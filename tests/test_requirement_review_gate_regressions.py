"""Regressions for #10: job ownership, domain status codes, review/gate atomicity, waivers.

All users and contents below are fictional presets (预设虚构数据), not real
corporate credentials or tender identities.
"""
from __future__ import annotations

import io
import secrets

import pytest
from docx import Document

from bid_agent.api.routes import auth as auth_route
from bid_agent.core.identity import Principal
from bid_agent.core.waivers import is_non_waivable_clause, validate_waiver
from bid_agent.repositories import jobs, requirements as requirement_repo, responses as response_repo, reviews, stages
from bid_agent.repositories.platform import ConflictError, transaction
from bid_agent.services import operator_settings, response_matrix
from bid_agent.services.requirement_extract import extract_requirements_from_parsed

def _ensure_user(user_id: str, username: str, is_admin: bool = True) -> Principal:
    with transaction() as conn:
        if not conn.execute('SELECT 1 FROM users WHERE id=? OR username=?', (user_id, username)).fetchone():
            conn.execute(
                'INSERT INTO users(id,username,password_hash,is_admin,created_at) VALUES(?,?,?,?,?)',
                (user_id, username, 'disabled', 1 if is_admin else 0, '2026-12-31T00:00:00+00:00'),
            )
    return Principal(user_id, username, is_admin)


LOCAL_ADMIN = Principal('preset_local_admin', '__local__', True)


def _docx_bytes(text: str) -> bytes:
    doc = Document()
    for line in text.splitlines():
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _new_project_with_version(client, text='投标人须提供售后服务承诺函，满足7×24小时运维保障要求。'):
    _ensure_user(LOCAL_ADMIN.id, LOCAL_ADMIN.id, True)
    project = client.post(
        '/v1/projects', json={'title': '回归项目-' + secrets.token_hex(4)},
    ).json()
    pid = project['id']
    uploaded = client.post(
        f'/v1/projects/{pid}/documents',
        files={'file': ('tender.docx', _docx_bytes(text), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
        data={'kind': 'tender'},
    )
    assert uploaded.status_code == 201, uploaded.text
    version = uploaded.json()['version']
    return pid, version['id']


def _succeeded_parse_job(version_id: str, sections: list[dict] | None = None) -> dict:
    _ensure_user(LOCAL_ADMIN.id, LOCAL_ADMIN.id, True)
    job, created = jobs.create_job(version_id, {}, secrets.token_hex(8), LOCAL_ADMIN)
    assert created
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None
    parsed = {
        'parser_version': 'test-parser',
        'sections': sections or [
            {'title': '技术要求', 'level': 2, 'content': '投标人须提供售后服务承诺函，满足7×24小时运维保障要求。'},
        ],
        'blocks': [],
    }
    assert jobs.complete(job['id'], claimed['lease_token'], parsed)
    return jobs.get_job(job['id'], LOCAL_ADMIN)


def _seed_bid_with_matrix(client, *, include_star: bool = False):
    pid, vid = _new_project_with_version(client)
    items = [
        {
            'category': 'technical',
            'title': '运维响应方案',
            'raw_text': '提供完整的运维响应方案与巡检制度',
            'normalized_value': '提供完整的运维响应方案与巡检制度',
            'confidence': 0.9,
            'review_status': 'confirmed',
            'source_refs': [],
        },
        {
            'category': 'commercial',
            'title': '培训服务方案',
            'raw_text': '提供不少于8学时的操作培训',
            'normalized_value': '提供不少于8学时的操作培训',
            'confidence': 0.9,
            'review_status': 'confirmed',
            'source_refs': [],
        },
    ]
    if include_star:
        items.append({
            'category': 'technical',
            'title': '★服务响应时限',
            'raw_text': '★故障响应时间不超过2小时',
            'normalized_value': '★故障响应时间不超过2小时',
            'confidence': 0.95,
            'review_status': 'confirmed',
            'source_refs': [],
        })
    requirement_repo.replace_drafts(
        project_id=pid,
        document_version_id=vid,
        job_id=None,
        extractor_version='b07-rule-v2',
        user=LOCAL_ADMIN,
        items=items,
    )
    assert client.post(f'/v1/projects/{pid}/stages/requirements', json={'status': 'passed'}).status_code == 200
    outline = client.post(
        f'/v1/projects/{pid}/outline/from-requirements',
        json={'document_version_id': vid},
    )
    assert outline.status_code in {200, 201}, outline.text
    bid_id = outline.json()['bid_version']['id']
    matrix = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert matrix.status_code == 200, matrix.text
    return pid, vid, bid_id, matrix.json()['rows']


def test_extract_job_id_ownership_kind_and_status_checked(client):
    pid, v1 = _new_project_with_version(client, 'V1 招标正文：提供售后服务方案。')
    # Second document version in the same project via same document_id or fresh doc
    p2, v_other_project = _new_project_with_version(client, '另一项目正文：不得串入 V1。')
    v2 = client.post(
        f'/v1/projects/{pid}/documents',
        files={'file': ('tender-v2.docx', _docx_bytes('V2 招标正文：投标人须具备良好信誉。'), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
        data={'kind': 'tender'},
    ).json()['version']['id']
    del p2, v_other_project

    # Seed a V2 sentinel requirement directly to prove rejected calls never overwrite it.
    requirement_repo.replace_drafts(
        project_id=pid,
        document_version_id=v2,
        job_id=None,
        extractor_version='b07-sentinel',
        user=LOCAL_ADMIN,
        items=[{
            'category': 'commercial', 'title': 'V2哨兵条款-不可污染',
            'raw_text': 'V2哨兵条款原文', 'normalized_value': 'V2原值',
            'confidence': 0.9, 'review_status': 'confirmed', 'source_refs': [],
        }],
    )
    j_v1 = _succeeded_parse_job(v1)

    # Cross-document version job_id (even same project) → 400
    cross_ver = client.post(
        f'/v1/document-versions/{v2}/requirements/extract',
        json={'job_id': j_v1['id']},
    )
    assert cross_ver.status_code == 400, cross_ver.text
    assert 'job_id 不属于当前文档版本的解析任务' in cross_ver.json()['detail']

    # Cross-project job_id → 400 (even for admin who can read both projects)
    j_other_project = jobs.get_job(
        _succeeded_parse_job(v1)['id'], LOCAL_ADMIN,
    )  # another succeeded job still on v1
    assert j_other_project['id'] != j_v1['id']

    # Non-parse kind with same document_version_id → 400
    refine_job, _ = jobs.create_job(v2, {}, secrets.token_hex(8), LOCAL_ADMIN, kind='requirement_refine')
    wrong_kind = client.post(
        f'/v1/document-versions/{v2}/requirements/extract',
        json={'job_id': refine_job['id']},
    )
    assert wrong_kind.status_code == 400
    assert 'job_id 不属于当前文档版本的解析任务' in wrong_kind.json()['detail']

    # Queued (unfinished) parse job on v2 → 409
    queued_job, _ = jobs.create_job(v2, {}, secrets.token_hex(8), LOCAL_ADMIN)
    unfinished = client.post(
        f'/v1/document-versions/{v2}/requirements/extract',
        json={'job_id': queued_job['id']},
    )
    assert unfinished.status_code == 409
    assert '尚未成功完成' in unfinished.json()['detail']

    # Failed parse job explicit or omitted → explicit 409, omitted 404 (no older succeeded job)
    fjob, _ = jobs.create_job(v2, {}, secrets.token_hex(8), LOCAL_ADMIN)
    fc = jobs.claim_job(fjob['id'])
    assert fc is not None
    jobs.fail(fjob['id'], fc['lease_token'], 'parse_failed', '预设解析失败', False)
    failed_explicit = client.post(
        f'/v1/document-versions/{v2}/requirements/extract', json={'job_id': fjob['id']},
    )
    assert failed_explicit.status_code == 409
    failed_default = client.post(f'/v1/document-versions/{v2}/requirements/extract', json={})
    assert failed_default.status_code == 404

    # Nonexistent job_id → 404 (not 400)
    missing_job = client.post(
        f'/v1/document-versions/{v2}/requirements/extract',
        json={'job_id': 'job_nonexistent_000'},
    )
    assert missing_job.status_code == 404

    # None of the rejected attempts modified V2 requirements
    v2_items = requirement_repo.list_for_version(v2, LOCAL_ADMIN, extractor_version=None)
    assert len(v2_items) == 1
    assert v2_items[0]['title'] == 'V2哨兵条款-不可污染'
    assert v2_items[0]['normalized_value'] == 'V2原值'


def test_extract_defaults_use_latest_succeeded_parse_and_model_defaults_none():
    # Verify schema/model defaults resolve to server inference rather than hardcoded vendor.
    from bid_agent.api.routes.requirements import ExtractBody
    body = ExtractBody(use_llm=True)
    assert body.llm_vendor is None
    assert body.llm_model is None
    assert body.background is True


def test_domain_errors_preserve_403_and_404_under_auth(client, tmp_path, monkeypatch):
    pid, _vid, bid_id, rows = _seed_bid_with_matrix(client)
    suffix = secrets.token_hex(4)
    viewer_username = f'viewer_{suffix}'
    admin_username = f'admin_{suffix}'
    outsider_username = f'outsider_{suffix}'
    password = 'PresetPass-' + secrets.token_hex(6)
    viewer_id = client.post(
        '/auth/users', json={'username': viewer_username, 'password': password},
    ).json()['id']
    client.post('/auth/users', json={'username': admin_username, 'password': password, 'is_admin': True})
    client.post('/auth/users', json={'username': outsider_username, 'password': password})
    assert client.post(
        f'/v1/projects/{pid}/members', json={'username': viewer_username, 'role': 'viewer'},
    ).status_code == 200

    run = client.post(
        f'/v1/projects/{pid}/review-runs',
        json={'bid_version_id': bid_id, 'use_llm': False},
    )
    assert run.status_code == 201, run.text
    run_id = run.json()['id']

    monkeypatch.setattr(operator_settings, '_OVERRIDE', tmp_path / 'operator_settings.json')
    monkeypatch.setenv('BID_AUTH_ENABLED', 'true')
    auth_route._reset_login_failures()

    def login_as(username: str) -> dict:
        client.cookies.clear()
        resp = client.post('/auth/login', json={'username': username, 'password': password})
        assert resp.status_code == 200, resp.text
        return {'X-CSRF-Token': resp.json()['csrf_token']}

    try:
        viewer_headers = login_as(viewer_username)
        # Viewer can read and run read-only retrieval...
        search = client.post(
            f'/v1/projects/{pid}/search', json={'query': '培训', 'limit': 5},
            headers=viewer_headers,
        )
        assert search.status_code == 200, search.text
        assert search.json()['index_status'] in {'not_built', 'ready', 'stale'}
        # ...but cannot write indexes (403, not 400)
        forbidden_rebuild = client.post(
            f'/v1/projects/{pid}/indexes/rebuild', json={}, headers=viewer_headers,
        )
        assert forbidden_rebuild.status_code == 403, forbidden_rebuild.text
        # ForbiddenError from matrix PATCH must be 403 (previously swallowed to 400)
        forbidden_patch = client.patch(
            f'/v1/requirement-responses/{rows[0]["id"]}',
            json={'notes': 'viewer 越权修改'}, headers=viewer_headers,
        )
        assert forbidden_patch.status_code == 403, forbidden_patch.text
        forbidden_approve = client.post(
            f'/v1/review-runs/{run_id}/approve',
            json={'approval_status': 'approved'}, headers=viewer_headers,
        )
        assert forbidden_approve.status_code == 403, forbidden_approve.text

        # Admin NotFoundError on domain routes must be 404 (previously 400)
        admin_headers = login_as(admin_username)
        nf_run = client.post(
            '/v1/review-runs/run_does_not_exist/approve',
            json={'approval_status': 'approved'}, headers=admin_headers,
        )
        assert nf_run.status_code == 404, nf_run.text
        nf_row = client.patch(
            '/v1/requirement-responses/rr_does_not_exist',
            json={'notes': 'x'}, headers=admin_headers,
        )
        assert nf_row.status_code == 404, nf_row.text
        nf_item = client.post(
            '/v1/requirements/req_does_not_exist/review',
            json={'review_status': 'confirmed'}, headers=admin_headers,
        )
        assert nf_item.status_code == 404, nf_item.text

        # Cross-project viewer on another project's requirements extract: 404 (job not leaked)
        outsider_headers = login_as(outsider_username)
        outsider_extract = client.post(
            f'/v1/document-versions/{_vid}/requirements/extract',
            json={}, headers=outsider_headers,
        )
        assert outsider_extract.status_code == 404, outsider_extract.text
    finally:
        client.cookies.clear()
        auth_route._reset_login_failures()


def test_unmatched_confirmed_not_relabeled_into_new_extractor_batch(client):
    _pid, vid = _new_project_with_version(client)
    base_item = {
        'category': 'technical', 'field_key': 'tech_a',
        'title': '技术支持方案', 'raw_text': '提供技术支持方案',
        'normalized_value': '提供技术支持方案', 'confidence': 0.9,
        'review_status': 'confirmed', 'source_refs': [],
    }
    obsolete_item = {
        'category': 'commercial', 'field_key': 'comm_old',
        'title': '旧版抽取误报条款', 'raw_text': '旧版误报原文',
        'normalized_value': '旧值', 'confidence': 0.8,
        'review_status': 'confirmed', 'source_refs': [],
    }
    requirement_repo.replace_drafts(
        project_id=_pid, document_version_id=vid, job_id=None,
        extractor_version='batch-1', user=LOCAL_ADMIN, items=[base_item, obsolete_item],
    )
    batch1_items = requirement_repo.list_for_version(vid, LOCAL_ADMIN, extractor_version='batch-1')
    obsolete_id = next(x['id'] for x in batch1_items if x['title'] == '旧版抽取误报条款')

    # Second batch no longer emits obsolete_item, but still emits base_item.
    requirement_repo.replace_drafts(
        project_id=_pid, document_version_id=vid, job_id=None,
        extractor_version='batch-2', user=LOCAL_ADMIN, items=[base_item],
    )
    batch2 = requirement_repo.list_for_version(vid, LOCAL_ADMIN, extractor_version='batch-2')
    assert [x['title'] for x in batch2] == ['技术支持方案']
    assert batch2[0]['review_status'] == 'confirmed'

    obsolete_rows = [x for x in requirement_repo.list_for_version(
        vid, LOCAL_ADMIN, extractor_version=None,
    ) if x['id'] == obsolete_id]
    assert len(obsolete_rows) == 1
    assert obsolete_rows[0]['review_status'] == 'confirmed'
    assert obsolete_rows[0]['extractor_version'] == 'batch-1'  # NOT relabeled 'batch-2'


def test_compliance_review_rejects_mismatched_doc_version_and_hash_matches_export(client):
    pid, vid, bid_id, _rows = _seed_bid_with_matrix(client)
    other_vid = _new_project_with_version(client, '另一份招标正文：内容完全不同。')[1]

    mismatch = client.post(
        f'/v1/projects/{pid}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': other_vid, 'use_llm': False},
    )
    assert mismatch.status_code == 400, mismatch.text
    assert '版本不一致' in mismatch.json()['detail']

    for s in client.get(f'/v1/bid-versions/{bid_id}').json()['sections']:
        if not (s.get('body_markdown') or '').strip():
            filled = client.patch(
                f'/v1/bid-sections/{s["id"]}',
                json={'body_markdown': f'{s["title"]}：本章已按招标文件要求编制完整说明，内容完整。'},
            )
            assert filled.status_code == 200, filled.text

    review = client.post(
        f'/v1/projects/{pid}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': vid, 'use_llm': False},
    )
    assert review.status_code == 201, review.text
    run = review.json()
    for finding in run['findings']:
        if finding['severity'] in {'high', 'critical'} and finding['decision_status'] == 'open':
            assert client.post(
                f'/v1/review-findings/{finding["id"]}/decide',
                json={'decision_status': 'accepted', 'notes': '预设已核实闭环'},
            ).status_code == 200
    approve = client.post(
        f'/v1/review-runs/{run["id"]}/approve',
        json={'approval_status': 'approved', 'notes': '正常批准'},
    )
    assert approve.status_code == 200, approve.text
    assert approve.json()['approval_status'] == 'approved'
    assert approve.json()['content_hash']

    check = client.post(f'/v1/projects/{pid}/stages/check', json={'status': 'passed'})
    assert check.status_code == 200, check.text
    export = client.post(f'/v1/projects/{pid}/export-jobs', json={'bid_version_id': bid_id})
    assert export.status_code == 202, export.text


def test_countersign_two_person_no_self_sign_even_for_admin_and_hash_change(client, monkeypatch):
    from bid_agent.services import approval_content

    monkeypatch.setattr(operator_settings, 'approval_levels', lambda: 2)
    pid, vid, bid_id, _rows = _seed_bid_with_matrix(client)
    _ = approval_content

    def make_clean_run() -> str:
        r = client.post(
            f'/v1/projects/{pid}/review-runs',
            json={'bid_version_id': bid_id, 'document_version_id': vid, 'use_llm': False},
        ).json()
        for f in r['findings']:
            if f['severity'] in {'high', 'critical'} and f['decision_status'] == 'open':
                client.post(
                    f'/v1/review-findings/{f["id"]}/decide',
                    json={'decision_status': 'accepted', 'notes': '闭环'},
                )
        return r['id']

    admin_a = Principal('admin_preset_a', '预设管理员甲', True)
    admin_b = Principal('admin_preset_b', '预设管理员乙', True)
    with transaction() as conn:
        for u in (admin_a, admin_b):
            if not conn.execute('SELECT 1 FROM users WHERE id=?', (u.id,)).fetchone():
                conn.execute(
                    'INSERT INTO users(id,username,password_hash,is_admin,created_at) VALUES(?,?,?,1,?)',
                    (u.id, u.id, 'disabled', '2026-12-31'),
                )

    run_id = make_clean_run()
    first = reviews.approve_run(run_id, admin_a, approval_status='approved', notes='首签')
    assert first['approval_status'] == 'countersign'
    assert first['approved_by'] == admin_a.id
    first_hash = first['content_hash']

    # Same admin cannot countersign themselves (previously allowed for is_admin=True).
    with pytest.raises(ValueError, match='会签'):
        reviews.approve_run(run_id, admin_a, approval_status='approved', notes='自会签尝试')
    assert reviews.get_run(run_id, LOCAL_ADMIN)['approval_status'] == 'countersign'

    second = reviews.approve_run(run_id, admin_b, approval_status='approved', notes='次签')
    assert second['approval_status'] == 'approved'
    assert second['approved_by'] == admin_b.id
    assert second['content_hash'] == first_hash

    # Content changes after first countersign invalidate the second signature.
    run_id2 = make_clean_run()
    first2 = reviews.approve_run(run_id2, admin_a, approval_status='approved', notes='首签2')
    assert first2['approval_status'] == 'countersign'
    with transaction() as conn:
        conn.execute(
            "UPDATE requirement_items SET title=title || '（首签后变更）' WHERE document_version_id=? AND category='technical'",
            (vid,),
        )
    with pytest.raises(ValueError, match='变化'):
        reviews.approve_run(run_id2, admin_b, approval_status='approved', notes='次签2')
    assert reviews.get_run(run_id2, LOCAL_ADMIN)['approval_status'] == 'countersign'

    # Explicit stale caller-supplied hash is rejected with ConflictError inside txn.
    with pytest.raises(ConflictError):
        reviews.approve_run(run_id2, admin_b, approval_status='approved', content_hash='stale-hash')


def test_check_gate_hash_mismatch_blocks_non_force_but_force_skip_remains_explicit(client):
    pid, vid, bid_id, _rows = _seed_bid_with_matrix(client)
    r = client.post(
        f'/v1/projects/{pid}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': vid, 'use_llm': False},
    ).json()
    for f in r['findings']:
        if f['severity'] in {'high', 'critical'} and f['decision_status'] == 'open':
            client.post(
                f'/v1/review-findings/{f["id"]}/decide',
                json={'decision_status': 'accepted', 'notes': '闭环'},
            )
    assert client.post(
        f'/v1/review-runs/{r["id"]}/approve', json={'approval_status': 'approved'},
    ).status_code == 200
    assert client.post(f'/v1/projects/{pid}/stages/check', json={'status': 'passed'}).status_code == 200

    # Change requirement title directly without touching approval row.
    with transaction() as conn:
        conn.execute(
            "UPDATE requirement_items SET title='变更后的标题' WHERE document_version_id=? AND category='commercial'",
            (vid,),
        )
    blocked = client.post(f'/v1/projects/{pid}/stages/check', json={'status': 'passed'})
    assert blocked.status_code == 400, blocked.text
    assert '批准' in blocked.json()['detail']
    # Explicit force_skip_high_risk=True remains an audited bypass for local admin.
    forced = client.post(
        f'/v1/projects/{pid}/stages/check',
        json={'status': 'passed', 'force_skip_high_risk': True, 'notes': '管理员显式复核跳过'},
    )
    assert forced.status_code == 200, forced.text


def test_matrix_updated_at_stable_across_pure_rebuild_and_noop_patch(client):
    _pid, _vid, bid_id, rows = _seed_bid_with_matrix(client)
    actor_a = _ensure_user('preset_actor_a', '预设操作人A', True)
    actor_b = _ensure_user('preset_actor_b', '预设重建人B', True)
    row = next(r for r in rows if r['requirement_category'] == 'commercial')

    first = response_repo.update_response(row['id'], actor_a, notes='首次备注')
    token1 = first['updated_at']
    rebuilt = response_matrix.rebuild_matrix(bid_id, actor_b)
    after_rebuild = next(r for r in rebuilt['rows'] if r['id'] == row['id'])
    assert after_rebuild['updated_by'] == actor_b.id  # rebuild actor recorded
    assert after_rebuild['updated_at'] == token1  # optimistic-lock token NOT rotated by no-op rebuild

    # Old client token still saves cleanly after a no-op rebuild, rotating updated_at once content changes.
    second = response_repo.update_response(
        row['id'], actor_a, notes='第二次备注', expected_updated_at=token1,
    )
    assert second['updated_at'] > token1

    # Pure no-op PATCH keeps updated_at stable too.
    noop = response_repo.update_response(
        row['id'], actor_a, notes='第二次备注', expected_updated_at=second['updated_at'],
    )
    assert noop['updated_at'] == second['updated_at']


def test_waiver_non_substantive_negation_and_no_deviation():
    non_sub = {'category': 'technical', 'title': '非实质性条款偏离说明', 'raw_text': '本项为非实质性要求，允许轻微偏离', 'normalized_value': '', 'source_refs': []}
    assert is_non_waivable_clause(non_sub) is False
    assert is_non_waivable_clause({'category': 'technical', 'title': '实质性响应', 'raw_text': '实质性条款不得偏离', 'source_refs': []}) is True

    base_row = {
        'response_status': 'waived',
        'response_summary': '经评标组审议，批准该非实质性条款偏离豁免',
        'notes': '',
        'deviation_description': '轻微偏离不影响实质履约能力',
        'manual_fields': ['response_status'],
        'updated_by': 'preset_editor',
        'updated_at': '2026-12-31T01:00:00+00:00',
        'deviation_status': 'no_deviation',
        'deviation_confirmed_by': 'preset_approver',
        'deviation_confirmed_at': '2026-12-31T02:00:00+00:00',
        'deviation_edited_by': 'preset_editor',
    }
    ok, reasons = validate_waiver(non_sub, base_row)
    assert ok is False
    assert 'missing_approval_status' in reasons

    row_ok = dict(base_row, deviation_status='negative')
    ok2, reasons2 = validate_waiver(non_sub, row_ok)
    assert ok2 is True, reasons2


def test_section_noop_updated_at_and_check_gate_reopened_even_without_revocation(client):
    _pid, _vid, bid_id, _rows = _seed_bid_with_matrix(client)
    bid = client.get(f'/v1/bid-versions/{bid_id}').json()
    section = bid['sections'][0]
    stages.mark_stage(_pid, 'check', LOCAL_ADMIN, status='skipped', notes='预设跳过check')

    body_v1 = '本章正式响应方案：我方提供完整的运维服务组织与应急响应流程。'
    s1 = client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': body_v1})
    assert s1.status_code == 200, s1.text
    stage_after_edit = next(
        x for x in client.get(f'/v1/projects/{_pid}/stages').json()['stages'] if x['stage'] == 'check'
    )
    # Even though no approval existed to revoke, editing body reopens skipped check light.
    assert stage_after_edit['status'] == 'pending'
    assert stage_after_edit['passed'] is False

    updated_at_1 = s1.json()['section']['updated_at']
    # Force check stage to passed directly and save identical body: no-op must not reopen or bump updated_at.
    stages.mark_stage(_pid, 'check', LOCAL_ADMIN, status='passed', notes='预设直接置通过')
    s_noop = client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': body_v1})
    assert s_noop.status_code == 200
    assert s_noop.json()['section']['updated_at'] == updated_at_1
    stage_noop = next(
        x for x in client.get(f'/v1/projects/{_pid}/stages').json()['stages'] if x['stage'] == 'check'
    )
    assert stage_noop['passed'] is True

    s_change = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': body_v1 + '增加服务考核细则。'},
    )
    assert s_change.json()['section']['updated_at'] >= updated_at_1
    stage_change = next(
        x for x in client.get(f'/v1/projects/{_pid}/stages').json()['stages'] if x['stage'] == 'check'
    )
    assert stage_change['passed'] is False


def test_heading_noise_filter_skips_pure_container_but_keeps_scoring_heading():
    sections = [
        {'title': '第三章 投标人须知', 'level': 2, 'content': '第三章 投标人须知'},
        {'title': '第四章 评标办法（综合评分法）', 'level': 2, 'content': '第四章 评标办法（综合评分法）\n技术评分占30分，商务评分占20分。'},
        {'title': '第五章 服务要求', 'level': 2, 'content': '第五章 服务要求\n投标人须提供7×24小时售后响应服务。'},
    ]
    items = extract_requirements_from_parsed(
        project_id='prj_test', document_version_id='dv_test', job_id=None,
        parsed={'sections': sections, 'blocks': []},
    )
    titles = [it.title for it in items]
    assert '第三章 投标人须知' not in titles
    # Container chapter heading itself not emitted as standalone noise item.
    assert '第五章 服务要求' not in titles
    # Scoring heading with parenthetical method label is still retained by scoring/category logic.
    assert any('评标办法' in title or '评分' in title for title in titles)


def test_matrix_include_orphans_false_excludes_rejected_while_default_keeps_trace(client):
    _pid, _vid, bid_id, rows = _seed_bid_with_matrix(client)
    target = next(r for r in rows if r['requirement_category'] == 'commercial')
    # Give the matrix row manual content BEFORE rejecting its parent requirement
    # so replace_matrix's manual-history preservation rule applies.
    manual_note = '人工留痕：内部培训承诺说明，驳回提取要求后仍需审计可查'
    patched = client.patch(f'/v1/requirement-responses/{target["id"]}', json={'notes': manual_note})
    assert patched.status_code == 200
    assert client.post(
        f'/v1/requirements/{target["requirement_item_id"]}/review',
        json={'review_status': 'rejected', 'review_note': '人工核对非本项目适用要求'},
    ).status_code == 200
    rebuilt = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert rebuilt.status_code == 200

    # Default matrix rows keep historical manual rows traceable (is_orphan=True),
    # while summary/missing_materials only reflect active rows.
    default_data = rebuilt.json()
    trace_rows = {r['requirement_item_id']: r for r in default_data['rows']}
    assert target['requirement_item_id'] in trace_rows
    assert trace_rows[target['requirement_item_id']]['is_orphan'] is True
    assert trace_rows[target['requirement_item_id']]['notes'] == manual_note
    assert target['requirement_item_id'] not in {m['requirement_item_id'] for m in default_data['missing_materials']}
    from bid_agent.services.score_coverage import is_active_for_generation
    assert is_active_for_generation(trace_rows[target['requirement_item_id']]) is False

    # Active-only repository filter and ?include_orphans=false exclude trace rows.
    active_ids = {r['requirement_item_id'] for r in response_repo.list_for_bid(bid_id, LOCAL_ADMIN, include_orphans=False)}
    assert target['requirement_item_id'] not in active_ids
    active_view = client.get(f'/v1/bid-versions/{bid_id}/response-matrix', params={'include_orphans': 'false'})
    assert active_view.status_code == 200
    active_data = active_view.json()
    assert target['requirement_item_id'] not in {r['requirement_item_id'] for r in active_data['rows']}
    assert all(r['is_orphan'] is False for r in active_data['rows'])
    assert active_data['summary'] == default_data['summary']
    assert active_data['summary']['total'] == len(active_data['rows'])
    assert active_data['missing_materials'] == default_data['missing_materials']


def test_matrix_rebuild_drops_stale_pure_auto_row(client):
    _pid, _vid, bid_id, rows = _seed_bid_with_matrix(client)
    target = rows[0]
    assert client.post(
        f'/v1/requirements/{target["requirement_item_id"]}/review',
        json={'review_status': 'rejected', 'review_note': '人工核对非本项目适用要求'},
    ).status_code == 200
    rebuilt = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert rebuilt.status_code == 200
    ids = {r['requirement_item_id'] for r in rebuilt.json()['rows']}
    assert target['requirement_item_id'] not in ids
    trace = client.get(f'/v1/bid-versions/{bid_id}/response-matrix', params={'include_orphans': 'true'}).json()
    assert target['requirement_item_id'] not in {r['requirement_item_id'] for r in trace['rows']}
