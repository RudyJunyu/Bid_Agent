"""Contract regressions for formal clause responses (P1-1).

Reproduces the previous split-brain where ``_compose_markdown`` nested
``#``/``##``/``###`` blocks failed online ``responded`` with ``定位不唯一`` while
the offline evaluator judged them substantive, and the mirror case where generic
boilerplate prose passed zero-force review/approval/check/export.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest
from docx import Document

from bid_agent.core.body_validity import (
    extract_clause_block,
    formal_body_problem,
    _normalize_title,
)
from bid_agent.core.identity import Principal
from bid_agent.infrastructure.object_store import object_store
from bid_agent.repositories import jobs
from bid_agent.repositories import requirements as requirement_repo
from bid_agent.services import evidence_section
from bid_agent.services import export_jobs as export_jobs_service

USER = Principal('local', '__local__', True)
ROOT = Path(__file__).resolve().parents[1]


def _load_eqm():
    spec = importlib.util.spec_from_file_location('eqm_contract_test', ROOT / 'scripts' / 'eval_quality_metrics.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _star_item(req_id='req_star_1', title='★故障响应时间不超过2小时'):
    return {
        'id': req_id,
        'title': title,
        'value': title,
        'category': 'technical',
        'is_clause': True,
        'response_status': 'drafted',
        'quotes': [{'quote': title, 'page': 1}],
        'scope': {'scope': 'general', 'packages': []},
    }


def test_nested_compose_markdown_locates_unique_clause_block():
    eqm = _load_eqm()
    item1 = _star_item('r1', '★故障响应时间不超过2小时')
    item2 = _star_item('r2', '★质保期不少于3年')
    body = evidence_section._compose_markdown(
        title='技术响应与实施方案', evidence={'items': [item1, item2], 'assets': []},
    )
    for item in (item1, item2):
        located = extract_clause_block(
            body, requirement_id=item['id'], requirement_title=item['title'],
        )
        assert located['found'] is True
        assert located['via'] == 'marker'
        assert f'requirement_id={item["id"]}' in located['text']
        assert f'requirement_id={item2["id"] if item is item1 else item1["id"]}' not in located['text']
        offline_text, offline_found, via_marker = eqm._extract_clause_block(body, item)
        assert offline_found is True
        assert via_marker is True
        assert offline_text.strip() == located['text'].strip()


def test_duplicate_markers_and_missing_clause_behave_identically_online_and_offline():
    eqm = _load_eqm()
    dup = (
        '### 1. ★故障响应时间不超过2小时\n'
        '<!-- evidence-bind requirement_id=r1 -->\n'
        '我方承诺故障响应时间不超过2小时。\n'
        '<!-- evidence-bind requirement_id=r1 -->\n'
        '补充说明故障响应时间不超过2小时。\n'
    )
    assert extract_clause_block(dup, requirement_id='r1')['via'] == 'ambiguous_marker'
    assert eqm._extract_clause_block(dup, {'id': 'r1', 'title': '★故障响应时间不超过2小时'})[1] is False

    missing = (
        '# 技术响应\n## 逐条响应\n'
        '### 1. ★故障响应时间不超过2小时\n'
        '<!-- evidence-bind requirement_id=r1 -->\n'
        '我方承诺故障响应时间不超过2小时。\n'
    )
    online = extract_clause_block(missing, requirement_id='r2', requirement_title='★质保期不少于3年')
    assert online['found'] is False and online['structured'] is True
    assert eqm._extract_clause_block(missing, {'id': 'r2', 'title': '★质保期不少于3年'})[1] is False


def test_title_normalization_handles_marker_after_numbering():
    assert _normalize_title('1. ★ 故障响应时间') == _normalize_title('★故障响应时间')
    assert _normalize_title('（2）▲ 质保期') == _normalize_title('▲质保期')


def test_generic_boilerplate_rejected_for_star_but_real_concise_commitment_accepted():
    body_boilerplate = '我方已按条款要求提交完整响应措施与证明材料，供人工复核。'
    assert formal_body_problem(
        body_boilerplate,
        requirement_id='r1',
        requirement_title='★故障响应时间不超过2小时',
        requirement_text='★故障响应时间不超过2小时',
        category='technical',
    ) == 'non_substantive_clause'
    # Concise but concrete single-sentence commitment to the actual metric passes.
    assert formal_body_problem(
        '我方承诺故障响应时间不超过2小时，安排7×24小时值班人员随时处置。',
        requirement_id='r1',
        requirement_title='★故障响应时间不超过2小时',
        requirement_text='★故障响应时间不超过2小时',
        category='technical',
    ) is None


def test_rule_scaffold_template_is_reported_honestly_not_as_ambiguous():
    item = _star_item('r1', '★投标人须提供原厂授权书')
    body = evidence_section._compose_markdown(title='资格响应', evidence={'items': [item], 'assets': []})
    problem = formal_body_problem(
        body,
        requirement_id='r1',
        requirement_title=item['title'],
        requirement_text=item['value'],
        category='technical',
    )
    assert problem == 'non_substantive_clause'


def test_llm_draft_preserves_clause_markers_and_strips_other_comments():
    item1 = _star_item('r1', '★故障响应时间不超过2小时')
    item2 = _star_item('r2', '★质保期不少于3年')

    class RewritingLLM:
        def think(self, messages, **kwargs):
            return (
                '# 技术响应\n\n'
                '## 逐条响应\n\n'
                '### 1. ★ 故障响应时间不超过2小时\n\n'
                '<!-- 内部批注不应保留 -->\n'
                '我方承诺故障响应时间不超过2小时，7×24小时专人值守。\n\n'
                '### 2. ★ 质保期不少于3年\n\n'
                '我方承诺整机质保期3年，自验收合格之日起计算。\n'
            )

    body = evidence_section.draft_section_with_llm(
        '技术响应', {'items': [item1, item2], 'assets': []}, RewritingLLM(),
    )
    assert '内部批注' not in body
    for item in (item1, item2):
        located = extract_clause_block(body, requirement_id=item['id'], requirement_title=item['title'])
        assert located['found'] is True and located['via'] == 'marker'
        assert formal_body_problem(
            body,
            requirement_id=item['id'],
            requirement_title=item['title'],
            requirement_text=item['value'],
            category='technical',
        ) is None


def test_llm_draft_dropped_heading_appends_explicit_placeholder_block():
    item1 = _star_item('r1', '★故障响应时间不超过2小时')
    item2 = _star_item('r2', '★质保期不少于3年')

    class OmitOneLLM:
        def think(self, messages, **kwargs):
            return '## 技术方案\n\n我方承诺故障响应时间不超过2小时并安排专人值守。\n'

    body = evidence_section.draft_section_with_llm(
        '技术响应', {'items': [item1, item2], 'assets': []}, OmitOneLLM(),
    )
    # First clause finds a heading or explicit block; second gets explicit block with marker.
    assert formal_body_problem(
        body, requirement_id='r2', requirement_title=item2['title'],
        requirement_text=item2['value'], category='technical',
    ) == 'pending_placeholder'
    assert body.count('requirement_id=r2') == 1


def test_build_requirement_llm_infers_vendor_from_base_url(monkeypatch):
    from bid_agent.services.requirement_llm_refine import build_requirement_llm

    monkeypatch.setenv('LLM_API_KEY', 'test-key')
    monkeypatch.setenv('LLM_BASE_URL', 'https://api.siliconflow.cn/v1')
    monkeypatch.setenv('LLM_MODEL_ID', 'deepseek-ai/DeepSeek-V4.1-Flash')
    llm = build_requirement_llm()
    assert llm.model == 'deepseek-ai/DeepSeek-V4.1-Flash'
    assert str(llm.client.base_url).rstrip('/') == 'https://api.siliconflow.cn/v1'


def _seed_project_with_star(client, title='★故障响应时间不超过2小时'):
    project = client.post('/v1/projects', json={'title': f'正式响应契约-{uuid4().hex[:6]}'}).json()
    doc = Document()
    doc.add_heading('采购需求', 1)
    doc.add_paragraph(title + '。')
    import io
    stream = io.BytesIO()
    doc.save(stream)
    uploaded = client.post(
        f'/v1/projects/{project["id"]}/documents',
        files={'file': ('tender.docx', stream.getvalue(), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
        data={'kind': 'tender'},
    ).json()
    version_id = uploaded['version']['id']
    requirement_repo.replace_drafts(
        project_id=project['id'],
        document_version_id=version_id,
        job_id=None,
        extractor_version='test-contract-v1',
        user=USER,
        items=[{
            'category': 'technical',
            'title': title.lstrip('★'),
            'raw_text': title + '。',
            'normalized_value': title,
            'confidence': 0.95,
            'review_status': 'confirmed',
            'source_refs': [{'quote': title + '。', 'page': 1}],
        }],
    )
    client.post(f'/v1/projects/{project["id"]}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project["id"]}/outline/from-requirements',
        json={'document_version_id': version_id},
    ).json()
    bid_id = outline['bid_version']['id']
    client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    rows = client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()['rows']
    row = next(r for r in rows if r['requirement_title'] == title.lstrip('★'))
    sections = client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
    section = next(s for s in sections if s['section_key'] == 'technical')
    return project['id'], version_id, bid_id, row, section


def test_http_boilerplate_blocked_but_completed_clause_passes_zero_force(client):
    eqm = _load_eqm()
    project_id, version_id, bid_id, row, section = _seed_project_with_star(client)

    # 1. Pure boilerplate prose cannot be rubber-stamped as formal response.
    boilerplate = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': '我方已按条款要求提交完整响应措施与证明材料，供人工复核。'},
    )
    assert boilerplate.status_code == 200
    rejected = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': section['id'], 'response_status': 'responded', 'missing_materials': []},
    )
    assert rejected.status_code == 400, rejected.text
    assert '定位不唯一' not in rejected.json()['detail']

    # 2. Real rule-generated body edited with concrete commitment inside its own clause block.
    draft_body = evidence_section._compose_markdown(
        title='技术响应与实施方案',
        evidence={'items': [{
            'id': row['requirement_item_id'],
            'title': row['requirement_title'],
            'value': '★故障响应时间不超过2小时',
            'category': 'technical',
            'is_clause': True,
            'response_status': 'drafted',
            'quotes': [{'quote': '★故障响应时间不超过2小时', 'page': 1}],
            'scope': {'scope': 'general', 'packages': []},
        }], 'assets': []},
    )
    marker_line = f'<!-- evidence-bind requirement_id={row["requirement_item_id"]} -->'
    marker_pos = draft_body.index(marker_line)
    line_start = draft_body.rfind('\n', 0, marker_pos) + 1
    next_h2 = draft_body.index('\n## ', marker_pos)
    concrete_block = (
        marker_line
        + '\n\n我方郑重承诺：本项目故障响应时间不超过2小时，提供7×24小时专人值守与备件支持，'
        '并出具加盖公章的售后服务承诺函。\n'
    )
    final_body = draft_body[:line_start] + concrete_block + draft_body[next_h2:]
    offline_item = {'id': row['requirement_item_id'], 'title': row['requirement_title']}
    _ot, offline_found, _om = eqm._extract_clause_block(final_body, offline_item)
    assert offline_found is True

    saved = client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': final_body})
    assert saved.status_code == 200, saved.text
    confirmed = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': section['id'], 'response_status': 'responded', 'missing_materials': []},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()['row']['formal_body_problem'] is None
    for other in client.get(f'/v1/bid-versions/{bid_id}').json()['sections']:
        if not (other.get('body_markdown') or '').strip():
            filled = client.patch(
                f'/v1/bid-sections/{other["id"]}',
                json={'body_markdown': f'{other["title"]}：本章已按招标文件要求编制完整说明，内容完整。'},
            )
            assert filled.status_code == 200, filled.text

    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review.status_code == 201, review.text
    run_id = review.json()['id']
    # Close any open high findings legitimately only if none exist; assert zero high first.
    open_high = [
        f for f in review.json()['findings']
        if f['severity'] in {'high', 'critical'} and f['decision_status'] == 'open'
    ]
    assert open_high == [], open_high

    approved = client.post(
        f'/v1/review-runs/{run_id}/approve',
        json={'approval_status': 'approved', 'notes': '人工核对正式响应'},
    )
    assert approved.status_code == 200, approved.text

    checked = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed'},
    )
    assert checked.status_code == 200, checked.text
    checked_payload = checked.json()
    assert checked_payload['stage'] == 'check'
    assert checked_payload['status'] == 'passed'
    assert checked_payload['passed'] is True

    exported = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    )
    assert exported.status_code == 202, exported.text
    job = exported.json()['job']
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None
    assert export_jobs_service.execute_job(job['id'], claimed['lease_token'])
    result = jobs.get_result(job['id'], USER)
    docx_path = object_store.path(result['artifact']['object_key'])
    doc = Document(str(docx_path))
    text = '\n'.join(p.text for p in doc.paragraphs)
    assert '本项目故障响应时间不超过2小时' in text
    assert 'evidence-bind' not in text


def _docx_bytes(text: str) -> bytes:
    import io
    doc = Document()
    for line in text.splitlines():
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
