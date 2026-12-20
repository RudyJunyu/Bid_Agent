"""从离线验收归档复制 SQLite，重建目录、矩阵和规则草稿。绝不写审批决定。"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path


def prepare(source: Path, target: Path) -> None:
    if target.is_relative_to(source) or target.exists():
        raise ValueError('需指定归档目录之外的全新输出目录')
    original = source / 'storage/data/bid_agent.db'
    storage = target / 'storage'
    database = storage / 'data/bid_agent.db'
    target.mkdir(parents=True, exist_ok=False)
    database.parent.mkdir(parents=True)
    with closing(sqlite3.connect(original.as_uri() + '?mode=ro', uri=True)) as src:
        with closing(sqlite3.connect(database)) as dest:
            src.backup(dest)
    # 归档副本继承旧轮次的已批准运行和已关闭发现；离线回放只验证本轮新 run，
    # 复制后先清空历史审批记录，避免把旧审批当作本轮结果。
    cleanup = {}
    with closing(sqlite3.connect(database)) as dest:
        for table in (
            'compliance_decision_events', 'compliance_findings', 'compliance_runs',
        ):
            exists = dest.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,),
            ).fetchone()
            if not exists:
                continue
            before = dest.total_changes
            dest.execute(f'DELETE FROM {table}')
            cleanup[table] = dest.total_changes - before
        dest.commit()
    print('cleaned historical compliance records:', cleanup, flush=True)
    os.environ.update(
        DATABASE_URL='', BID_STORAGE_DIR=str(storage), BID_DB_PATH=str(database),
        BID_VECTOR_STORE_ENABLED='false', RERANKER_ENABLED='false',
        CHROMA_PERSIST_DIR=str(storage / 'chroma'), LLM_API_KEY='', MINERU_API_TOKEN='',
    )
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
    from bid_agent.core import settings

    if settings.DB_PATH != database or settings.DATABASE_URL:
        raise RuntimeError('隔离数据库未生效')


def replay(sample: Path, output: Path, bidder_name: str) -> None:
    from bid_agent.core import settings
    from bid_agent.core.identity import Principal
    from bid_agent.infrastructure.docx_export import build_bid_docx, inspect_docx_structure
    from bid_agent.repositories import bids, reviews
    from bid_agent.services import (
        bid_export, bid_outline, compliance_review, evidence_section, response_matrix,
        stage_gates,
    )

    output.mkdir(parents=True)
    original = json.loads((sample / 'result.json').read_text(encoding='utf-8'))
    project, version = original['project_id'], original['document_version_id']
    user = Principal('local', '__local__', True)
    bid = bid_outline.outline_from_requirements(project, user, document_version_id=version)['bid_version']
    bid_id = bid['id']
    initial = response_matrix.rebuild_matrix(bid_id, user)
    for section in bid['sections']:
        evidence_section.generate_from_evidence(section['id'], user, use_llm=False)
    matrix = response_matrix.rebuild_matrix(bid_id, user)
    repeated = response_matrix.rebuild_matrix(bid_id, user)

    def links(payload):
        return sorted((r['requirement_item_id'], r['section_id']) for r in payload['rows'])

    if len({r['requirement_item_id'] for r in matrix['rows']}) != len(matrix['rows']):
        raise ValueError('重复矩阵行')
    if links(initial) != links(matrix) or links(matrix) != links(repeated):
        raise ValueError('矩阵重建不稳定')
    review = compliance_review.create_review_run(
        project, user, bid_version_id=bid_id, document_version_id=version, use_llm=False,
    )
    findings = review['findings']
    if any(f['decision_status'] != 'open' for f in findings):
        raise ValueError('离线复审不应自动关闭告警')
    star_row = next((
        row for row in matrix['rows']
        if row.get('requirement_marker') == '★'
        or '★' in str(row.get('requirement_title') or '')
    ), None)
    if star_row is None:
        raise RuntimeError(f'{sample.name} 缺少★条款，无法验证强制阻断')
    star_findings = [
        finding for finding in findings
        if finding.get('requirement_item_id') == star_row.get('requirement_item_id')
    ]
    if not star_findings:
        raise RuntimeError(f'{sample.name} 的★条款未产生审查发现，无法验证强制阻断')

    def expect_star_block(label, action):
        try:
            action()
        except ValueError as exc:
            message = str(exc)
            if '★' not in message:
                raise RuntimeError(f'{label} 因非★原因被阻断：{message}') from exc
            return message
        raise RuntimeError(f'{label} 未被★强制阻断')

    star_block_checks = {
        'decide_finding': expect_star_block(
            '审查发现接受', lambda: reviews.decide_finding(
                star_findings[0]['id'], user, decision_status='accepted',
                notes='离线校验：不得接受★',
            ),
        ),
        'approve_run': expect_star_block(
            '强制批准审查', lambda: reviews.approve_run(
                review['id'], user, approval_status='approved', force=True,
                notes='离线校验：强制批准不得绕过★',
            ),
        ),
        'stage_gate': expect_star_block(
            '强制通过检查闸门', lambda: stage_gates.mark_stage(
                project, 'check', user, status='passed', force_skip_high_risk=True,
                notes='离线校验：强制通过不得绕过★',
            ),
        ),
    }
    with closing(sqlite3.connect(settings.DB_PATH)) as conn:
        changed = conn.execute(
            "SELECT COUNT(*) FROM compliance_findings WHERE run_id=? AND decision_status!='open'",
            (review['id'],),
        ).fetchone()[0]
        approval = conn.execute(
            'SELECT approval_status FROM compliance_runs WHERE id=?', (review['id'],),
        ).fetchone()[0]
    if changed or approval not in {None, 'pending'}:
        raise RuntimeError('★阻断失败后审查记录状态被意外修改')
    try:
        bid_export.validate_export(project, user, bid_version_id=bid_id)
    except ValueError as exc:
        blocked = str(exc)
    else:
        raise RuntimeError('未批准的新标书不应通过正式导出校验')
    bid = bids.get_bid_version(bid_id, user)
    checks = {}
    for template in ('full', 'technical', 'commercial', 'dark_technical'):
        terms = bid_export._collect_dark_identity_terms(project, user, bidder_name) if template == 'dark_technical' else []
        title = '离线草稿（未经审批）' + bid['title']
        data = build_bid_docx(
            project_name=title, outline_tree=bid['outline_tree'], sections=bid['sections'],
            cover={'title': title, 'bidder_name': bidder_name}, missing_materials=matrix['missing_materials'],
            matrix_rows=matrix['rows'], template_id=template, identity_terms=terms,
        )
        checks[template] = inspect_docx_structure(data, forbidden_terms=terms)
        if not checks[template]['has_toc_field'] or not checks[template]['has_page_numbers']:
            raise ValueError(f'{template} 缺少目录域或页码')
        if terms and checks[template]['identity_leak_count']:
            raise ValueError('暗标草稿存在身份泄漏，停止保存')
        (output / f'export-{template}.docx').write_bytes(data)
    risks = Counter(f['check_name'] for f in findings if f['severity'] in {'high', 'critical'})
    result = {
        'slug': sample.name, 'project_id': project, 'document_version_id': version,
        'bid_version_id': bid_id, 'review_initial': {'finding_count': len(findings)},
        'open_high_risk': risks, 'review_run_id': review['id'], 'formal_export_blocked': blocked,
        'star_block_checks': star_block_checks,
        'matrix_after_generation': matrix, 'draft_checks': checks, 'use_llm': False,
    }
    (output / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(sample.name, len(links(matrix)), risks, blocked[:38], flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--bidder-name', default='离线评测示例有限公司')
    args = parser.parse_args()
    source, target = args.source.resolve(), args.output.resolve()
    samples = sorted((source / 'samples').glob('*/result.json'))
    if not samples:
        parser.error('归档缺少 samples/*/result.json')
    prepare(source, target)
    for path in samples:
        replay(path.parent, target / 'samples' / path.parent.name, args.bidder_name)
    from eval_quality_metrics import main as evaluate

    raise SystemExit(evaluate(['--run-dir', str(target), '--bidder-name', args.bidder_name,
                               '--json-out', str(target / 'metrics.json')]))


if __name__ == '__main__':
    main()
