"""Asset attachment parsing, structured field confirmation, evidence indexing and generation."""
import io
from datetime import date, timedelta
from uuid import uuid4

import pytest
from docx import Document

from bid_agent.core.identity import Principal
from bid_agent.repositories import jobs, requirements as requirement_repo
from bid_agent.repositories.platform import ForbiddenError
from bid_agent.services import asset_parse_jobs

USER = Principal('local', '__local__', True)


def _project(client, title='资产解析样例项目'):
    return client.post('/v1/projects', json={'title': title}).json()


def _docx_bytes(lines):
    document = Document()
    for line in lines:
        document.add_paragraph(line)
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


def _upload_asset_version(client, asset_id, lines, filename='certificate.docx'):
    uploaded = client.post(
        f'/v1/enterprise-assets/{asset_id}/versions',
        files={
            'file': (
                filename,
                _docx_bytes(lines),
                'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            ),
        },
        data={'notes': '资产解析样例'},
    )
    assert uploaded.status_code == 201, uploaded.text
    return uploaded.json()['version']


def _start_parse(client, project_id, asset_id, *, version_id=None, key=None):
    return client.post(
        f'/v1/projects/{project_id}/assets/{asset_id}/parse-jobs',
        headers={'Idempotency-Key': key or uuid4().hex},
        json={'version_id': version_id} if version_id else {},
    )


def _run_job(job_id):
    claimed = jobs.claim_job(job_id)
    assert claimed is not None
    assert asset_parse_jobs.execute_job(job_id, claimed['lease_token']) is True
    return jobs.get_result(job_id, USER)


def test_asset_parse_fields_index_and_generation_evidence(client):
    project = _project(client, '企业资产解析全链路样例')
    project_id = project['id']
    expires = (date.today() + timedelta(days=365)).isoformat()
    asset_resp = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': 'ISO 9001 质量管理体系认证证书（解析样例）',
            'subject_name': '示例科技有限公司',
            'status': 'active',
            'expires_on': expires,
            'tags': ['ISO9001', '质量管理体系'],
        },
    )
    assert asset_resp.status_code == 201, asset_resp.text
    asset = asset_resp.json()
    version = _upload_asset_version(
        client,
        asset['id'],
        [
            '质量管理体系认证证书',
            '证书编号：CN-ASSET-2026-0088',
            '持证单位：示例科技有限公司',
            '颁发机构：中国质量认证中心',
            '发证日期：2025年3月1日',
            '有效期至：2028-12-31',
            '认证范围：政务云运维服务质量管理体系。',
        ],
    )
    link = client.post(f'/v1/projects/{project_id}/assets/{asset["id"]}/link')
    assert link.status_code == 200, link.text

    key = uuid4().hex
    started = _start_parse(client, project_id, asset['id'], version_id=version['id'], key=key)
    assert started.status_code == 202, started.text
    job = started.json()['job']
    assert job['kind'] == 'asset_parse'
    assert job['document_version_id'] is None
    assert job['asset_version_id'] == version['id']
    assert job['options']['parse_method'] == 'auto'

    replay = _start_parse(client, project_id, asset['id'], version_id=version['id'], key=key)
    assert replay.status_code == 202, replay.text
    assert replay.json()['job']['id'] == job['id']
    conflict = _start_parse(client, project_id, asset['id'], version_id=version['id'])
    assert conflict.status_code == 409, conflict.text

    result = _run_job(job['id'])
    assert result['asset_id'] == asset['id']
    assert result['asset_version_id'] == version['id']
    assert result['field_count'] == 5
    assert result['chunk_count'] >= 1

    listed = client.get(f'/v1/enterprise-asset-versions/{version["id"]}/fields')
    assert listed.status_code == 200, listed.text
    fields = {item['field_key']: item for item in listed.json()['fields']}
    assert fields['certificate_no']['value'] == 'CN-ASSET-2026-0088'
    assert fields['holder']['value'] == '示例科技有限公司'
    assert fields['issuer']['value'] == '中国质量认证中心'
    assert fields['issued_on']['value'] == '2025-03-01'
    assert fields['expires_on']['value'] == '2028-12-31'
    assert fields['certificate_no']['status'] == 'suggested'
    assert fields['certificate_no']['source_refs'][0]['quote'] == '证书编号：CN-ASSET-2026-0088'
    assert 'page' in fields['certificate_no']['source_refs'][0]
    assert fields['certificate_no']['source_refs'][0]['block_id']

    # Unconfirmed fields do not silently overwrite asset master data.
    asset_after_parse = client.get(f'/v1/enterprise-assets/{asset["id"]}').json()
    assert asset_after_parse['certificate_no'] == ''
    assert asset_after_parse['latest_version']['parse_status'] == 'parsed'
    assert asset_after_parse['latest_version']['field_count'] == 5
    assert asset_after_parse['latest_version']['field_confirmed_count'] == 0

    # Human confirmation syncs master fields and turns the value into searchable evidence.
    for key_name in ('certificate_no', 'issuer', 'expires_on', 'holder'):
        field = fields[key_name]
        confirmed = client.patch(
            f'/v1/enterprise-asset-fields/{field["id"]}',
            json={'status': 'confirmed', 'value': field['value']},
        )
        assert confirmed.status_code == 200, confirmed.text
    asset_confirmed = client.get(f'/v1/enterprise-assets/{asset["id"]}').json()
    assert asset_confirmed['certificate_no'] == 'CN-ASSET-2026-0088'
    assert asset_confirmed['issuer'] == '中国质量认证中心'
    assert asset_confirmed['expires_on'] == '2028-12-31'
    assert asset_confirmed['subject_name'] == '示例科技有限公司'
    assert asset_confirmed['usable'] is True

    searched = client.post(
        f'/v1/projects/{project_id}/search',
        json={'query': 'CN-ASSET-2026-0088', 'limit': 5},
    )
    assert searched.status_code == 200, searched.text
    asset_hits = [
        hit for hit in searched.json()['hits']
        if hit.get('source_type') == 'enterprise_asset' and hit.get('source_id') == asset['id']
    ]
    assert asset_hits
    assert asset_hits[0]['asset_version_id'] == version['id']
    assert '政务云运维服务质量管理体系' in asset_hits[0]['text'] or 'CN-ASSET-2026-0088' in asset_hits[0]['text']

    # Another project that did not link the asset must not retrieve it.
    other_project = _project(client, '未关联资产的其他项目')
    other_search = client.post(
        f'/v1/projects/{other_project["id"]}/search',
        json={'query': 'CN-ASSET-2026-0088', 'limit': 5},
    )
    assert other_search.status_code == 200, other_search.text
    assert not any(
        hit.get('source_type') == 'enterprise_asset' and hit.get('source_id') == asset['id']
        for hit in other_search.json()['hits']
    )

    # Section generation receives the attachment quote and grounded field values.
    tender = Document()
    tender.add_paragraph('投标人须具备有效的质量管理体系认证证书（ISO 9001）。')
    stream = io.BytesIO()
    tender.save(stream)
    uploaded = client.post(
        f'/v1/projects/{project_id}/documents',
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
    version_id = uploaded.json()['version']['id']
    requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='asset-parse-test',
        user=USER,
        items=[{
            'category': 'qualification',
            'title': '质量管理体系认证',
            'raw_text': '投标人须具备有效的质量管理体系认证证书（ISO 9001）。',
            'normalized_value': '具备有效的 ISO 9001 质量管理体系认证证书',
            'confidence': 0.95,
            'review_status': 'confirmed',
            'source_refs': [{'quote': '投标人须具备有效的质量管理体系认证证书（ISO 9001）。', 'page': 1}],
        }],
    )
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    bid = outline.json()['bid_version']
    client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    qualification = next(item for item in bid['sections'] if item['section_key'] == 'qualification')
    generated = client.post(
        f'/v1/bid-sections/{qualification["id"]}/generate-from-evidence',
        json={'overwrite': True, 'mark_generate_gate': True},
    )
    assert generated.status_code == 200, generated.text
    evidence = generated.json()['evidence']
    assert generated.json()['evidence_summary']['asset_quote_count'] >= 1
    assert any(quote for item in evidence['assets'] for quote in (item.get('evidence_quotes') or []))
    body = generated.json()['section']['body_markdown']
    assert 'CN-ASSET-2026-0088' in body
    assert '证书编号：CN-ASSET-2026-0088' in body
    assert '证书编号：【待补充】' not in body
    assert '附件 v1' in body
    assert '认证范围：政务云运维服务质量管理体系' in body or '政务云运维服务质量管理体系' in body


def test_expired_asset_attachment_never_enters_evidence_or_confirmation(client):
    project = _project(client, '过期资产解析屏蔽样例')
    project_id = project['id']
    asset = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': '已过期安全生产许可证（解析样例）',
            'status': 'active',
            'expires_on': (date.today() - timedelta(days=1)).isoformat(),
        },
    ).json()
    assert asset['usable'] is False
    version = _upload_asset_version(
        client,
        asset['id'],
        ['安全生产许可证', '证书编号：EXPIRED-CERT-999', '有效期至：2024-12-31'],
    )
    client.post(f'/v1/projects/{project_id}/assets/{asset["id"]}/link')
    job = _start_parse(client, project_id, asset['id']).json()['job']
    result = _run_job(job['id'])
    assert result['field_count'] >= 1

    searched = client.post(
        f'/v1/projects/{project_id}/search',
        json={'query': 'EXPIRED-CERT-999', 'limit': 10},
    )
    assert searched.status_code == 200, searched.text
    hits = [
        hit for hit in searched.json()['hits']
        if hit.get('source_type') == 'enterprise_asset' and hit.get('source_id') == asset['id']
    ]
    assert hits == []

    usable = client.get(f'/v1/projects/{project_id}/assets?usable_only=true').json()['assets']
    assert not any(item['id'] == asset['id'] for item in usable)


def test_confirming_expired_field_marks_asset_expired_and_is_audited(client):
    project = _project(client, '字段确认过期联动样例')
    project_id = project['id']
    asset = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': '待核验到期日证书（解析样例）',
            'status': 'active',
            'expires_on': (date.today() + timedelta(days=180)).isoformat(),
        },
    ).json()
    version = _upload_asset_version(
        client,
        asset['id'],
        ['质量管理体系认证证书', '证书编号：CERT-EXPIRE-777', '有效期至：2024-06-30'],
    )
    client.post(f'/v1/projects/{project_id}/assets/{asset["id"]}/link')
    job = _start_parse(client, project_id, asset['id']).json()['job']
    _run_job(job['id'])
    fields = client.get(f'/v1/enterprise-asset-versions/{version["id"]}/fields').json()['fields']
    expires_field = next(item for item in fields if item['field_key'] == 'expires_on')
    confirmed = client.patch(
        f'/v1/enterprise-asset-fields/{expires_field["id"]}',
        json={'status': 'confirmed', 'value': '2024-06-30'},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()['field']['status'] == 'confirmed'
    assert confirmed.json()['asset']['expires_on'] == '2024-06-30'
    assert confirmed.json()['asset']['status'] == 'expired'
    assert confirmed.json()['asset']['usable'] is False

    # Human edits are preserved when the same immutable version is re-parsed.
    reparse = _start_parse(client, project_id, asset['id'], version_id=version['id']).json()['job']
    _run_job(reparse['id'])
    fields_after = client.get(f'/v1/enterprise-asset-versions/{version["id"]}/fields').json()['fields']
    expires_after = next(item for item in fields_after if item['field_key'] == 'expires_on')
    assert expires_after['status'] == 'confirmed'
    assert expires_after['value'] == '2024-06-30'


def test_unknown_expiry_cannot_reactivate_expired_asset(client):
    project = _project(client, '过期证书未知到期日校验样例')
    project_id = project['id']
    asset = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': '已过期证书（未知到期日样例）',
            'status': 'active',
            'expires_on': (date.today() + timedelta(days=180)).isoformat(),
        },
    ).json()
    version = _upload_asset_version(
        client,
        asset['id'],
        ['质量管理体系认证证书', '证书编号：CERT-UNKNOWN-888', '有效期至：2024-06-30'],
    )
    client.post(f'/v1/projects/{project_id}/assets/{asset["id"]}/link')
    job = _start_parse(client, project_id, asset['id']).json()['job']
    _run_job(job['id'])
    fields = client.get(f'/v1/enterprise-asset-versions/{version["id"]}/fields').json()['fields']
    expires_field = next(item for item in fields if item['field_key'] == 'expires_on')
    confirmed = client.patch(
        f'/v1/enterprise-asset-fields/{expires_field["id"]}',
        json={'status': 'confirmed', 'value': '2024-06-30'},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()['asset']['status'] == 'expired'
    assert confirmed.json()['asset']['usable'] is False

    # Confirming an unparseable expiry must be rejected instead of reactivating the asset.
    invalid = client.patch(
        f'/v1/enterprise-asset-fields/{expires_field["id"]}',
        json={'status': 'confirmed', 'value': '未知'},
    )
    assert invalid.status_code == 400, invalid.text
    assert 'YYYY-MM-DD' in invalid.json()['detail']
    still = client.get(f'/v1/enterprise-assets/{asset["id"]}').json()
    assert still['status'] == 'expired'
    assert still['usable'] is False
    assert still['expires_on'] == '2024-06-30'

    impossible = client.patch(
        f'/v1/enterprise-asset-fields/{expires_field["id"]}',
        json={'status': 'confirmed', 'value': '2024-02-30'},
    )
    assert impossible.status_code == 400, impossible.text

    # Clearing the expiry of an expired asset must be rejected instead of
    # dropping the only evidence that the certificate was already expired.
    cleared = client.patch(
        f'/v1/enterprise-assets/{asset["id"]}',
        json={'clear_expires_on': True},
    )
    assert cleared.status_code == 400, cleared.text
    assert '不能清除原有到期日期' in cleared.json()['detail']
    still_after_clear = client.get(f'/v1/enterprise-assets/{asset["id"]}').json()
    assert still_after_clear['expires_on'] == '2024-06-30'
    assert still_after_clear['status'] == 'expired'
    assert still_after_clear['usable'] is False

    # An explicit valid future date is allowed to reactivate the asset.
    fixed = client.patch(
        f'/v1/enterprise-asset-fields/{expires_field["id"]}',
        json={'status': 'confirmed', 'value': (date.today() + timedelta(days=365)).isoformat()},
    )
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()['asset']['status'] == 'active'
    assert fixed.json()['asset']['usable'] is True


def test_historical_attachment_field_cannot_override_current_master_data(client):
    project = _project(client, '历史附件字段隔离样例')
    project_id = project['id']
    asset = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': '双版本证书（历史字段样例）',
            'status': 'active',
            'expires_on': (date.today() + timedelta(days=180)).isoformat(),
        },
    ).json()
    v1 = _upload_asset_version(
        client, asset['id'],
        ['证书编号：CERT-V1', '有效期至：2024-06-30'], filename='v1.docx',
    )
    client.post(f'/v1/projects/{project_id}/assets/{asset["id"]}/link')
    job1 = _start_parse(client, project_id, asset['id'], version_id=v1['id']).json()['job']
    _run_job(job1['id'])
    fields_v1 = client.get(f'/v1/enterprise-asset-versions/{v1["id"]}/fields').json()['fields']
    expires_v1 = next(item for item in fields_v1 if item['field_key'] == 'expires_on')
    confirmed_v1 = client.patch(
        f'/v1/enterprise-asset-fields/{expires_v1["id"]}',
        json={'status': 'confirmed', 'value': '2024-06-30'},
    )
    assert confirmed_v1.status_code == 200, confirmed_v1.text
    assert confirmed_v1.json()['field']['is_current_version'] is True
    assert confirmed_v1.json()['field']['master_synced'] is True
    expired_asset = client.get(f'/v1/enterprise-assets/{asset["id"]}').json()
    assert expired_asset['expires_on'] == '2024-06-30'
    assert expired_asset['status'] == 'expired'
    assert expired_asset['usable'] is False
    source_v1 = expired_asset['metadata']['master_field_sources']['expires_on']
    assert source_v1['asset_version_id'] == v1['id']
    assert source_v1['field_id'] == expires_v1['id']

    # 上传 V2 新附件：明确要求重新审核，旧主数据不再视为已审核可用。
    uploaded_v2 = client.post(
        f'/v1/enterprise-assets/{asset["id"]}/versions',
        files={
            'file': (
                'v2.docx',
                _docx_bytes(['证书编号：CERT-V2', '有效期至：2035-12-31']),
                'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            ),
        },
        data={'notes': '新附件 v2'},
    )
    assert uploaded_v2.status_code == 201, uploaded_v2.text
    v2 = uploaded_v2.json()['version']
    assert uploaded_v2.json()['requires_review'] is True
    asset_after_v2 = client.get(f'/v1/enterprise-assets/{asset["id"]}').json()
    assert asset_after_v2['latest_version']['id'] == v2['id']
    assert asset_after_v2['review_status'] == 'pending_review'
    assert asset_after_v2['usable'] is False

    # 历史 V1 字段允许确认留痕，但不同步主数据、不恢复可用。
    old_edit = client.patch(
        f'/v1/enterprise-asset-fields/{expires_v1["id"]}',
        json={'status': 'confirmed', 'value': '2035-12-31'},
    )
    assert old_edit.status_code == 200, old_edit.text
    assert old_edit.json()['field']['status'] == 'confirmed'
    assert old_edit.json()['field']['value'] == '2035-12-31'
    assert old_edit.json()['field']['is_current_version'] is False
    assert old_edit.json()['field']['master_synced'] is False
    assert old_edit.json()['field']['master_sync_blocked_reason']
    after_old_edit = client.get(f'/v1/enterprise-assets/{asset["id"]}').json()
    assert after_old_edit['expires_on'] == '2024-06-30'
    assert after_old_edit['validity_status'] == 'expired'
    assert after_old_edit['review_status'] == 'pending_review'
    assert after_old_edit['usable'] is False
    assert after_old_edit['latest_version']['id'] == v2['id']
    assert (
        after_old_edit['metadata']['master_field_sources']['expires_on']['asset_version_id']
        == v1['id']
    )

    # 最新附件 V2 的确认字段才可同步主数据，并记录新的来源版本与字段 ID。
    job2 = _start_parse(client, project_id, asset['id'], version_id=v2['id']).json()['job']
    _run_job(job2['id'])
    fields_v2 = client.get(f'/v1/enterprise-asset-versions/{v2["id"]}/fields').json()['fields']
    expires_v2 = next(item for item in fields_v2 if item['field_key'] == 'expires_on')
    confirmed_v2 = client.patch(
        f'/v1/enterprise-asset-fields/{expires_v2["id"]}',
        json={'status': 'confirmed', 'value': '2035-12-31'},
    )
    assert confirmed_v2.status_code == 200, confirmed_v2.text
    assert confirmed_v2.json()['field']['master_synced'] is True
    after_v2_confirm = client.get(f'/v1/enterprise-assets/{asset["id"]}').json()
    assert after_v2_confirm['expires_on'] == '2035-12-31'
    assert after_v2_confirm['validity_status'] == 'valid'
    assert after_v2_confirm['review_status'] == 'pending_review'
    assert after_v2_confirm['usable'] is False
    source_v2 = after_v2_confirm['metadata']['master_field_sources']['expires_on']
    assert source_v2['asset_version_id'] == v2['id']
    assert source_v2['field_id'] == expires_v2['id']
    # 重新审核通过后恢复可用。
    approved = client.patch(
        f'/v1/enterprise-assets/{asset["id"]}',
        json={'status': 'active'},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()['usable'] is True


def test_asset_field_confirmation_requires_writer_and_worker_dispatch(monkeypatch):
    from bid_agent import worker
    from bid_agent.repositories import asset_parsing

    with pytest.raises(ForbiddenError):
        asset_parsing.update_field('eaf_missing', Principal('usr_stranger', 'stranger', False),
                                   value='x', status='confirmed')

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
        lambda job_id, token: {'id': job_id, 'kind': 'asset_parse', 'status': 'running'},
    )
    monkeypatch.setattr(
        asset_parse_jobs,
        'execute_job',
        lambda job_id, lease_token: calls.append((job_id, lease_token)) or True,
    )
    worker.run_attempt('job_asset', 'lease_asset')
    assert calls == [('job_asset', 'lease_asset')]


def test_sqlite_v10_jobs_table_migrates_to_v11_preserving_rows(tmp_path, monkeypatch):
    import sqlite3

    from bid_agent.infrastructure import db_connection
    from bid_agent.infrastructure.database import init_database
    from bid_agent.repositories.platform import init_platform_schema

    monkeypatch.setattr(db_connection, 'DATABASE_URL', '')
    path = tmp_path / 'v11.db'
    init_database(path)
    init_platform_schema(path)

    # Downgrade only the jobs table shape in this throwaway file to emulate a v10 database.
    conn = sqlite3.connect(path)
    conn.execute('PRAGMA foreign_keys=OFF')
    conn.executescript('''
        DROP TABLE jobs;
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            document_version_id TEXT NOT NULL REFERENCES document_versions(id) ON DELETE CASCADE,
            kind TEXT NOT NULL DEFAULT 'parse',
            status TEXT NOT NULL,
            options_json TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            available_at REAL NOT NULL DEFAULT 0,
            lease_token TEXT,
            lease_expires_at REAL,
            progress INTEGER NOT NULL DEFAULT 0,
            stage TEXT NOT NULL DEFAULT 'queued',
            error_code TEXT,
            error_message TEXT,
            retryable INTEGER NOT NULL DEFAULT 0,
            created_by TEXT NOT NULL REFERENCES users(id),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(project_id, idempotency_key)
        );
        DELETE FROM platform_migrations WHERE version=11;
    ''')
    conn.execute("INSERT INTO users(id,username,password_hash,is_admin,created_at) VALUES('u1','u1','x',1,'2026-12-16')")
    conn.execute("INSERT INTO projects(id,project_name,created_at,updated_at) VALUES('p1','旧项目','2026-12-16','2026-12-16')")
    conn.execute("INSERT INTO documents(id,project_id,title,kind,created_at) VALUES('d1','p1','旧文档','tender','2026-12-16')")
    conn.execute(
        "INSERT INTO document_versions(id,document_id,version,file_name,media_type,object_key,sha256,size_bytes,"
        "created_by,created_at) VALUES('dv_old','d1',1,'old.docx','application/octet-stream','aa/old','sha-old',1,'u1','2026-12-16')"
    )
    conn.execute(
        "INSERT INTO jobs(id,project_id,document_version_id,kind,status,options_json,idempotency_key,request_hash,"
        "created_by,created_at,updated_at) VALUES('j_old','p1','dv_old','parse','succeeded','{}','key-old','hash','u1','2026-12-16','2026-12-16')"
    )
    conn.commit()
    conn.close()

    init_platform_schema(path)
    init_platform_schema(path)
    with sqlite3.connect(path) as conn:
        columns = [row[1] for row in conn.execute('PRAGMA table_info(jobs)').fetchall()]
        assert 'asset_version_id' in columns
        assert columns[-1] == 'asset_version_id'
        not_null = {row[1]: row[3] for row in conn.execute('PRAGMA table_info(jobs)').fetchall()}
        assert not_null['document_version_id'] == 0
        row = conn.execute("SELECT id,kind,document_version_id,asset_version_id FROM jobs WHERE id='j_old'").fetchone()
        assert row == ('j_old', 'parse', 'dv_old', None)
        assert conn.execute('SELECT MAX(version) FROM platform_migrations').fetchone()[0] == 15
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_unknown_page_marker_stops_asset_page_inheritance():
    from bid_agent.services.asset_parsing import build_asset_chunks, extract_asset_fields

    parsed = {
        'blocks': [
            {
                'id': 'block_unknown',
                'type': 'section',
                'page': 1,
                'section_path': ['全文'],
                'text': (
                    '<!-- page:1 -->\n\n附件封面\n\n'
                    '<!-- page:2 -->\n\n证书编号：CN-UNKNOWN-001\n\n'
                    '<!-- page:unknown -->\n\n颁发机构：未知页码机构'
                ),
            }
        ]
    }
    fields = {field['field_key']: field for field in extract_asset_fields(parsed)}
    assert fields['certificate_no']['source_refs'][0]['page'] == 2
    assert fields['issuer']['source_refs'][0]['page'] is None
    chunks = build_asset_chunks(
        {'id': 'a_unknown_page', 'title': '未知页证书', 'usable': True},
        {'id': 'v_unknown_page', 'version': 1},
        parsed,
    )
    assert [chunk['page'] for chunk in chunks] == [1, 2, None]


def test_mineru_unmatched_page_flows_to_unknown_asset_page():
    from bid_agent.infrastructure.mineru import _inject_mineru_page_markers
    from bid_agent.parsing.document_parser import consolidate_bid_sections, split_bid_markdown_sections
    from bid_agent.parsing.normalize import normalize_bid_sections, preprocess_bid_markdown
    from bid_agent.services.asset_parsing import build_asset_chunks, extract_asset_fields

    markdown = '封面\n\n说明文字\n\n# 证书信息\n\n证书编号：ABC-123\n'
    injected = _inject_mineru_page_markers(
        markdown,
        {
            0: ['封面', '说明文字'],
            1: ['证书信息', '与正文无关的页脚文本'],
        },
    )
    assert '<!-- page:unknown -->' in injected
    cleaned = preprocess_bid_markdown(injected)
    assert '<!-- page:unknown -->' in cleaned
    sections = normalize_bid_sections(consolidate_bid_sections(split_bid_markdown_sections(cleaned)))
    parsed = {
        'blocks': [
            {
                'id': f'block_{section.index}',
                'type': 'section',
                'page': section.metadata.get('page_start'),
                'section_path': section.metadata.get('title_path') or [section.title],
                'text': section.markdown,
            }
            for section in sections
        ]
    }
    cert_blocks = [block for block in parsed['blocks'] if '证书编号：ABC-123' in block['text']]
    assert cert_blocks
    assert all(block['page'] is None for block in cert_blocks)
    fields = {field['field_key']: field for field in extract_asset_fields(parsed)}
    assert fields['certificate_no']['value'] == 'ABC-123'
    assert fields['certificate_no']['source_refs'][0]['page'] is None
    chunks = build_asset_chunks(
        {'id': 'a_mineru_unknown', 'title': '未知页扫描件', 'usable': True},
        {'id': 'v_mineru_unknown', 'version': 1},
        parsed,
    )
    matching = [chunk for chunk in chunks if 'ABC-123' in chunk['quote']]
    assert matching
    assert all(chunk['page'] is None for chunk in matching)


def test_mineru_partial_page_match_fields_stay_unknown_page():
    from bid_agent.infrastructure.mineru import _inject_mineru_page_markers
    from bid_agent.parsing.document_parser import consolidate_bid_sections, split_bid_markdown_sections
    from bid_agent.parsing.normalize import normalize_bid_sections, preprocess_bid_markdown
    from bid_agent.services.asset_parsing import build_asset_chunks, extract_asset_fields

    markdown = (
        '封面\n\n第一页正文\n\n'
        '证书编号：ABC-123\n\n'
        '第二页正文\n\n尾部说明\n'
    )
    injected = _inject_mineru_page_markers(
        markdown,
        {
            0: ['封面', '第一页正文'],
            1: ['证书编号 ABC-123', '第二页正文', '尾部说明'],
        },
    )
    assert '<!-- page:unknown -->' in injected
    cleaned = preprocess_bid_markdown(injected)
    sections = normalize_bid_sections(consolidate_bid_sections(split_bid_markdown_sections(cleaned)))
    parsed = {
        'blocks': [
            {
                'id': f'block_{section.index}',
                'type': 'section',
                'page': section.metadata.get('page_start'),
                'section_path': section.metadata.get('title_path') or [section.title],
                'text': section.markdown,
            }
            for section in sections
        ]
    }
    fields = {field['field_key']: field for field in extract_asset_fields(parsed)}
    assert fields['certificate_no']['value'] == 'ABC-123'
    assert fields['certificate_no']['source_refs'][0]['page'] is None
    chunks = build_asset_chunks(
        {'id': 'a_partial_unknown', 'title': '部分匹配扫描件', 'usable': True},
        {'id': 'v_partial_unknown', 'version': 1},
        parsed,
    )
    matching = [chunk for chunk in chunks if 'ABC-123' in chunk['quote']]
    assert matching
    assert all(chunk['page'] is None for chunk in matching)


def test_asset_fields_and_chunks_resolve_inline_page_markers():
    from bid_agent.services.asset_parsing import build_asset_chunks, extract_asset_fields

    parsed = {
        'blocks': [
            {
                'id': 'block_pdf',
                'type': 'section',
                'page': 1,
                'section_path': ['全文'],
                'text': (
                    '<!-- page:1 -->\n\n附件封面\n本页仅包含证书使用说明。\n\n'
                    '<!-- page:2 -->\n\n证书编号：CN-PAGE-002\n有效期至：2028年12月31日'
                ),
            }
        ]
    }
    fields = {field['field_key']: field for field in extract_asset_fields(parsed)}
    assert fields['certificate_no']['value'] == 'CN-PAGE-002'
    assert fields['certificate_no']['source_refs'][0]['page'] == 2
    assert fields['expires_on']['value'] == '2028-12-31'
    assert fields['expires_on']['source_refs'][0]['page'] == 2

    chunks = build_asset_chunks(
        {'id': 'a_page', 'title': '带页码证书', 'usable': True},
        {'id': 'v_page', 'version': 1},
        parsed,
    )
    assert [chunk['page'] for chunk in chunks] == [1, 2]
    assert '<!-- page:' not in chunks[1]['quote']
    assert '证书编号：CN-PAGE-002' in chunks[1]['quote']


def test_mineru_heading_page_markers_flow_into_asset_pages():
    from bid_agent.parsing.document_parser import consolidate_bid_sections, split_bid_markdown_sections
    from bid_agent.parsing.normalize import normalize_bid_sections, preprocess_bid_markdown
    from bid_agent.services.asset_parsing import build_asset_chunks, extract_asset_fields

    markdown = (
        '## 附件封面\n\n<!-- page:1 -->\n\n'
        '本页仅包含证书使用说明。\n\n'
        '## 质量管理体系认证证书\n\n<!-- page:2 -->\n\n'
        '证书编号：CN-HEADING-003\n颁发机构：中国质量认证中心\n'
    )
    cleaned = preprocess_bid_markdown(markdown)
    sections = normalize_bid_sections(consolidate_bid_sections(split_bid_markdown_sections(cleaned)))
    parsed = {
        'blocks': [
            {
                'id': f'block_{section.index}',
                'type': 'section',
                'page': section.metadata.get('page_start'),
                'section_path': section.metadata.get('title_path') or [section.title],
                'text': section.markdown,
            }
            for section in sections
        ]
    }
    fields = {field['field_key']: field for field in extract_asset_fields(parsed)}
    assert fields['certificate_no']['source_refs'][0]['page'] == 2
    assert fields['issuer']['source_refs'][0]['page'] == 2

    chunks = build_asset_chunks(
        {'id': 'a_mineru', 'title': '扫描件证书', 'usable': True},
        {'id': 'v_mineru', 'version': 1},
        parsed,
    )
    assert {chunk['page'] for chunk in chunks} == {1, 2}
    assert any('CN-HEADING-003' in chunk['quote'] and chunk['page'] == 2 for chunk in chunks)