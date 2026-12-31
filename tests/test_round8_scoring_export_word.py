"""Round-8 regressions: scoring identity filtering, export modes and Word layout."""
from __future__ import annotations

import io
import zipfile
from uuid import uuid4

from docx import Document

from bid_agent.compliance.checks import response_matrix_check
from bid_agent.compliance.types import CheckContext
from bid_agent.core.identity import Principal
from bid_agent.core.waivers import (
    require_formal_response_bodies,
    require_non_star_mandatory_materials,
)
from bid_agent.infrastructure.docx_export import build_bid_docx
from bid_agent.repositories import jobs, requirements as requirement_repo
from bid_agent.repositories import responses as responses_repo
from bid_agent.services import export_jobs as export_jobs_service
from bid_agent.services.score_coverage import (
    apply_identity_score_mappings,
    build_aligned_outline,
    compute_score_coverage,
    is_structured_scoring_item,
    parse_score_value,
    scoring_matrix_from_requirements,
)

USER = Principal('local', '__local__', True)


def _seed_scoring_bid(client) -> tuple[str, str, str]:
    project = client.post('/v1/projects', json={'title': f'round8-score-{uuid4().hex[:8]}'}).json()
    doc = Document()
    doc.add_heading('评标办法', level=1)
    doc.add_paragraph('价格评审 10分')
    doc.add_paragraph('7.1 评标方法说明段落')
    stream = io.BytesIO()
    doc.save(stream)
    uploaded = client.post(
        f'/v1/projects/{project["id"]}/documents',
        files={
            'file': (
                'tender.docx',
                stream.getvalue(),
                'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            ),
        },
        data={'kind': 'tender'},
    )
    version_id = uploaded.json()['version']['id']
    requirement_repo.replace_drafts(
        project_id=project['id'],
        document_version_id=version_id,
        job_id=None,
        extractor_version=f'test-r8-score-{uuid4().hex[:6]}',
        user=USER,
        items=[
            {
                'category': 'scoring',
                'field_key': 'score:价格评审',
                'title': '价格评审',
                'raw_text': '价格评审 10分',
                'normalized_value': '10分',
                'confidence': 0.95,
                'review_status': 'confirmed',
                'source_refs': [],
            },
            {
                # Pseudo scoring block: clause number / chapter heading misclassified as scoring.
                'category': 'scoring',
                'title': '7.1',
                'raw_text': '7.1 评标方法',
                'normalized_value': '',
                'confidence': 0.6,
                'review_status': 'confirmed',
                'source_refs': [],
            },
        ],
    )
    client.post(f'/v1/projects/{project["id"]}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project["id"]}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code in {200, 201}, outline.text
    bid_id = outline.json()['bid_version']['id']
    rebuild = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert rebuild.status_code == 200, rebuild.text
    return project['id'], version_id, bid_id


# ---------------------------------------------------------------------------
# Pseudo-scoring filtering & score identity mappings
# ---------------------------------------------------------------------------

def test_pseudo_scoring_items_rejected_even_when_confirmed():
    for pseudo_title in ('7.1', '2.2.2', '1. 评标方法', '第四章 评标办法（综合评分法）', '前言'):
        item = {
            'category': 'scoring',
            'field_key': None,
            'normalized_value': None,
            'title': pseudo_title,
            'review_status': 'confirmed',
        }
        assert is_structured_scoring_item(item) is False

    assert is_structured_scoring_item({'category': 'scoring', 'field_key': 'score:第2包:技术方案', 'title': '技术方案'}) is True
    assert is_structured_scoring_item({'category': 'scoring', 'title': '售后方案', 'normalized_value': '8分'}) is True

    # Default bare-number compatibility kept for explicit callers, strict mode rejects bare numbers.
    assert parse_score_value('7.1') == 7.1
    assert parse_score_value('7.1', allow_bare=False) is None
    assert parse_score_value('2.2.2', allow_bare=False) is None
    assert parse_score_value('技术方案（10分）', allow_bare=False) == 10.0


def test_scoring_matrix_and_aligned_outline_contain_no_pseudo_scores():
    items = [
        {'category': 'scoring', 'field_key': 'score:第2包:价格评审', 'title': '价格评审', 'normalized_value': '10分', 'review_status': 'confirmed'},
        {'category': 'scoring', 'title': '7.1', 'normalized_value': None, 'field_key': None, 'review_status': 'confirmed'},
        {'category': 'scoring', 'title': '2.1 详细评审标准', 'normalized_value': None, 'field_key': None, 'review_status': 'confirmed'},
    ]
    matrix_rows = scoring_matrix_from_requirements(items)
    assert len(matrix_rows) == 1
    assert all(r.get('max_score') != 7.1 and r.get('score') != 7.1 for r in matrix_rows)
    scores = [r.get('max_score', r.get('score')) for r in matrix_rows]
    assert 7.1 not in scores and 2.1 not in scores

    aligned = build_aligned_outline(project_name='测试项目', scoring_rows=matrix_rows)
    all_titles: list[str] = []

    def _walk(nodes):
        for n in nodes or []:
            all_titles.append(str(n.get('title') or ''))
            _walk(n.get('children'))

    _walk(aligned.get('tree') or aligned.get('chapters') or aligned.get('outline') or [])
    if not all_titles and isinstance(aligned.get('sections'), list):
        all_titles = [str(s.get('title') or '') for s in aligned['sections']]
    joined = '\n'.join(all_titles)
    assert '7.1分' not in joined and '2.1分' not in joined
    # Package-scoped item without package token in its own title gets explicit （第2包） suffix.
    assert any('价格评审' in t and '第2包' in t and '10分' in t for t in all_titles), all_titles


def test_rebuild_matrix_and_active_list_exclude_pseudo_scoring(client):
    _project_id, _version_id, bid_id = _seed_scoring_bid(client)
    active_rows = responses_repo.list_for_bid(bid_id, USER, include_orphans=False)
    scoring_titles = [r['requirement_title'] for r in active_rows if r['requirement_category'] == 'scoring']
    assert scoring_titles == ['价格评审'], scoring_titles

    sections = client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
    for s in sections:
        assert '7.1分' not in s['title'] and '2.1分' not in s['title']


def test_apply_identity_score_mappings_with_package_scope_and_conflict_guard():
    scoring_rows = [{
        'item': '价格评审（第2包）',
        'field_key': 'score:第2包:价格评审',
        'requirement_item_id': 'req_p2',
        'scope': {'scope': 'package', 'packages': ['2']},
    }]
    sections = [{'section_key': 'sec_legacy_price', 'title': '价格评审（10分）'}]
    initial = compute_score_coverage(scoring_rows, sections)
    score_cov = {'field_key_mapping': {'score:第2包:价格评审': 'sec_legacy_price'}}
    merged = apply_identity_score_mappings(initial, scoring_rows, sections, score_cov)
    assert merged['uncovered'] == [], merged

    # Cross-package explicit conflict on target section title must not be force-mapped.
    conflicting_sections = [{'section_key': 'sec_legacy_price', 'title': '价格评审（第1包）（10分）'}]
    init2 = compute_score_coverage(scoring_rows, conflicting_sections)
    merged2 = apply_identity_score_mappings(init2, scoring_rows, conflicting_sections, score_cov)
    assert len(merged2['uncovered']) == 1, merged2


# ---------------------------------------------------------------------------
# Scoring row body gate vs human-acceptable material risk
# ---------------------------------------------------------------------------

def test_scoring_row_own_block_placeholder_blocked_at_write_and_hard_gate(client):
    project_id, version_id, bid_id = _seed_scoring_bid(client)
    scoring_row = next(
        r for r in client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()['rows']
        if r['requirement_category'] == 'scoring'
    )
    req_id = scoring_row['requirement_item_id']
    title = scoring_row['requirement_title']
    section_id = scoring_row['section_id'] or (
        client.get(f'/v1/bid-versions/{bid_id}').json()['sections'][0]['id']
    )

    # 1. Writing own block with placeholder and marking responded -> 400.
    bad_body = f'### {title}\n<!-- evidence-bind requirement_id={req_id} -->\n报价明细与优惠率【待补充】。\n'
    assert client.patch(f'/v1/bid-sections/{section_id}', json={'body_markdown': bad_body}).status_code == 200
    mark_bad = client.patch(
        f'/v1/requirement-responses/{scoring_row["id"]}',
        json={'section_id': section_id, 'response_status': 'responded', 'response_summary': '人工复核：已覆盖'},
    )
    assert mark_bad.status_code == 400, mark_bad.text

    # 2. Clean own block can be marked responded.
    good_body = (
        f'### {title}\n<!-- evidence-bind requirement_id={req_id} -->\n'
        '我方严格按照招标工程量清单计价，报价合理，承诺报价明细完整真实并随附分项报价表。\n'
    )
    assert client.patch(f'/v1/bid-sections/{section_id}', json={'body_markdown': good_body}).status_code == 200
    marked = client.patch(
        f'/v1/requirement-responses/{scoring_row["id"]}',
        json={'section_id': section_id, 'response_status': 'responded'},
    )
    assert marked.status_code == 200, marked.text

    # 3. Body edited afterwards to contain placeholder -> review emits response_matrix high,
    #    non-force approve, accepted decision and formal export all blocked.
    bad_after = good_body.replace('报价合理，承诺报价明细完整真实', '报价【待补充】')
    assert client.patch(f'/v1/bid-sections/{section_id}', json={'body_markdown': bad_after}).status_code == 200
    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review.status_code in {200, 201}, review.text
    run = review.json()
    rm_high = [
        f for f in run['findings']
        if f['check_name'] == 'response_matrix' and f['severity'] in {'high', 'critical'}
        and f['decision_status'] == 'open'
    ]
    assert rm_high, f'expected response_matrix high finding for scoring placeholder: {run["findings"]}'
    ap = client.post(f"/v1/review-runs/{run['id']}/approve", json={'approval_status': 'approved', 'force': False})
    assert ap.status_code == 400, ap.text
    dec = client.post(
        f"/v1/review-findings/{rm_high[0]['id']}/decide",
        json={'decision_status': 'accepted', 'notes': '尝试用风险接受跳过评分区块占位'},
    )
    assert dec.status_code == 400, dec.text


def test_scoring_material_gap_is_high_finding_but_not_hard_material_gate():
    row = {
        'requirement_item_id': 'req_score_mat',
        'requirement_title': '类似项目业绩（10分）',
        'requirement_category': 'scoring',
        'category': 'scoring',
        'response_status': 'responded',
        'formal_body_problem': None,
        'section_has_body': True,
        'is_mandatory': False,
        'missing_materials': ['待补证明材料：项目业绩合同复印件'],
        'authoritative_material_gaps': ['待补证明材料：项目业绩合同复印件'],
    }
    ctx = CheckContext(project_id='p1', response_matrix=[row])
    findings = response_matrix_check(ctx)
    mat_findings = [
        f for f in findings
        if f.check_name == 'required_materials' and f.severity == 'high'
    ]
    assert mat_findings, findings
    # Human CAN accept score material risk (not hard-gated), and body gate is clean.
    require_non_star_mandatory_materials([], [row])
    require_formal_response_bodies([], [row])


# ---------------------------------------------------------------------------
# Export modes (formal vs draft) + job pipeline propagation
# ---------------------------------------------------------------------------

def _execute_export_job(response):
    assert response.status_code == 202, response.text
    job = response.json()['job']
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None
    assert export_jobs_service.execute_job(job['id'], claimed['lease_token'])
    return job['id']


def test_formal_export_placeholder_blocked_even_with_force_and_draft_succeeds(client):
    from bid_agent.repositories.platform import transaction

    items = [{
        'category': 'technical',
        'title': '一般技术说明条款',
        'raw_text': '一般技术说明条款内容。',
        'normalized_value': '一般技术说明条款内容',
        'confidence': 0.9,
        'review_status': 'confirmed',
        'source_refs': [],
    }]
    project = client.post('/v1/projects', json={'title': f'round8-exp-{uuid4().hex[:8]}'}).json()
    doc = Document()
    doc.add_paragraph('一般技术说明条款内容。')
    buf = io.BytesIO()
    doc.save(buf)
    version_id = client.post(
        f'/v1/projects/{project["id"]}/documents',
        files={'file': ('tender.docx', buf.getvalue(), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
        data={'kind': 'tender'},
    ).json()['version']['id']
    requirement_repo.replace_drafts(
        project_id=project['id'], document_version_id=version_id, job_id=None,
        extractor_version=f'test-r8-exp-{uuid4().hex[:6]}', user=USER, items=items,
    )
    client.post(f'/v1/projects/{project["id"]}/stages/requirements', json={'status': 'passed'})
    bid_id = client.post(
        f'/v1/projects/{project["id"]}/outline/from-requirements',
        json={'document_version_id': version_id},
    ).json()['bid_version']['id']

    # 1. Unapproved project formal export is blocked without force.
    ex_plain = client.post(
        f'/v1/projects/{project["id"]}/export-jobs',
        json={'bid_version_id': bid_id, 'export_mode': 'formal', 'force_skip_gate': False, 'template_id': 'full'},
    )
    assert ex_plain.status_code == 400, ex_plain.text

    # 2. Even with force_skip_gate=True (admin client), placeholder/empty bodies in template chapters
    #    still block formal export.
    first_sec = client.get(f'/v1/bid-versions/{bid_id}').json()['sections'][0]
    assert client.patch(
        f'/v1/bid-sections/{first_sec["id"]}',
        json={'body_markdown': '本节报价负责人：【待补充】，方案后续完善。'},
    ).status_code == 200
    ex_force_ph = client.post(
        f'/v1/projects/{project["id"]}/export-jobs',
        json={'bid_version_id': bid_id, 'export_mode': 'formal', 'force_skip_gate': True, 'template_id': 'full'},
    )
    assert ex_force_ph.status_code == 400, ex_force_ph.text
    assert '占位' in ex_force_ph.text or '正文' in ex_force_ph.text

    # Empty body section also blocked in formal mode (set via DB so API body validation cannot hide it).
    with transaction(immediate=True) as conn:
        conn.execute('UPDATE bid_sections SET body_markdown=? WHERE id=?', ('', first_sec['id']))
    from bid_agent.services import bid_export
    try:
        bid_export.validate_export(
            project['id'], USER, bid_version_id=bid_id, force_skip_gate=True,
            export_mode='formal', template_id='full',
        )
        raise AssertionError('empty template section must block formal export even with force_skip_gate=True')
    except ValueError as exc:
        assert '正文' in str(exc) or '占位' in str(exc)

    # 3. Draft export succeeds without approval and without force; job carries export_mode='draft'.
    job_id = _execute_export_job(client.post(
        f'/v1/projects/{project["id"]}/export-jobs',
        json={'bid_version_id': bid_id, 'export_mode': 'draft', 'force_skip_gate': True, 'template_id': 'full'},
    ))
    jrow = jobs.get_job(job_id, USER)
    assert jrow['status'] == 'succeeded', jrow
    opts = jrow['options']
    assert opts['export_mode'] == 'draft'
    assert opts['force_skip_gate'] is False  # draft forces force_skip_gate=False

    exports = client.get(f'/v1/projects/{project["id"]}/exports').json()
    items_list = exports if isinstance(exports, list) else (exports.get('items') or exports.get('exports') or [])
    draft_arts = [a for a in items_list if 'draft' in str(a.get('file_name') or '').lower()]
    assert draft_arts, items_list
    dl = client.get(f"/v1/exports/{draft_arts[-1]['id']}/download")
    doc_out = Document(io.BytesIO(dl.content))
    text = '\n'.join(p.text for p in doc_out.paragraphs)
    assert '草稿预览文件' in text
    assert '<!--' not in text and '-->' not in text  # internal HTML comments stripped
    assert '【待补充】' in text  # draft preview keeps unresolved placeholders visible for human follow-up

    # 4. Invalid export_mode rejected by API schema (422).
    bad_mode = client.post(
        f'/v1/projects/{project["id"]}/export-jobs',
        json={'bid_version_id': bid_id, 'export_mode': 'preview_fake', 'template_id': 'full'},
    )
    assert bad_mode.status_code == 422, bad_mode.text


# ---------------------------------------------------------------------------
# Word formatting & TOC XML contract
# ---------------------------------------------------------------------------

def _build_sections_for_word() -> list[dict]:
    return [
        {
            'id': 's1', 'section_key': 'technical', 'title': '3.4 详细评审', 'level': 1, 'sort_order': 1,
            'body_markdown': '### 1. 3.4 详细评审\n\n本节针对详细评审办法逐条说明，内容详实。\n\n'
            '《招标文件》 第 19 页 共92页 | 指标 | 要求 | | --- | --- | | 响应时间 | 2小时 | | 质保期 | 3年 |\n',
        },
        {
            'id': 's2', 'section_key': 'commercial', 'title': '2.4', 'level': 3, 'sort_order': 2,
            'body_markdown': '商务条款响应正文，已按要求编制。\n',
        },
        {
            'id': 's3', 'section_key': 'pricing', 'title': '报价与价格组成', 'level': 3, 'sort_order': 3,
            'body_markdown': '报价与价格组成说明正文，内容完整。\n\n```\n| 代码内竖线 | 不应成表 |\n```\n',
        },
        {
            'id': 's4', 'section_key': 'other', 'title': '其他材料', 'level': 1, 'sort_order': 4,
            'body_markdown': '### 2.9\n\n其他材料正文说明。\n',
        },
        {
            'id': 's5', 'section_key': 'qualification', 'title': '资格证明文件', 'level': 2, 'sort_order': 5,
            'body_markdown': '资格证明文件说明。\n',
        },
    ]


def test_word_heading_dedup_numbering_levels_pipes_and_toc():
    raw = build_bid_docx(
        project_name='Word 结构测试项目',
        sections=_build_sections_for_word(),
        template_id='full',
        export_mode='draft',
    )
    doc = Document(io.BytesIO(raw))

    heading_texts = [p.text for p in doc.paragraphs if str(p.style.name).startswith('Heading')]
    # Stacked number '### 1. 3.4 详细评审' cleaned and duplicate of section title suppressed.
    assert not any('3.4' in t and '详细评审' in t for t in heading_texts), heading_texts
    assert heading_texts.count('详细评审') == 1, heading_texts
    # Pure numeric title exported as '条款 2.4' (not adjacent bare '2.4' double number).
    assert '条款 2.4' in heading_texts, heading_texts
    # Pure numeric body heading '### 2.9' likewise labelled '条款 2.9' (level 3 heading, not in 1-2 TOC).
    assert '条款 2.9' in heading_texts and '2.9' not in heading_texts, heading_texts

    # Section heading levels come from continuous level_stack: raw 1,3,3,1,2 -> out 1,2,2,1,2.
    # (Body markdown headings keep product's markdown-level mapping contract separately.)
    section_out_titles = ['详细评审', '条款 2.4', '报价与价格组成', '其他材料', '资格证明文件']
    section_levels = [
        int(str(p.style.name).split()[-1])
        for p in doc.paragraphs
        if p.text in section_out_titles and str(p.style.name).startswith('Heading')
    ]
    assert section_levels == [1, 2, 2, 1, 2], section_levels

    # Flattened pipe table turned into native Word table; no paragraph or separator residue.
    table_text = '\n'.join(
        cell.text for t in doc.tables for r in t.rows for cell in r.cells
    )
    assert '指标' in table_text and '2小时' in table_text
    pipe_paras = [p.text for p in doc.paragraphs if '|' in p.text and '代码内竖线' not in p.text]
    assert pipe_paras == [], pipe_paras
    assert not any('《招标文件》' in p.text and '第 19 页' in p.text for p in doc.paragraphs)

    # TOC contract: 1-2 levels only, cached entries equal level 1/2 heading counts, bookmarks, updateFields.
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        doc_xml = zf.read('word/document.xml').decode('utf-8')
        settings_xml = zf.read('word/settings.xml').decode('utf-8')
        styles_xml = zf.read('word/styles.xml').decode('utf-8')
    assert 'TOC \\o &quot;1-2&quot;' in doc_xml or 'TOC \\o "1-2"' in doc_xml or '1-2' in doc_xml
    assert '1-4' not in doc_xml
    assert '目录将在 Word 中更新域后生成' not in doc_xml
    assert 'BidSecBookmark' in doc_xml
    assert 'updateFields' in settings_xml
    assert 'w:styleId="TOC1"' in styles_xml and 'w:val="toc 1"' in styles_xml

    h1_h2_count = sum(
        1 for p in doc.paragraphs if str(p.style.name) in ('Heading 1', 'Heading 2')
    )
    cached_toc = [
        p for p in doc.paragraphs if str(p.style.name or '').lower() in ('toc 1', 'toc 2')
    ]
    assert len(cached_toc) == h1_h2_count
    assert any('\t' in p.text for p in cached_toc)
    # '目录' title itself must not be a Heading style (so it never enters TOC).
    for p in doc.paragraphs:
        if p.text.strip() == '目录':
            assert not str(p.style.name).startswith('Heading')
