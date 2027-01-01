#!/usr/bin/env python3
"""三样例端到端验收运行器（仓库正式版本，跨 Windows/macOS/Linux，无硬编码个人路径）。

与旧版 ``.work/`` 临时脚本的关键区别：

1. **默认不调付费 LLM**：离线规则成章可直接复现管线；只有显式加 ``--use-llm`` 才读取
   ``.env`` 中的 LLM 凭据跑真实模型成章，且报告中 ``generation_mode`` 如实记录。
2. **不冒充人工、不伪造闭环**：
   - 不批量把要求 ``POST /review`` 成 ``confirmed`` 后声称“人工审核完成”；保留抽取默认状态并记录分布；
   - 默认不执行外部脚本正文补写（``--allow-script-body-edits`` 显式开启才执行，并单列 ``script_adjusted``）；
   - 默认不接受任何 ``open_high`` 风险（``--simulate-risk-decisions`` 显式开启时才模拟 ``accepted``，
     备注写明「自动化脚本模拟风险接受，非人工复核」，并计数 ``simulated_risk_decision_count``）；
   - ``human_reviewed`` 阶段恒为未执行（``performed=False, metrics=None``），
     ``human_review_completed`` 与 ``business_acceptance_passed`` 恒为 ``False``。
3. **正式导出与草稿预览分离**：正式导出 ``export_mode='formal'``（``force_skip_gate=False``）被门禁阻断时
   如实记录失败/400，绝不拿草稿冒充正式产物；草稿预览 ``export_mode='draft'`` 单独保存为
   ``draft-<template>.docx``（``preview_only=True``，不计入正式导出通过）。
4. **AI 原始成稿质量在管线内冻结采集**：成章任务一结束即对隔离库做 ``backup`` 冻结到独立快照库，
   计算 ``ai_original`` 指标；即使后续显式开启脚本补写/模拟风险决策也不会污染 ``ai_original``。
5. **汇总单快照原子写出**：每个样例父进程独立子进程隔离 DB；最终汇总由 ``acceptance_report``
   构造并通过 ``validate_summary_consistency`` 后才原子落盘。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / 'backend') not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / 'backend'))

from scripts import acceptance_report as ar  # noqa: E402

DEFAULT_BIDDER_NAME = '云枢数科（预设虚构测试企业）有限公司'
STAGE_KEYS = ('requirements', 'outline')

SAMPLES: dict[str, dict[str, str]] = {
    '01-anyang-service': {
        'source_file': '01-anyang-zhengwu-yunwei.pdf',
        'title': '安阳市政务云运维服务项目（验收样例）',
    },
    '02-anhui-goods': {
        'source_file': '02-anhui-shuili-wenxianxitong.pdf',
        'title': '安徽文献管理系统升级与设备采购项目（验收样例）',
    },
    '03-customs-docx': {
        'source_file': '海关总署2025年数据治理咨询及实施服务采购项目(CG2025-BJ-GK-FW-017-包2)招标文件.docx',
        'title': '数据治理咨询及实施服务采购项目包2（验收样例）',
    },
}


def log(msg: str, slug: str = '') -> None:
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M:%S')
    prefix = f'[{stamp}] [{slug}] ' if slug else f'[{stamp}] '
    print(prefix + msg, flush=True)


def now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat()


def load_env_file(path: Path | None = None) -> dict[str, str]:
    env_file = path or (REPO_ROOT / '.env')
    out: dict[str, str] = {}
    if not env_file.exists():
        return out
    for line in env_file.read_text(encoding='utf-8-sig').splitlines():
        s = line.strip()
        if not s or s.startswith('#') or '=' not in s:
            continue
        k, v = s.split('=', 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def extract_list(payload: Any) -> list:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ('items', 'rows', 'assets', 'exports', 'artifacts', 'versions', 'fields', 'data', 'templates'):
            if isinstance(payload.get(key), list):
                return payload[key]
        for value in payload.values():
            if isinstance(value, list):
                return value
    return []


def docx_bytes(title: str, paragraphs: list[str]) -> bytes:
    from docx import Document

    doc = Document()
    doc.add_heading(title, level=1)
    for text in paragraphs:
        doc.add_paragraph(text)
    stream = io.BytesIO()
    doc.save(stream)
    return stream.getvalue()


def freeze_sqlite_snapshot(src_db: Path, dst_db: Path) -> None:
    """Consistent SQLite backup snapshot (never touches source content)."""
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(f'file:{src_db.resolve().as_posix()}?mode=ro', uri=True)
    src_conn.execute('PRAGMA temp_store = MEMORY')
    dst_conn = sqlite3.connect(str(dst_db))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()


def preset_asset_specs() -> list[dict[str, Any]]:
    from bid_agent.core.proof_materials import REQUIRED_MATERIAL_RULES

    qual_keys = {
        'legal_rep_authorization', 'commitment_letter', 'iso9001', 'iso14001', 'iso45001',
        'itss', 'safety_production_license', 'business_operation_permit', 'qualification_certificate',
        'business_license', 'energy_or_compulsory_certificate',
    }
    fin_keys = {'financial_audit_report', 'bid_bond'}
    perf_keys = {'project_performance', 'third_party_test_report'}
    specs: list[dict[str, Any]] = []
    for rule in REQUIRED_MATERIAL_RULES:
        key = rule['key']
        category = (
            'qualification' if key in qual_keys
            else ('financial' if key in fin_keys
                  else ('performance' if key in perf_keys
                        else ('personnel' if key in {'personnel_certificate', 'project_manager_experience'} else 'qualification')))
        )
        specs.append({
            'key': key,
            'category': category,
            'label': rule['label'],
            'keywords': list(rule['asset_keywords']),
            'triggers': list(rule['trigger_keywords']),
            'asset_rule_key': key,
        })
    return specs


def make_job_drainer(client: Any, executors: dict[str, Any], slug: str):
    def drain_job(job_id: str, *, label: str, timeout_sec: int = 1800) -> tuple[dict, dict]:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            info = client.get(f'/v1/jobs/{job_id}')
            job = info.json() if info.status_code == 200 else {}
            if job.get('status') in {'succeeded', 'failed', 'cancelled'}:
                break
            claimed = executors['claim'](job_id)
            if claimed:
                kind = str(claimed.get('kind') or 'parse')
                try:
                    executors[kind](claimed['id'], claimed['lease_token'])
                except Exception as exc:  # noqa: BLE001 - worker executor records failure itself
                    log(f'worker 执行异常 {kind}: {exc!r} ({label})', slug)
            else:
                time.sleep(0.5)
            time.sleep(0.2)
        final_job = client.get(f'/v1/jobs/{job_id}').json()
        result_resp = client.get(f'/v1/jobs/{job_id}/result')
        result = result_resp.json() if result_resp.status_code == 200 and isinstance(result_resp.json(), (dict, list)) else {}
        return final_job, result

    return drain_job


def provision_fixture_assets(client: Any, project_id: str, slug: str, drain_job: Any, bidder_name: str) -> dict[str, Any]:
    """Provision explicit fictional test fixtures (clearly labelled in DB and audit)."""
    stats = {
        'fixture_declared': True,
        'created': 0,
        'linked': 0,
        'usable_after_link': 0,
        'parse_succeeded': 0,
        'parse_failed': 0,
        'failures': [],
    }
    for index, spec in enumerate(preset_asset_specs(), start=1):
        cert_no = f'PRESET-{index:02d}-2025-TEST'
        title = f"{spec['keywords'][0]}（{bidder_name}）"
        notes = (
            '【自动化测试虚构夹具】用于流程连通性测试的虚构材料，非真实企业资质、业绩或人工审核结果。'
            f"关键词：{'、'.join(spec['keywords'][:4])}。"
        )
        resp = client.post('/v1/enterprise-assets', json={
            'category': spec['category'],
            'title': title,
            'subject_name': bidder_name,
            'certificate_no': cert_no,
            'issuer': '自动化测试虚构发证机构（非真实机构）',
            'issued_on': '2025-06-01',
            'expires_on': '2032-12-31',
            'status': 'active',
            'review_notes': notes,
            'tags': spec['keywords'][:6],
            'metadata': {
                'preset_fixture': True,
                'fixture_note': '自动化脚本生成的虚构测试材料，不得用于真实投标',
                'preset_rule_key': spec['asset_rule_key'],
            },
        })
        if resp.status_code != 201:
            stats['failures'].append({'key': spec['key'], 'stage': 'create', 'http': resp.status_code})
            continue
        asset = resp.json()
        asset_id = asset['id']
        stats['created'] += 1
        paragraphs = [
            f'持有人：{bidder_name}（自动化虚构测试主体）',
            f'证书或资料编号：{cert_no}（虚构编号）',
            '出具机构：自动化测试虚构发证机构；出具日期：2025-06-01；有效期至：2032-12-31。',
            f'资料名称：{title}',
            f"能力说明：用于自动化测试的模拟材料，覆盖{'、'.join(spec['keywords'])}关键词，不代表真实履约证明。",
            '本文件仅用于自动化验收脚本测试，禁止作为真实投标资质或业绩证明。',
        ]
        vb = docx_bytes(title, paragraphs)
        up = client.post(
            f'/v1/enterprise-assets/{asset_id}/versions',
            files={'file': (f'fixture-{spec["key"]}.docx', vb, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
            data={'notes': '自动化测试虚构附件'},
        )
        if up.status_code not in {200, 201}:
            stats['failures'].append({'key': spec['key'], 'stage': 'upload', 'http': up.status_code})
            continue
        upj = up.json()
        version_id = (upj.get('version') or {}).get('id') or upj.get('id')
        link = client.post(f'/v1/projects/{project_id}/assets/{asset_id}/link')
        if link.status_code in {200, 201}:
            stats['linked'] += 1
        pj = client.post(
            f'/v1/projects/{project_id}/assets/{asset_id}/parse-jobs',
            headers={'Idempotency-Key': f'{slug}-fixture-{index}-{uuid.uuid4().hex[:6]}'},
            json={'version_id': version_id, 'parse_method': 'auto'},
        )
        if pj.status_code in {200, 201, 202}:
            pj_id = (pj.json().get('job') or pj.json()).get('id')
            jfinal, _ = drain_job(pj_id, label=f'fixture-{spec["key"]}', timeout_sec=240)
            if jfinal.get('status') == 'succeeded':
                stats['parse_succeeded'] += 1
            else:
                stats['parse_failed'] += 1
        # Confirm parsed fields so fixture assets count as usable fixtures (labelled test fixture, not human review).
        fresp = client.get(f'/v1/enterprise-asset-versions/{version_id}/fields')
        for field in extract_list(fresp.json()):
            if field.get('id'):
                client.patch(f'/v1/enterprise-asset-fields/{field["id"]}', json={'status': 'confirmed'})
    uresp = client.get(f'/v1/projects/{project_id}/assets', params={'usable_only': 'true'})
    stats['usable_after_link'] = len(extract_list(uresp.json()))
    return stats


def run_script_body_edits_via_product_api(client: Any, project_id: str, bid_id: str) -> dict[str, Any]:
    """Optional script-stage remediation using product rule-evidence API only.

    Never writes custom prose strings or overwrites response_summary with fake
    "人工复核" text.  Returns the count of sections whose body changed.
    """
    matrix = client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()
    rows = [r for r in (matrix.get('rows') or []) if not r.get('is_orphan')]
    target_section_ids = sorted({
        str(r['section_id'])
        for r in rows
        if r.get('section_id') and (
            r.get('response_status') in {'pending', 'drafted', 'missing_material'}
            or r.get('formal_body_problem')
        )
    })
    changed = 0
    for sid in target_section_ids:
        before = client.get(f'/v1/bid-sections/{sid}')
        before_text = str(before.json().get('body_markdown') or '') if before.status_code == 200 else ''
        gen = client.post(f'/v1/bid-sections/{sid}/generate-from-evidence', json={
            'overwrite': False, 'use_llm': False, 'mark_generate_gate': False,
        })
        if gen.status_code == 200:
            after = client.get(f'/v1/bid-sections/{sid}')
            after_text = str(after.json().get('body_markdown') or '') if after.status_code == 200 else ''
            if after_text != before_text:
                changed += 1
        # Sync response statuses for rows that already have valid formal blocks, without
        # touching missing_materials or summary fields.  Server-side hard gates still enforce validity.
        for r in rows:
            if str(r.get('section_id') or '') != sid or r.get('response_status') not in {'pending', 'drafted'}:
                continue
            client.patch(f'/v1/requirement-responses/{r["id"]}', json={'response_status': 'responded'})
    return {
        'performed': True,
        'target_section_count': len(target_section_ids),
        'sections_body_changed_count': changed,
        'notes': '仅调用产品规则证据成章接口（use_llm=False）与正文无补写文本模板；不清理材料缺口，不写人工复核摘要',
    }


def collect_metrics_bundle(
    sample_dir: Path,
    db_path: Path,
    *,
    project_id: str,
    bid_version_id: str,
    document_version_id: str,
    slug: str,
    bidder_name: str,
    golden_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    snap = ar.collect_readonly_snapshot(db_path, project_id=project_id, bid_version_id=bid_version_id)
    official = ar.evaluate_official_metrics_isolated(
        sample_dir,
        db_path,
        project_id=project_id,
        bid_version_id=bid_version_id,
        document_version_id=document_version_id,
        slug=slug,
        bidder_name=bidder_name,
        golden_dir=golden_dir,
    )
    struct_score = ar.compute_structured_scoring_metrics(
        snap['requirement_rows'], snap['rows'], snap['section_rows'], snap['asset_rows'],
    )
    compact = ar._compact_official_metrics(official)
    compact['structured_scoring_metrics'] = struct_score
    compact['formal_status_summary'] = {
        k: snap['formal_status'][k]
        for k in ('star_total', 'star_responded_valid', 'non_star_material_gap_row_count',
                  'scoring_material_gap_row_count', 'response_status_counts')
    }
    compact['open_high_count_at_snapshot'] = snap['final_review']['open_high_count']
    return compact, official, snap['rows']


def run_single_sample(args: argparse.Namespace) -> int:
    """Child-process worker entry: runs one slug against its own isolated SQLite DB."""
    slug = args.slug
    spec = SAMPLES[slug]
    sample_dir = args.work_dir / 'samples' / slug
    runtime_dir = args.work_dir / 'db_runs' / slug
    sample_dir.mkdir(parents=True, exist_ok=True)
    (runtime_dir / 'storage' / 'data').mkdir(parents=True, exist_ok=True)
    db_path = runtime_dir / 'storage' / 'data' / 'bid_agent.db'

    # Clean environment for this isolated run.
    env_map = load_env_file() if args.use_llm else {}
    os.environ['DATABASE_URL'] = ''
    os.environ['BID_DB_PATH'] = str(db_path)
    os.environ['BID_STORAGE_DIR'] = str(runtime_dir / 'storage')
    os.environ['CHROMA_PERSIST_DIR'] = str(runtime_dir / 'chroma')
    os.environ['BID_VECTOR_STORE_ENABLED'] = 'false'
    os.environ['RERANKER_ENABLED'] = 'false'
    os.environ['BID_AUTH_ENABLED'] = 'false'
    os.environ['BID_ALLOW_SERVER_PATHS'] = 'false'
    os.environ['LLM_LOG_CONTENT'] = 'false'
    os.environ['LLM_FALLBACK_MODELS'] = ''
    os.environ['BID_OBJECT_STORE'] = 'local'
    if args.use_llm:
        for key in ('LLM_API_KEY', 'LLM_BASE_URL', 'LLM_MODEL_ID'):
            if env_map.get(key):
                os.environ[key] = env_map[key]
        if not os.environ.get('LLM_API_KEY'):
            raise RuntimeError(f'{slug}: --use-llm 已开启但环境变量/.env 中缺少 LLM_API_KEY')
    else:
        os.environ['LLM_API_KEY'] = ''
    os.environ['MINERU_API_TOKEN'] = ''

    from fastapi.testclient import TestClient

    from bid_agent.main import app
    from bid_agent.repositories import jobs as jobs_repo
    from bid_agent.services import (
        asset_parse_jobs,
        export_jobs,
        parse_jobs,
        section_jobs,
    )

    executors = {
        'claim': jobs_repo.claim_job,
        'parse': lambda jid, tok: parse_jobs.execute_parse_job(jid, lease_token=tok),
        'export': lambda jid, tok: export_jobs.execute_job(jid, lease_token=tok),
        'section_generation': lambda jid, tok: section_jobs.execute_job(jid, lease_token=tok),
        'asset_parse': lambda jid, tok: asset_parse_jobs.execute_job(jid, lease_token=tok),
    }

    history: list[dict[str, Any]] = []
    script_body_edit_count = 0
    simulated_risk_decision_count = 0
    golden_dir = (args.golden_dir or (REPO_ROOT / 'docs' / 'samples' / 'golden')).resolve()
    generation_mode = 'llm' if args.use_llm else 'rule_offline'

    with TestClient(app) as client:
        drain_job = make_job_drainer(client, executors, slug)
        log(f'开始创建项目与上传招标文件（generation_mode={generation_mode}）', slug)
        proj_resp = client.post('/v1/projects', json={'title': spec['title']})
        proj_resp.raise_for_status()
        project_id = proj_resp.json()['id']

        src_path = REPO_ROOT / 'docs' / 'samples' / spec['source_file']
        mime = (
            'application/pdf' if src_path.suffix.lower() == '.pdf'
            else 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        )
        up = client.post(
            f'/v1/projects/{project_id}/documents',
            files={'file': (src_path.name, src_path.read_bytes(), mime)},
            data={'kind': 'tender'},
        )
        assert up.status_code in {200, 201}, up.text[:300]
        doc_version_id = up.json()['version']['id']

        pj = client.post(
            f'/v1/document-versions/{doc_version_id}/parse-jobs',
            headers={'Idempotency-Key': f'{slug}-parse-{uuid.uuid4().hex[:6]}'},
            json={'parse_method': 'auto', 'enable_table': True, 'timeout': 600},
        )
        assert pj.status_code in {200, 201, 202}, pj.text[:300]
        parse_job_id = (pj.json().get('job') or pj.json())['id']
        pjob, _ = drain_job(parse_job_id, label='tender-parse', timeout_sec=900)
        assert pjob.get('status') == 'succeeded', f'招标文件解析失败: {pjob}'

        ex = client.post(
            f'/v1/document-versions/{doc_version_id}/requirements/extract',
            json={'job_id': parse_job_id, 'use_llm': False},
        )
        assert ex.status_code in {200, 201}, ex.text[:300]
        req_payload = client.get(f'/v1/document-versions/{doc_version_id}/requirements').json()
        req_items = req_payload.get('items') or []
        review_status_counts = dict(Counter(str(r.get('review_status') or 'draft') for r in req_items))
        history.append({
            'event': 'requirement_extraction',
            'at': now_iso(),
            'review_status_counts': review_status_counts,
            'note': '未批量 POST /review 确认要求，保留规则抽取默认状态；不冒充人工逐条审核',
        })

        st_req = client.post(f'/v1/projects/{project_id}/stages/requirements', json={
            'status': 'passed', 'notes': '【自动化脚本推进阶段，非人工审核】要求抽取完成',
        })
        history.append({'event': 'stage_requirements', 'http_status': st_req.status_code})

        ol = client.post(
            f'/v1/projects/{project_id}/outline/from-requirements',
            json={'document_version_id': doc_version_id},
        )
        assert ol.status_code in {200, 201}, ol.text[:300]
        bid_id = ol.json()['bid_version']['id']
        st_out = client.post(f'/v1/projects/{project_id}/stages/outline', json={
            'status': 'passed', 'notes': '【自动化脚本推进阶段，非人工审核】目录生成完成',
        })
        history.append({'event': 'stage_outline', 'http_status': st_out.status_code})

        fixture_stats = {'fixture_declared': False, 'skipped': True}
        if args.fixture_assets:
            fixture_stats = provision_fixture_assets(client, project_id, slug, drain_job, args.bidder_name)
            log(f"虚构夹具资产可用数: {fixture_stats.get('usable_after_link')}", slug)

        client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild', params={'include_orphans': 'false'})

        # Section generation via product API / worker.
        if args.use_llm:
            sg = client.post(
                f'/v1/bid-versions/{bid_id}/section-generation-jobs',
                headers={'Idempotency-Key': f'{slug}-sg-{uuid.uuid4().hex[:6]}'},
                json={'scope': 'all', 'overwrite': True, 'use_llm': True, 'mark_generate_gate': True},
            )
            sg_summary: dict[str, Any] = {'http_status': sg.status_code}
            if sg.status_code in {200, 201, 202}:
                sg_id = (sg.json().get('job') or sg.json())['id']
                jfinal, jresult = drain_job(sg_id, label='section-generation-llm', timeout_sec=2700)
                sg_summary.update({'job_status': jfinal.get('status'), 'result': jresult if isinstance(jresult, dict) else {}})
            else:
                sg_summary['detail'] = sg.text[:240]
            history.append({'event': 'llm_section_generation', 'at': now_iso(), 'detail': sg_summary})
        else:
            history.append({'event': 'offline_rule_generation', 'at': now_iso(), 'note': '默认离线模式（未调用付费 LLM）'})

        # Even in offline default, run product offline section generation so draft chapters exist
        # (explicitly labelled generation_mode='rule_offline').
        if not args.use_llm:
            bid_for_fill = client.get(f'/v1/bid-versions/{bid_id}').json()
            for sec in bid_for_fill.get('sections') or []:
                body_resp = client.get(f'/v1/bid-sections/{sec["id"]}')
                body_text = str(body_resp.json().get('body_markdown') or '') if body_resp.status_code == 200 else ''
                if not body_text.strip():
                    client.post(f'/v1/bid-sections/{sec["id"]}/generate-from-evidence', json={
                        'overwrite': False, 'use_llm': False, 'mark_generate_gate': False,
                    })

        client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild', params={'include_orphans': 'false'})

        # Initial compliance review on untouched AI/rule-generated output.
        rr_init = client.post(f'/v1/projects/{project_id}/review-runs', json={
            'bid_version_id': bid_id, 'document_version_id': doc_version_id, 'use_llm': False,
        })
        assert rr_init.status_code in {200, 201}, rr_init.text[:300]
        init_run = rr_init.json()
        init_open_high = [
            f for f in (init_run.get('findings') or [])
            if f.get('decision_status') == 'open' and f.get('severity') in {'high', 'critical'}
        ]
        negative_approve = {'attempted': False}
        if init_open_high:
            neg = client.post(f"/v1/review-runs/{init_run['id']}/approve", json={
                'approval_status': 'approved', 'force': False,
                'notes': '【自动化负向门禁测试】存在未处理高风险时验证非 force 审批应被拒绝',
            })
            negative_approve = {'attempted': True, 'http_status': neg.status_code, 'blocked_as_expected': neg.status_code == 400}

        # Freeze TRUE AI-original (or rule-original) DB snapshot BEFORE any script edits or risk decisions.
        frozen_ai_db = args.work_dir / 'snapshots' / f'{slug}-ai-original.db'
        freeze_sqlite_snapshot(db_path, frozen_ai_db)
        ai_compact, _ai_official, _ = collect_metrics_bundle(
            sample_dir, frozen_ai_db,
            project_id=project_id, bid_version_id=bid_id, document_version_id=doc_version_id,
            slug=slug, bidder_name=args.bidder_name, golden_dir=golden_dir,
        )
        ai_compact['initial_review'] = {
            'compliance_run_id': init_run['id'],
            'finding_count': len(init_run.get('findings') or []),
            'open_high_count': len(init_open_high),
            'open_high_by_check': dict(Counter(f.get('check_name') for f in init_open_high)),
        }
        ai_compact['negative_approve_with_open_high_blocked'] = negative_approve
        log(
            f"原始成稿冻结快照完成：open_high={len(init_open_high)} 占位={ai_compact.get('placeholders')} "
            f"强制块有效率={(ai_compact.get('mandatory_clause_response') or {}).get('clause_body_valid_rate')}",
            slug,
        )

        # Optional script-adjusted stage (default OFF).
        script_compact = None
        script_prov: dict[str, Any] = {}
        script_body_edit_count = 0
        if args.allow_script_body_edits:
            edit_info = run_script_body_edits_via_product_api(client, project_id, bid_id)
            script_body_edit_count = int(edit_info.get('sections_body_changed_count') or 0)
            client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild', params={'include_orphans': 'false'})
            client.post(f'/v1/projects/{project_id}/review-runs', json={
                'bid_version_id': bid_id, 'document_version_id': doc_version_id, 'use_llm': False,
            })
            frozen_script_db = args.work_dir / 'snapshots' / f'{slug}-script-adjusted.db'
            freeze_sqlite_snapshot(db_path, frozen_script_db)
            script_compact, _script_official, _ = collect_metrics_bundle(
                sample_dir, frozen_script_db,
                project_id=project_id, bid_version_id=bid_id, document_version_id=doc_version_id,
                slug=slug, bidder_name=args.bidder_name, golden_dir=golden_dir,
            )
            script_prov = {'snapshot_db': str(frozen_script_db), 'edit_detail': edit_info}
            history.append({'event': 'script_adjusted_stage', 'at': now_iso(), **edit_info})

        # Final review run AFTER all body edits (if any) so open_high & content_hash match current body.
        rr_final = client.post(f'/v1/projects/{project_id}/review-runs', json={
            'bid_version_id': bid_id, 'document_version_id': doc_version_id, 'use_llm': False,
        })
        assert rr_final.status_code in {200, 201}, rr_final.text[:300]
        final_run = rr_final.json()
        final_run_id = final_run['id']
        open_high_list = [
            f for f in (final_run.get('findings') or [])
            if f.get('decision_status') == 'open' and f.get('severity') in {'high', 'critical'}
        ]

        # Risk decisions: default NONE (no /decide calls at all).
        decision_plan = ar.plan_risk_decisions(open_high_list, allow_simulated=args.simulate_risk_decisions)
        if decision_plan['will_call_decide_api']:
            for payload in decision_plan['decision_payloads']:
                fid = payload['finding_id']
                dresp = client.post(f'/v1/review-findings/{fid}/decide', json={
                    'decision_status': payload['decision_status'],
                    'notes': payload['notes'],
                })
                if dresp.status_code == 200:
                    simulated_risk_decision_count += 1
            history.append({
                'event': 'simulated_risk_decisions_applied',
                'at': now_iso(),
                'simulated_risk_decision_count': simulated_risk_decision_count,
                'note': ar.SIMULATED_DECISION_NOTE_TAG,
            })

        # Non-force approval & check gate on final run (never pass force=True).
        approve_block = {
            'attempted': True,
            'http_status': None,
            'approval_status': None,
            'force': False,
            'compliance_run_id': final_run_id,
            'bid_version_id': bid_id,
            'content_hash': ar.collect_readonly_snapshot(db_path, project_id=project_id, bid_version_id=bid_id)['content_hash'],
            'detail': None,
        }
        ap = client.post(f'/v1/review-runs/{final_run_id}/approve', json={
            'approval_status': 'approved', 'force': False,
            'notes': '【自动化验收脚本非 force 审批请求】不代表真实业务负责人人工审批',
        })
        approve_block.update({
            'http_status': ap.status_code,
            'approval_status': (ap.json().get('approval_status') if ap.status_code == 200 and isinstance(ap.json(), dict) else None),
            'detail': None if ap.status_code == 200 else (
                ap.json().get('detail') if ap.headers.get('content-type', '').startswith('application/json') else ap.text[:240]
            ),
        })

        check_block = {
            'attempted': True,
            'http_status': None,
            'force_skip_high_risk': False,
            'bid_version_id': bid_id,
            'content_hash': ar.collect_readonly_snapshot(db_path, project_id=project_id, bid_version_id=bid_id)['content_hash'],
            'detail': None,
        }
        cg = client.post(f'/v1/projects/{project_id}/stages/check', json={
            'status': 'passed', 'force_skip_high_risk': False,
            'notes': '【自动化验收脚本非 force check 闸门请求】',
        })
        check_block.update({
            'http_status': cg.status_code,
            'detail': None if cg.status_code == 200 else (
                cg.json().get('detail') if cg.headers.get('content-type', '').startswith('application/json') else cg.text[:240]
            ),
        })

        # Exports: formal (no force) vs draft preview, kept strictly separate.
        formal_exports: dict[str, Any] = {}
        draft_exports: dict[str, Any] = {}
        for tpl in ('full', 'dark_technical'):
            er = client.post(f'/v1/projects/{project_id}/export-jobs', json={
                'bid_version_id': bid_id,
                'document_version_id': doc_version_id,
                'export_mode': 'formal',
                'force_skip_gate': False,
                'bidder_name': args.bidder_name,
                'template_id': tpl,
                'convert_pdf': False,
                'notes': '【自动化验收脚本】非 force 正式导出（export_mode=formal）',
            })
            exp_entry: dict[str, Any] = {
                'export_mode': 'formal',
                'bid_version_id': bid_id,
                'force_skip_gate': False,
                'content_hash': ar.collect_readonly_snapshot(db_path, project_id=project_id, bid_version_id=bid_id)['content_hash'],
                'create_http_status': er.status_code,
            }
            if er.status_code not in {200, 201, 202}:
                exp_entry['detail'] = (
                    er.json().get('detail') if er.headers.get('content-type', '').startswith('application/json') else er.text[:240]
                )
                exp_entry['job_status'] = None
            else:
                ejob_id = (er.json().get('job') or er.json())['id']
                jfinal, _ = drain_job(ejob_id, label=f'formal-export-{tpl}', timeout_sec=900)
                exp_entry['job_status'] = jfinal.get('status')
                exp_entry['job_error'] = jfinal.get('error_message') or jfinal.get('error')
                if jfinal.get('status') == 'succeeded':
                    exports_list = extract_list(client.get(f'/v1/projects/{project_id}/exports').json())
                    candidates = [
                        a for a in exports_list
                        if str(a.get('template_id') or '') == tpl or tpl in str(a.get('file_name') or '')
                    ]
                    candidates.sort(key=lambda a: str(a.get('created_at') or ''))
                    if candidates:
                        artifact = candidates[-1]
                        dl = client.get(f"/v1/exports/{artifact['id']}/download")
                        if dl.status_code == 200 and len(dl.content) > 1000:
                            out_file = sample_dir / f'export-{tpl}.docx'
                            out_file.write_bytes(dl.content)
                            exp_entry['saved_file'] = out_file.name
                            exp_entry['docx_inspection'] = ar.inspect_word_file(out_file, dark=(tpl == 'dark_technical'))
            formal_exports[tpl] = exp_entry
            log(f"正式导出 {tpl}: create_http={exp_entry['create_http_status']} job={exp_entry.get('job_status')}", slug)

            # Draft preview (explicit preview_only=True; never counted as formal success).
            dr = client.post(f'/v1/projects/{project_id}/export-jobs', json={
                'bid_version_id': bid_id,
                'document_version_id': doc_version_id,
                'export_mode': 'draft',
                'force_skip_gate': False,
                'bidder_name': args.bidder_name,
                'template_id': tpl,
                'convert_pdf': False,
                'notes': '【自动化验收脚本】草稿预览导出（export_mode=draft，不计正式通过）',
            })
            draft_entry: dict[str, Any] = {
                'export_mode': 'draft',
                'preview_only': True,
                'bid_version_id': bid_id,
                'force_skip_gate': False,
                'content_hash': ar.collect_readonly_snapshot(db_path, project_id=project_id, bid_version_id=bid_id)['content_hash'],
                'create_http_status': dr.status_code,
            }
            if dr.status_code not in {200, 201, 202}:
                draft_entry['detail'] = (
                    dr.json().get('detail') if dr.headers.get('content-type', '').startswith('application/json') else dr.text[:240]
                )
                draft_entry['job_status'] = None
            else:
                djob_id = (dr.json().get('job') or dr.json())['id']
                djfinal, _ = drain_job(djob_id, label=f'draft-export-{tpl}', timeout_sec=900)
                draft_entry['job_status'] = djfinal.get('status')
                draft_entry['job_error'] = djfinal.get('error_message') or djfinal.get('error')
                if djfinal.get('status') == 'succeeded':
                    exports_list = extract_list(client.get(f'/v1/projects/{project_id}/exports').json())
                    # Match draft job id via artifact payload if present; fallback newest artifact for this template
                    # created after job start (draft file names contain '-draft').
                    draft_cands = [a for a in exports_list if 'draft' in str(a.get('file_name') or '')]
                    draft_cands = [
                        a for a in draft_cands
                        if str(a.get('template_id') or tpl) == tpl or f'-{tpl}-draft' in str(a.get('file_name') or '')
                    ]
                    draft_cands.sort(key=lambda a: str(a.get('created_at') or ''))
                    if draft_cands:
                        artifact = draft_cands[-1]
                        dl = client.get(f"/v1/exports/{artifact['id']}/download")
                        if dl.status_code == 200 and len(dl.content) > 1000:
                            out_file = sample_dir / f'draft-{tpl}.docx'
                            out_file.write_bytes(dl.content)
                            draft_entry['saved_file'] = out_file.name
                            draft_entry['docx_inspection'] = ar.inspect_word_file(out_file, dark=(tpl == 'dark_technical'))
            draft_exports[tpl] = draft_entry

    # Final single-snapshot read-only state (after all writes committed).
    snap = ar.collect_readonly_snapshot(db_path, project_id=project_id, bid_version_id=bid_id)
    official_now = ar.evaluate_official_metrics_isolated(
        sample_dir, db_path,
        project_id=project_id, bid_version_id=bid_id, document_version_id=doc_version_id,
        slug=slug, bidder_name=args.bidder_name, golden_dir=golden_dir,
    )
    struct_now = ar.compute_structured_scoring_metrics(
        snap['requirement_rows'], snap['rows'], snap['section_rows'], snap['asset_rows'],
    )

    quality_stages = ar.build_unattended_quality_stages(
        ai_original_metrics=ai_compact,
        ai_original_provenance={
            'frozen_snapshot_db': str(frozen_ai_db),
            'generation_mode': generation_mode,
            'fixture_assets_used': bool(args.fixture_assets),
            'captured_before_script_edits_and_risk_decisions': True,
            'note': 'AI/规则原始成稿在成章刚结束、任何脚本补写或风险决策前冻结（离线默认 generation_mode=rule_offline 时会标明）',
        },
        script_adjusted_metrics=script_compact,
        script_adjusted_provenance=script_prov,
    )

    entry = {
        'slug': slug,
        'project_id': project_id,
        'bid_version_id': snap['bid_version_id'],
        'compliance_run_id': snap['compliance_run_id'],
        'content_hash': snap['content_hash'],
        'snapshot_id': snap['snapshot_id'],
        'captured_at': snap['captured_at'],
        'generation_mode': generation_mode,
        'fixture_assets_used': bool(args.fixture_assets),
        'fixture_asset_stats': fixture_stats,
        'source_db_path': str(db_path),
        'formal_status': snap['formal_status'],
        'final_review': snap['final_review'],
        'approval_latest_in_db': snap['approval_latest_in_db'],
        'approval': approve_block,
        'check_gate': check_block,
        'formal_exports': formal_exports,
        'draft_exports': draft_exports,
        'zero_force_audit': snap['zero_force_audit'],
        'simulation': {
            'simulated_risk_decision_count': simulated_risk_decision_count,
            'simulation_allowed_by_caller': bool(args.simulate_risk_decisions),
            'script_body_edit_count': script_body_edit_count,
        },
        'quality_stages': quality_stages,
        'metrics': ar._compact_official_metrics(official_now),
        'structured_scoring_metrics': struct_now,
        'history': history,
    }

    ar.write_json_atomic(sample_dir / 'sample_summary_entry.json', entry)
    result_file = {
        'slug': slug,
        'project_id': project_id,
        'bid_version_id': entry['bid_version_id'],
        'document_version_id': doc_version_id,
        'schema_version': ar.SUMMARY_SCHEMA_VERSION,
        'generation_mode': generation_mode,
        'sample_summary_entry': entry,
    }
    ar.write_json_atomic(sample_dir / 'result.json', result_file)
    log('完成并原子写入 sample_summary_entry.json / result.json', slug)
    return 0


def run_orchestrator(args: argparse.Namespace) -> int:
    os.environ['DATABASE_URL'] = ''
    args.work_dir = args.work_dir.resolve()
    args.work_dir.mkdir(parents=True, exist_ok=True)
    pipeline_run_id = f'run-{uuid.uuid4().hex[:12]}'
    slugs = args.slugs or list(SAMPLES.keys())
    log(f'启动规范化三样例验收 pipeline_run_id={pipeline_run_id} work_dir={args.work_dir}')

    entries: list[dict[str, Any]] = []
    official_list: list[dict[str, Any]] = []
    errors: list[str] = []
    for slug in slugs:
        if slug not in SAMPLES:
            errors.append(f'未知样例 slug: {slug}')
            continue
        sample_dir = args.work_dir / 'samples' / slug
        if sample_dir.exists() and args.clean:
            shutil.rmtree(sample_dir)
        sample_dir.mkdir(parents=True, exist_ok=True)
        runtime_dir = args.work_dir / 'db_runs' / slug
        if runtime_dir.exists() and args.clean:
            shutil.rmtree(runtime_dir)

        child_cmd = [
            sys.executable, str(Path(__file__).resolve()),
            '--worker-slug', slug,
            '--work-dir', str(args.work_dir),
            '--bidder-name', args.bidder_name,
        ]
        child_cmd.append('--use-llm' if args.use_llm else '--no-llm')
        child_cmd.append('--fixture-assets' if args.fixture_assets else '--no-fixture-assets')
        if args.allow_script_body_edits:
            child_cmd.append('--allow-script-body-edits')
        if args.simulate_risk_decisions:
            child_cmd.append('--simulate-risk-decisions')
        if args.golden_dir:
            child_cmd.extend(['--golden-dir', str(args.golden_dir)])

        log(f'启动独立子进程运行 {slug}', slug)
        proc = subprocess.run(child_cmd, cwd=str(REPO_ROOT), check=False)
        if proc.returncode != 0:
            errors.append(f'{slug} 子进程异常退出 returncode={proc.returncode}')
            continue
        entry_path = sample_dir / 'sample_summary_entry.json'
        if not entry_path.exists():
            errors.append(f'{slug} 未产出 sample_summary_entry.json')
            continue
        entry = json.loads(entry_path.read_text(encoding='utf-8'))
        entry['pipeline_run_id'] = pipeline_run_id
        ar.write_json_atomic(entry_path, entry)
        entries.append(entry)

        db_path = args.work_dir / 'db_runs' / slug / 'storage' / 'data' / 'bid_agent.db'
        eqm = ar.load_quality_metrics_module()
        official_list.append(eqm.evaluate_sample(
            sample_dir, db_path, bidder_name=args.bidder_name,
            golden_dir=(args.golden_dir or (REPO_ROOT / 'docs' / 'samples' / 'golden')),
        ))

    if not entries:
        print(json.dumps({'pipeline_run_id': pipeline_run_id, 'errors': errors, 'message': '无成功样例，未生成汇总'}, ensure_ascii=False))
        return 1

    eqm = ar.load_quality_metrics_module()
    aggregate = eqm.aggregate(official_list) if official_list else None
    summary = ar.build_acceptance_summary(
        pipeline_run_id=pipeline_run_id,
        samples=entries,
        mode='full_pipeline',
        note=(
            '单快照单轮次汇总：所有当前字段来自各子进程末尾同一快照；'
            'ai_original（成章刚结束冻结）/ script_adjusted / human_reviewed 独立统计；'
            '默认未开启脚本补写与模拟风险决策，真实人工复核未执行。'
        ),
        aggregate_metrics=aggregate,
    )
    summary['errors'] = errors
    out_path = args.work_dir / 'final_acceptance_summary.json'
    ar.write_json_atomic(out_path, summary)
    print(json.dumps({
        'summary_path': str(out_path),
        'pipeline_run_id': pipeline_run_id,
        'consistency_valid': not ar.validate_summary_consistency(summary),
        'flags': summary['flags'],
        'errors': errors,
    }, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='三样例端到端规范化验收脚本（正式入库版）')
    parser.add_argument('--work-dir', type=Path, default=REPO_ROOT / '.work' / 'three_sample_acceptance_official')
    parser.add_argument('--slugs', nargs='*', default=None)
    parser.add_argument('--bidder-name', default=DEFAULT_BIDDER_NAME)
    parser.add_argument('--golden-dir', type=Path, default=None)
    parser.add_argument('--use-llm', dest='use_llm', action='store_true', help='显式调用付费 LLM 成章（默认关闭）')
    parser.add_argument('--no-llm', dest='use_llm', action='store_false', help='离线规则成章（默认）')
    parser.set_defaults(use_llm=False)
    parser.add_argument('--fixture-assets', dest='fixture_assets', action='store_true', help='启用显式虚构测试夹具资产（默认开启）')
    parser.add_argument('--no-fixture-assets', dest='fixture_assets', action='store_false', help='不注入虚构资产，裸测企业材料缺口')
    parser.set_defaults(fixture_assets=True)
    parser.add_argument('--allow-script-body-edits', action='store_true', default=False, help='显式允许脚本阶段调用产品规则补正文（默认关闭）')
    parser.add_argument('--simulate-risk-decisions', action='store_true', default=False, help='显式模拟 accepted 风险决策（默认关闭，绝不标人工复核）')
    parser.add_argument('--clean', action='store_true', help='重跑前清理目标样例旧输出与隔离库目录（仅限 --work-dir 内部）')
    parser.add_argument('--worker-slug', default=None, help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.worker_slug:
        args.slug = args.worker_slug
        args.work_dir = args.work_dir.resolve()
        return run_single_sample(args)
    return run_orchestrator(args)


if __name__ == '__main__':
    raise SystemExit(main())
