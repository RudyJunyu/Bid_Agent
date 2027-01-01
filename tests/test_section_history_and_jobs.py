"""Section version history and background batch section generation."""
import io
from uuid import uuid4

import pytest
from docx import Document

from bid_agent.core.identity import Principal
from bid_agent.infrastructure.object_store import object_store
from bid_agent.repositories import bids, jobs, requirements as requirement_repo, responses
from bid_agent.repositories.platform import ForbiddenError, NotFoundError, now, transaction
from bid_agent.services import bid_sections, evidence_section, section_jobs

USER = Principal('local', '__local__', True)
_HUMAN_BODY = '我方具备有效的质量管理体系认证，质量管理体系覆盖全流程并已通过年度监督审核。'


def _save_section_body(client, section_id, body=_HUMAN_BODY):
    saved = client.patch(f'/v1/bid-sections/{section_id}', json={'body_markdown': body})
    assert saved.status_code == 200, saved.text
    return body


def _seed(client):
    project = client.post('/v1/projects', json={'title': '章节版本与批量生成样例'}).json()
    document = Document()
    document.add_heading('资格要求', 1)
    document.add_paragraph('投标人须具备有效的质量管理体系认证证书。')
    document.add_paragraph('技术方案完整性 20分。')
    document.add_paragraph('★故障响应时间不超过2小时。')
    stream = io.BytesIO()
    document.save(stream)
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
        user=USER,
        items=[
            {
                'category': 'qualification',
                'title': '质量管理体系认证',
                'raw_text': '投标人须具备有效的质量管理体系认证证书。',
                'normalized_value': '须具备有效的质量管理体系认证证书',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [{'quote': '投标人须具备有效的质量管理体系认证证书。', 'page': 1}],
            },
            {
                'category': 'scoring',
                'title': '技术方案完整性',
                'raw_text': '技术方案完整性 20分',
                'normalized_value': '20分',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [{'quote': '技术方案完整性 20分', 'page': 1}],
            },
            {
                'category': 'technical',
                'title': '故障响应时间',
                'raw_text': '★故障响应时间不超过2小时',
                'normalized_value': '★故障响应时间不超过2小时',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [{'quote': '★故障响应时间不超过2小时', 'page': 1}],
            },
        ],
    )
    client.post(f'/v1/projects/{project["id"]}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project["id"]}/outline/from-requirements',
        json={'document_version_id': version['id']},
    )
    assert outline.status_code == 200, outline.text
    bid = outline.json()['bid_version']
    return project['id'], version['id'], bid


def _section(bid, key):
    return next(item for item in bid['sections'] if item['section_key'] == key)


def _close_open_high_findings(client, findings):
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


def _approve_review_and_pass_check(client, project_id, bid_version_id, version_id):
    for s in client.get(f'/v1/bid-versions/{bid_version_id}').json()['sections']:
        if not (s.get('body_markdown') or '').strip():
            r = client.patch(
                f'/v1/bid-sections/{s["id"]}',
                json={'body_markdown': f'{s["title"]}：本章已按招标文件要求编制完整说明，内容完整。'},
            )
            assert r.status_code == 200, r.text
    rebuild = client.post(f'/v1/bid-versions/{bid_version_id}/response-matrix/rebuild')
    assert rebuild.status_code == 200, rebuild.text
    sections = client.get(f'/v1/bid-versions/{bid_version_id}').json()['sections']
    technical = next(s for s in sections if s['section_key'] == 'technical')
    star = next(r for r in rebuild.json()['rows'] if r['requirement_title'] == '故障响应时间')
    confirmed = client.patch(
        f'/v1/requirement-responses/{star["id"]}',
        json={'section_id': technical['id'], 'response_status': 'responded', 'missing_materials': []},
    )
    assert confirmed.status_code == 200, confirmed.text
    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_version_id, 'document_version_id': version_id, 'use_llm': False},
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
    return run_id


def _start_batch(client, bid_id, *, key=None, body=None):
    return client.post(
        f'/v1/bid-versions/{bid_id}/section-generation-jobs',
        headers={'Idempotency-Key': key or uuid4().hex},
        json=body or {},
    )


def _run_job(job_id):
    from bid_agent.services.section_jobs import execute_job

    claimed = jobs.claim_job(job_id)
    assert claimed is not None
    assert execute_job(job_id, claimed['lease_token'])
    return jobs.get_result(job_id, USER)


def test_section_save_creates_versions_and_skips_unchanged(client):
    _project_id, _version_id, bid = _seed(client)
    section = _section(bid, 'technical')
    assert client.get(f'/v1/bid-sections/{section["id"]}/versions').json()['versions'] == []

    saved = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': '第一版正文：提供 7×24 运维响应。'},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()['version'] == 1
    assert saved.json()['section_version_id']

    versions = client.get(f'/v1/bid-sections/{section["id"]}/versions').json()['versions']
    assert len(versions) == 1
    assert versions[0]['version'] == 1
    assert versions[0]['change_source'] == 'manual'
    assert versions[0]['is_current'] is True
    assert '第一版正文' in versions[0]['preview']

    unchanged = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': '第一版正文：提供 7×24 运维响应。'},
    )
    assert unchanged.status_code == 200, unchanged.text
    assert unchanged.json()['section_version_id'] is None
    assert len(client.get(f'/v1/bid-sections/{section["id"]}/versions').json()['versions']) == 1

    second = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': '第二版正文：补充应急联系人。'},
    )
    assert second.json()['version'] == 2
    versions = client.get(f'/v1/bid-sections/{section["id"]}/versions').json()['versions']
    assert [item['version'] for item in versions] == [2, 1]
    assert versions[0]['is_current'] is True
    assert versions[1]['is_current'] is False

    detail = client.get(f'/v1/bid-section-versions/{versions[1]["id"]}')
    assert detail.status_code == 200, detail.text
    assert detail.json()['body_markdown'] == '第一版正文：提供 7×24 运维响应。'
    assert detail.json()['is_current'] is False

    retitled = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': '第二版正文：补充应急联系人。', 'title': '技术响应（修订）'},
    )
    assert retitled.status_code == 200, retitled.text
    assert retitled.json()['version'] == 3
    newest = client.get(f'/v1/bid-sections/{section["id"]}/versions').json()['versions'][0]
    assert newest['title'] == '技术响应（修订）'
    assert newest['is_current'] is True


def test_restore_version_creates_new_version_and_revokes_approval(client):
    project_id, version_id, bid = _seed(client)
    section = _section(bid, 'technical')
    first = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': '旧稿：技术方案完整性响应。【历史原文】我方承诺故障响应时间不超过2小时，提供7×24小时值守。'},
    ).json()
    second = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': '新稿：技术方案完整性响应，增加值班安排。【当前原文】我方承诺故障响应时间不超过2小时。'},
    ).json()
    assert second['version'] == 2

    run_id = _approve_review_and_pass_check(client, project_id, bid['id'], version_id)

    restored = client.post(
        f'/v1/bid-sections/{section["id"]}/restore-version/{first["section_version_id"]}',
    )
    assert restored.status_code == 200, restored.text
    payload = restored.json()
    assert payload['restored'] is True
    assert payload['version'] == 3
    assert payload['restored_from_version_id'] == first['section_version_id']
    assert payload['section']['body_markdown'] == '旧稿：技术方案完整性响应。【历史原文】我方承诺故障响应时间不超过2小时，提供7×24小时值守。'
    assert payload['approvals_revoked'] == 1
    assert payload['check_reopened'] is True

    assert client.get(f'/v1/review-runs/{run_id}').json()['approval_status'] == 'pending'
    check_stage = next(
        item for item in client.get(f'/v1/projects/{project_id}/stages').json()['stages']
        if item['stage'] == 'check'
    )
    assert check_stage['passed'] is False

    versions = client.get(f'/v1/bid-sections/{section["id"]}/versions').json()['versions']
    assert [item['version'] for item in versions] == [3, 2, 1]
    assert versions[0]['change_source'] == 'restore'
    assert versions[0]['restored_from_version_id'] == first['section_version_id']
    assert versions[0]['is_current'] is True

    # Restoring content that already equals the current body is a no-op.
    repeat = client.post(
        f'/v1/bid-sections/{section["id"]}/restore-version/{first["section_version_id"]}',
    )
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()['restored'] is False
    assert repeat.json()['approvals_revoked'] == 0
    assert len(client.get(f'/v1/bid-sections/{section["id"]}/versions').json()['versions']) == 3

    logs = client.get(
        f'/v1/projects/{project_id}/audit-logs',
        params={'object_type': 'bid_section', 'object_id': section['id']},
    ).json()['logs']
    assert any(item['action'] == 'section.version_restored' for item in logs)


def test_section_version_permissions_and_cross_project(client):
    _project_id, _version_id, bid = _seed(client)
    section = _section(bid, 'technical')
    other_section = _section(bid, 'qualification')
    saved = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': '权限测试正文'},
    ).json()
    version_id = saved['section_version_id']

    viewer_id = 'viewer_' + uuid4().hex
    with transaction(immediate=True) as conn:
        conn.execute('INSERT INTO users VALUES(?,?,?,?,?)', (viewer_id, viewer_id, 'disabled', 0, now()))
        conn.execute('INSERT INTO project_members VALUES(?,?,?)', (bid['project_id'], viewer_id, 'viewer'))
    viewer = Principal(viewer_id, viewer_id, False)
    stranger = Principal('stranger_' + uuid4().hex, 'stranger', False)

    assert bids.list_section_versions(section['id'], viewer)[0]['id'] == version_id
    assert bids.get_section_version(version_id, viewer)['body_markdown'] == '权限测试正文'
    with pytest.raises(ForbiddenError):
        bid_sections.restore_version(section['id'], version_id, viewer)
    with pytest.raises(NotFoundError):
        bids.list_section_versions(section['id'], stranger)
    with pytest.raises(NotFoundError):
        bids.get_section_version(version_id, stranger)
    with pytest.raises(NotFoundError):
        bid_sections.restore_version(other_section['id'], version_id, USER)
    assert client.get('/v1/bid-section-versions/ssv_missing').status_code == 404


def test_batch_section_generation_skips_body_and_human_finalized(client):
    _project_id, version_id, bid = _seed(client)
    technical = _section(bid, 'technical')
    qualification = _section(bid, 'qualification')
    commercial = _section(bid, 'commercial')
    cover = _section(bid, 'cover')

    manual = client.patch(
        f'/v1/bid-sections/{technical["id"]}',
        json={'body_markdown': '人工编写的技术方案正文，不得被默认覆盖。'},
    )
    assert manual.status_code == 200, manual.text
    seeded = client.post(f'/v1/bid-sections/{qualification["id"]}/seed-placeholder', json={})
    assert seeded.status_code == 200, seeded.text
    _save_section_body(client, commercial['id'])

    rebuild = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuild.status_code == 200, rebuild.text
    rows = rebuild.json()['rows']
    row = rows[0]
    responded = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={
            'response_status': 'responded',
            'section_id': commercial['id'],
            'response_summary': '人工已响应，保留人工稿',
        },
    )
    assert responded.status_code == 200, responded.text

    key = uuid4().hex
    created = _start_batch(client, bid['id'], key=key)
    assert created.status_code == 202, created.text
    job = created.json()['job']
    assert job['kind'] == 'section_generation'
    assert job['status'] == 'queued'
    assert job['document_version_id'] == version_id
    target_ids = [item['section_id'] for item in job['options']['targets']]
    skipped_reasons = {item['section_id']: item['reason'] for item in job['options']['skipped']}
    assert technical['id'] not in target_ids
    assert skipped_reasons[technical['id']] == 'has_body'
    assert commercial['id'] not in target_ids
    assert skipped_reasons[commercial['id']] == 'human_finalized'
    assert qualification['id'] in target_ids
    assert cover['id'] in target_ids

    replay = _start_batch(client, bid['id'], key=key)
    assert replay.status_code == 202, replay.text
    assert replay.json()['job']['id'] == job['id']

    conflict = _start_batch(client, bid['id'], key=uuid4().hex)
    assert conflict.status_code == 409
    assert '进行中' in conflict.json()['detail']

    result = _run_job(job['id'])
    assert result['summary']['generated'] == len(target_ids), result['failed']
    assert result['summary']['failed'] == 0
    assert result['summary']['skipped'] == 2
    assert result['use_llm'] is False

    refreshed = client.get(f'/v1/bid-versions/{bid["id"]}').json()
    refreshed_technical = next(item for item in refreshed['sections'] if item['id'] == technical['id'])
    assert refreshed_technical['body_markdown'] == '人工编写的技术方案正文，不得被默认覆盖。'
    refreshed_commercial = next(item for item in refreshed['sections'] if item['id'] == commercial['id'])
    assert refreshed_commercial['body_markdown'] == _HUMAN_BODY
    refreshed_cover = next(item for item in refreshed['sections'] if item['id'] == cover['id'])
    assert '【待补充】' in refreshed_cover['body_markdown']

    generated_history = client.get(
        f'/v1/bid-sections/{cover["id"]}/versions',
    ).json()['versions']
    assert len(generated_history) == 1
    assert generated_history[0]['change_source'] == 'rule_generate'
    assert generated_history[0]['job_id'] == job['id']
    assert generated_history[0]['is_current'] is True

    progress_messages = [
        event['payload'].get('message')
        for event in jobs.events(job['id'], USER, after=0)
        if event['event_type'] == 'progress' and event['payload'].get('message')
    ]
    assert any('正在生成' in (message or '') for message in progress_messages)

    stage = next(
        item for item in client.get(f'/v1/projects/{bid["project_id"]}/stages').json()['stages']
        if item['stage'] == 'generate'
    )
    # cover and qualification still contain 【待补充】 placeholders from rule
    # generation, so the generation gate must NOT be marked passed yet.
    assert stage['passed'] is False

    # Saving a placeholder body with mark_generate_gate=True also keeps gate closed.
    placeholder_save = client.patch(
        f'/v1/bid-sections/{cover["id"]}',
        json={'body_markdown': '【待补充】请补充完整方案', 'mark_generate_gate': True},
    )
    assert placeholder_save.status_code == 200

    # Once every section is filled with substantive body without placeholders,
    # explicit gate confirmation marks generate passed.
    for section in refreshed['sections']:
        saved_ok = client.patch(
            f'/v1/bid-sections/{section["id"]}',
            json={
                'body_markdown': '本章正式响应方案：提供完整的实施组织、进度计划、质量保障与售后服务承诺。',
                'mark_generate_gate': True,
            },
        )
        assert saved_ok.status_code == 200, saved_ok.text
    stage_after = next(
        item for item in client.get(f'/v1/projects/{bid["project_id"]}/stages').json()['stages']
        if item['stage'] == 'generate'
    )
    assert stage_after['passed'] is True


def test_batch_generation_isolates_chapter_failure(client, monkeypatch):
    _project_id, _version_id, bid = _seed(client)
    qualification = _section(bid, 'qualification')
    cover = _section(bid, 'cover')

    created = _start_batch(
        client,
        bid['id'],
        body={'section_ids': [cover['id'], qualification['id']]},
    )
    assert created.status_code == 202, created.text
    job = created.json()['job']
    assert [item['section_id'] for item in job['options']['targets']] == [cover['id'], qualification['id']]

    original = evidence_section.generate_from_evidence

    def flaky(section_id, user, **kwargs):
        if section_id == cover['id']:
            raise ValueError('模型成章失败：模拟单章异常')
        return original(section_id, user, **kwargs)

    monkeypatch.setattr(evidence_section, 'generate_from_evidence', flaky)
    result = _run_job(job['id'])
    assert result['summary'] == {
        'planned': 2, 'total': 2, 'generated': 1, 'skipped': 0, 'failed': 1,
    }
    assert result['failed'][0]['section_id'] == cover['id']
    assert '模拟单章异常' in result['failed'][0]['error']
    assert result['generated'][0]['section_id'] == qualification['id']
    assert result['generate_gate_passed'] is False
    assert result['partial_failure'] is True
    stage_on_failure = next(
        item for item in client.get(f'/v1/projects/{bid["project_id"]}/stages').json()['stages']
        if item['stage'] == 'generate'
    )
    assert stage_on_failure['passed'] is False

    refreshed = client.get(f'/v1/bid-versions/{bid["id"]}').json()
    cover_section = next(item for item in refreshed['sections'] if item['id'] == cover['id'])
    qualification_section = next(
        item for item in refreshed['sections'] if item['id'] == qualification['id']
    )
    assert cover_section['body_markdown'] == ''
    assert '【待补充】' in qualification_section['body_markdown']

    # A follow-up batch naturally picks up only the still-empty failed chapter.
    follow = _start_batch(client, bid['id'], key=uuid4().hex)
    assert follow.status_code == 202, follow.text
    follow_targets = [
        item['section_id'] for item in follow.json()['job']['options']['targets']
    ]
    assert cover['id'] in follow_targets
    assert qualification['id'] not in follow_targets


def test_batch_generation_overwrite_and_llm_validation(client, monkeypatch):
    _project_id, _version_id, bid = _seed(client)
    for item in bid['sections']:
        saved = client.patch(
            f'/v1/bid-sections/{item["id"]}',
            json={'body_markdown': f'人工正文：{item["title"]}'},
        )
        assert saved.status_code == 200, saved.text

    blocked = _start_batch(client, bid['id'])
    assert blocked.status_code == 400
    assert '没有可生成' in blocked.json()['detail']

    no_key = _start_batch(
        client,
        bid['id'],
        body={'scope': 'all', 'overwrite': True, 'use_llm': True},
    )
    assert no_key.status_code == 400
    assert 'LLM_API_KEY' in no_key.json()['detail']

    bad_section = _start_batch(
        client,
        bid['id'],
        body={'scope': 'all', 'overwrite': True, 'section_ids': ['sec_missing']},
    )
    assert bad_section.status_code == 400
    assert '不属于当前标书版本' in bad_section.json()['detail']

    monkeypatch.setenv('LLM_API_KEY', 'test-key-only')
    monkeypatch.setattr(
        evidence_section,
        'draft_section_with_llm',
        lambda title, evidence, llm: f'## {title}\n\n模型改写正文。【待补充】',
    )
    monkeypatch.setattr(
        evidence_section,
        'compose_section_body',
        lambda title, evidence, use_llm=False: (
            f'## {title}\n\n模型改写正文：use_llm={use_llm}。【待补充】'
        ),
    )
    chosen = _section(bid, 'technical')
    created = _start_batch(
        client,
        bid['id'],
        body={
            'scope': 'all', 'overwrite': True, 'use_llm': True,
            'section_ids': [chosen['id']],
        },
    )
    assert created.status_code == 202, created.text
    job = created.json()['job']
    assert job['options']['targets'][0]['overwrite'] is True
    result = _run_job(job['id'])
    assert result['summary']['generated'] == 1
    assert result['use_llm'] is True

    refreshed = client.get(f'/v1/bid-versions/{bid["id"]}').json()
    section = next(item for item in refreshed['sections'] if item['id'] == chosen['id'])
    assert '模型改写正文：use_llm=True' in section['body_markdown']
    versions = client.get(f'/v1/bid-sections/{chosen["id"]}/versions').json()['versions']
    assert versions[0]['change_source'] == 'llm_generate'
    assert versions[1]['change_source'] == 'manual'
    assert versions[0]['job_id'] == job['id']


def test_batch_generation_cancel_between_chapters(client, monkeypatch):
    _project_id, _version_id, bid = _seed(client)
    qualification = _section(bid, 'qualification')
    cover = _section(bid, 'cover')
    created = _start_batch(
        client,
        bid['id'],
        body={'section_ids': [cover['id'], qualification['id']]},
    )
    assert created.status_code == 202, created.text
    job = created.json()['job']
    original = evidence_section.generate_from_evidence
    calls = []

    def cancel_after_first(section_id, user, **kwargs):
        calls.append(section_id)
        result = original(section_id, user, **kwargs)
        jobs.cancel_job(job['id'], USER)
        return result

    monkeypatch.setattr(evidence_section, 'generate_from_evidence', cancel_after_first)
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None
    assert section_jobs.execute_job(job['id'], claimed['lease_token']) is False
    assert calls == [cover['id']]
    assert jobs.get_job(job['id'], USER)['status'] == 'cancelling'

    # The worker supervisor reaps an exited attempt through the same fail path.
    jobs.fail(job['id'], claimed['lease_token'], 'cancelled', '章节生成已取消', True)
    assert jobs.get_job(job['id'], USER)['status'] == 'cancelled'
    refreshed = client.get(f'/v1/bid-versions/{bid["id"]}').json()
    qualification_section = next(
        item for item in refreshed['sections'] if item['id'] == qualification['id']
    )
    assert qualification_section['body_markdown'] == ''


def test_worker_run_attempt_dispatches_section_generation(monkeypatch):
    from bid_agent import worker

    calls = []

    class NoopThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            pass

    monkeypatch.setattr(worker.threading, 'Thread', NoopThread)
    monkeypatch.setattr(
        worker.jobs,
        'owned_job',
        lambda job_id, token: {'id': job_id, 'kind': 'section_generation', 'status': 'running'},
    )
    monkeypatch.setattr(
        section_jobs,
        'execute_job',
        lambda job_id, lease_token: calls.append((job_id, lease_token)) or True,
    )
    worker.run_attempt('job_section', 'lease_section')
    assert calls == [('job_section', 'lease_section')]


def test_sqlite_v10_migration_is_idempotent_and_backfills_history(tmp_path, monkeypatch):
    import sqlite3

    from bid_agent.infrastructure import db_connection
    from bid_agent.infrastructure.database import init_database
    from bid_agent.repositories.platform import init_platform_schema

    # This case targets a local SQLite file even when the suite runs against PostgreSQL.
    monkeypatch.setattr(db_connection, 'DATABASE_URL', '')
    path = tmp_path / 'v10.db'
    init_database(path)
    init_platform_schema(path)
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT MAX(version) FROM platform_migrations').fetchone()[0] == 16
        conn.execute("INSERT INTO users VALUES('local','__local__','disabled',1,'2026-12-16')")
        conn.execute(
            "INSERT INTO projects(id,project_name,created_at,updated_at) VALUES('prj','旧项目','2026-12-16','2026-12-16')"
        )
        conn.execute(
            "INSERT INTO bid_versions(id,project_id,title,outline_markdown,outline_json,score_coverage_json,created_by,created_at)"
            " VALUES('bid','prj','目录','','{}','{}','local','2026-12-16')"
        )
        conn.execute(
            "INSERT INTO bid_sections(id,bid_version_id,section_key,title,level,sort_order,body_markdown,updated_at,updated_by)"
            " VALUES('sec','bid','technical','技术响应',1,0,'旧库已有正文', '2026-12-16','local')"
        )
    init_platform_schema(path)
    init_platform_schema(path)
    with sqlite3.connect(path) as conn:
        versions = conn.execute(
            'SELECT version,change_source,body_markdown,created_by FROM bid_section_versions WHERE section_id=?',
            ('sec',),
        ).fetchall()
        assert versions == [(1, 'migration_backfill', '旧库已有正文', 'local')]
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO bid_section_versions(id,section_id,bid_version_id,version,title,body_markdown,change_source,created_at)"
                " VALUES('ssv_bad','sec','bid',2,'标题','正文','unknown','2026-12-16')"
            )


def test_postgres_alembic_heads_match_schema_revision():
    import importlib.util
    from pathlib import Path

    from bid_agent.infrastructure import db_connection

    versions_dir = Path(__file__).resolve().parents[1] / 'deploy' / 'postgres' / 'versions'
    revisions = {}
    for path in sorted(versions_dir.glob('b08_*.py')):
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        revisions[module.revision] = module.down_revision
    heads = set(revisions) - set(revisions.values())
    assert heads == {db_connection.SCHEMA_REVISION}
    assert revisions['b08_0002'] == 'b08_0001'
    assert revisions['b08_0003'] == 'b08_0002'
    assert revisions['b08_0004'] == 'b08_0003'
    assert revisions['b08_0005'] == 'b08_0004'
    assert revisions['b08_0006'] == 'b08_0005'
    assert revisions['b08_0007'] == 'b08_0006'
    assert revisions['b08_0008'] == 'b08_0007'


def test_get_section_state_reads_body_and_version_in_one_statement(client, monkeypatch):
    from contextlib import contextmanager

    from bid_agent.infrastructure import db_connection

    _project_id, _version_id, bid = _seed(client)
    cover = _section(bid, 'cover')
    saved = client.patch(
        f'/v1/bid-sections/{cover["id"]}',
        json={'body_markdown': '第一版人工正文。'},
    )
    assert saved.status_code == 200, saved.text

    def fail_version_lookup(*_args, **_kwargs):
        raise AssertionError('get_section_state must not issue a separate version query')

    monkeypatch.setattr(bids, '_section_version_number', fail_version_lookup)
    statements: list[str] = []
    if not db_connection.is_postgres():
        original_transaction = bids.transaction

        @contextmanager
        def traced_transaction(*args, **kwargs):
            with original_transaction(*args, **kwargs) as conn:
                conn.set_trace_callback(statements.append)
                yield conn

        monkeypatch.setattr(bids, 'transaction', traced_transaction)

    section, version = bids.get_section_state(cover['id'], USER)
    assert section['body_markdown'] == '第一版人工正文。'
    assert version == 1
    if not db_connection.is_postgres():
        snapshot_queries = [
            statement for statement in statements
            if 'bid_sections' in statement and 'bid_section_versions' in statement
        ]
        assert len(snapshot_queries) == 1
        assert not [
            statement for statement in statements
            if statement.lstrip().upper().startswith('SELECT COALESCE(MAX(VERSION),0)')
        ]


def test_batch_generation_does_not_overwrite_manual_save_during_generation(client, monkeypatch):
    _project_id, _version_id, bid = _seed(client)
    cover = _section(bid, 'cover')
    created = _start_batch(client, bid['id'], body={'section_ids': [cover['id']]})
    assert created.status_code == 202, created.text
    job = created.json()['job']

    original_collect = evidence_section.collect_evidence

    def collect_with_manual_edit(project_id, user, *, bid, section):
        if section['id'] == cover['id']:
            # Simulate a human saving the chapter while the model is generating.
            saved = bid_sections.save_section(
                cover['id'], user, body_markdown='人工在模型生成期间保存的正文。',
            )
            assert saved['version'] == 1
        return original_collect(project_id, user, bid=bid, section=section)

    monkeypatch.setattr(evidence_section, 'collect_evidence', collect_with_manual_edit)
    result = _run_job(job['id'])
    assert result['summary'] == {'planned': 1, 'total': 1, 'generated': 0, 'skipped': 1, 'failed': 0}
    assert result['skipped'][0]['reason'] == 'section_changed'

    refreshed = client.get(f'/v1/bid-sections/{cover["id"]}').json()
    assert refreshed['body_markdown'] == '人工在模型生成期间保存的正文。'
    versions = client.get(f'/v1/bid-sections/{cover["id"]}/versions').json()['versions']
    assert len(versions) == 1
    assert versions[0]['change_source'] == 'manual'


def test_batch_overwrite_protects_manual_edit_after_queue(client):
    _project_id, _version_id, bid = _seed(client)
    cover = _section(bid, 'cover')
    created = _start_batch(
        client,
        bid['id'],
        body={'scope': 'all', 'overwrite': True, 'section_ids': [cover['id']]},
    )
    assert created.status_code == 202, created.text
    job = created.json()['job']
    target = job['options']['targets'][0]
    assert target['planned_version'] == 0

    saved = client.patch(
        f'/v1/bid-sections/{cover["id"]}',
        json={'body_markdown': '任务排队期间人工保存的正文。'},
    )
    assert saved.status_code == 200, saved.text

    result = _run_job(job['id'])
    assert result['summary'] == {'planned': 1, 'total': 1, 'generated': 0, 'skipped': 1, 'failed': 0}
    assert result['skipped'][0]['reason'] == 'section_changed'
    refreshed = client.get(f'/v1/bid-sections/{cover["id"]}').json()
    assert refreshed['body_markdown'] == '任务排队期间人工保存的正文。'


def test_batch_overwrite_allows_planned_human_finalized_but_blocks_new_ones(client, monkeypatch):
    _project_id, _version_id, bid = _seed(client)
    commercial = _section(bid, 'commercial')
    cover = _section(bid, 'cover')
    _save_section_body(client, commercial['id'])
    _save_section_body(client, cover['id'], '我方质量管理体系认证证书真实有效并已随附在册，投标文件已由业务负责人审核确认。')
    rebuild = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuild.status_code == 200, rebuild.text
    non_star_rows = [
        row for row in rebuild.json()['rows']
        if not str(row.get('requirement_title') or '').startswith('★')
        and row.get('requirement_category') != 'technical'
    ]
    assert len(non_star_rows) >= 2
    row_a, row_b = non_star_rows[:2]

    responded = client.patch(
        f'/v1/requirement-responses/{row_a["id"]}',
        json={
            'response_status': 'responded',
            'section_id': commercial['id'],
            'response_summary': '排队前已响应',
        },
    )
    assert responded.status_code == 200, responded.text

    created = _start_batch(
        client,
        bid['id'],
        body={
            'scope': 'all',
            'overwrite': True,
            'section_ids': [commercial['id'], cover['id']],
        },
    )
    assert created.status_code == 202, created.text
    job = created.json()['job']
    targets = {item['section_id']: item for item in job['options']['targets']}
    assert targets[commercial['id']]['human_finalized_at_plan'] is True
    assert targets[commercial['id']]['allowed_human_finalized_ids'] == [row_a['id']]
    assert targets[cover['id']]['human_finalized_at_plan'] is False
    assert targets[cover['id']]['allowed_human_finalized_ids'] == []

    original_collect = evidence_section.collect_evidence

    def collect_then_human_finalize(project_id, user, *, bid, section):
        if section['id'] == cover['id']:
            updated = responses.update_response(
                row_b['id'], user, response_status='responded', section_id=cover['id'],
            )
            assert updated['response_status'] == 'responded'
        return original_collect(project_id, user, bid=bid, section=section)

    monkeypatch.setattr(evidence_section, 'collect_evidence', collect_then_human_finalize)
    result = _run_job(job['id'])
    assert result['summary'] == {'planned': 2, 'total': 2, 'generated': 1, 'skipped': 1, 'failed': 0}
    assert result['generated'][0]['section_id'] == commercial['id']
    assert result['skipped'][0]['section_id'] == cover['id']
    assert result['skipped'][0]['reason'] == 'human_finalized'

    refreshed = client.get(f'/v1/bid-versions/{bid["id"]}').json()
    commercial_body = next(
        item for item in refreshed['sections'] if item['id'] == commercial['id']
    )['body_markdown']
    cover_body = next(
        item for item in refreshed['sections'] if item['id'] == cover['id']
    )['body_markdown']
    assert commercial_body.strip()
    assert cover_body == '我方质量管理体系认证证书真实有效并已随附在册，投标文件已由业务负责人审核确认。'


def test_batch_overwrite_invalidates_same_response_when_decision_changes(client):
    _project_id, _version_id, bid = _seed(client)
    commercial = _section(bid, 'commercial')
    _save_section_body(client, commercial['id'])
    rebuild = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuild.status_code == 200, rebuild.text
    row = rebuild.json()['rows'][0]

    responded = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={
            'response_status': 'responded',
            'section_id': commercial['id'],
            'response_summary': '排队前已响应',
        },
    )
    assert responded.status_code == 200, responded.text
    initial = responses.get_response(row['id'], USER)

    created = _start_batch(
        client,
        bid['id'],
        body={
            'scope': 'all',
            'overwrite': True,
            'section_ids': [commercial['id']],
        },
    )
    assert created.status_code == 202, created.text
    job = created.json()['job']
    target = job['options']['targets'][0]
    assert target['allowed_human_finalized_ids'] == [row['id']]
    assert target['allowed_human_finalized_snapshots'] == [{
        'id': row['id'],
        'response_status': 'responded',
        'updated_at': initial['updated_at'],
    }]

    # Same row id, but the human decision changes while the job is queued.
    changed = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'response_status': 'drafted'},
    )
    assert changed.status_code == 200, changed.text

    result = _run_job(job['id'])
    assert result['summary'] == {'planned': 1, 'total': 1, 'generated': 0, 'skipped': 1, 'failed': 0}
    assert result['skipped'][0]['reason'] == 'response_changed'
    refreshed = client.get(f'/v1/bid-sections/{commercial["id"]}').json()
    assert refreshed['body_markdown'] == _HUMAN_BODY


def test_batch_overwrite_rechecks_same_response_changed_during_generation(client, monkeypatch):
    _project_id, _version_id, bid = _seed(client)
    commercial = _section(bid, 'commercial')
    _save_section_body(client, commercial['id'])
    rebuild = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuild.status_code == 200, rebuild.text
    row = rebuild.json()['rows'][0]
    responded = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'response_status': 'responded', 'section_id': commercial['id']},
    )
    assert responded.status_code == 200, responded.text
    created = _start_batch(
        client,
        bid['id'],
        body={
            'scope': 'all',
            'overwrite': True,
            'section_ids': [commercial['id']],
        },
    )
    assert created.status_code == 202, created.text
    job = created.json()['job']

    original_collect = evidence_section.collect_evidence

    def collect_then_change_decision(project_id, user, *, bid, section):
        updated = responses.update_response(
            row['id'], user, response_status='drafted',
        )
        assert updated['response_status'] == 'drafted'
        return original_collect(project_id, user, bid=bid, section=section)

    monkeypatch.setattr(evidence_section, 'collect_evidence', collect_then_change_decision)
    result = _run_job(job['id'])
    assert result['summary'] == {'planned': 1, 'total': 1, 'generated': 0, 'skipped': 1, 'failed': 0}
    assert result['skipped'][0]['reason'] == 'response_changed'
    assert client.get(f'/v1/bid-sections/{commercial["id"]}').json()['body_markdown'] == _HUMAN_BODY


@pytest.mark.parametrize(
    'change',
    [
        {'response_status': 'missing_material'},
        {'response_status': 'mapped', 'clear_section': True},
    ],
)
def test_batch_overwrite_blocks_when_planned_response_leaves_terminal_scope(client, change):
    _project_id, _version_id, bid = _seed(client)
    commercial = _section(bid, 'commercial')
    _save_section_body(client, commercial['id'])
    rebuild = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuild.status_code == 200, rebuild.text
    row = rebuild.json()['rows'][0]
    responded = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'response_status': 'responded', 'section_id': commercial['id']},
    )
    assert responded.status_code == 200, responded.text
    initial = responses.get_response(row['id'], USER)

    created = _start_batch(
        client,
        bid['id'],
        body={
            'scope': 'all',
            'overwrite': True,
            'section_ids': [commercial['id']],
        },
    )
    assert created.status_code == 202, created.text
    job = created.json()['job']
    assert job['options']['targets'][0]['planned_response_snapshots'] == [{
        'id': row['id'],
        'response_status': 'responded',
        'updated_at': initial['updated_at'],
    }]

    changed = client.patch(f'/v1/requirement-responses/{row["id"]}', json=change)
    assert changed.status_code == 200, changed.text

    result = _run_job(job['id'])
    assert result['summary'] == {'planned': 1, 'total': 1, 'generated': 0, 'skipped': 1, 'failed': 0}
    expected_reason = 'response_unlinked' if change.get('clear_section') else 'response_changed'
    assert result['skipped'][0]['reason'] == expected_reason
    assert client.get(f'/v1/bid-sections/{commercial["id"]}').json()['body_markdown'] == _HUMAN_BODY


@pytest.mark.parametrize(
    'change',
    [
        {'response_status': 'missing_material'},
        {'response_status': 'mapped', 'clear_section': True},
    ],
)
def test_batch_overwrite_rechecks_response_leaving_terminal_during_generation(
    client, monkeypatch, change,
):
    _project_id, _version_id, bid = _seed(client)
    commercial = _section(bid, 'commercial')
    _save_section_body(client, commercial['id'])
    rebuild = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuild.status_code == 200, rebuild.text
    row = rebuild.json()['rows'][0]
    responded = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'response_status': 'responded', 'section_id': commercial['id']},
    )
    assert responded.status_code == 200, responded.text
    created = _start_batch(
        client,
        bid['id'],
        body={
            'scope': 'all',
            'overwrite': True,
            'section_ids': [commercial['id']],
        },
    )
    assert created.status_code == 202, created.text
    job = created.json()['job']

    original_collect = evidence_section.collect_evidence

    def collect_then_change_response(project_id, user, *, bid, section):
        updated = responses.update_response(row['id'], user, **change)
        assert updated is not None
        return original_collect(project_id, user, bid=bid, section=section)

    monkeypatch.setattr(evidence_section, 'collect_evidence', collect_then_change_response)
    result = _run_job(job['id'])
    assert result['summary'] == {'planned': 1, 'total': 1, 'generated': 0, 'skipped': 1, 'failed': 0}
    expected_reason = 'response_unlinked' if change.get('clear_section') else 'response_changed'
    assert result['skipped'][0]['reason'] == expected_reason
    assert client.get(f'/v1/bid-sections/{commercial["id"]}').json()['body_markdown'] == _HUMAN_BODY


def test_batch_overwrite_reports_new_linked_response_as_response_added(client):
    _project_id, _version_id, bid = _seed(client)
    commercial = _section(bid, 'commercial')
    rebuild = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuild.status_code == 200, rebuild.text
    rows = rebuild.json()['rows']
    row = next(item for item in rows if item['section_id'] != commercial['id'])
    assert responses.get_response(row['id'], USER)['section_id'] != commercial['id']
    created = _start_batch(
        client,
        bid['id'],
        body={
            'scope': 'all',
            'overwrite': True,
            'section_ids': [commercial['id']],
        },
    )
    assert created.status_code == 202, created.text
    job = created.json()['job']
    assert job['options']['targets'][0]['planned_response_snapshots'] == []
    linked = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'response_status': 'mapped', 'section_id': commercial['id']},
    )
    assert linked.status_code == 200, linked.text
    result = _run_job(job['id'])
    assert result['summary'] == {'planned': 1, 'total': 1, 'generated': 0, 'skipped': 1, 'failed': 0}
    assert result['skipped'][0]['reason'] == 'response_added'
    assert client.get(f'/v1/bid-sections/{commercial["id"]}').json()['body_markdown'] == ''


def test_batch_generation_queries_response_snapshots_per_section(client, monkeypatch):
    _project_id, _version_id, bid = _seed(client)
    commercial = _section(bid, 'commercial')
    cover = _section(bid, 'cover')
    created = _start_batch(
        client,
        bid['id'],
        body={
            'scope': 'all',
            'overwrite': True,
            'section_ids': [commercial['id'], cover['id']],
        },
    )
    assert created.status_code == 202, created.text
    job = created.json()['job']
    calls: list[str | None] = []
    section_calls: list[str] = []
    original = responses.list_response_snapshots
    original_section = responses.list_for_section

    def tracked(bid_version_id, user, *, section_id=None):
        calls.append(section_id)
        return original(bid_version_id, user, section_id=section_id)

    def tracked_section(bid_version_id, user, *, section_id, section_key=None, title=''):
        section_calls.append(section_id)
        return original_section(
            bid_version_id, user,
            section_id=section_id, section_key=section_key, title=title,
        )

    def fail_full_matrix(*_args, **_kwargs):
        raise AssertionError('collect_evidence must not query the full response matrix')

    monkeypatch.setattr(responses, 'list_response_snapshots', tracked)
    monkeypatch.setattr(responses, 'list_for_section', tracked_section)
    monkeypatch.setattr(responses, 'list_for_bid', fail_full_matrix)
    result = _run_job(job['id'])
    assert result['summary'] == {'planned': 2, 'total': 2, 'generated': 2, 'skipped': 0, 'failed': 0}
    assert None not in calls
    assert set(calls) == {commercial['id'], cover['id']}
    assert set(section_calls) == {commercial['id'], cover['id']}


def test_generate_from_evidence_conflicts_when_manual_edit_lands(client, monkeypatch):
    _project_id, _version_id, bid = _seed(client)
    cover = _section(bid, 'cover')
    original_collect = evidence_section.collect_evidence

    def collect_with_manual_edit(project_id, user, *, bid, section):
        bid_sections.save_section(section['id'], user, body_markdown='人工先保存的正文。')
        return original_collect(project_id, user, bid=bid, section=section)

    monkeypatch.setattr(evidence_section, 'collect_evidence', collect_with_manual_edit)
    response = client.post(
        f'/v1/bid-sections/{cover["id"]}/generate-from-evidence',
        json={'overwrite': True},
    )
    assert response.status_code == 409, response.text
    assert '被修改' in response.json()['detail']
    assert client.get(f'/v1/bid-sections/{cover["id"]}').json()['body_markdown'] == '人工先保存的正文。'


def test_batch_generation_rechecks_human_finalized_before_and_during_chapter(client, monkeypatch):
    _project_id, _version_id, bid = _seed(client)
    commercial = _section(bid, 'commercial')
    cover = _section(bid, 'cover')
    _save_section_body(client, commercial['id'])
    _save_section_body(client, cover['id'], '我方质量管理体系认证证书真实有效并已随附在册，投标文件已由业务负责人审核确认。')
    rebuild = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuild.status_code == 200, rebuild.text
    row = rebuild.json()['rows'][0]

    created = _start_batch(
        client, bid['id'],
        body={'scope': 'all', 'overwrite': True, 'section_ids': [commercial['id'], cover['id']]},
    )
    assert created.status_code == 202, created.text
    job = created.json()['job']
    assert [item['section_id'] for item in job['options']['targets']] == [
        commercial['id'], cover['id'],
    ]

    # Mark commercial responded while the job is still queued; execution must re-check.
    responded = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={
            'response_status': 'responded',
            'section_id': commercial['id'],
            'response_summary': '排队后人工已响应',
        },
    )
    assert responded.status_code == 200, responded.text

    original_collect = evidence_section.collect_evidence

    def collect_then_human_finalize(project_id, user, *, bid, section):
        if section['id'] == cover['id']:
            updated = responses.update_response(
                row['id'], USER, response_status='responded', section_id=cover['id'],
            )
            assert updated['response_status'] == 'responded'
        return original_collect(project_id, user, bid=bid, section=section)

    monkeypatch.setattr(evidence_section, 'collect_evidence', collect_then_human_finalize)
    result = _run_job(job['id'])
    assert result['summary'] == {'planned': 2, 'total': 2, 'generated': 0, 'skipped': 2, 'failed': 0}
    reasons = {item['section_id']: item['reason'] for item in result['skipped']}
    assert reasons == {
        commercial['id']: 'human_finalized',
        cover['id']: 'human_finalized',
    }
    refreshed = client.get(f'/v1/bid-versions/{bid["id"]}').json()
    assert next(
        item for item in refreshed['sections'] if item['id'] == commercial['id']
    )['body_markdown'] == _HUMAN_BODY
    assert next(
        item for item in refreshed['sections'] if item['id'] == cover['id']
    )['body_markdown'] == '我方质量管理体系认证证书真实有效并已随附在册，投标文件已由业务负责人审核确认。'


def test_batch_generation_idempotent_replay_after_completion(client):
    _project_id, _version_id, bid = _seed(client)
    key = uuid4().hex
    created = _start_batch(client, bid['id'], key=key)
    assert created.status_code == 202, created.text
    job = created.json()['job']
    result = _run_job(job['id'])
    assert result['summary']['failed'] == 0
    assert result['summary']['generated'] == job['options']['planned_count']

    # Replaying the same key after completion returns the original job instead of 400.
    replay = _start_batch(client, bid['id'], key=key)
    assert replay.status_code == 202, replay.text
    replayed = replay.json()['job']
    assert replayed['id'] == job['id']
    assert replayed['status'] == 'succeeded'
    assert replayed['options']['targets'] == job['options']['targets']

    conflict = _start_batch(
        client, bid['id'], key=key, body={'scope': 'all', 'overwrite': True},
    )
    assert conflict.status_code == 409, conflict.text
    assert '幂等键' in conflict.json()['detail']

    fresh = _start_batch(client, bid['id'], key=uuid4().hex)
    assert fresh.status_code == 400
    assert '没有可生成' in fresh.json()['detail']


def test_section_generation_recovers_after_worker_loss_without_duplicate_writes(client):
    _project_id, _version_id, bid = _seed(client)
    cover = _section(bid, 'cover')
    qualification = _section(bid, 'qualification')
    created = _start_batch(
        client, bid['id'], body={'section_ids': [cover['id'], qualification['id']]},
    )
    assert created.status_code == 202, created.text
    job = created.json()['job']
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None
    # First attempt finishes the first chapter, then the worker disappears.
    first = evidence_section.generate_from_evidence(
        cover['id'], USER, mark_generate_gate=False, job_id=job['id'],
    )
    assert first['version'] == 1
    with transaction(immediate=True) as conn:
        conn.execute('UPDATE jobs SET lease_expires_at=0 WHERE id=?', (job['id'],))
    assert jobs.recover_stale_jobs() >= 1
    assert jobs.get_job(job['id'], USER)['status'] == 'queued'

    result = _run_job(job['id'])
    assert result['summary'] == {
        'planned': 2, 'total': 2, 'generated': 1, 'skipped': 1, 'failed': 0,
    }
    assert result['generated'][0]['section_id'] == qualification['id']
    assert result['skipped'][0] == {
        'section_id': cover['id'],
        'title': cover['title'],
        'reason': 'has_body_changed',
    }
    versions = client.get(f'/v1/bid-sections/{cover["id"]}/versions').json()['versions']
    assert len(versions) == 1
    assert '【待补充】' in client.get(
        f'/v1/bid-sections/{qualification["id"]}'
    ).json()['body_markdown']


def _one_shot_evidence_hook(monkeypatch, section_id, hook):
    original_collect = evidence_section.collect_evidence
    fired = {'done': False}

    def collect(project_id, user, *, bid, section):
        if section['id'] == section_id and not fired['done']:
            fired['done'] = True
            hook()
        return original_collect(project_id, user, bid=bid, section=section)

    monkeypatch.setattr(evidence_section, 'collect_evidence', collect)
    return fired


def test_cancelled_job_cannot_write_section_after_generation(client, monkeypatch):
    _project_id, _version_id, bid = _seed(client)
    cover = _section(bid, 'cover')
    created = _start_batch(client, bid['id'], body={'section_ids': [cover['id']]})
    assert created.status_code == 202, created.text
    job = created.json()['job']
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None

    def cancel_during_generation():
        jobs.cancel_job(job['id'], USER)

    fired = _one_shot_evidence_hook(monkeypatch, cover['id'], cancel_during_generation)
    assert section_jobs.execute_job(job['id'], claimed['lease_token']) is False
    assert fired['done'] is True
    assert jobs.get_job(job['id'], USER)['status'] == 'cancelling'
    section = client.get(f'/v1/bid-sections/{cover["id"]}').json()
    assert section['body_markdown'] == ''
    assert client.get(f'/v1/bid-sections/{cover["id"]}/versions').json()['versions'] == []


def test_expired_lease_job_cannot_write_section_after_recovery(client, monkeypatch):
    _project_id, _version_id, bid = _seed(client)
    cover = _section(bid, 'cover')
    created = _start_batch(client, bid['id'], body={'section_ids': [cover['id']]})
    assert created.status_code == 202, created.text
    job = created.json()['job']
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None

    def expire_and_recover():
        with transaction(immediate=True) as conn:
            conn.execute('UPDATE jobs SET lease_expires_at=0 WHERE id=?', (job['id'],))
        assert jobs.recover_stale_jobs() >= 1

    fired = _one_shot_evidence_hook(monkeypatch, cover['id'], expire_and_recover)
    assert section_jobs.execute_job(job['id'], claimed['lease_token']) is False
    assert fired['done'] is True
    assert jobs.get_job(job['id'], USER)['status'] == 'queued'
    section = client.get(f'/v1/bid-sections/{cover["id"]}').json()
    assert section['body_markdown'] == ''
    assert client.get(f'/v1/bid-sections/{cover["id"]}/versions').json()['versions'] == []


def test_stale_worker_cannot_write_section_after_job_reclaimed(client, monkeypatch):
    _project_id, _version_id, bid = _seed(client)
    cover = _section(bid, 'cover')
    created = _start_batch(client, bid['id'], body={'section_ids': [cover['id']]})
    assert created.status_code == 202, created.text
    job = created.json()['job']
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None
    reclaimed = {'token': None}

    def expire_recover_and_reclaim():
        with transaction(immediate=True) as conn:
            conn.execute('UPDATE jobs SET lease_expires_at=0 WHERE id=?', (job['id'],))
        assert jobs.recover_stale_jobs() >= 1
        fresh = jobs.claim_job(job['id'])
        assert fresh is not None
        assert fresh['lease_token'] != claimed['lease_token']
        reclaimed['token'] = fresh['lease_token']

    fired = _one_shot_evidence_hook(monkeypatch, cover['id'], expire_recover_and_reclaim)
    # 旧 Worker 返回生成结果：租约持有者已变化，必须拒绝写入。
    assert section_jobs.execute_job(job['id'], claimed['lease_token']) is False
    assert fired['done'] is True
    assert reclaimed['token']
    assert jobs.owned_job(job['id'], reclaimed['token']) is not None
    assert client.get(f'/v1/bid-sections/{cover["id"]}').json()['body_markdown'] == ''
    assert client.get(f'/v1/bid-sections/{cover["id"]}/versions').json()['versions'] == []

    # 新租约持有者仍可正常完成该章节。
    assert section_jobs.execute_job(job['id'], reclaimed['token']) is True
    section = client.get(f'/v1/bid-sections/{cover["id"]}').json()
    assert '【待补充】' in section['body_markdown']
    versions = client.get(f'/v1/bid-sections/{cover["id"]}/versions').json()['versions']
    assert len(versions) == 1
    assert versions[0]['job_id'] == job['id']


def test_row_matches_section_priority_and_title_ambiguity():
    legacy = {'section_id': None, 'section_key': None, 'section_title': '技术方案'}
    assert responses.row_matches_section(
        legacy, section_id='s1', section_key='technical', title='技术方案', title_ambiguous=False,
    )
    assert not responses.row_matches_section(
        legacy, section_id='s1', section_key='technical', title='技术方案', title_ambiguous=True,
    )
    assert not responses.row_matches_section(
        legacy, section_id='s1', section_key='technical', title='售后技术方案', title_ambiguous=False,
    )
    # 已显式绑定其他章节的行只能按 section_id 精确匹配，相似标题不得命中。
    bound_other = {'section_id': 's2', 'section_key': 'after_sales', 'section_title': '售后技术方案'}
    assert not responses.row_matches_section(
        bound_other, section_id='s1', section_key='technical', title='技术方案', title_ambiguous=False,
    )
    assert responses.row_matches_section(
        bound_other, section_id='s2', section_key='technical', title='技术方案', title_ambiguous=True,
    )


def test_similar_section_titles_do_not_leak_bound_requirements(client):
    project_id, _version_id, bid = _seed(client)
    technical = _section(bid, 'technical')
    other_title = f'售后{technical["title"]}'
    with transaction(immediate=True) as conn:
        conn.execute(
            '''INSERT INTO bid_sections(
                   id,bid_version_id,section_key,title,level,sort_order,
                   body_markdown,updated_at,updated_by
               ) VALUES(?,?,?,?,?,?,?,?,?)''',
            (
                'sec_after_sales', bid['id'], 'after_sales', other_title,
                1, 99, '', now(), 'local',
            ),
        )
    rebuilt = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    row = next(
        item for item in rebuilt.json()['rows'] if item['requirement_category'] == 'technical'
    )
    moved = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': 'sec_after_sales'},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()['row']['section_id'] == 'sec_after_sales'

    refreshed = client.get(f'/v1/bid-versions/{bid["id"]}').json()
    tech_section = next(item for item in refreshed['sections'] if item['id'] == technical['id'])
    other_section = next(item for item in refreshed['sections'] if item['id'] == 'sec_after_sales')

    first_evidence = evidence_section.collect_evidence(
        project_id, USER, bid=refreshed, section=tech_section,
    )
    assert not any(
        item['id'] == row['requirement_item_id'] for item in first_evidence['items']
    )
    second_evidence = evidence_section.collect_evidence(
        project_id, USER, bid=refreshed, section=other_section,
    )
    assert any(item['id'] == row['requirement_item_id'] for item in second_evidence['items'])

    first_rows = responses.list_for_section(
        bid['id'], USER,
        section_id=technical['id'],
        section_key=technical['section_key'],
        title=technical['title'],
    )
    assert all(item['requirement_item_id'] != row['requirement_item_id'] for item in first_rows)
    second_rows = responses.list_for_section(
        bid['id'], USER,
        section_id='sec_after_sales', section_key='after_sales', title=other_title,
    )
    assert any(item['requirement_item_id'] == row['requirement_item_id'] for item in second_rows)


def test_export_uses_current_section_body_not_history(client):
    project_id, version_id, bid = _seed(client)
    technical = _section(bid, 'technical')
    first = client.patch(
        f'/v1/bid-sections/{technical["id"]}',
        json={'body_markdown': '历史快照正文：【旧稿不应导出】我方承诺故障响应时间不超过2小时。', 'mark_generate_gate': True},
    ).json()
    second = client.patch(
        f'/v1/bid-sections/{technical["id"]}',
        json={'body_markdown': '当前正文：【最新稿应导出】我方承诺故障响应时间不超过2小时。', 'mark_generate_gate': True},
    ).json()
    assert first['version'] == 1 and second['version'] == 2

    _approve_review_and_pass_check(client, project_id, bid['id'], version_id)
    exported = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid['id']},
    )
    assert exported.status_code == 202, exported.text
    from bid_agent.services.export_jobs import execute_job

    job = exported.json()['job']
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None
    assert execute_job(job['id'], claimed['lease_token'])
    result = jobs.get_result(job['id'], USER)
    artifact = result['artifact']
    path = object_store.path(artifact['object_key'])
    exported_doc = Document(str(path))
    text = '\n'.join(paragraph.text for paragraph in exported_doc.paragraphs)
    assert '最新稿应导出' in text
    assert '旧稿不应导出' not in text

def test_batch_overwrite_empty_llm_output_keeps_existing_body(client, monkeypatch):
    _project_id, _version_id, bid = _seed(client)
    chosen = _section(bid, 'technical')
    original_body = '## 技术方案\n\n已有正文：提供 7×24 运维值班。'
    saved = client.patch(
        f'/v1/bid-sections/{chosen["id"]}',
        json={'body_markdown': original_body},
    )
    assert saved.status_code == 200, saved.text
    versions_before = client.get(
        f'/v1/bid-sections/{chosen["id"]}/versions',
    ).json()['versions']

    monkeypatch.setenv('LLM_API_KEY', 'test-key-only')
    from bid_agent.services import requirement_llm_refine

    class EmptyLLM:
        def think(self, messages, **kwargs):
            return '   '

    monkeypatch.setattr(
        requirement_llm_refine,
        'build_requirement_llm',
        lambda **kwargs: EmptyLLM(),
    )
    created = _start_batch(
        client,
        bid['id'],
        body={
            'scope': 'all', 'overwrite': True, 'use_llm': True,
            'section_ids': [chosen['id']],
        },
    )
    assert created.status_code == 202, created.text
    result = _run_job(created.json()['job']['id'])
    assert result['summary']['generated'] == 0
    assert result['summary']['failed'] == 1
    assert result['failed'][0]['section_id'] == chosen['id']
    assert '空内容或无效正文' in result['failed'][0]['error']

    refreshed = client.get(f'/v1/bid-versions/{bid["id"]}').json()
    section = next(item for item in refreshed['sections'] if item['id'] == chosen['id'])
    assert section['body_markdown'] == original_body
    versions_after = client.get(
        f'/v1/bid-sections/{chosen["id"]}/versions',
    ).json()['versions']
    assert versions_after == versions_before
