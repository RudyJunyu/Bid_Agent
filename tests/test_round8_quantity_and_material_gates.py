"""Round-8 regressions: quantified subject binding and non-star material hard gates.

Reproduces the external reviewer findings on commit ``2f08962`` where
``★故障响应时间不超过2小时`` was satisfied without force by a response promising
``包装完成不超过1小时`` (same ``小时`` unit, looser bound), and where client-side
``missing_materials=[]`` / risk ``accepted`` could mask non-star mandatory proof gaps.
"""
from __future__ import annotations

import io
import os
from pathlib import Path
from uuid import uuid4

import pytest
from docx import Document

from bid_agent.core.body_validity import formal_body_problem
from bid_agent.core.identity import Principal
from bid_agent.core.waivers import (
    require_formal_response_bodies,
    require_non_star_mandatory_materials,
)
from bid_agent.repositories import jobs, requirements as requirement_repo
from bid_agent.services import export_jobs as export_jobs_service

USER = Principal('local', '__local__', True)


def _block_body(req_id: str, title: str, sentence: str) -> str:
    return (
        f'### {title}\n'
        f'<!-- evidence-bind requirement_id={req_id} -->\n'
        f'{sentence}\n'
    )


def _seed_bid(client, items: list[dict]) -> tuple[str, str, str]:
    project = client.post('/v1/projects', json={'title': f'round8-gate-{uuid4().hex[:8]}'}).json()
    doc = Document()
    doc.add_heading('采购需求', level=1)
    for item in items:
        doc.add_paragraph(item.get('raw_text') or item['title'])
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
    assert uploaded.status_code in {200, 201}, uploaded.text
    version_id = uploaded.json()['version']['id']
    requirement_repo.replace_drafts(
        project_id=project['id'],
        document_version_id=version_id,
        job_id=None,
        extractor_version=f'test-r8-{uuid4().hex[:6]}',
        user=USER,
        items=items,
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


def _fill_blank_sections(client, bid_id: str, exclude_ids: set[str] | None = None) -> None:
    exclude_ids = exclude_ids or set()
    sections = client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
    for s in sections:
        if s['id'] in exclude_ids:
            continue
        body = s.get('body_markdown') or ''
        if not body.strip():
            r = client.patch(
                f'/v1/bid-sections/{s["id"]}',
                json={'body_markdown': f'{s["title"]}：本章已按招标文件要求编制完整实施说明，保障措施具体可执行。'},
            )
            assert r.status_code == 200, r.text


def _execute_export_job(response):
    assert response.status_code == 202, response.text
    job = response.json()['job']
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None
    assert export_jobs_service.execute_job(job['id'], claimed['lease_token'])
    return jobs.get_result(job['id'], USER)


def _download_docx_text(client, project_id: str, *, prefer_draft: bool) -> tuple[str, str]:
    exports = client.get(f'/v1/projects/{project_id}/exports').json()
    items = exports if isinstance(exports, list) else (exports.get('items') or exports.get('exports') or [])
    if prefer_draft:
        candidates = [e for e in items if 'draft' in str(e.get('file_name') or '').lower()]
    else:
        candidates = [e for e in items if 'draft' not in str(e.get('file_name') or '').lower()]
    assert candidates, f'no matching export artifact in {items}'
    latest = sorted(candidates, key=lambda e: str(e.get('created_at') or ''))[-1]
    dl = client.get(f"/v1/exports/{latest['id']}/download")
    assert dl.status_code == 200, dl.text
    doc = Document(io.BytesIO(dl.content))
    parts = [p.text for p in doc.paragraphs]
    for t in doc.tables:
        for row in t.rows:
            for c in row.cells:
                parts.append(c.text)
    return '\n'.join(parts), str(latest.get('file_name') or '')


@pytest.mark.parametrize(
    'sentence,expected_ok',
    [
        ('我方承诺配送时间不超过1小时。', False),
        ('我方承诺咨询响应时间不超过1小时。', False),
        ('我方承诺售后故障响应时间不超过1小时。', True),
        ('我方故障响应不超过2小时，实际花了8小时。', False),
        ('我方故障响应不超过2小时，实测用时180分钟。', False),
        ('我方故障响应不超过2小时，实际配送耗时8小时。', True),
        ('我方故障响应不超过2小时，投诉响应时间不超过8小时。', True),
        ('我方承诺午餐休息时间不超过1小时。', False),
        ('我方承诺包装完成不超过1小时。', False),
        ('我方故障响应不超过2小时，实际响应8小时。', False),
        # Fault repair duration must not be mistaken for fault response value.
        ('我方故障响应不超过2小时，实际故障修复时间8小时。', True),
        ('我方承诺故障响应时间不超过2小时，安排7×24小时值班。', True),
        ('我方承诺故障响应不超过2小时，实际故障修复时间不超过8小时。', True),
    ],
)
def test_quantity_subject_reviewer_cases(sentence: str, expected_ok: bool):
    title = '★故障响应时间不超过2小时'
    body = _block_body('req_q1', title, sentence)
    problem = formal_body_problem(
        body,
        requirement_id='req_q1',
        requirement_title=title,
        requirement_text=title,
        category='technical',
    )
    if expected_ok:
        assert problem is None
    else:
        assert problem is not None


@pytest.mark.parametrize('package,sentence', [
    ('', '我方承诺包装完成不超过1小时。'),
    ('', '我方承诺投诉响应时间不超过1小时。'),
    ('', '我方故障响应不超过2小时，实际耗时8小时。'),
    ('第1包', '我方承诺第1包故障排查不超过1小时。'),
])
def test_wrong_subject_or_conflict_blocked_end_to_end(client, package, sentence):
    title = f'★{package}故障响应时间不超过2小时'
    items = [{
        'category': 'technical',
        'title': title.lstrip('★'),
        'raw_text': title + '。',
        'normalized_value': title,
        'confidence': 0.95,
        'review_status': 'confirmed',
        'source_refs': [{'quote': title + '。', 'page': 1}],
    }]
    project_id, version_id, bid_id = _seed_bid(client, items)
    row = next(
        r for r in client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()['rows']
        if r['requirement_title'] == title.lstrip('★')
    )
    req_id = row['requirement_item_id']
    section = next(
        s for s in client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
        if s['section_key'] == 'technical'
    )

    # Step 1: 标正式响应 — directly marking wrong-subject body responded is rejected.
    wrong_body = _block_body(req_id, title, sentence)
    r_sec = client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': wrong_body})
    assert r_sec.status_code == 200, r_sec.text
    mark_bad = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': section['id'], 'response_status': 'responded', 'missing_materials': []},
    )
    assert mark_bad.status_code == 400, mark_bad.text

    # Step 2: Also prove that even if a row was previously marked responded and the body is
    # edited afterwards, review -> approve -> check -> export all block without force.
    good_body = _block_body(req_id, title, f'我方承诺{package}故障响应时间不超过2小时，安排7×24小时值班。')
    assert client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': good_body}).status_code == 200
    marked = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': section['id'], 'response_status': 'responded'},
    )
    assert marked.status_code == 200, marked.text
    assert client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': wrong_body}).status_code == 200
    _fill_blank_sections(client, bid_id, exclude_ids={section['id']})

    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review.status_code in {200, 201}, review.text
    run = review.json()
    open_high = [
        f for f in run['findings']
        if f['decision_status'] == 'open' and f['severity'] in {'high', 'critical'}
    ]
    assert open_high, 'wrong-subject star response must produce open high/critical findings'

    for force_flag in (False, True):
        ap = client.post(
            f"/v1/review-runs/{run['id']}/approve",
            json={'approval_status': 'approved', 'force': force_flag},
        )
        assert ap.status_code == 400, f'approve force={force_flag} should be blocked: {ap.text}'

    dec = client.post(
        f"/v1/review-findings/{open_high[0]['id']}/decide",
        json={'decision_status': 'accepted', 'notes': '尝试风险接受错误承诺'},
    )
    assert dec.status_code == 400, dec.text

    for skip_flag in (False, True):
        cg = client.post(
            f'/v1/projects/{project_id}/stages/check',
            json={'status': 'passed', 'force_skip_high_risk': skip_flag, 'notes': 'negative gate probe'},
        )
        assert cg.status_code == 400, f'check force_skip={skip_flag} should be blocked: {cg.text}'

    for skip_gate in (False, True):
        ex = client.post(
            f'/v1/projects/{project_id}/export-jobs',
            json={
                'bid_version_id': bid_id,
                'export_mode': 'formal',
                'force_skip_gate': skip_gate,
                'template_id': 'full',
            },
        )
        assert ex.status_code == 400, f'formal export force_skip_gate={skip_gate} should be blocked: {ex.text}'

    # Draft preview remains available and clearly labelled as draft, never formal.
    draft_ex = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id, 'export_mode': 'draft', 'force_skip_gate': False, 'template_id': 'full'},
    )
    _execute_export_job(draft_ex)
    draft_text, draft_name = _download_docx_text(client, project_id, prefer_draft=True)
    assert 'draft' in draft_name.lower()
    assert '草稿' in draft_text


def test_quantified_correct_commitment_passes_zero_force_formal_export(client):
    """Positive: 故障响应2h合格 + 故障修复8h（另一指标）可以走通零 force 正式导出。"""
    title = '★故障响应时间不超过2小时'
    items = [{
        'category': 'technical',
        'title': title.lstrip('★'),
        'raw_text': title + '。',
        'normalized_value': title,
        'confidence': 0.95,
        'review_status': 'confirmed',
        'source_refs': [{'quote': title + '。', 'page': 1}],
    }]
    project_id, version_id, bid_id = _seed_bid(client, items)
    row = next(
        r for r in client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()['rows']
        if r['requirement_title'] == title.lstrip('★')
    )
    req_id = row['requirement_item_id']
    section = next(
        s for s in client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
        if s['section_key'] == 'technical'
    )
    body = _block_body(req_id, title, '我方故障响应不超过2小时，实际故障修复时间8小时。')
    assert client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': body}).status_code == 200
    marked = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': section['id'], 'response_status': 'responded'},
    )
    assert marked.status_code == 200, marked.text
    _fill_blank_sections(client, bid_id, exclude_ids={section['id']})

    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review.status_code in {200, 201}, review.text
    run = review.json()
    for f in run['findings']:
        if f['decision_status'] == 'open' and f['severity'] in {'high', 'critical'}:
            dec = client.post(
                f"/v1/review-findings/{f['id']}/decide",
                json={'decision_status': 'accepted', 'notes': '正例回归：已核对非阻断启发式提示'},
            )
            assert dec.status_code == 200, dec.text

    ap = client.post(f"/v1/review-runs/{run['id']}/approve", json={'approval_status': 'approved', 'force': False})
    assert ap.status_code == 200, ap.text
    cg = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'force_skip_high_risk': False},
    )
    assert cg.status_code == 200, cg.text

    ex = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={
            'bid_version_id': bid_id,
            'export_mode': 'formal',
            'force_skip_gate': False,
            'template_id': 'full',
        },
    )
    _execute_export_job(ex)
    text, fname = _download_docx_text(client, project_id, prefer_draft=False)
    assert 'draft' not in fname.lower()
    assert '故障响应不超过2小时' in text

    # Offline acceptance uses SQLite. A separate human capture must be able
    # to bind the unchanged export, then diverge when its content changes.
    if not os.environ.get('DATABASE_URL'):
        from scripts.acceptance_report import capture_human_snapshot, collect_readonly_snapshot

        db = Path(os.environ['BID_DB_PATH'])
        snapshot = collect_readonly_snapshot(db, project_id=project_id, bid_version_id=bid_id)
        stage = capture_human_snapshot(
            db, project_id=None, bid_version_id=bid_id,
            reviewer='test', attestation='fixture only', bidder_name='fixture',
        )
        for key in ('project_id', 'bid_version_id', 'snapshot_id', 'content_hash', 'compliance_run_id'):
            assert stage['provenance'][key] == snapshot[key]
        assert stage['metrics']['approved_content_hash'] == snapshot['content_hash']
        with pytest.raises(ValueError, match='项目'):
            collect_readonly_snapshot(db, project_id='different', bid_version_id=bid_id)
        assert client.patch(
            f'/v1/bid-sections/{section["id"]}', json={'body_markdown': body + '另附说明。'},
        ).status_code == 200
        changed = collect_readonly_snapshot(db, project_id=project_id, bid_version_id=bid_id)
        assert changed['snapshot_id'] != stage['provenance']['snapshot_id']
        assert changed['content_hash'] != stage['provenance']['content_hash']


def test_non_star_mandatory_material_gap_cannot_be_cleared_or_bypassed(client):
    """Client missing_materials=[], accepted, force=True/force_skip_* cannot bypass non-star material hard gate."""
    title = '投标人须提供ISO9001质量管理体系认证证书'
    items = [{
        'category': 'qualification',
        'title': title,
        'raw_text': title + '。',
        'normalized_value': title,
        'confidence': 0.95,
        'review_status': 'confirmed',
        'source_refs': [{'quote': title, 'page': 1}],
    }]
    project_id, version_id, bid_id = _seed_bid(client, items)
    row = next(
        r for r in client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()['rows']
        if r['requirement_title'] == title
    )
    assert not row.get('is_orphan')
    # Non-star row: explicitly confirm its body first so only material gap is tested.
    assert row['authoritative_material_gaps'], f'expected authoritative material gap on fresh row: {row}'

    section = next(
        s for s in client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
        if s['section_key'] == 'qualification'
    ) if any(s['section_key'] == 'qualification' for s in client.get(f'/v1/bid-versions/{bid_id}').json()['sections']) else (
        client.get(f'/v1/bid-versions/{bid_id}').json()['sections'])[0]

    req_id = row['requirement_item_id']
    body = _block_body(req_id, title, f'我方承诺提供{title}，证书在有效期内，随附有效资质复印件。')
    assert client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': body}).status_code == 200
    assert row['is_mandatory']
    downgrade = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': section['id'], 'response_status': 'responded',
              'is_mandatory': False, 'missing_materials': []},
    )
    assert downgrade.status_code == 400, downgrade.text
    assert '强制' in downgrade.text
    marked = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={
            'section_id': section['id'],
            'response_status': 'responded',
            'is_mandatory': True,
            'missing_materials': [],  # Attempt to clear material gaps on the wire.
        },
    )
    assert marked.status_code == 200, marked.text

    refreshed = next(
        r for r in client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()['rows']
        if r['id'] == row['id']
    )
    assert refreshed['is_mandatory'] is True
    assert refreshed['authoritative_material_gaps'], 'client [] must not clear server-authoritative material gaps'
    assert refreshed['missing_materials'], 'merged missing_materials must also retain gaps'

    _fill_blank_sections(client, bid_id, exclude_ids={section['id']})

    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review.status_code in {200, 201}, review.text
    run = review.json()
    open_high = [
        f for f in run['findings']
        if f['decision_status'] == 'open' and f['severity'] in {'high', 'critical'}
    ]
    assert open_high, 'material gap on responded mandatory non-star row must yield high findings'

    # accepted / approve(force=False or True) all blocked by hard material gate.
    dec = client.post(
        f"/v1/review-findings/{open_high[0]['id']}/decide",
        json={'decision_status': 'accepted', 'notes': '试图以风险接受代替证明材料'},
    )
    assert dec.status_code == 400, dec.text
    assert '非★强制要求正式响应缺少证明材料' in dec.text

    for force_flag in (False, True):
        ap = client.post(
            f"/v1/review-runs/{run['id']}/approve",
            json={'approval_status': 'approved', 'force': force_flag},
        )
        assert ap.status_code == 400, f'force={force_flag} must not bypass non-star material hard gate: {ap.text}'

    cg = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'force_skip_high_risk': True, 'notes': '尝试强制跳过'},
    )
    assert cg.status_code == 400, cg.text

    for skip_gate in (False, True):
        ex = client.post(
            f'/v1/projects/{project_id}/export-jobs',
            json={
                'bid_version_id': bid_id,
                'export_mode': 'formal',
                'force_skip_gate': skip_gate,
                'template_id': 'full',
            },
        )
        assert ex.status_code == 400, f'export force_skip_gate={skip_gate} must be blocked: {ex.text}'
        assert '非★强制要求正式响应缺少证明材料' in ex.text

    # Remedy by linking a genuinely usable asset with uploaded attachment that covers ISO9001.
    asset = client.post('/v1/enterprise-assets', json={
        'category': 'qualification',
        'title': 'ISO9001质量管理体系认证证书',
        'status': 'active',
        'expires_on': '2032-12-31',
        'tags': ['ISO9001', '质量管理体系', '认证证书'],
    })
    assert asset.status_code == 201, asset.text
    asset_id = asset.json()['id']
    adoc = Document()
    adoc.add_heading('ISO9001质量管理体系认证证书', level=1)
    adoc.add_paragraph('质量管理体系认证证书 ISO9001 有效期至2032年12月31日。')
    buf = io.BytesIO()
    adoc.save(buf)
    upv = client.post(
        f'/v1/enterprise-assets/{asset_id}/versions',
        files={
            'file': (
                'iso9001.docx',
                buf.getvalue(),
                'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            ),
        },
    )
    assert upv.status_code in {200, 201}, upv.text
    link = client.post(f'/v1/projects/{project_id}/assets/{asset_id}/link')
    assert link.status_code in {200, 201}, link.text

    after_assets = client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()['rows']
    healed_row = next(r for r in after_assets if r['id'] == row['id'])
    assert healed_row['authoritative_material_gaps'] == [], (
        f'linked usable asset should clear authoritative gaps: {healed_row["authoritative_material_gaps"]}'
    )


def test_non_star_material_hard_gate_exemptions_and_scoring_exclusion():
    base_row = {
        'requirement_item_id': 'req_n1',
        'requirement_title': '企业资信证明要求条款',
        'requirement_category': 'qualification',
        'is_mandatory': True,
        'response_status': 'responded',
        'authoritative_material_gaps': ['待补证明材料：ISO9001'],
    }
    # Responded non-star mandatory row with authoritative gap is blocked.
    with pytest.raises(ValueError, match='非★强制要求正式响应缺少证明材料'):
        require_non_star_mandatory_materials([], [base_row])

    # Scoring rows and rejected rows are excluded from this hard gate.
    scoring_row = {**base_row, 'requirement_category': 'scoring'}
    require_non_star_mandatory_materials([], [scoring_row])
    # Ordinary reasoned rejection and independently approved rejection exempt.
    rejected_row = {
        **base_row,
        'requirement_review_status': 'rejected',
        'requirement_review_note': '人工核对不属于本项目',
        'requirement_rejection_approved': True,
    }
    require_non_star_mandatory_materials([], [rejected_row])
    # Fail-closed: a bare rejected flag without reason/approval never exempts.
    with pytest.raises(ValueError, match='非★强制'):
        require_non_star_mandatory_materials(
            [], [{**base_row, 'requirement_review_status': 'rejected'}],
        )
    # Non-star rows not marked responded retain /decide human risk acceptance.
    require_non_star_mandatory_materials([], [{**base_row, 'response_status': 'mapped'}])
    # Client-writable is_mandatory=False never exempts an explicit proof gap on
    # responded non-star rows regardless of category.
    non_mandatory = {**base_row, 'is_mandatory': False}
    with pytest.raises(ValueError, match='非★强制'):
        require_non_star_mandatory_materials([], [non_mandatory])
    with pytest.raises(ValueError, match='非★强制'):
        require_non_star_mandatory_materials([], [{**non_mandatory, 'requirement_category': 'technical'}])
    # Hint-only asset gaps never trigger the explicit proof hard gate.
    require_non_star_mandatory_materials([], [{
        'requirement_item_id': 'req_hint', 'requirement_category': 'commercial',
        'requirement_title': '验收后30日内付款', 'is_mandatory': False,
        'response_status': 'responded',
        'authoritative_material_gaps': ['未匹配到可用企业资产'],
        'unmatched_proof_materials': [],
    }])

    # Valid approved deviation (waived) on a genuinely waivable non-star technical clause exempts;
    # an invalid waiver (missing confirmation) does not.
    waived_valid = {
        **base_row,
        'requirement_category': 'technical',
        'requirement_title': '售后服务补充支持条款',
        'response_status': 'waived',
        'response_summary': '客户书面同意以等效远程支持服务替代现场驻场条款',
        'deviation_status': 'positive',
        'deviation_description': '双方已确认以等效服务方案替代，依据补充协议执行',
        'deviation_confirmed_by': 'reviewer-b',
        'deviation_confirmed_at': '2026-12-31T10:00:00+08:00',
        'deviation_edited_by': 'editor-a',
        'manual_fields': ['response_status'],
        'updated_by': 'editor-a',
        'updated_at': '2026-12-31T09:00:00+08:00',
    }
    require_non_star_mandatory_materials([], [waived_valid])
    # Invalid waiver is not accepted as an exemption: it is caught by the invalid-waiver
    # hard gate (which guards both check stage and formal export).
    from bid_agent.core.waivers import collect_invalid_waivers
    invalid_waiver = {**waived_valid, 'deviation_confirmed_by': ''}
    assert collect_invalid_waivers([invalid_waiver]), 'missing approver must fail waiver validation'

    # And formal body hard gate applies to scoring responded rows too.
    bad_scoring_body = {**scoring_row, 'formal_body_problem': 'pending_placeholder', 'section_has_body': True}
    with pytest.raises(ValueError, match='实质性正文'):
        require_formal_response_bodies([], [bad_scoring_body])


@pytest.mark.parametrize('label,valid', [('包1', True), ('第2包', False), ('包11', False)])
def test_package_label_scope_and_metric(label, valid):
    title = '★第1包故障响应时间不超过2小时'
    problem = formal_body_problem(
        _block_body('pkg', title, f'我方承诺{label}故障响应不超过1小时。'),
        requirement_id='pkg', requirement_title=title, requirement_text=title, category='technical',
    )
    assert (problem is None) == valid


def test_source_marker_still_requires_materials_when_legacy_row_is_false():
    row = {
        'requirement_item_id': 'req', 'requirement_category': 'technical',
        'requirement_source_refs': [{'marker': '▲'}], 'is_mandatory': False,
        'response_status': 'responded', 'authoritative_material_gaps': ['待补证明材料：检测报告'],
    }
    with pytest.raises(ValueError, match='非★强制'):
        require_non_star_mandatory_materials([], [row])
