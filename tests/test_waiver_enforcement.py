"""P1-4 shared waiver validation across matrix writes, compliance, gates, export."""
import io

from docx import Document

from bid_agent.core.identity import Principal
from bid_agent.core.waivers import collect_invalid_waivers, validate_waiver
from bid_agent.repositories import requirements as requirement_repo
from bid_agent.repositories import responses as response_repo
from bid_agent.repositories.platform import transaction


def _seed_project_with_version(client):
    project = client.post('/v1/projects', json={'title': '豁免校验回归项目'}).json()
    document = Document()
    document.add_heading('招标公告', 1)
    document.add_paragraph('项目名称：豁免校验项目。培训方案完整性 10分。')
    stream = io.BytesIO()
    document.save(stream)
    stream.seek(0)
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
    assert uploaded.status_code == 201, uploaded.text
    version = uploaded.json()['version']
    requirement_repo.replace_drafts(
        project_id=project['id'],
        document_version_id=version['id'],
        job_id=None,
        extractor_version='test-v1',
        user=Principal('local', '__local__', True),
        items=[
            {
                'category': 'scoring',
                'title': '培训方案完整性',
                'raw_text': '培训方案完整性 10分',
                'normalized_value': '10分',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [],
            },
            {
                'category': 'technical',
                'title': '★响应时间',
                'raw_text': '★故障响应时间不超过2小时',
                'normalized_value': '★故障响应时间不超过2小时',
                'confidence': 0.8,
                'review_status': 'confirmed',
                'source_refs': [],
            },
            {
                'category': 'commercial',
                'title': '培训方案',
                'raw_text': '提供完整培训方案',
                'normalized_value': '提供完整培训方案',
                'confidence': 0.8,
                'review_status': 'confirmed',
                'source_refs': [],
            },
        ],
    )
    return project['id'], version['id']


def _seed_matrix(client):
    project_id, version_id = _seed_project_with_version(client)
    passed = client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    assert passed.status_code == 200, passed.text
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code in {200, 201}, outline.text
    bid_id = outline.json()['bid_version']['id']
    rebuilt = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    rows = rebuilt.json()['rows']
    return project_id, version_id, bid_id, rows


def _force_status(response_id: str, status: str):
    with transaction() as conn:
        conn.execute(
            'UPDATE requirement_responses SET response_status=? WHERE id=?',
            (status, response_id),
        )


def test_waiver_rules_unit_reasons():
    item = {
        'id': 'r1', 'category': 'technical', 'title': '★响应时间',
        'normalized_value': '★故障响应时间不超过2小时', 'raw_text': '', 'source_refs': [],
    }
    ok, reasons = validate_waiver(item, {'response_status': 'waived'})
    assert ok is False
    assert 'non_waivable_mandatory_clause' in reasons
    assert 'missing_waiver_reason' in reasons
    assert 'missing_operation_record' in reasons
    assert 'missing_approval_status' in reasons

    rows = [
        {'id': 'row1', 'requirement_item_id': 'r1', 'requirement_title': '★响应时间',
         'response_status': 'waived'},
        {'id': 'row2', 'requirement_item_id': 'r2', 'requirement_title': '已响应条款',
         'response_status': 'responded'},
    ]
    invalid = collect_invalid_waivers(rows)
    assert [entry['id'] for entry in invalid] == ['r1']


def test_invalid_waiver_rejected_at_write_time_and_valid_waiver_passes(client):
    project_id, version_id, bid_id, rows = _seed_matrix(client)
    mandatory_row = next(row for row in rows if row['requirement_category'] == 'technical')
    commercial_row = next(row for row in rows if row['requirement_title'] == '培训方案')

    full_waiver_payload = {
        'response_status': 'waived',
        'response_summary': '该条款偏离，经批准豁免响应',
        'deviation_status': 'negative',
        'deviation_description': '经评标组批准，该条偏离不响应',
    }
    blocked_mandatory = client.patch(
        f'/v1/requirement-responses/{mandatory_row["id"]}',
        json=full_waiver_payload,
    )
    assert blocked_mandatory.status_code == 400, blocked_mandatory.text
    assert '不可豁免' in blocked_mandatory.json()['detail']

    bare_waived = client.patch(
        f'/v1/requirement-responses/{commercial_row["id"]}',
        json={'response_status': 'waived'},
    )
    assert bare_waived.status_code == 400, bare_waived.text
    assert '豁免校验未通过' in bare_waived.json()['detail']

    # 第一步：编辑偏离结论与说明只产生“待审批”结论，不会自动通过审批。
    edited = client.patch(
        f'/v1/requirement-responses/{commercial_row["id"]}',
        json={
            'deviation_status': 'negative',
            'deviation_description': '经评标组批准，该条偏离不响应',
        },
    )
    assert edited.status_code == 200, edited.text
    edited_row = edited.json()['row']
    assert edited_row['deviation_confirmed_by'] is None
    assert edited_row['deviation_confirmed_at'] is None

    # 同一用户不能自己确认自己刚编辑的偏离。
    self_confirm = client.patch(
        f'/v1/requirement-responses/{commercial_row["id"]}',
        json={'confirm_deviation': True, 'expected_updated_at': edited_row['updated_at']},
    )
    assert self_confirm.status_code == 400, self_confirm.text
    assert '不能与最后修改人相同' in self_confirm.json()['detail']

    # 确认必须单独提交，不能夹带其他字段。
    mixed_confirm = client.patch(
        f'/v1/requirement-responses/{commercial_row["id"]}',
        json={
            'confirm_deviation': True,
            'response_summary': '夹带修改',
            'expected_updated_at': edited_row['updated_at'],
        },
    )
    assert mixed_confirm.status_code == 400, mixed_confirm.text
    assert '单独提交' in mixed_confirm.json()['detail']

    # 第二步：由另一位审批人仅提交确认；保留最后编辑人，写入审批人/时间。
    reviewer = Principal('u_reviewer', 'reviewer', True)
    confirmed = response_repo.update_response(
        commercial_row['id'],
        reviewer,
        confirm_deviation=True,
        expected_updated_at=edited_row['updated_at'],
    )
    assert confirmed['deviation_confirmed_by'] == 'u_reviewer'
    assert confirmed['deviation_confirmed_at']
    assert confirmed['updated_by'] == edited_row['updated_by']

    # 第三步：审批完成后才可把响应状态改为已豁免。
    valid = client.patch(
        f'/v1/requirement-responses/{commercial_row["id"]}',
        json={
            'response_status': 'waived',
            'response_summary': '该条款偏离，经批准豁免响应',
        },
    )
    assert valid.status_code == 200, valid.text
    assert valid.json()['row']['response_status'] == 'waived'

    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review.status_code == 201, review.text
    waiver_findings = [
        finding for finding in review.json()['findings']
        if finding.get('check_name') == 'waiver_validation'
    ]
    assert waiver_findings == []

    sections = client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
    section = next(s for s in sections if s['section_key'] == 'technical')
    assert client.patch(f'/v1/bid-sections/{section["id"]}', json={
        'body_markdown': '我方承诺故障响应时间不超过2小时。',
    }).status_code == 200
    assert client.patch(f'/v1/requirement-responses/{mandatory_row["id"]}', json={
        'section_id': section['id'], 'response_status': 'responded', 'missing_materials': [],
    }).status_code == 200
    # A complete, approved waiver must not be blocked by the check-stage waiver gate.
    gate = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'force_skip_high_risk': True, 'notes': '仅验证豁免校验闸门'},
    )
    assert gate.status_code == 200, gate.text


def test_legacy_invalid_waiver_blocks_compliance_gate_and_export(client):
    project_id, version_id, bid_id, rows = _seed_matrix(client)
    mandatory_row = next(row for row in rows if row['requirement_category'] == 'technical')
    commercial_row = next(row for row in rows if row['requirement_title'] == '培训方案')
    # Simulate historical rows that bypassed the new write-time validation.
    _force_status(mandatory_row['id'], 'waived')
    _force_status(commercial_row['id'], 'waived')

    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review.status_code == 201, review.text
    findings = {
        finding['requirement_item_id']: finding
        for finding in review.json()['findings']
        if finding.get('check_name') == 'waiver_validation'
    }
    mandatory_row_id = mandatory_row['requirement_item_id']
    commercial_row_id = commercial_row['requirement_item_id']
    assert mandatory_row_id in findings
    assert findings[mandatory_row_id]['severity'] == 'critical'
    assert '不可豁免' in findings[mandatory_row_id]['detail']
    assert commercial_row_id in findings
    assert findings[commercial_row_id]['severity'] == 'high'

    gate = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'force_skip_high_risk': True, 'notes': '尝试强制通过'},
    )
    assert gate.status_code == 400, gate.text
    assert '无效豁免' in gate.json()['detail']

    export = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={
            'bid_version_id': bid_id,
            'force_skip_gate': True,
            'notes': '尝试强制导出',
            'bidder_name': '测试公司',
        },
    )
    assert export.status_code == 400, export.text
    assert '无效豁免' in export.json()['detail']

def test_editing_deviation_clears_confirmation_and_pending_cannot_confirm(client):
    _, _, _, rows = _seed_matrix(client)
    row = next(item for item in rows if item['requirement_title'] == '培训方案')
    pending_confirm = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'confirm_deviation': True},
    )
    assert pending_confirm.status_code == 400, pending_confirm.text
    assert '仍为待审' in pending_confirm.json()['detail']

    edited = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'deviation_status': 'positive', 'deviation_description': '正偏离：额外赠送一年培训'},
    )
    assert edited.status_code == 200, edited.text
    edited_row = edited.json()['row']
    reviewer = Principal('u_reviewer', 'reviewer', True)
    confirmed = response_repo.update_response(
        row['id'], reviewer, confirm_deviation=True,
        expected_updated_at=edited_row['updated_at'],
    )
    assert confirmed['deviation_confirmed_by'] == 'u_reviewer'

    changed = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'deviation_description': '正偏离：额外赠送两年培训'},
    )
    assert changed.status_code == 200, changed.text
    changed_row = changed.json()['row']
    assert changed_row['deviation_confirmed_by'] is None
    assert changed_row['deviation_confirmed_at'] is None

    unconfirmed_waiver = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'response_status': 'waived', 'response_summary': '经批准豁免响应'},
    )
    assert unconfirmed_waiver.status_code == 400, unconfirmed_waiver.text
    assert '缺少审批人/审批时间记录' in unconfirmed_waiver.json()['detail']


def test_unanswered_star_cannot_be_closed_by_review_or_force(client):
    project, version, bid, rows = _seed_matrix(client)
    star = next(row for row in rows if row['requirement_title'].startswith('★'))
    run = client.post(f'/v1/projects/{project}/review-runs', json={
        'bid_version_id': bid, 'document_version_id': version, 'use_llm': False,
    }).json()
    findings = [f for f in run['findings'] if f['requirement_item_id'] == star['requirement_item_id']]
    assert {f['check_name'] for f in findings} >= {'mandatory_req_check', 'response_matrix'}
    for finding in findings:
        for status in ('waived', 'accepted', 'fixed'):
            result = client.post(f'/v1/review-findings/{finding["id"]}/decide', json={
                'decision_status': status, 'notes': '人工复核确认该项不影响本次投标实质响应',
            })
            assert result.status_code == 400 and '★' in result.json()['detail']
    for force in (False, True):
        for url, body in (
            (f'/v1/review-runs/{run["id"]}/approve', {'approval_status': 'approved', 'force': force}),
            (f'/v1/projects/{project}/stages/check', {'status': 'passed', 'force_skip_high_risk': force}),
            (f'/v1/projects/{project}/export-jobs', {'bid_version_id': bid, 'force_skip_gate': force}),
        ):
            result = client.post(url, json={**body, 'notes': '不能仅凭备注放行'})
            assert result.status_code == 400 and '★' in result.json()['detail'], result.text


def _ensure_actor(user_id: str, username: str):
    with transaction() as conn:
        exists = conn.execute('SELECT 1 FROM users WHERE id=?', (user_id,)).fetchone()
        if not exists:
            conn.execute(
                'INSERT INTO users(id,username,password_hash,is_admin,created_at) VALUES(?,?,?,1,?)',
                (user_id, username, 'disabled', '2026-12-20'),
            )
    return Principal(user_id, username, True)


def test_deviation_approval_survives_matrix_rebuild_and_notes_edits(client):
    from bid_agent.services import response_matrix

    _, _, bid_id, rows = _seed_matrix(client)
    row = next(item for item in rows if item['requirement_title'] == '培训方案')
    editor = _ensure_actor('u_editor', 'editor')
    reviewer = _ensure_actor('u_reviewer', 'reviewer')

    edited = response_repo.update_response(
        row['id'], editor,
        deviation_status='negative',
        deviation_description='经评标组批准，该条偏离不响应并作豁免处理',
    )
    assert edited['deviation_edited_by'] == 'u_editor'
    assert edited['deviation_edited_at']
    confirmed = response_repo.update_response(row['id'], reviewer, confirm_deviation=True)
    assert confirmed['deviation_confirmed_by'] == 'u_reviewer'
    assert confirmed['deviation_edited_by'] == 'u_editor'
    assert confirmed['updated_by'] == 'u_editor'

    waived = response_repo.update_response(
        row['id'], reviewer,
        response_status='waived',
        response_summary='经评标组批准，该条款偏离并豁免响应',
    )
    item = {
        'id': row['requirement_item_id'], 'category': 'commercial',
        'title': row['requirement_title'],
        'normalized_value': row['requirement_value'],
        'raw_text': row['requirement_raw_text'],
        'source_refs': row.get('requirement_source_refs') or [],
    }
    assert validate_waiver(item, waived)[0] is True

    # B rebuilds the matrix: ordinary operator (updated_by) changes, approval
    # identity and validity must not.
    rebuilt_by_reviewer = response_matrix.rebuild_matrix(bid_id, reviewer)
    after_reviewer = next(
        entry for entry in rebuilt_by_reviewer['rows'] if entry['id'] == row['id']
    )
    assert after_reviewer['deviation_edited_by'] == 'u_editor'
    assert after_reviewer['deviation_confirmed_by'] == 'u_reviewer'
    assert after_reviewer['updated_by'] == 'u_reviewer'
    assert validate_waiver(item, after_reviewer)[0] is True

    # Another ordinary operator edits only notes: still not a deviation edit.
    noted = response_repo.update_response(
        after_reviewer['id'], reviewer, notes='仅补充内部跟进备注，不改变偏离说明',
    )
    assert noted['deviation_edited_by'] == 'u_editor'
    assert validate_waiver(item, noted)[0] is True

    # A rebuilds the matrix again: still valid.
    rebuilt_by_editor = response_matrix.rebuild_matrix(bid_id, editor)
    after_editor = next(
        entry for entry in rebuilt_by_editor['rows'] if entry['id'] == row['id']
    )
    assert after_editor['updated_by'] == 'u_editor'
    assert after_editor['deviation_edited_by'] == 'u_editor'
    assert validate_waiver(item, after_editor)[0] is True

    # Editing the deviation text itself reopens approval.
    reedited = response_repo.update_response(
        row['id'], editor,
        response_status='mapped',
        deviation_status='positive',
        deviation_description='正偏离：额外赠送一年培训服务',
    )
    assert reedited['deviation_edited_by'] == 'u_editor'
    assert reedited['deviation_confirmed_by'] is None
    assert reedited['deviation_confirmed_at'] is None


def test_self_confirmation_blocked_after_other_user_rebuild_and_notes_edit(client):
    from bid_agent.services import response_matrix

    _, _, bid_id, rows = _seed_matrix(client)
    row = next(item for item in rows if item['requirement_title'].startswith('★'))
    editor = _ensure_actor('u_editor', 'editor')
    reviewer = _ensure_actor('u_reviewer', 'reviewer')

    edited = response_repo.update_response(
        row['id'], editor,
        deviation_status='negative',
        deviation_description='负偏离说明：本条存在实质性偏离，需另行评估',
    )
    assert edited['deviation_edited_by'] == 'u_editor'
    import pytest
    with pytest.raises(ValueError, match='不能与最后修改人相同'):
        response_repo.update_response(row['id'], editor, confirm_deviation=True)

    response_matrix.rebuild_matrix(bid_id, reviewer)
    response_repo.update_response(row['id'], reviewer, notes='普通备注更新')
    # Despite updated_by switching to reviewer, editor identity is still editor.
    with pytest.raises(ValueError, match='不能与最后修改人相同'):
        response_repo.update_response(row['id'], editor, confirm_deviation=True)

    # The reviewer remains allowed to confirm; rebuilding afterwards keeps it.
    confirmed = response_repo.update_response(row['id'], reviewer, confirm_deviation=True)
    assert confirmed['deviation_confirmed_by'] == 'u_reviewer'
    assert confirmed['deviation_edited_by'] == 'u_editor'
    rebuilt = response_matrix.rebuild_matrix(bid_id, editor)
    kept = next(entry for entry in rebuilt['rows'] if entry['id'] == row['id'])
    assert kept['deviation_edited_by'] == 'u_editor'
    assert kept['deviation_confirmed_by'] == 'u_reviewer'
