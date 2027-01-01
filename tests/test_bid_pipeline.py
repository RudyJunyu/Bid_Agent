"""Stage gates, scoring outline, compliance review, and DOCX export."""
import io

import pytest
from docx import Document

from bid_agent.core.identity import Principal
from bid_agent.infrastructure.object_store import object_store
from bid_agent.repositories import requirements as requirement_repo
from bid_agent.repositories import responses as response_repo


def _seed_project_with_version(client):
    project = client.post('/v1/projects', json={'title': '投标闭环样例项目'}).json()
    document = Document()
    document.add_heading('招标公告', 1)
    document.add_paragraph('项目名称：政务信息化运维项目。技术方案完整性 20分。报价合理性 10分。')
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
    user = Principal('local', '__local__', True)
    requirement_repo.replace_drafts(
        project_id=project['id'],
        document_version_id=version['id'],
        job_id=None,
        extractor_version='test-v1',
        user=user,
        items=[
            {
                'category': 'scoring',
                'title': '技术方案完整性',
                'raw_text': '技术方案完整性 20分',
                'normalized_value': '20分',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [],
            },
            {
                'category': 'scoring',
                'title': '报价合理性',
                'raw_text': '报价合理性 10分',
                'normalized_value': '10分',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [],
            },
            {
                'category': 'rejection',
                'title': '弄虚作假',
                'raw_text': '弄虚作假作废标处理',
                'normalized_value': '弄虚作假作废标处理',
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
        ],
    )
    return project['id'], version['id']


def _execute_export(response):
    assert response.status_code == 202, response.text
    from bid_agent.repositories import jobs
    from bid_agent.services.export_jobs import execute_job

    job = response.json()['job']
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None
    assert execute_job(job['id'], claimed['lease_token'])
    return jobs.get_result(job['id'], Principal('local', '__local__', True))


def _fill_blank_sections(client, bid_id):
    """Fill only still-blank outline sections so formal export has no empty chapters."""
    sections = client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
    for s in sections:
        if not (s.get('body_markdown') or '').strip():
            r = client.patch(
                f'/v1/bid-sections/{s["id"]}',
                json={'body_markdown': f'{s["title"]}：本章已按招标文件要求编制完整说明，内容完整。'},
            )
            assert r.status_code == 200, r.text


def _confirm_star(client, bid_id):
    sections = client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
    section = next(s for s in sections if s['section_key'] == 'technical')
    if not section.get('body_markdown'):
        saved = client.patch(f'/v1/bid-sections/{section["id"]}', json={'body_markdown': '故障响应时间不超过2小时。'})
        assert saved.status_code == 200
    rows = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild').json()['rows']
    star = next(r for r in rows if r['requirement_title'].startswith('★'))
    confirmed = client.patch(
        f'/v1/requirement-responses/{star["id"]}',
        json={'section_id': section['id'], 'response_status': 'responded', 'missing_materials': []},
    )
    assert confirmed.status_code == 200, confirmed.text


def test_export_requires_approval_for_the_bid_version(client):
    project_id, version_id = _seed_project_with_version(client)
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    bid_id = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    ).json()['bid_version']['id']
    _confirm_star(client, bid_id)
    forced = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'force_skip_high_risk': True, 'notes': '没有审查任务时强制通过闸门'},
    )
    assert forced.status_code == 200, forced.text
    blocked = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    )
    assert blocked.status_code == 400
    assert '批准' in blocked.json()['detail']


def test_placeholder_body_does_not_count_as_drafted(client):
    project_id, version_id = _seed_project_with_version(client)
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    ).json()
    section_id = next(
        item['id'] for item in outline['bid_version']['sections'] if item['section_key'] == 'technical'
    )
    seeded = client.post(f'/v1/bid-sections/{section_id}/seed-placeholder', json={})
    assert seeded.status_code == 200, seeded.text
    matrix = client.post(f'/v1/bid-versions/{outline["bid_version"]["id"]}/response-matrix/rebuild')
    assert matrix.status_code == 200, matrix.text
    technical = [
        item for item in matrix.json()['rows'] if item['requirement_category'] == 'technical'
    ]
    assert technical
    assert all(item['response_status'] != 'drafted' for item in technical)


def test_placeholder_body_blocked_at_write_approval_gate_and_export(client):
    from bid_agent.repositories.platform import transaction

    project_id, version_id = _seed_project_with_version(client)
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    ).json()
    bid_id = outline['bid_version']['id']
    sections = client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
    technical = next(item for item in sections if item['section_key'] == 'technical')
    seeded = client.post(f'/v1/bid-sections/{technical["id"]}/seed-placeholder', json={})
    assert seeded.status_code == 200, seeded.text
    assert '请在此填写本章响应要点' in seeded.json()['section']['body_markdown']

    matrix = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert matrix.status_code == 200, matrix.text
    star_row = next(
        item for item in matrix.json()['rows']
        if item['requirement_category'] == 'technical' and '★' in item['requirement_title']
    )
    blocked_write = client.patch(
        f'/v1/requirement-responses/{star_row["id"]}',
        json={
            'response_status': 'responded',
            'section_id': technical['id'],
            'missing_materials': [],
        },
    )
    assert blocked_write.status_code == 400, blocked_write.text
    assert '占位' in blocked_write.json()['detail']

    # Simulate a legacy row that bypassed the write-time guard: approval, the
    # check gate and export preflight must still block the placeholder body.
    with transaction() as conn:
        conn.execute(
            """UPDATE requirement_responses
               SET response_status='responded', section_id=?, missing_materials_json='[]'
               WHERE id=?""",
            (technical['id'], star_row['id']),
        )
    refreshed = client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()
    legacy_row = next(item for item in refreshed['rows'] if item['id'] == star_row['id'])
    assert legacy_row['section_has_body'] is False
    assert legacy_row['formal_body_problem'] == 'placeholder_body'

    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review.status_code == 201, review.text
    for finding in review.json()['findings']:
        if finding['decision_status'] == 'open':
            client.post(
                f'/v1/review-findings/{finding["id"]}/decide',
                json={'decision_status': 'accepted', 'notes': '人工复核确认已处理'},
            )
    approve = client.post(
        f'/v1/review-runs/{review.json()["id"]}/approve',
        json={'approval_status': 'approved', 'notes': '普通审批'},
    )
    assert approve.status_code == 400, approve.text
    check = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'force_skip_high_risk': True, 'notes': '尝试强制'},
    )
    assert check.status_code == 400, check.text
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

    # Once real prose replaces the placeholder template, formal response works.
    saved = client.patch(
        f'/v1/bid-sections/{technical["id"]}',
        json={'body_markdown': '我方提供7×24小时值守，故障响应时间不超过2小时，并配置备件保障。'},
    )
    assert saved.status_code == 200, saved.text
    accepted = client.patch(
        f'/v1/requirement-responses/{star_row["id"]}',
        json={'response_status': 'responded', 'missing_materials': []},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()['row']['formal_body_problem'] is None


def test_reextract_keeps_requirement_id_and_matrix_status(client):
    project_id, version_id = _seed_project_with_version(client)
    user = Principal('local', '__local__', True)
    created = requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='test-v1',
        user=user,
        items=[{
            'category': 'commercial',
            'title': '付款进度',
            'raw_text': '签约后支付',
            'normalized_value': '签约后支付',
            'confidence': 0.4,
            'review_status': 'draft',
            'source_refs': [],
        }],
    )
    draft = next(item for item in created if item['title'] == '付款进度')
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    bid_id = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    ).json()['bid_version']['id']
    matrix = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild').json()
    row = next(item for item in matrix['rows'] if item['requirement_item_id'] == draft['id'])
    section_id = row.get('section_id') or next(
        section['id']
        for section in client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
        if section['section_key'] == 'commercial'
    )
    saved = client.patch(
        f'/v1/bid-sections/{section_id}',
        json={'body_markdown': '我方承诺按合同约定节点支付进度款，并配合验收与结算。'},
    )
    assert saved.status_code == 200, saved.text
    patched = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={
            'response_status': 'responded',
            'section_id': section_id,
            'response_summary': '已响应，重新抽取后应保留',
        },
    )
    assert patched.status_code == 200, patched.text
    refreshed = requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='test-v1',
        user=user,
        items=[{
            'id': 'req_should_not_replace',
            'category': 'commercial',
            'title': '付款进度',
            'raw_text': '重新抽取后的付款进度',
            'normalized_value': '重新抽取后的付款进度',
            'confidence': 0.6,
            'review_status': 'draft',
            'source_refs': [],
        }],
    )
    assert any(item['id'] == draft['id'] and '重新抽取' in item['raw_text'] for item in refreshed)
    listed = client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()
    kept = next(item for item in listed['rows'] if item['requirement_item_id'] == draft['id'])
    assert kept['response_status'] == 'responded'


def test_outline_blocked_without_requirements_gate(client):
    project_id, version_id = _seed_project_with_version(client)
    blocked = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert blocked.status_code == 400
    assert '闸门' in blocked.json()['detail']


def test_full_pipeline_outline_review_export(client):
    project_id, version_id = _seed_project_with_version(client)
    stages = client.get(f'/v1/projects/{project_id}/stages').json()['stages']
    assert len(stages) == 5
    assert all(item['status'] == 'pending' for item in stages)

    passed = client.post(
        f'/v1/projects/{project_id}/stages/requirements',
        json={'status': 'passed', 'notes': '测试确认'},
    )
    assert passed.status_code == 200, passed.text
    assert passed.json()['passed'] is True

    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    payload = outline.json()
    assert payload['score_coverage']['total'] == 2
    bid_id = payload['bid_version']['id']
    sections = payload['bid_version']['sections']
    assert sections
    assert payload['bid_version']['content_stats']['total'] == len(sections)
    assert payload['bid_version']['content_stats']['filled'] == 0

    stages_after_outline = client.get(f'/v1/projects/{project_id}/stages').json()['stages']
    outline_stage = next(item for item in stages_after_outline if item['stage'] == 'outline')
    assert outline_stage['passed'] is True

    coverage = client.get(f'/v1/bid-versions/{bid_id}/score-coverage')
    assert coverage.status_code == 200
    assert 'coverage_rate' in coverage.json()['score_coverage']

    target = next(item for item in sections if item['section_key'] == 'technical')
    saved = client.patch(
        f'/v1/bid-sections/{target["id"]}',
        json={
            'body_markdown': '技术方案完整性响应：提供运维值班与应急预案。故障响应时间不超过2小时。【验收锚点-章节正文】',
            'mark_generate_gate': True,
        },
    )
    assert saved.status_code == 200, saved.text
    assert '验收锚点-章节正文' in saved.json()['section']['body_markdown']
    assert saved.json()['content_stats']['filled'] == 1
    reloaded = client.get(f'/v1/bid-versions/{bid_id}')
    assert reloaded.status_code == 200
    reloaded_section = next(
        item for item in reloaded.json()['sections'] if item['id'] == target['id']
    )
    assert '验收锚点-章节正文' in reloaded_section['body_markdown']
    generate_stage = next(
        item for item in client.get(f'/v1/projects/{project_id}/stages').json()['stages']
        if item['stage'] == 'generate'
    )
    assert generate_stage['passed'] is True

    matrix = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert matrix.status_code == 200, matrix.text
    assert matrix.json()['summary']['total'] >= 3
    assert matrix.json()['summary']['mandatory_total'] >= 1
    matrix_row = next(
        item for item in matrix.json()['rows']
        if item['requirement_category'] == 'technical'
    )
    patched = client.patch(
        f'/v1/requirement-responses/{matrix_row["id"]}',
        json={'response_status': 'responded', 'response_summary': '已在技术章节响应',
              'section_id': target['id'], 'missing_materials': []},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()['row']['response_status'] == 'responded'

    export_blocked = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    )
    assert export_blocked.status_code == 400
    _fill_blank_sections(client, bid_id)

    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review.status_code == 201, review.text
    assert review.json()['summary']['finding_count'] >= 1
    run_id = review.json()['id']
    first_finding_id = review.json()['findings'][0]['id']

    open_high_before = [
        item for item in review.json()['findings']
        if item['decision_status'] == 'open' and item['severity'] in {'high', 'critical'}
    ]
    if open_high_before:
        blocked_check = client.post(
            f'/v1/projects/{project_id}/stages/check',
            json={'status': 'passed'},
        )
        assert blocked_check.status_code == 400

    for finding in review.json()['findings']:
        if finding['decision_status'] != 'open':
            continue
        if finding['severity'] not in {'high', 'critical'}:
            continue
        decided = client.post(
            f'/v1/review-findings/{finding["id"]}/decide',
            json={'decision_status': 'accepted', 'notes': f'已核对：{finding["title"]}'},
        )
        assert decided.status_code == 200, decided.text

    approved = client.post(
        f'/v1/review-runs/{run_id}/approve',
        json={'approval_status': 'approved', 'notes': '高风险已处理'},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()['approval_status'] == 'approved'

    history = client.get(f'/v1/review-findings/{first_finding_id}/history')
    assert history.status_code == 200
    if open_high_before and first_finding_id in {item['id'] for item in open_high_before}:
        assert history.json()['events']

    audit_logs = client.get(f'/v1/projects/{project_id}/audit-logs')
    assert audit_logs.status_code == 200
    assert any(item['action'].startswith('review.') for item in audit_logs.json()['logs'])

    passed_check = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'notes': '审查已批准'},
    )
    assert passed_check.status_code == 200, passed_check.text
    exported = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id, 'bidder_name': '测试公司'},
    )
    assert exported.status_code == 202, exported.text
    artifact = _execute_export(exported)['artifact']
    path = object_store.path(artifact['object_key'])
    assert path.exists()
    assert path.read_bytes()[:2] == b'PK'
    exported_doc = Document(str(path))
    text = '\n'.join(paragraph.text for paragraph in exported_doc.paragraphs)
    assert '验收锚点-章节正文' in text
    assert '缺失材料与待办清单' in text
    download = client.get(f'/v1/exports/{artifact["id"]}/download')
    assert download.status_code == 200
    assert download.content[:2] == b'PK'

    mineru = client.get('/v1/integrations/mineru')
    assert mineru.status_code == 200
    assert 'configured' in mineru.json()


def test_high_risk_decision_requires_notes_and_blocks_check(client):
    project_id, version_id = _seed_project_with_version(client)
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    bid_id = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    ).json()['bid_version']['id']
    client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id},
    ).json()
    high = next(
        (item for item in review['findings'] if item['severity'] in {'high', 'critical'}),
        review['findings'][0],
    )
    rejected = client.post(
        f'/v1/review-findings/{high["id"]}/decide',
        json={'decision_status': 'waived', 'notes': ''},
    )
    assert rejected.status_code == 400
    blocked = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed'},
    )
    # If this finding is high/critical and still open, check must fail.
    if high['severity'] in {'high', 'critical'}:
        assert blocked.status_code == 400
    forced = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'force_skip_high_risk': True, 'notes': '业务签字强制通过'},
    )
    assert forced.status_code == 400 and '★' in forced.json()['detail']


def test_response_matrix_preserves_manual_status(client):
    project_id, version_id = _seed_project_with_version(client)
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    bid_id = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    ).json()['bid_version']['id']
    first = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild').json()
    row = next(
        item for item in first['rows']
        if item.get('section_id') and item.get('requirement_category') != 'scoring'
    )
    row_id = row['id']
    body = (
        '我方郑重承诺本项目故障响应时间不超过2小时，安排7×24小时专人值班处置。'
        if '响应时间' in str(row.get('requirement_title') or '')
        else '我方郑重承诺严格遵守诚实信用原则，绝不提供虚假材料或弄虚作假，如有违规愿依法承担废标责任。'
    )
    saved = client.patch(
        f'/v1/bid-sections/{row["section_id"]}',
        json={'body_markdown': body},
    )
    assert saved.status_code == 200, saved.text
    patched = client.patch(
        f'/v1/requirement-responses/{row_id}',
        json={
            'response_status': 'responded',
            'section_id': row['section_id'],
            'notes': '业务确认响应',
            'response_summary': '响应说明',
        },
    )
    assert patched.status_code == 200, patched.text
    second = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild').json()
    kept = next(item for item in second['rows'] if item['id'] == row_id)
    assert kept['response_status'] == 'responded'
    assert '响应' in (kept['response_summary'] or kept['notes'] or '')


def test_section_seed_placeholder_and_reject_overwrite(client):
    project_id, version_id = _seed_project_with_version(client)
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    ).json()
    section_id = outline['bid_version']['sections'][0]['id']
    seeded = client.post(f'/v1/bid-sections/{section_id}/seed-placeholder', json={})
    assert seeded.status_code == 200, seeded.text
    assert '【待补充】' in seeded.json()['section']['body_markdown']
    blocked = client.post(f'/v1/bid-sections/{section_id}/seed-placeholder', json={})
    assert blocked.status_code == 400
    overwritten = client.post(
        f'/v1/bid-sections/{section_id}/seed-placeholder',
        json={'overwrite': True},
    )
    assert overwritten.status_code == 200


def _close_open_high_findings(client, findings: list[dict]) -> None:
    for finding in findings:
        if finding['decision_status'] != 'open':
            continue
        if finding['severity'] not in {'high', 'critical'}:
            continue
        decided = client.post(
            f'/v1/review-findings/{finding["id"]}/decide',
            json={'decision_status': 'accepted', 'notes': f'已核对：{finding["title"]}'},
        )
        assert decided.status_code == 200, decided.text


def test_section_edit_revokes_approval_and_blocks_export(client):
    project_id, version_id = _seed_project_with_version(client)
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    bid_id = outline.json()['bid_version']['id']
    section = next(
        item for item in outline.json()['bid_version']['sections']
        if item['section_key'] == 'technical'
    )
    original = '技术方案完整性响应：提供运维值班与应急预案。故障响应时间不超过2小时。【批准绑定-原文】'
    saved = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': original},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()['approvals_revoked'] == 0

    client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    _confirm_star(client, bid_id)
    _fill_blank_sections(client, bid_id)
    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review.status_code == 201, review.text
    run_id = review.json()['id']
    _close_open_high_findings(client, review.json()['findings'])
    approved = client.post(
        f'/v1/review-runs/{run_id}/approve',
        json={'approval_status': 'approved', 'notes': '正文已核对'},
    )
    assert approved.status_code == 200, approved.text
    passed = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'notes': '审查已批准'},
    )
    assert passed.status_code == 200, passed.text

    unchanged = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': original},
    )
    assert unchanged.status_code == 200, unchanged.text
    assert unchanged.json()['approvals_revoked'] == 0
    assert client.get(f'/v1/review-runs/{run_id}').json()['approval_status'] == 'approved'

    edited = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': original + '\n补充应急联系人。【批准绑定-改后】'},
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()['approvals_revoked'] == 1
    assert edited.json()['check_reopened'] is True
    assert client.get(f'/v1/review-runs/{run_id}').json()['approval_status'] == 'pending'
    check_stage = next(
        item for item in client.get(f'/v1/projects/{project_id}/stages').json()['stages']
        if item['stage'] == 'check'
    )
    assert check_stage['passed'] is False

    blocked_export = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    )
    assert blocked_export.status_code == 400

    blocked_check = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'notes': '尚未重新批准'},
    )
    assert blocked_check.status_code == 400
    assert '批准' in blocked_check.json()['detail']

    client.post(
        f'/v1/review-runs/{run_id}/approve',
        json={'approval_status': 'approved', 'notes': '改后正文已重新核对'},
    )
    recheck = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'notes': '重新批准后通过'},
    )
    assert recheck.status_code == 200, recheck.text
    exported = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    )
    assert exported.status_code == 202, exported.text
    artifact = _execute_export(exported)['artifact']
    path = object_store.path(artifact['object_key'])
    exported_doc = Document(str(path))
    text = '\n'.join(paragraph.text for paragraph in exported_doc.paragraphs)
    assert '批准绑定-改后' in text

    logs = client.get(f'/v1/projects/{project_id}/audit-logs').json()['logs']
    assert any(item['action'] == 'review.approval_revoked' for item in logs)

    retitled = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': original + '\n补充应急联系人。【批准绑定-改后】', 'title': '技术响应（修订）'},
    )
    assert retitled.status_code == 200, retitled.text
    assert retitled.json()['approvals_revoked'] == 1
    assert retitled.json()['check_reopened'] is True
    assert client.get(f'/v1/review-runs/{run_id}').json()['approval_status'] == 'pending'

    client.post(
        f'/v1/review-runs/{run_id}/approve',
        json={'approval_status': 'approved', 'notes': '标题修订已核对'},
    )
    assert client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'notes': '标题修订后通过'},
    ).status_code == 200
    finding_id = client.get(f'/v1/review-runs/{run_id}').json()['findings'][0]['id']
    decided = client.post(
        f'/v1/review-findings/{finding_id}/decide',
        json={'decision_status': 'accepted', 'notes': '发现复核后需重批'},
    )
    assert decided.status_code == 200, decided.text
    assert client.get(f'/v1/review-runs/{run_id}').json()['approval_status'] == 'pending'
    check_after_finding = next(
        item for item in client.get(f'/v1/projects/{project_id}/stages').json()['stages']
        if item['stage'] == 'check'
    )
    assert check_after_finding['passed'] is False
    assert client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    ).status_code == 400


def test_response_matrix_change_revokes_approval_and_blocks_export(client):
    project_id, version_id = _seed_project_with_version(client)
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    bid_id = outline.json()['bid_version']['id']
    section = next(
        item for item in outline.json()['bid_version']['sections']
        if item['section_key'] == 'technical'
    )
    assert client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': '技术方案完整性响应：提供运维值班与应急预案。故障响应时间不超过2小时。【矩阵审批绑定】'},
    ).status_code == 200
    matrix = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert matrix.status_code == 200, matrix.text
    row = next(
        item for item in matrix.json()['rows'] if item['requirement_category'] == 'technical'
    )
    patched = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'response_status': 'responded', 'response_summary': '已在技术章节响应',
              'section_id': section['id'], 'missing_materials': []},
    )
    assert patched.status_code == 200, patched.text

    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review.status_code == 201, review.text
    run_id = review.json()['id']
    _close_open_high_findings(client, review.json()['findings'])
    approved = client.post(
        f'/v1/review-runs/{run_id}/approve',
        json={'approval_status': 'approved', 'notes': '矩阵已核对'},
    )
    assert approved.status_code == 200, approved.text
    passed = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'notes': '审查已批准'},
    )
    assert passed.status_code == 200, passed.text

    # 未改变矩阵内容的重建不得撤销审批。
    unchanged = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert unchanged.status_code == 200, unchanged.text
    assert client.get(f'/v1/review-runs/{run_id}').json()['approval_status'] == 'approved'

    # 审批后将响应行改回 uncovered：审批失效、检查闸门重开、导出被阻止。
    changed = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'response_status': 'uncovered'},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()['row']['response_status'] == 'uncovered'
    assert client.get(f'/v1/review-runs/{run_id}').json()['approval_status'] == 'pending'
    check_stage = next(
        item for item in client.get(f'/v1/projects/{project_id}/stages').json()['stages']
        if item['stage'] == 'check'
    )
    assert check_stage['passed'] is False
    blocked = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    )
    assert blocked.status_code == 400
    assert '★' in blocked.json()['detail']
    rejected = client.post(
        f'/v1/review-runs/{run_id}/approve',
        json={'approval_status': 'approved', 'notes': '仍缺正式响应'},
    )
    assert rejected.status_code == 400 and '★' in rejected.json()['detail']
    _confirm_star(client, bid_id)

    # 重新批准并通过检查闸门后，矩阵重建带来的新增行同样使审批失效。
    client.post(
        f'/v1/review-runs/{run_id}/approve',
        json={'approval_status': 'approved', 'notes': '改后矩阵已重新核对'},
    )
    assert client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'notes': '重新批准后通过'},
    ).status_code == 200
    user = Principal('local', '__local__', True)
    requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='test-v1',
        user=user,
        items=[
            {
                'category': 'technical',
                'title': '新增实施要求',
                'raw_text': '新增实施要求：需提供实施方案',
                'normalized_value': '新增实施要求：需提供实施方案',
                'confidence': 0.8,
                'review_status': 'confirmed',
                'source_refs': [],
            },
        ],
    )
    rebuilt = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    assert client.get(f'/v1/review-runs/{run_id}').json()['approval_status'] == 'pending'
    check_after_rebuild = next(
        item for item in client.get(f'/v1/projects/{project_id}/stages').json()['stages']
        if item['stage'] == 'check'
    )
    assert check_after_rebuild['passed'] is False
    assert client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    ).status_code == 400
    logs = client.get(f'/v1/projects/{project_id}/audit-logs').json()['logs']
    matrix_revokes = [
        item for item in logs
        if item['action'] == 'review.approval_revoked'
        and '响应矩阵' in (item.get('summary') or '')
    ]
    assert matrix_revokes


def test_response_matrix_patch_optimistic_lock_rejects_stale_version(client):
    project_id, version_id = _seed_project_with_version(client)
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    bid_id = outline.json()['bid_version']['id']
    matrix = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert matrix.status_code == 200, matrix.text
    row = matrix.json()['rows'][0]
    token = row['updated_at']
    assert token

    first = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'notes': '标签页A保存', 'expected_updated_at': token},
    )
    assert first.status_code == 200, first.text
    latest = first.json()['row']['updated_at']
    assert latest != token

    # 另一个标签页仍携带旧版本号提交：返回 409，且不覆盖已有内容。
    stale = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'notes': '标签页B过时保存', 'expected_updated_at': token},
    )
    assert stale.status_code == 409
    assert '已被其他人更新' in stale.json()['detail']
    current = next(
        item
        for item in client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()['rows']
        if item['id'] == row['id']
    )
    assert current['notes'] == '标签页A保存'
    assert current['updated_at'] == latest

    # 未携带版本号的请求保持兼容；刷新拿到新版本号后可正常写入。
    compatible = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'notes': '兼容写入'},
    )
    assert compatible.status_code == 200, compatible.text
    fresh_token = compatible.json()['row']['updated_at']
    fresh = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'notes': '刷新后写入', 'expected_updated_at': fresh_token},
    )
    assert fresh.status_code == 200, fresh.text
    assert fresh.json()['row']['notes'] == '刷新后写入'


def _prepare_approved_bid(client):
    project_id, version_id = _seed_project_with_version(client)
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    bid_id = outline.json()['bid_version']['id']
    section = next(
        item for item in outline.json()['bid_version']['sections']
        if item['section_key'] == 'technical'
    )
    saved = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': '## 技术方案\n**响应正文**，提供运维值班。故障响应时间不超过2小时。'},
    )
    assert saved.status_code == 200, saved.text
    matrix = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert matrix.status_code == 200, matrix.text
    _confirm_star(client, bid_id)
    _fill_blank_sections(client, bid_id)
    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'document_version_id': version_id, 'use_llm': False},
    )
    assert review.status_code == 201, review.text
    run_id = review.json()['id']
    _close_open_high_findings(client, review.json()['findings'])
    approved = client.post(
        f'/v1/review-runs/{run_id}/approve',
        json={'approval_status': 'approved', 'notes': '内容已核对'},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()['content_hash']
    passed = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'notes': '审查已批准'},
    )
    assert passed.status_code == 200, passed.text
    return project_id, version_id, bid_id, run_id, matrix.json()['rows']


def test_requirement_change_after_approval_is_rejected_by_content_hash(client):
    project_id, version_id, bid_id, run_id, _rows = _prepare_approved_bid(client)
    requirements = client.get(
        f'/v1/document-versions/{version_id}/requirements',
    ).json()['items']
    scoring = next(
        item for item in requirements
        if item['category'] == 'scoring' and item['title'] == '技术方案完整性'
    )
    # Saving the identical requirement content does not invalidate approval.
    unchanged = client.post(
        f'/v1/requirements/{scoring["id"]}/review',
        json={'review_status': 'confirmed', 'normalized_value': scoring['normalized_value']},
    )
    assert unchanged.status_code == 200, unchanged.text
    exportable = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    )
    assert exportable.status_code == 202, exportable.text

    # Round 10: changing a scoring value after approval revokes the approval and
    # reopens check in the same transaction, and also blocks formal export.
    mutated = client.post(
        f'/v1/requirements/{scoring["id"]}/review',
        json={'review_status': 'confirmed', 'normalized_value': '77分'},
    )
    assert mutated.status_code == 200, mutated.text
    stage_check = next(
        s for s in client.get(f'/v1/projects/{project_id}/stages').json()['stages']
        if s['stage'] == 'check'
    )
    assert stage_check['passed'] is False
    blocked = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    )
    assert blocked.status_code == 400, blocked.text
    assert '阶段闸门未通过' in blocked.json()['detail'] or '发生变化' in blocked.json()['detail']

    reapproved = client.post(
        f'/v1/review-runs/{run_id}/approve',
        json={'approval_status': 'approved', 'notes': '77分变更重新批准'},
    )
    assert reapproved.status_code == 200, reapproved.text
    passed = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'notes': '重新批准后通过'},
    )
    assert passed.status_code == 200, passed.text
    exported = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    )
    assert exported.status_code == 202, exported.text
    artifact = _execute_export(exported)['artifact']
    path = object_store.path(artifact['object_key'])
    document = Document(str(path))
    scoring_tables = [
        table for table in document.tables
        if table.rows and table.rows[0].cells[1].text == '评分项'
    ]
    assert scoring_tables
    scoring_text = '\n'.join(
        cell.text for row in scoring_tables[0].rows for cell in row.cells
    )
    assert '77分' in scoring_text

    # Re-extraction changing requirement content while the matrix stays as-is
    # is also detected by the content fingerprint.
    user = Principal('local', '__local__', True)
    reextracted = requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='test-v1',
        user=user,
        items=[{
            'category': 'qualification',
            'title': '新增资格要求：重新抽取新增条目',
            'raw_text': '投标人须具备新的资质条件。',
            'confidence': 0.9,
            'review_status': 'draft',
            'source_refs': [],
        }],
    )
    assert reextracted
    drift = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    )
    assert drift.status_code == 400, drift.text
    assert '发生变化' in drift.json()['detail']


def test_deviation_status_is_independent_and_matrix_change_revokes_approval(client):
    project_id, version_id, bid_id, run_id, rows = _prepare_approved_bid(client)
    row = next(
        item for item in rows
        if item['requirement_category'] == 'technical'
    )
    # Changing deviation state after approval revokes approval/check and blocks export.
    changed = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={
            'response_status': 'responded',
            'notes': '内部备注：成本未核算',
            'deviation_status': 'negative',
            'deviation_description': '交付周期晚5个工作日，负偏离',
        },
    )
    assert changed.status_code == 200, changed.text
    changed_row = changed.json()['row']
    assert changed_row['response_status'] == 'responded'
    assert changed_row['deviation_status'] == 'negative'
    assert changed_row['deviation_description'] == '交付周期晚5个工作日，负偏离'
    assert changed_row['notes'] == '内部备注：成本未核算'
    # 编辑偏离结论不会自动变成已审批，必须由另一名有权限人员单独确认。
    assert changed_row['deviation_confirmed_by'] is None
    confirmed_row = response_repo.update_response(
        row['id'],
        Principal('u_reviewer', 'reviewer', True),
        confirm_deviation=True,
        expected_updated_at=changed_row['updated_at'],
    )
    assert confirmed_row['deviation_confirmed_by'] == 'u_reviewer'
    assert confirmed_row['updated_by'] == changed_row['updated_by']
    changed_row = confirmed_row
    assert client.get(f'/v1/review-runs/{run_id}').json()['approval_status'] == 'pending'
    assert client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    ).status_code == 400

    rebuilt = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    preserved = next(
        item for item in rebuilt.json()['rows'] if item['id'] == row['id']
    )
    assert preserved['response_status'] == 'responded'
    assert preserved['deviation_status'] == 'negative'
    assert preserved['deviation_description'] == '交付周期晚5个工作日，负偏离'
    assert preserved['deviation_confirmed_by'] == changed_row['deviation_confirmed_by']

    invalid = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'deviation_status': 'accepted'},
    )
    assert invalid.status_code == 400


def test_export_renders_from_validated_snapshot_despite_concurrent_score_change(
    client, monkeypatch,
):
    from bid_agent.services import bid_export

    project_id, version_id, bid_id, _run_id, _rows = _prepare_approved_bid(client)
    requirements = client.get(
        f'/v1/document-versions/{version_id}/requirements',
    ).json()['items']
    scoring = next(
        item for item in requirements
        if item['category'] == 'scoring' and item['title'] == '技术方案完整性'
    )
    queued = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    )
    assert queued.status_code == 202, queued.text

    original_validate = bid_export.validate_export
    mutation = {'applied': False}

    def racing_validate(*args, **kwargs):
        result = original_validate(*args, **kwargs)
        # Simulate another user changing the scoring requirement after the
        # approval hash was checked but before the old code read the matrix.
        changed = client.post(
            f'/v1/requirements/{scoring["id"]}/review',
            json={'review_status': 'confirmed', 'normalized_value': '77分'},
        )
        assert changed.status_code == 200, changed.text
        mutation['applied'] = True
        return result

    monkeypatch.setattr(bid_export, 'validate_export', racing_validate)
    result = _execute_export(queued)
    assert mutation['applied'] is True
    # The database now has the unapproved 77分, proving the race happened.
    current = client.get(
        f'/v1/document-versions/{version_id}/requirements',
    ).json()['items']
    assert next(item for item in current if item['id'] == scoring['id'])['normalized_value'] == '77分'

    artifact = result['artifact']
    document = Document(str(object_store.path(artifact['object_key'])))
    texts = [paragraph.text for paragraph in document.paragraphs]
    texts.extend(
        cell.text
        for table in document.tables
        for table_row in table.rows
        for cell in table_row.cells
    )
    rendered = '\n'.join(texts)
    assert '20分' in rendered
    assert '77分' not in rendered
    assert result['checklist']['matrix_rows'] > 0


def test_dark_export_blocks_when_identity_leak_remains(client, monkeypatch):
    from bid_agent.infrastructure.docx_export import build_bid_docx as real_build_bid_docx
    from bid_agent.services import bid_export

    project_id, _version_id, bid_id, _run_id, _rows = _prepare_approved_bid(client)
    leaky_content = real_build_bid_docx(
        project_name='暗标阻断测试',
        sections=[{
            'section_key': 'technical',
            'title': '技术方案',
            'level': 1,
            'sort_order': 0,
            'body_markdown': '联系单位：示例科技有限公司',
        }],
        cover={'title': '暗标阻断测试', 'bidder_name': '示例科技有限公司'},
        template_id='full',
    )
    before = client.get(f'/v1/projects/{project_id}/exports').json()['exports']
    monkeypatch.setattr(bid_export, 'build_bid_docx', lambda **kwargs: leaky_content)
    user = Principal('local', '__local__', True)
    with pytest.raises(ValueError, match='暗标导出检测到投标人身份信息泄漏'):
        bid_export.export_docx(
            project_id,
            user,
            bid_version_id=bid_id,
            template_id='dark_technical',
            bidder_name='示例科技有限公司',
        )
    after = client.get(f'/v1/projects/{project_id}/exports').json()['exports']
    assert len(after) == len(before)
