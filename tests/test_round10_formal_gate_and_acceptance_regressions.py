"""Round-10 permanent regressions for formal export gates and acceptance trustworthiness.

All reviewer counterexamples and positive cases are pinned here:
- Material proof obligation is derived server-side from text/specs and never from
  client-writable ``is_mandatory`` or matrix ``category`` (``须提供`` in commercial /
  technical rows must still hard-block when marked ``responded``).
- Payment terms (``验收后30日内付款``) and explicit proof exemptions
  (``无需提供ISO9001...``) do NOT trigger proof hard gates, whereas bare seal
  exemptions (``无需盖章``) and reverse invalidity clauses do not lose obligations.
- Direct ``rejected`` bypass of protected items is blocked; rejection requests require
  reason, project-owner/admin decider different from requester (no self-approval even
  for admins), persist an approval record, and atomically revoke prior run approvals
  and reopen the check gate. Unapproved raw ``review_status='rejected'`` never exempts.
- Structured quantitative metric binding (object/action/package/value/unit) blocks
  cross-subject borrowing and actual-value conflicts without hardcoding test phrases,
  while concise commitments and joint-metric commitments pass zero-force formal export.
- Acceptance summary pipeline status has ONE shared formula for build & validate;
  human metrics ``formal_status`` and ``reviewed_at`` must bind to the final snapshot;
  official merge CLI and ``--check --verify-db`` work against real read-only SQLite
  snapshots and reject stale or post-edit states.

Cross-database contract: every test runs natively on SQLite and PostgreSQL test runs
(no backend-conditional skips); standalone SQLite snapshot fixtures are created in
``tmp_path`` via the repository SQLite DDL with global transactions forbidden.
"""
from __future__ import annotations

import copy
import gc
import io
import json
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from docx import Document

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import acceptance_report as ar  # noqa: E402

from bid_agent.core.body_validity import formal_body_problem  # noqa: E402
from bid_agent.core.clause_substance import clause_substance  # noqa: E402
from bid_agent.core.identity import Principal  # noqa: E402
from bid_agent.core.material_obligations import (  # noqa: E402
    OBLIGATION_ASSET_HINT,
    OBLIGATION_EXPLICIT,
    OBLIGATION_EXEMPT,
    explicit_proof_specs,
    has_explicit_proof_obligation,
    material_obligation_kind,
)
from bid_agent.core.proof_materials import required_materials_for_text  # noqa: E402
from bid_agent.core.security import current_user  # noqa: E402
from bid_agent.core.waivers import (  # noqa: E402
    is_source_mandatory,
    require_non_star_mandatory_materials,
    require_star_responses,
)
from bid_agent.repositories import jobs, requirements as requirement_repo  # noqa: E402
from bid_agent.repositories.platform import transaction  # noqa: E402
from bid_agent.services import export_jobs as export_jobs_service  # noqa: E402
from bid_agent.services.material_readiness import assess_row_materials  # noqa: E402

USER = Principal('local', '__local__', True)
NOW = '2027-01-01T00:00:00+00:00'


# ---------------------------------------------------------------------------
# Shared helpers (HTTP + Worker + real DOCX download, portable across DB backends)
# ---------------------------------------------------------------------------


def _block_body(req_id: str, title: str, sentence: str) -> str:
    return f'### {title}\n<!-- evidence-bind requirement_id={req_id} -->\n{sentence}\n'


def _seed_bid(client, items: list[dict]) -> tuple[str, str, str]:
    project = client.post('/v1/projects', json={'title': f'round10-gate-{uuid4().hex[:8]}'}).json()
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
        extractor_version=f'test-r10-{uuid4().hex[:6]}',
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


def _item(title: str, category: str = 'technical', *, normalized: str | None = None, raw: str | None = None) -> dict:
    return {
        'category': category,
        'title': title,
        'raw_text': raw or (title + '。'),
        'normalized_value': normalized if normalized is not None else title,
        'confidence': 0.95,
        'review_status': 'confirmed',
        'source_refs': [{'quote': raw or (title + '。'), 'page': 1}],
    }


def _matrix_rows(client, bid_id: str) -> list[dict]:
    resp = client.get(f'/v1/bid-versions/{bid_id}/response-matrix')
    assert resp.status_code == 200, resp.text
    return resp.json()['rows']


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


def _ensure_user(user_id: str, *, is_admin: bool = False, username: str | None = None) -> Principal:
    name = username or user_id
    with transaction() as conn:
        if not conn.execute('SELECT 1 FROM users WHERE id=?', (user_id,)).fetchone():
            conn.execute(
                'INSERT INTO users(id,username,password_hash,is_admin,created_at) VALUES(?,?,?,?,?)',
                (user_id, name, 'disabled', 1 if is_admin else 0, NOW),
            )
        elif is_admin:
            conn.execute('UPDATE users SET is_admin=1 WHERE id=?', (user_id,))
    return Principal(user_id, name, is_admin)


def _add_member(project_id: str, user: Principal, role: str) -> None:
    with transaction() as conn:
        existing = conn.execute(
            'SELECT role FROM project_members WHERE project_id=? AND user_id=?',
            (project_id, user.id),
        ).fetchone()
        if existing:
            conn.execute(
                'UPDATE project_members SET role=? WHERE project_id=? AND user_id=?',
                (role, project_id, user.id),
            )
        else:
            conn.execute(
                'INSERT INTO project_members(project_id,user_id,role) VALUES(?,?,?)',
                (project_id, user.id, role),
            )


@contextmanager
def _as_user(user: Principal):
    from bid_agent.main import app

    app.dependency_overrides[current_user] = lambda: user
    try:
        yield
    finally:
        app.dependency_overrides.pop(current_user, None)


def _section_key_for_category(category: str) -> str:
    return category if category in {'qualification', 'commercial', 'technical'} else 'technical'


# ---------------------------------------------------------------------------
# 1. Material proof obligations independent of category / is_mandatory
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'text,category,expected_kind,expected_obligation',
    [
        ('投标人须提供ISO9001质量管理体系认证证书', 'commercial', OBLIGATION_EXPLICIT, True),
        ('须提供ISO9001质量管理体系认证证书', 'technical', OBLIGATION_EXPLICIT, True),
        ('投标人应提供ISO9001质量管理体系认证证书复印件', 'commercial', OBLIGATION_EXPLICIT, True),
        ('投标人必须提供ISO9001质量管理体系认证证书', 'technical', OBLIGATION_EXPLICIT, True),
        ('验收后30日内付款', 'commercial', OBLIGATION_ASSET_HINT, False),
        ('无需提供ISO9001质量管理体系认证证书', 'technical', OBLIGATION_EXEMPT, False),
        ('本项目无须提交ISO9001质量管理体系认证证书复印件', 'qualification', OBLIGATION_EXEMPT, False),
        # Seal exemption only waives stamping, never certificate itself.
        ('须提供ISO9001质量管理体系认证证书，复印件无需盖章', 'technical', OBLIGATION_EXPLICIT, True),
        # Reverse invalidity phrasing is still a proof obligation, not an exemption.
        ('未提供ISO9001质量管理体系认证证书的投标无效', 'rejection', OBLIGATION_EXPLICIT, True),
    ],
)
def test_round10_material_obligation_classification_boundaries(
    text: str, category: str, expected_kind: str, expected_obligation: bool,
):
    item = {'category': category, 'title': text, 'raw_text': text, 'normalized_value': text}
    assert material_obligation_kind(item) == expected_kind
    assert has_explicit_proof_obligation(item) is expected_obligation
    if not expected_obligation:
        # Exempt text must also not generate fake "待补证明材料：ISO9001..." gaps.
        assessed = assess_row_materials(item, [])
        assert assessed['unmatched_proof_materials'] == []
        assert material_obligation_kind(item) != OBLIGATION_EXPLICIT
        if expected_kind == OBLIGATION_EXEMPT:
            assert assessed['gaps'] == [], f'exempt text still produced material gaps: {assessed["gaps"]}'
            assert required_materials_for_text(text) == []


def test_round10_iso_obligation_decoupled_from_source_mandatory_keywords():
    # Reviewer root cause: "须提供" was not in is_source_mandatory keyword list; gate must still catch it.
    item = {'category': 'commercial', 'title': '须提供ISO9001质量管理体系认证证书', 'raw_text': '须提供ISO9001质量管理体系认证证书'}
    assert is_source_mandatory(item) is False
    assert has_explicit_proof_obligation(item) is True
    assert len(explicit_proof_specs(item)) >= 1


@pytest.mark.parametrize('category', ['commercial', 'technical'])
def test_round10_commercial_technical_iso9001_is_mandatory_false_cannot_bypass(client, category: str):
    title = '投标人须提供ISO9001质量管理体系认证证书'
    items = [_item(title, category)]
    project_id, version_id, bid_id = _seed_bid(client, items)
    row = next(r for r in _matrix_rows(client, bid_id) if r['requirement_title'] == title)
    section = next(
        s for s in client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
        if s['section_key'] == _section_key_for_category(category)
    )
    body = _block_body(row['requirement_item_id'], title, f'我方承诺提供{title}，证书在有效期内，随附有效复印件。')
    assert client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': body}).status_code == 200

    # Reviewer bypass attempt: set is_mandatory=false and clear missing_materials while marking responded.
    downgrade = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={
            'section_id': section['id'],
            'response_status': 'responded',
            'is_mandatory': False,
            'missing_materials': [],
        },
    )
    # Server may accept or refuse the flag PATCH; the matrix row must still expose proof gap either way.
    assert downgrade.status_code in {200, 400}, downgrade.text
    refreshed = next(r for r in _matrix_rows(client, bid_id) if r['id'] == row['id'])
    assert refreshed['unmatched_proof_materials'], f'proof gap must survive is_mandatory=false: {refreshed}'
    assert refreshed['material_obligation_kind'] == OBLIGATION_EXPLICIT

    # Single-editor direct rejection of a proof obligation must also fail.
    rej = client.post(
        f'/v1/requirements/{row["requirement_item_id"]}/review',
        json={'review_status': 'rejected', 'review_note': '试图直接驳回材料义务'},
    )
    assert rej.status_code == 400, rej.text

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
    assert open_high
    mat_high = [f for f in open_high if f['check_name'] == 'required_materials']
    assert mat_high, f'explicit proof gap must create required_materials high finding: {open_high}'

    dec = client.post(
        f"/v1/review-findings/{mat_high[0]['id']}/decide",
        json={'decision_status': 'accepted', 'notes': '试图通过风险接受豁免明确材料证明义务'},
    )
    assert dec.status_code == 400, dec.text

    for force_flag in (False, True):
        ap = client.post(f"/v1/review-runs/{run['id']}/approve", json={'approval_status': 'approved', 'force': force_flag})
        assert ap.status_code == 400, f'approve force={force_flag} must be blocked: {ap.text}'
    for skip_flag in (False, True):
        cg = client.post(
            f'/v1/projects/{project_id}/stages/check',
            json={'status': 'passed', 'force_skip_high_risk': skip_flag, 'notes': 'round10 probe'},
        )
        assert cg.status_code == 400, f'check force_skip={skip_flag} must be blocked: {cg.text}'
    for skip_gate in (False, True):
        ex = client.post(
            f'/v1/projects/{project_id}/export-jobs',
            json={'bid_version_id': bid_id, 'export_mode': 'formal', 'force_skip_gate': skip_gate, 'template_id': 'full'},
        )
        assert ex.status_code == 400, f'formal export force_skip_gate={skip_gate} must be blocked: {ex.text}'

    draft_ex = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id, 'export_mode': 'draft', 'force_skip_gate': False, 'template_id': 'full'},
    )
    _execute_export_job(draft_ex)
    _text, fname = _download_docx_text(client, project_id, prefer_draft=True)
    assert 'draft' in fname.lower()


def test_round10_payment_hint_and_proof_exemption_not_hard_blocked(client):
    pay_title = '验收后30日内付款'
    ex_title = '无需提供ISO9001质量管理体系认证证书'
    items = [
        _item(pay_title, 'commercial', raw='验收合格后30日内付款，具体按合同约定执行。'),
        _item(ex_title, 'technical', raw='本项目无需提供ISO9001质量管理体系认证证书。'),
    ]
    project_id, version_id, bid_id = _seed_bid(client, items)
    rows = {r['requirement_title']: r for r in _matrix_rows(client, bid_id)}
    pay_row = rows[pay_title]
    ex_row = rows[ex_title]
    assert pay_row['material_obligation_kind'] == OBLIGATION_ASSET_HINT
    assert pay_row['unmatched_proof_materials'] == []
    assert ex_row['material_obligation_kind'] == OBLIGATION_EXEMPT
    assert ex_row['unmatched_proof_materials'] == []
    assert not any('待补证明材料' in str(g) and 'ISO9001' in str(g) for g in ex_row['authoritative_material_gaps'])

    sections = client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
    for title, body_text, key in (
        (pay_title, '我方承诺严格执行验收后30日内付款的约定，在验收后30日内完成全部付款结算流程。', 'commercial'),
        (ex_title, '我方确认本项目无需提供ISO9001质量管理体系认证证书，完全响应此项材料要求。', 'technical'),
    ):
        row = rows[title]
        sec = next(s for s in sections if s['section_key'] == key)
        sec_body = _block_body(row['requirement_item_id'], title, body_text)
        assert client.patch(f'/v1/bid-sections/{sec["id"]}', json={'body_markdown': sec_body}).status_code == 200
        marked = client.patch(
            f'/v1/requirement-responses/{row["id"]}',
            json={'section_id': sec['id'], 'response_status': 'responded', 'missing_materials': []},
        )
        assert marked.status_code == 200, marked.text

    after_rows = _matrix_rows(client, bid_id)
    items_view = [dict(r, id=r['requirement_item_id'], category=r['requirement_category']) for r in after_rows]
    # Direct hard-gate pure check must not raise for either row.
    require_non_star_mandatory_materials(items_view, after_rows)
    _fill_blank_sections(client, bid_id)

    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review.status_code in {200, 201}, review.text
    run = review.json()
    # Any remaining non-proof hard findings must not come from explicit proof materials.
    for f in run['findings']:
        if f['decision_status'] == 'open' and f['severity'] in {'high', 'critical'}:
            dec = client.post(
                f"/v1/review-findings/{f['id']}/decide",
                json={'decision_status': 'accepted', 'notes': '普通资产匹配提示经人工核实后确认接受'},
            )
            # Only non-hard findings may be accepted; if dec is 400 something hard is still open.
            assert dec.status_code == 200, f'unexpected non-acceptable high finding for hint/exempt case: {f} -> {dec.text}'

    ap = client.post(f"/v1/review-runs/{run['id']}/approve", json={'approval_status': 'approved', 'force': False})
    assert ap.status_code == 200, ap.text


def test_round10_unapproved_rejected_never_exempts_star_or_material_gates():
    star_item = {
        'id': 's_r1',
        'category': 'technical',
        'title': '故障响应时间不超过2小时',
        'normalized_value': '★故障响应时间不超过2小时',
        'review_status': 'rejected',
        # Hand-written / legacy unapproved flag: no rejection_approved credential.
    }
    with pytest.raises(ValueError, match='★要求'):
        require_star_responses([star_item], [])
    approved_item = {**star_item, 'rejection_approved': True}
    require_star_responses([approved_item], [])

    # Non-star explicit proof item omitted from active rows after hand-written rejected flag.
    mat_item = {
        'id': 'm_r1',
        'category': 'commercial',
        'title': '须提供ISO9001质量管理体系认证证书',
        'normalized_value': '须提供ISO9001质量管理体系认证证书',
        'review_status': 'rejected',
    }
    with pytest.raises(ValueError):
        require_non_star_mandatory_materials([mat_item], [])
    # Even if row object is present with proof gaps, unapproved rejected status never clears them.
    row_with_gaps = {
        'requirement_item_id': 'm_r1',
        'requirement_category': 'commercial',
        'requirement_title': '须提供ISO9001质量管理体系认证证书',
        'response_status': 'responded',
        'requirement_review_status': 'rejected',
        'requirement_rejection_approved': False,
        'unmatched_proof_materials': ['ISO9001质量管理体系认证证书'],
        'authoritative_material_gaps': ['待补证明材料：ISO9001质量管理体系认证证书'],
    }
    with pytest.raises(ValueError):
        require_non_star_mandatory_materials([mat_item], [row_with_gaps])


# ---------------------------------------------------------------------------
# 2. Requirement rejection reason, permissions, independent approval, revocation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'item',
    [
        _item('投标人须提供ISO9001质量管理体系认证证书', 'qualification'),
        _item('投标人须提供ISO9001质量管理体系认证证书', 'commercial'),
        _item('故障响应时间不超过2小时', 'technical', normalized='★故障响应时间不超过2小时', raw='★故障响应时间不超过2小时。'),
        _item('重要参数响应', 'technical', normalized='▲重要参数响应', raw='▲重要参数响应。'),
        _item('投标人必须遵守数据保密协议', 'technical'),
    ],
)
def test_round10_protected_direct_reject_blocked_and_ordinary_needs_reason(client, item: dict):
    _project_id, version_id, bid_id = _seed_bid(client, [item])
    rows = _matrix_rows(client, bid_id)
    target = next(r for r in rows if r['requirement_title'] == item['title'])
    req_id = target['requirement_item_id']
    r = client.post(f'/v1/requirements/{req_id}/review', json={'review_status': 'rejected', 'review_note': '单人直接驳回'})
    assert r.status_code == 400, r.text
    listed = client.get(f'/v1/document-versions/{version_id}/requirements')
    assert listed.status_code == 200, listed.text
    payload = listed.json()
    entries = payload if isinstance(payload, list) else (payload.get('items') or payload.get('requirements') or [])
    current = next(x for x in entries if x['id'] == req_id)
    assert current['review_status'] != 'rejected'


def test_round10_ordinary_rejection_requires_nonempty_reason_and_persists_note(client):
    title = '普通技术描述性要求'
    project_id, version_id, _bid_id = _seed_bid(client, [_item(title, 'technical', raw='方案排版可采用横向或纵向装订。')])
    listed = client.get(f'/v1/document-versions/{version_id}/requirements')
    payload = listed.json()
    entries = payload if isinstance(payload, list) else (payload.get('items') or [])
    row = next(x for x in entries if x['title'] == title)
    # Sanity: this synthetic item is non-protected so we exercise ordinary reason rule.
    no_note = client.post(f'/v1/requirements/{row["id"]}/review', json={'review_status': 'rejected', 'review_note': '   '})
    assert no_note.status_code == 400, no_note.text
    ok = client.post(
        f'/v1/requirements/{row["id"]}/review',
        json={'review_status': 'rejected', 'review_note': '经核对招标文件第3页补充说明，该装订描述为可选建议而非强制要求。'},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()['review_status'] == 'rejected'
    assert '补充说明' in (ok.json().get('review_note') or '')


def test_round10_independent_rejection_two_person_flow_and_revocation_http(client):
    # Protected star item with valid response so it can be approved & check-passed before rejection.
    star_title = '故障响应时间不超过2小时'
    items = [_item(star_title, 'technical', normalized='★故障响应时间不超过2小时', raw='★故障响应时间不超过2小时。')]
    project_id, version_id, bid_id = _seed_bid(client, items)
    row = _matrix_rows(client, bid_id)[0]
    req_id = row['requirement_item_id']
    section = next(s for s in client.get(f'/v1/bid-versions/{bid_id}').json()['sections'] if s['section_key'] == 'technical')
    good_body = _block_body(req_id, '★故障响应时间不超过2小时', '我方承诺故障响应时间不超过1小时。')
    assert client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': good_body}).status_code == 200
    assert client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': section['id'], 'response_status': 'responded'},
    ).status_code == 200
    _fill_blank_sections(client, bid_id, exclude_ids={section['id']})

    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    run_id = review.json()['id']
    for f in review.json()['findings']:
        if f['decision_status'] == 'open' and f['severity'] in {'high', 'critical'}:
            d = client.post(f'/v1/review-findings/{f["id"]}/decide', json={'decision_status': 'accepted', 'notes': '核对后非阻断提示'})
            assert d.status_code == 200, d.text
    ap = client.post(f'/v1/review-runs/{run_id}/approve', json={'approval_status': 'approved', 'force': False})
    assert ap.status_code == 200, ap.text
    cg = client.post(f'/v1/projects/{project_id}/stages/check', json={'status': 'passed', 'force_skip_high_risk': False})
    assert cg.status_code == 200, cg.text

    with transaction() as conn:
        assert conn.execute('SELECT approval_status FROM compliance_runs WHERE id=?', (run_id,)).fetchone()['approval_status'] == 'approved'
        check_before = conn.execute("SELECT status FROM project_stages WHERE project_id=? AND stage='check'", (project_id,)).fetchone()
        assert check_before is not None and check_before['status'] == 'passed'

    editor = _ensure_user(f'u_ed_{uuid4().hex[:6]}', is_admin=False)
    owner2 = _ensure_user(f'u_ow2_{uuid4().hex[:6]}', is_admin=False)
    viewer = _ensure_user(f'u_vw_{uuid4().hex[:6]}', is_admin=False)
    admin_req = _ensure_user(f'u_adm_{uuid4().hex[:6]}', is_admin=True)
    _add_member(project_id, editor, 'editor')
    _add_member(project_id, owner2, 'owner')
    _add_member(project_id, viewer, 'viewer')

    # 1) Empty reason blocked (400).
    with _as_user(editor):
        empty_req = client.post(f'/v1/requirements/{req_id}/rejection-requests', json={'reason': '   '})
        assert empty_req.status_code == 400, empty_req.text
        req = client.post(
            f'/v1/requirements/{req_id}/rejection-requests',
            json={'reason': '招标澄清回复确认该条服务指标适用于第二标段，本标段不适用'},
        )
        assert req.status_code in {200, 201}, req.text
        req_body = req.json()
        req_pk = req_body.get('id') or req_body.get('request', {}).get('id')
        assert req_pk

    # Pending request alone must NOT reject item or revoke approval / check gate.
    with transaction() as conn:
        assert conn.execute('SELECT review_status FROM requirement_items WHERE id=?', (req_id,)).fetchone()['review_status'] == 'confirmed'
        assert conn.execute('SELECT approval_status FROM compliance_runs WHERE id=?', (run_id,)).fetchone()['approval_status'] == 'approved'
        assert conn.execute("SELECT status FROM project_stages WHERE project_id=? AND stage='check'", (project_id,)).fetchone() is not None

    # 2) Duplicate pending request -> 409.
    with _as_user(owner2):
        dup = client.post(f'/v1/requirements/{req_id}/rejection-requests', json={'reason': '重复提交'})
        assert dup.status_code == 409, dup.text

    # 3) Viewer cannot decide (403), requester cannot self-approve (403), non-owner editor cannot approve (403).
    decide_url = f'/v1/requirement-rejection-requests/{req_pk}/decide'
    with _as_user(viewer):
        r_view = client.post(decide_url, json={'decision': 'approved', 'note': 'viewer尝试审批'})
        assert r_view.status_code == 403, r_view.text
    with _as_user(editor):
        r_self = client.post(decide_url, json={'decision': 'approved', 'note': '申请人尝试自批'})
        assert r_self.status_code == 403, r_self.text

    # Admin self-approval on a separate protected item is also forbidden.
    star2_item = _item('质保服务响应', 'technical', normalized='★质保服务响应时间不超过4小时', raw='★质保服务响应时间不超过4小时。')
    p2, _v2, _b2 = _seed_bid(client, [star2_item])
    req2_id = _matrix_rows(client, _b2)[0]['requirement_item_id']
    _add_member(p2, admin_req, 'owner')
    with _as_user(admin_req):
        r_admin_self_req = client.post(f'/v1/requirements/{req2_id}/rejection-requests', json={'reason': '管理员申请驳回但不能自批'})
        assert r_admin_self_req.status_code == 200, r_admin_self_req.text
        admin_pk = r_admin_self_req.json().get('id') or r_admin_self_req.json().get('request', {}).get('id')
        r_admin_self_dec = client.post(
            f'/v1/requirement-rejection-requests/{admin_pk}/decide',
            json={'decision': 'approved', 'note': '管理员尝试自批'},
        )
        assert r_admin_self_dec.status_code == 403, r_admin_self_dec.text
    # Non-self owner rejects the request (decision='rejected') -> item stays active and can be re-requested.
    owner_admin_other = _ensure_user(f'u_adm2_{uuid4().hex[:6]}', is_admin=True)
    with _as_user(owner_admin_other):
        reject_req = client.post(
            f'/v1/requirement-rejection-requests/{admin_pk}/decide',
            json={'decision': 'rejected', 'note': '不同意驳回，条款仍属有效要求'},
        )
        assert reject_req.status_code == 200, reject_req.text
    listed_reqs = client.get(f'/v1/document-versions/{_v2}/requirement-rejection-requests').json()
    entries_reqs = listed_reqs if isinstance(listed_reqs, list) else (listed_reqs.get('items') or [])
    target_entry = next(x for x in entries_reqs if x['id'] == admin_pk)
    assert target_entry['status'] == 'rejected'

    # 4) Different project owner (owner2) approves -> item rejected + run revoked + check reopened atomically.
    with _as_user(owner2):
        ok = client.post(decide_url, json={'decision': 'approved', 'note': '依据招标澄清文件第2号确认不适用于本标段'})
        assert ok.status_code == 200, ok.text
    # Re-deciding same request is conflict (409).
    with _as_user(owner2):
        again = client.post(decide_url, json={'decision': 'approved', 'note': '重复审批'})
        assert again.status_code == 409, again.text

    with transaction() as conn:
        item_row = conn.execute('SELECT review_status, rejection_request_id, review_note FROM requirement_items WHERE id=?', (req_id,)).fetchone()
        assert item_row['review_status'] == 'rejected'
        assert item_row['rejection_request_id'] == req_pk
        assert '澄清' in (item_row['review_note'] or '')
        assert conn.execute('SELECT approval_status FROM compliance_runs WHERE id=?', (run_id,)).fetchone()['approval_status'] != 'approved'
        assert conn.execute("SELECT status FROM project_stages WHERE project_id=? AND stage='check'", (project_id,)).fetchone() is None

    # Legitimate approved rejection now genuinely exempts the star gate in a fresh review run.
    review2 = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review2.status_code in {200, 201}, review2.text
    ap2 = client.post(f"/v1/review-runs/{review2.json()['id']}/approve", json={'approval_status': 'approved', 'force': False})
    assert ap2.status_code == 200, ap2.text


def test_round10_review_edit_after_approval_revokes_approval_and_reopens_check(client):
    title = '技术方案装订说明'
    project_id, version_id, bid_id = _seed_bid(client, [_item(title, 'technical', raw='方案装订方式可根据招标文件要求执行。')])
    row = _matrix_rows(client, bid_id)[0]
    req_id = row['requirement_item_id']
    section = next(s for s in client.get(f'/v1/bid-versions/{bid_id}').json()['sections'] if s['section_key'] == 'technical')
    body = _block_body(req_id, title, '我方承诺严格按照招标文件规定的装订方式编制并提交投标文件。')
    assert client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': body}).status_code == 200
    assert client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': section['id'], 'response_status': 'responded'},
    ).status_code == 200
    _fill_blank_sections(client, bid_id, exclude_ids={section['id']})
    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    run_id = review.json()['id']
    for f in review.json()['findings']:
        if f['decision_status'] == 'open' and f['severity'] in {'high', 'critical'}:
            client.post(f'/v1/review-findings/{f["id"]}/decide', json={'decision_status': 'accepted', 'notes': '核对非阻断项'})
    assert client.post(f'/v1/review-runs/{run_id}/approve', json={'approval_status': 'approved', 'force': False}).status_code == 200
    cg = client.post(f'/v1/projects/{project_id}/stages/check', json={'status': 'passed', 'force_skip_high_risk': False})
    assert cg.status_code == 200, cg.text

    # Idempotent save of unchanged review_status must NOT revoke approval.
    unchanged = client.post(
        f'/v1/requirements/{req_id}/review',
        json={'review_status': 'confirmed', 'normalized_value': title},
    )
    assert unchanged.status_code == 200, unchanged.text
    with transaction() as conn:
        assert conn.execute('SELECT approval_status FROM compliance_runs WHERE id=?', (run_id,)).fetchone()['approval_status'] == 'approved'

    # Changing normalized_value invalidates content snapshot -> must revoke approval & reopen check.
    changed = client.post(
        f'/v1/requirements/{req_id}/review',
        json={'review_status': 'confirmed', 'normalized_value': title + '（修订）'},
    )
    assert changed.status_code == 200, changed.text
    with transaction() as conn:
        assert conn.execute('SELECT approval_status FROM compliance_runs WHERE id=?', (run_id,)).fetchone()['approval_status'] != 'approved'
        assert conn.execute("SELECT status FROM project_stages WHERE project_id=? AND stage='check'", (project_id,)).fetchone() is None


# ---------------------------------------------------------------------------
# 3. Quantitative structured metric binding (unit + end-to-end formal export)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'title,sentence,expected_ok',
    [
        # Original round-9 / round-8 counterexamples.
        ('★故障响应时间不超过2小时', '我方承诺投诉响应时间不超过1小时', False),
        ('★故障响应时间不超过2小时', '我方故障响应不超过2小时，实际耗时8小时', False),
        ('★第1包故障响应时间不超过2小时', '我方承诺第1包故障排查不超过1小时', False),
        # Five round-10 reviewer actual/elided variants.
        ('★故障响应时间不超过2小时', '我方故障响应不超过2小时，实际处理需8小时。', False),
        ('★故障响应时间不超过2小时', '我方故障响应不超过2小时，实际处理为8小时。', False),
        ('★故障响应时间不超过2小时', '我方故障响应不超过2小时，实际处置耗时8小时。', False),
        ('★故障响应时间不超过2小时', '我方故障响应不超过2小时，平均耗时8小时。', False),
        ('★故障响应时间不超过2小时', '我方故障响应不超过2小时，通常需要8小时。', False),
        # Additional independent variants of elided subject / adversative structure.
        ('★故障响应时间不超过2小时', '我方故障响应不超过2小时，但通常要用8小时。', False),
        ('★故障响应时间不超过2小时', '我方故障响应承诺不超过2小时，实际服务需8小时。', False),
        ('★故障响应时间不超过2小时', '我方故障响应不超过2小时，实际花了8小时。', False),
        # Cross-object / cross-action non-response metric borrowing.
        ('★数据备份时间不超过2小时', '我方承诺数据传输时间不超过1小时。', False),
        ('★设备维修时间不超过2小时', '我方承诺设备清洁时间不超过1小时。', False),
        ('★投诉处理时间不超过2小时', '我方承诺投诉响应时间不超过1小时。', False),
        # Package scope must be exact (1 vs 2, 1 vs 10).
        ('★第1包故障响应时间不超过2小时', '我方承诺第2包故障响应不超过1小时。', False),
        ('★第1包故障响应时间不超过2小时', '我方承诺包10故障响应不超过1小时。', False),
        # Positives: exact, concise, joint, orthogonally separate metrics, prefix synonyms.
        ('★故障响应时间不超过2小时', '我方承诺故障响应时间不超过2小时。', True),
        ('故障响应时间不超过2小时', '我方承诺故障响应时间不超过2小时。', True),
        ('★故障响应时间不超过2小时', '我方承诺故障响应及投诉响应均不超过1小时。', True),
        ('★故障响应时间不超过2小时', '我方承诺售后故障响应时间不超过1小时。', True),
        ('★故障响应时间不超过2小时', '我方故障响应不超过2小时，实际故障修复时间8小时。', True),
        ('★故障响应时间不超过2小时', '我方故障响应不超过2小时，实际配送耗时8小时。', True),
        ('★故障响应时间不超过2小时', '我方故障响应不超过2小时，投诉响应时间不超过8小时。', True),
        ('★包1故障响应时间不超过2小时', '我方承诺第1包故障响应不超过1小时。', True),
    ],
)
def test_round10_quantitative_counterexamples_and_positives_unit(title: str, sentence: str, expected_ok: bool):
    body = _block_body('req_q10', title, sentence)
    problem = formal_body_problem(
        body,
        requirement_id='req_q10',
        requirement_title=title.lstrip('★'),
        requirement_text=title,
        category='technical',
    )
    assert (problem is None) is expected_ok, f'unexpected problem={problem} for {title} || {sentence}'


@pytest.mark.parametrize(
    'title,sentence,good_sentence',
    [
        ('★数据备份时间不超过2小时', '我方承诺数据传输时间不超过1小时。', '我方承诺数据备份时间不超过1小时。'),
        ('★设备维修时间不超过2小时', '我方承诺设备清洁时间不超过1小时。', '我方承诺设备维修时间不超过1小时。'),
        ('★故障响应时间不超过2小时', '我方故障响应不超过2小时，实际处理需8小时。', '我方故障响应时间不超过1小时。'),
        ('★故障响应时间不超过2小时', '我方故障响应不超过2小时，平均耗时8小时。', '我方故障响应时间不超过1小时。'),
        ('★第1包故障响应时间不超过2小时', '我方承诺第1包故障排查不超过1小时。', '我方承诺第1包故障响应不超过1小时。'),
    ],
)
def test_round10_quantitative_variants_blocked_end_to_end(client, title: str, sentence: str, good_sentence: str):
    items = [_item(title.lstrip('★'), 'technical', normalized=title, raw=title + '。')]
    project_id, version_id, bid_id = _seed_bid(client, items)
    row = _matrix_rows(client, bid_id)[0]
    req_id = row['requirement_item_id']
    section = next(s for s in client.get(f'/v1/bid-versions/{bid_id}').json()['sections'] if s['section_key'] == 'technical')

    wrong_body = _block_body(req_id, title, sentence)
    assert client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': wrong_body}).status_code == 200
    mark_bad = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': section['id'], 'response_status': 'responded', 'missing_materials': []},
    )
    assert mark_bad.status_code == 400, mark_bad.text

    # Previously responded then edited afterwards -> all formal gates must still block.
    good_body = _block_body(req_id, title, good_sentence)
    assert client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': good_body}).status_code == 200
    assert client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': section['id'], 'response_status': 'responded'},
    ).status_code == 200
    assert client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': wrong_body}).status_code == 200
    _fill_blank_sections(client, bid_id, exclude_ids={section['id']})

    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    run = review.json()
    open_high = [f for f in run['findings'] if f['decision_status'] == 'open' and f['severity'] in {'high', 'critical'}]
    assert open_high, f'quant violation must produce open high: {sentence}'

    for force_flag in (False, True):
        ap = client.post(f"/v1/review-runs/{run['id']}/approve", json={'approval_status': 'approved', 'force': force_flag})
        assert ap.status_code == 400, f'approve force={force_flag} leaked for {sentence}: {ap.text}'
    for skip_flag in (False, True):
        cg = client.post(
            f'/v1/projects/{project_id}/stages/check',
            json={'status': 'passed', 'force_skip_high_risk': skip_flag},
        )
        assert cg.status_code == 400, f'check skip={skip_flag} leaked for {sentence}: {cg.text}'
    for skip_gate in (False, True):
        ex = client.post(
            f'/v1/projects/{project_id}/export-jobs',
            json={'bid_version_id': bid_id, 'export_mode': 'formal', 'force_skip_gate': skip_gate, 'template_id': 'full'},
        )
        assert ex.status_code == 400, f'export skip={skip_gate} leaked for {sentence}: {ex.text}'

    draft_ex = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id, 'export_mode': 'draft', 'force_skip_gate': False, 'template_id': 'full'},
    )
    _execute_export_job(draft_ex)


@pytest.mark.parametrize(
    'sentence,needle',
    [
        ('我方承诺故障响应时间不超过2小时。', '故障响应时间不超过2小时'),
        ('我方承诺故障响应及投诉响应均不超过1小时。', '均不超过1小时'),
        ('我方承诺售后故障响应时间不超过1小时。', '售后故障响应时间不超过1小时'),
    ],
)
def test_round10_quantitative_positives_pass_zero_force_formal_export(client, sentence: str, needle: str):
    # Real extraction combination: title has no ★, normalized_value carries ★.
    items = [_item('故障响应时间不超过2小时', 'technical', normalized='★故障响应时间不超过2小时', raw='★故障响应时间不超过2小时。')]
    project_id, version_id, bid_id = _seed_bid(client, items)
    row = _matrix_rows(client, bid_id)[0]
    req_id = row['requirement_item_id']
    section = next(s for s in client.get(f'/v1/bid-versions/{bid_id}').json()['sections'] if s['section_key'] == 'technical')
    body = _block_body(req_id, '故障响应时间不超过2小时', sentence)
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
    run = review.json()
    for f in run['findings']:
        if f['decision_status'] == 'open' and f['severity'] in {'high', 'critical'}:
            dec = client.post(f'/v1/review-findings/{f["id"]}/decide', json={'decision_status': 'accepted', 'notes': '正例核对非阻断提示'})
            assert dec.status_code == 200, dec.text

    ap = client.post(f"/v1/review-runs/{run['id']}/approve", json={'approval_status': 'approved', 'force': False})
    assert ap.status_code == 200, ap.text
    cg = client.post(f'/v1/projects/{project_id}/stages/check', json={'status': 'passed', 'force_skip_high_risk': False})
    assert cg.status_code == 200, cg.text
    ex = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id, 'export_mode': 'formal', 'force_skip_gate': False, 'template_id': 'full'},
    )
    _execute_export_job(ex)
    text, fname = _download_docx_text(client, project_id, prefer_draft=False)
    assert 'draft' not in fname.lower()
    assert needle in text


# ---------------------------------------------------------------------------
# 4. Acceptance summary & human snapshot binding (pure JSON)
# ---------------------------------------------------------------------------


def _synthetic_green_sample() -> dict:
    star_rows = [
        {
            'requirement_item_id': 'r_star_1',
            'requirement_title': '★故障响应时间不超过2小时',
            'requirement_category': 'technical',
            'response_status': 'responded',
            'formal_body_problem': None,
            'is_orphan': False,
        },
    ]
    formal = ar.build_formal_status(star_rows)
    formal['captured_at'] = '2027-01-01T12:00:00+08:00'
    bid_id, run_id, snap_id, chash = 'bid_syn1', 'rr_syn1', 'snap_syn1', 'hash_syn1_v1'
    return {
        'slug': 'syn-sample-1',
        'pipeline_run_id': 'pipe-r10-test',
        'project_id': 'proj_syn1',
        'bid_version_id': bid_id,
        'compliance_run_id': run_id,
        'content_hash': chash,
        'snapshot_id': snap_id,
        'captured_at': '2027-01-01T12:00:00+08:00',
        'formal_status': formal,
        'final_review': {
            'compliance_run_id': run_id,
            'bid_version_id': bid_id,
            'content_hash': chash,
            'snapshot_id': snap_id,
            'open_high_count': 0,
        },
        'approval': {
            'attempted': True, 'http_status': 200, 'approval_status': 'approved', 'force': False,
            'compliance_run_id': run_id, 'bid_version_id': bid_id, 'content_hash': chash,
        },
        'approval_latest_in_db': {'approval_status': 'approved', 'content_hash': chash},
        'check_gate': {
            'attempted': True, 'http_status': 200, 'force_skip_high_risk': False,
            'bid_version_id': bid_id, 'content_hash': chash,
        },
        'formal_exports': {
            'full': {
                'bid_version_id': bid_id, 'export_mode': 'formal', 'force_skip_gate': False,
                'create_http_status': 202, 'job_status': 'succeeded', 'content_hash': chash,
            },
        },
        'draft_exports': {},
        'zero_force_audit': {'verified': True},
        'simulation': {'simulated_risk_decision_count': 0, 'script_body_edit_count': 0},
        'quality_stages': ar.build_unattended_quality_stages(
            ai_original_metrics={'placeholder_count': 0},
            ai_original_provenance={'frozen_snapshot': True},
        ),
    }


def _attach_human_stage(sample: dict) -> None:
    sample['quality_stages']['human_reviewed'] = ar.make_quality_stage(
        'human_reviewed',
        performed=True,
        actor_kind='human_user',
        metrics={
            'open_high_count': sample['final_review']['open_high_count'],
            'approval_status_in_db': 'approved',
            'approved_content_hash': sample['content_hash'],
            'content_hash': sample['content_hash'],
            'compliance_run_id': sample['compliance_run_id'],
            'formal_status': copy.deepcopy(sample['formal_status']),
        },
        provenance={
            'reviewer': '复核员A', 'attestation': '已逐条复核正文与材料并确认', 'reviewed_at': sample['captured_at'],
            'project_id': sample['project_id'], 'bid_version_id': sample['bid_version_id'],
            'snapshot_id': sample['snapshot_id'], 'content_hash': sample['content_hash'],
            'compliance_run_id': sample['compliance_run_id'],
        },
    )


def test_round10_stale_approval_and_export_cannot_mix_with_new_content_hash():
    # Case A (soft mix: legacy approval dict without content_hash, DB latest approval no longer current):
    # build must emit honest False flags (human stage itself matches current sample so human checks pass),
    # and hand-forging green flags on top must be caught by validate_summary_consistency.
    sample = _synthetic_green_sample()
    sample['content_hash'] = 'hash_syn1_v2_after_edit'
    sample['formal_status']['content_hash'] = sample['content_hash']
    sample['final_review']['content_hash'] = sample['content_hash']
    sample['final_review']['snapshot_id'] = sample['snapshot_id']
    # Update human stage to match current sample snapshot so ONLY stale approval/gate layers differ.
    sample.pop('quality_stages')
    sample['quality_stages'] = ar.build_unattended_quality_stages(ai_original_metrics={'placeholder_count': 0})
    _attach_human_stage(sample)
    # Old approval/check/export blocks did not record content_hash; DB latest approval is pending for current content.
    sample['approval'].pop('content_hash')
    sample['check_gate'].pop('content_hash')
    sample['formal_exports']['full'].pop('content_hash')
    sample['approval_latest_in_db'] = {'approval_status': 'pending', 'content_hash': None}

    summary = ar.build_acceptance_summary(pipeline_run_id='pipe-r10-test', samples=[sample])
    assert summary['samples'][0]['human_review_completed'] is True
    assert summary['samples'][0]['pipeline_zero_force_passed'] is False
    assert summary['samples'][0]['business_acceptance_passed'] is False
    assert ar.validate_summary_consistency(summary) == []

    forged = copy.deepcopy(summary)
    forged['samples'][0]['pipeline_zero_force_passed'] = True
    forged['samples'][0]['business_acceptance_passed'] = True
    forged['flags']['pipeline_zero_force_passed'] = True
    forged['flags']['business_acceptance_passed'] = True
    errors = ar.validate_summary_consistency(forged)
    assert errors, 'forged green flags on stale-approval summary must produce consistency errors'
    assert any('pipeline_zero_force_passed' in e or 'content_hash' in e or '库内最新审批' in e for e in errors)

    # Case B (hard mix: approval/export explicitly carrying old content_hash on new content_hash sample):
    # both build and validate reject cross-snapshot binding contradictions.
    hard_mix = _synthetic_green_sample()
    _attach_human_stage(hard_mix)
    hard_mix['content_hash'] = 'hash_new_final'
    hard_mix['formal_status']['content_hash'] = 'hash_new_final'
    hard_mix['final_review']['content_hash'] = 'hash_new_final'
    # Leave approval/check/export content_hash at old hash_syn1_v1.
    with pytest.raises(ValueError, match='一致性校验失败'):
        ar.build_acceptance_summary(pipeline_run_id='pipe-r10-test', samples=[hard_mix])
    manual = {
        'schema_version': ar.SUMMARY_SCHEMA_VERSION,
        'pipeline_run_id': 'pipe-r10-test',
        'flags': {'pipeline_zero_force_passed': True, 'human_review_completed': True, 'business_acceptance_passed': True},
        'samples': [{**hard_mix, 'pipeline_zero_force_passed': True, 'human_review_completed': True, 'business_acceptance_passed': True}],
    }
    assert ar.validate_summary_consistency(manual)

    # 3) Reproduce exact reviewer output structure manually (mixed approval run_id + human provenance from old run).
    old_sample = _synthetic_green_sample()
    _attach_human_stage(old_sample)
    new_base = _synthetic_green_sample()
    new_base['content_hash'] = 'hash_new'
    new_base['formal_status']['content_hash'] = 'hash_new'
    new_base['final_review']['content_hash'] = 'hash_new'
    mixed = {
        **new_base,
        'schema_version': ar.SUMMARY_SCHEMA_VERSION,
        'pipeline_zero_force_passed': True,
        'human_review_completed': True,
        'business_acceptance_passed': True,
        # All fields below are from OLD snapshot:
        'approval': old_sample['approval'],
        'compliance_run_id': old_sample['compliance_run_id'],
        'approval_latest_in_db': {'approval_status': 'approved', 'content_hash': old_sample['content_hash']},
        'formal_exports': old_sample['formal_exports'],
        'quality_stages': old_sample['quality_stages'],
    }
    manual_summary = {
        'schema_version': ar.SUMMARY_SCHEMA_VERSION,
        'pipeline_run_id': 'pipe-r10-test',
        'flags': {'pipeline_zero_force_passed': True, 'human_review_completed': True, 'business_acceptance_passed': True},
        'samples': [mixed],
    }
    # `mixed` has matching compliance_run_id on sample vs old approval? sample got old_sample's compliance_run_id so
    # force sample-level IDs to the NEW values while approval/exports/human stay OLD — the exact cross-version mix.
    mixed['compliance_run_id'] = 'rr_NEW_SNAPSHOT_RUN'
    mixed['bid_version_id'] = new_base['bid_version_id']
    errors = ar.validate_summary_consistency(manual_summary)
    assert errors, 'cross-version approval + human review + export mix must be rejected'

    # Also when build is called with cross-run compliance_run_id it must refuse to emit at all.
    mixed_build = copy.deepcopy(new_base)
    mixed_build['compliance_run_id'] = 'rr_NEW_SNAPSHOT_RUN'
    mixed_build['final_review']['compliance_run_id'] = 'rr_NEW_SNAPSHOT_RUN'
    mixed_build['approval'] = copy.deepcopy(old_sample['approval'])  # old run id & old content hash
    _attach_human_stage(mixed_build)  # human stage itself matches NEW snapshot so pipeline binding alone must fail
    with pytest.raises(ValueError, match='一致性校验失败'):
        ar.build_acceptance_summary(pipeline_run_id='pipe-r10-test', samples=[mixed_build])
    # And manually assembled mixed summary with forced True flags is also rejected by validator.
    manual_bad = copy.deepcopy(mixed_build)
    manual_bad.update({'pipeline_zero_force_passed': True, 'human_review_completed': True, 'business_acceptance_passed': True})
    assert ar.validate_summary_consistency({
        'schema_version': ar.SUMMARY_SCHEMA_VERSION,
        'pipeline_run_id': 'pipe-r10-test',
        'flags': {'pipeline_zero_force_passed': True, 'human_review_completed': True, 'business_acceptance_passed': True},
        'samples': [manual_bad],
    })


@pytest.mark.parametrize('mutation,expected_keyword', [
    ('contradict_formal_status', 'formal_status'),
    ('missing_formal_status', 'formal_status'),
    ('predate_reviewed_at', '早于'),
    ('invalid_reviewed_at', 'ISO'),
])
def test_round10_human_metrics_and_reviewed_at_cannot_contradict_or_predate_snapshot(mutation: str, expected_keyword: str):
    sample = _synthetic_green_sample()
    _attach_human_stage(sample)
    human = sample['quality_stages']['human_reviewed']
    if mutation == 'contradict_formal_status':
        # Internal metrics still claim 10 high-risk problems / zero stars responded while sample formal_status differs.
        human['metrics']['formal_status']['non_scoring_placeholder_problem_rows'] = 10
        human['metrics']['formal_status']['star_responded_valid'] = 0
        human['metrics']['formal_status']['star_total'] = 10
    elif mutation == 'missing_formal_status':
        human['metrics'].pop('formal_status')
    elif mutation == 'predate_reviewed_at':
        human['provenance']['reviewed_at'] = '1999-01-01T00:00:00+08:00'
    elif mutation == 'invalid_reviewed_at':
        human['provenance']['reviewed_at'] = 'not-an-iso-datetime'

    # validator on assembled green summary must report errors
    assembled = copy.deepcopy(sample)
    assembled.update({
        'pipeline_zero_force_passed': True,
        'human_review_completed': True,
        'business_acceptance_passed': True,
    })
    manual_summary = {
        'schema_version': ar.SUMMARY_SCHEMA_VERSION,
        'pipeline_run_id': 'pipe-r10-test',
        'flags': {'pipeline_zero_force_passed': True, 'human_review_completed': True, 'business_acceptance_passed': True},
        'samples': [assembled],
    }
    errors = ar.validate_summary_consistency(manual_summary)
    assert errors, f'{mutation} must produce validation errors'
    assert any(expected_keyword in e for e in errors), errors
    with pytest.raises(ValueError, match='一致性校验失败'):
        ar.build_acceptance_summary(pipeline_run_id='pipe-r10-test', samples=[sample])


def test_round10_human_stage_matching_final_snapshot_passes_positive_control():
    sample = _synthetic_green_sample()
    _attach_human_stage(sample)
    sample['quality_stages']['human_reviewed']['provenance']['reviewed_at'] = '2027-01-01T12:05:00+08:00'
    summary = ar.build_acceptance_summary(pipeline_run_id='pipe-r10-test', samples=[sample])
    assert summary['flags'] == {
        'pipeline_zero_force_passed': True,
        'human_review_completed': True,
        'business_acceptance_passed': True,
    }
    assert ar.validate_summary_consistency(summary) == []


# ---------------------------------------------------------------------------
# 5. Standalone SQLite snapshot DB + official merge CLI + --check --verify-db
# (Portable on both SQLite and PostgreSQL pytest runs; global transactions blocked.)
# ---------------------------------------------------------------------------


def _insert_sqlite_row(conn: sqlite3.Connection, table: str, data: dict) -> None:
    info = conn.execute(f'PRAGMA table_info({table})').fetchall()
    valid = {r[1] for r in info}
    row = {k: v for k, v in data.items() if k in valid}
    for r in info:
        name, ctype, notnull, dflt, pk = r[1], str(r[2]).upper(), r[3], r[4], r[5]
        if name not in row and notnull and dflt is None and not pk:
            if 'INT' in ctype:
                row[name] = 1
            elif 'REAL' in ctype or 'NUMERIC' in ctype:
                row[name] = 1.0
            else:
                row[name] = NOW
    conn.execute(
        f"INSERT INTO {table}({','.join(row)}) VALUES({','.join(['?'] * len(row))})",
        tuple(row.values()),
    )


def _build_standalone_sqlite_green_db(db_path: Path, *, project_id: str = 'p_r10', bid_id: str = 'b_r10') -> None:
    import bid_agent.infrastructure.database as database
    import bid_agent.infrastructure.db_connection as dbc
    import bid_agent.repositories.platform as platform
    from bid_agent.services.approval_content import compute_approval_content_hash

    orig_dbc_pg = dbc.is_postgres
    orig_db_pg = database.is_postgres
    orig_pl_pg = platform.is_postgres
    dbc.is_postgres = lambda: False
    database.is_postgres = lambda: False
    platform.is_postgres = lambda: False
    try:
        database.init_database(db_path)
        platform.init_platform_schema(db_path)
    finally:
        dbc.is_postgres = orig_dbc_pg
        database.is_postgres = orig_db_pg
        platform.is_postgres = orig_pl_pg
    gc.collect()

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA foreign_keys=OFF')
        _insert_sqlite_row(conn, 'projects', {'id': project_id, 'project_name': '合成测试项目', 'created_at': NOW, 'updated_at': NOW})
        doc_id, dv_id = f'doc_{project_id}', f'dv_{bid_id}'
        _insert_sqlite_row(conn, 'documents', {'id': doc_id, 'project_id': project_id, 'title': '招标文件.docx', 'kind': 'tender'})
        _insert_sqlite_row(conn, 'document_versions', {
            'id': dv_id, 'document_id': doc_id, 'version': 1, 'file_name': 'tender.docx', 'media_type': 'docx',
            'object_key': 'k', 'sha256': 'sha', 'size_bytes': 100, 'created_by': 'u1', 'created_at': NOW,
        })
        body = '### 故障响应时间不超过2小时\n<!-- evidence-bind requirement_id=req1 -->\n我方承诺故障响应时间不超过1小时。\n'
        _insert_sqlite_row(conn, 'bid_versions', {
            'id': bid_id, 'project_id': project_id, 'document_version_id': dv_id, 'title': '测试标书',
            'outline_markdown': '', 'outline_json': '[]', 'score_coverage_json': '{}', 'created_by': 'u1', 'created_at': NOW,
        })
        _insert_sqlite_row(conn, 'bid_sections', {
            'id': f'sec_{bid_id}', 'bid_version_id': bid_id, 'section_key': 'technical', 'title': '技术方案',
            'body_markdown': body, 'updated_at': NOW, 'updated_by': 'u1',
        })
        _insert_sqlite_row(conn, 'requirement_items', {
            'id': 'req1', 'project_id': project_id, 'document_version_id': dv_id, 'category': 'technical',
            'title': '故障响应时间不超过2小时', 'raw_text': '★故障响应时间不超过2小时',
            'normalized_value': '★故障响应时间不超过2小时', 'confidence': 0.9, 'source_refs_json': '[]',
            'extractor_version': 'r10-test', 'review_status': 'confirmed', 'created_at': NOW, 'updated_at': NOW,
        })
        _insert_sqlite_row(conn, 'requirement_responses', {
            'id': f'rr_{bid_id}', 'project_id': project_id, 'bid_version_id': bid_id, 'requirement_item_id': 'req1',
            'section_id': f'sec_{bid_id}', 'response_status': 'responded', 'response_summary': '故障响应不超过1小时',
            'is_mandatory': 1, 'created_by': 'u1', 'created_at': NOW, 'updated_at': NOW,
        })
        conn.commit()
        h = compute_approval_content_hash(
            bid_version_id=bid_id, document_version_id=dv_id, user=USER, conn=conn,
        )
        _insert_sqlite_row(conn, 'compliance_runs', {
            'id': f'run_{bid_id}', 'project_id': project_id, 'bid_version_id': bid_id, 'document_version_id': dv_id,
            'checker_version': 'r10-test', 'summary_json': '{}', 'approval_status': 'approved',
            'content_hash': h, 'created_by': 'u1', 'created_at': '2027-01-01T00:00:01+00:00',
        })
        conn.commit()
    finally:
        conn.close()
    gc.collect()


@contextmanager
def _forbid_global_db_transactions(monkeypatch):
    import bid_agent.infrastructure.db_connection as dbc
    import bid_agent.repositories.platform as platform

    @contextmanager
    def _forbidden(*_args, **_kwargs):
        raise AssertionError('只读快照核验不得打开全局数据库事务或连接')
        yield

    monkeypatch.setattr(dbc, 'transaction', _forbidden)
    monkeypatch.setattr(platform, 'transaction', _forbidden)
    yield


def _unattended_sample_from_snap(snap: dict, db_path: Path, slug: str = 'syn-db') -> dict:
    return {
        'slug': slug,
        'pipeline_run_id': 'pipe-r10-live',
        'project_id': snap['project_id'],
        'bid_version_id': snap['bid_version_id'],
        'document_version_id': snap['document_version_id'],
        'compliance_run_id': snap['compliance_run_id'],
        'content_hash': snap['content_hash'],
        'snapshot_id': snap['snapshot_id'],
        'captured_at': snap['captured_at'],
        'source_db_path': str(db_path),
        'formal_status': snap['formal_status'],
        'final_review': snap['final_review'],
        'approval_latest_in_db': snap['approval_latest_in_db'],
        'approval': {
            'attempted': True, 'http_status': 200, 'approval_status': 'approved', 'force': False,
            'compliance_run_id': snap['compliance_run_id'], 'bid_version_id': snap['bid_version_id'],
            'content_hash': snap['content_hash'],
        },
        'check_gate': {
            'attempted': True, 'http_status': 200, 'force_skip_high_risk': False,
            'bid_version_id': snap['bid_version_id'], 'content_hash': snap['content_hash'],
        },
        'formal_exports': {
            'full': {
                'export_mode': 'formal', 'bid_version_id': snap['bid_version_id'], 'job_status': 'succeeded',
                'create_http_status': 202, 'force_skip_gate': False, 'content_hash': snap['content_hash'],
            },
        },
        'draft_exports': {},
        'zero_force_audit': snap['zero_force_audit'],
        'simulation': {'simulated_risk_decision_count': 0, 'script_body_edit_count': 0},
        'quality_stages': ar.build_unattended_quality_stages(
            ai_original_metrics={'placeholder_count': 0},
            ai_original_provenance={'fixture': True},
        ),
    }


def test_round10_human_snapshot_merge_cli_and_verify_db_full_cycle(tmp_path: Path, monkeypatch):
    db = tmp_path / 'standalone_r10.db'
    _build_standalone_sqlite_green_db(db)
    bid_id = 'b_r10'
    proj_id = 'p_r10'

    with _forbid_global_db_transactions(monkeypatch):
        snap = ar.collect_readonly_snapshot(db, project_id=proj_id, bid_version_id=bid_id)
        sample = _unattended_sample_from_snap(snap, db)
        base_summary = ar.build_acceptance_summary(pipeline_run_id='pipe-r10-live', samples=[sample])
        assert base_summary['flags'] == {
            'pipeline_zero_force_passed': True,
            'human_review_completed': False,
            'business_acceptance_passed': False,
        }

        base_path = tmp_path / 'base_summary.json'
        human_path = tmp_path / 'human_stage.json'
        merged_path = tmp_path / 'merged_summary.json'
        ar.write_json_atomic(base_path, base_summary)
        base_bytes_before = base_path.read_bytes()

        # Capture human snapshot through official CLI.
        rc_cap = ar.main([
            '--capture-human-snapshot', '--db', str(db),
            '--project-id', proj_id, '--bid-version-id', bid_id,
            '--reviewer', '张复核', '--attestation', '已在系统逐条复核并确认全部承诺与企业材料',
            '--out', str(human_path),
        ])
        assert rc_cap == 0 and human_path.exists()
        human_stage = json.loads(human_path.read_text(encoding='utf-8'))
        assert human_stage['metrics']['formal_status']['star_responded_valid'] == 1

        # Official merge without human-snapshot -> argparse error (SystemExit 2).
        with pytest.raises(SystemExit):
            ar.main(['--merge-human-snapshot', '--summary', str(base_path)])

        # Cross-version human snapshot (provenance project/bid not in summary) -> exit 2, base file untouched.
        foreign_stage = copy.deepcopy(human_stage)
        foreign_stage['provenance']['project_id'] = 'proj_FOREIGN'
        foreign_stage['provenance']['bid_version_id'] = 'bid_FOREIGN'
        foreign_path = tmp_path / 'foreign.json'
        ar.write_json_atomic(foreign_path, foreign_stage)
        rc_foreign = ar.main([
            '--merge-human-snapshot', '--summary', str(base_path),
            '--human-snapshot', str(foreign_path), '--out', str(tmp_path / 'should_not_exist.json'),
        ])
        assert rc_foreign == 2
        assert not (tmp_path / 'should_not_exist.json').exists()
        assert base_path.read_bytes() == base_bytes_before

        # Legitimate merge -> exit 0, business_acceptance_passed=True, both --check and --check --verify-db pass.
        rc_merge = ar.main([
            '--merge-human-snapshot', '--summary', str(base_path),
            '--human-snapshot', str(human_path), '--out', str(merged_path),
        ])
        assert rc_merge == 0
        merged = json.loads(merged_path.read_text(encoding='utf-8'))
        assert merged['flags']['business_acceptance_passed'] is True
        assert ar.main(['--check', str(merged_path)]) == 0
        assert ar.main(['--check', str(merged_path), '--verify-db']) == 0

        # Hand-typed fake snapshot_id that is self-consistent across sample + stage + formal_status
        # passes pure JSON --check but MUST fail --verify-db against the real SQLite DB.
        forged = copy.deepcopy(merged)
        fake_snap_id = '手写伪造snapshot'
        fs0 = forged['samples'][0]
        fs0['snapshot_id'] = fake_snap_id
        fs0['formal_status']['snapshot_id'] = fake_snap_id
        fs0['final_review']['snapshot_id'] = fake_snap_id
        fs0['quality_stages']['human_reviewed']['provenance']['snapshot_id'] = fake_snap_id
        forged_path = tmp_path / 'forged_self_consistent.json'
        ar.write_json_atomic(forged_path, forged)
        assert ar.main(['--check', str(forged_path)]) == 0
        assert ar.main(['--check', str(forged_path), '--verify-db']) == 2

        # Mutate the body in the standalone SQLite DB *after* human review:
        # (a) re-merging the earlier human snapshot must fail as stale (exit 2);
        # (b) previously merged file still passes pure JSON --check but fails --check --verify-db.
        conn = sqlite3.connect(db)
        try:
            conn.execute(
                "UPDATE bid_sections SET body_markdown = body_markdown || '复核后追加变更。' WHERE id=?",
                (f'sec_{bid_id}',),
            )
            conn.commit()
        finally:
            conn.close()
        rc_stale_merge = ar.main([
            '--merge-human-snapshot', '--summary', str(base_path),
            '--human-snapshot', str(human_path), '--out', str(tmp_path / 'stale_merged.json'),
        ])
        assert rc_stale_merge == 2
        assert not (tmp_path / 'stale_merged.json').exists()
        assert ar.main(['--check', str(merged_path)]) == 0
        assert ar.main(['--check', str(merged_path), '--verify-db']) == 2


def test_round10_internal_metrics_contradiction_caught_even_before_db_check(tmp_path: Path, monkeypatch):
    db = tmp_path / 'standalone_r10_metrics.db'
    _build_standalone_sqlite_green_db(db)
    with _forbid_global_db_transactions(monkeypatch):
        snap = ar.collect_readonly_snapshot(db, project_id='p_r10', bid_version_id='b_r10')
        summary = ar.build_acceptance_summary(
            pipeline_run_id='pipe-r10-live', samples=[_unattended_sample_from_snap(snap, db)],
        )
        stage = ar.capture_human_snapshot(
            db, project_id='p_r10', bid_version_id='b_r10',
            reviewer='张复核', attestation='已在系统逐条复核', bidder_name='fixture',
        )
        # Capture happened at now_iso() >= sample.captured_at; verify base merge succeeds first.
        assert ar.merge_human_snapshots_into_summary(summary, [stage])['flags']['business_acceptance_passed'] is True

        # Reviewer case: metrics contains internal contradiction (e.g. 10 open high problems) vs final formal_status.
        bad_stage = copy.deepcopy(stage)
        bad_stage['metrics']['formal_status']['star_responded_valid'] = 0
        bad_stage['metrics']['formal_status']['star_total'] = 99
        with pytest.raises(ValueError, match='formal_status'):
            ar.merge_human_snapshots_into_summary(summary, [bad_stage])
        with pytest.raises(ValueError, match='自相矛盾'):
            ar.build_acceptance_summary(
                pipeline_run_id=summary['pipeline_run_id'],
                samples=[{
                    **summary['samples'][0],
                    'quality_stages': {**summary['samples'][0]['quality_stages'], 'human_reviewed': bad_stage},
                }],
            )
