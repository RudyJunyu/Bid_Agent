"""B09 enterprise assets: versions, expiry, project link, generation filter."""
import io
from datetime import date, timedelta

from docx import Document


def _project(client):
    return client.post('/v1/projects', json={'title': '企业资产样例项目'}).json()


def _docx_bytes(text='证明材料'):
    document = Document()
    document.add_paragraph(text)
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


def test_list_identity_fields_returns_all_assets_beyond_page_limit(client):
    from bid_agent.core.identity import Principal
    from bid_agent.repositories import assets
    from bid_agent.repositories.platform import transaction

    admin = Principal('local', '__local__', True)
    with transaction(immediate=True) as conn:
        for index in range(510):
            conn.execute(
                '''INSERT INTO enterprise_assets(
                     id,organization_key,category,title,subject_name,certificate_no,issuer,
                     issued_on,expires_on,status,review_notes,tags_json,metadata_json,
                     created_by,created_at,updated_by,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    f'ea_identity_{index:04d}', 'default', 'other',
                    f'身份词样例{index:04d}', f'历史公司{index:04d}',
                    f'CERT-{index:04d}', '', '', None, 'draft', '', '[]', '{}',
                    'local', '2026-12-18', 'local', '2026-12-18',
                ),
            )
    try:
        rows = assets.list_identity_fields(admin)
        names = {row['subject_name'] for row in rows}
        assert '历史公司0000' in names
        assert '历史公司0509' in names
        assert all(set(row) == {'subject_name', 'certificate_no'} for row in rows[:5])
    finally:
        with transaction(immediate=True) as conn:
            conn.execute("DELETE FROM enterprise_assets WHERE id LIKE 'ea_identity_%'")


def test_stranger_cannot_create_enterprise_asset(client):
    from bid_agent.core.identity import Principal
    from bid_agent.repositories import assets
    from bid_agent.repositories.platform import ForbiddenError
    try:
        assets.create_asset(Principal('usr_stranger', 'stranger', False), category='other', title='不应写入')
    except ForbiddenError as exc:
        assert '编辑' in str(exc)
    else:
        raise AssertionError('无项目身份不应能创建企业资产')


def test_expired_asset_not_usable_and_flagged_in_review(client):
    project = _project(client)
    project_id = project['id']
    # Business expiry uses Asia/Shanghai calendar days.
    yesterday = (date.today() - timedelta(days=2)).isoformat()
    tomorrow = (date.today() + timedelta(days=30)).isoformat()

    expired = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': 'ISO9001（已过期）',
            'subject_name': '测试公司',
            'expires_on': yesterday,
            'status': 'active',
        },
    )
    assert expired.status_code == 201, expired.text
    assert expired.json()['status'] == 'expired'
    assert expired.json()['usable'] is False

    valid = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': '安全生产许可证',
            'subject_name': '测试公司',
            'expires_on': tomorrow,
            'status': 'active',
        },
    )
    assert valid.status_code == 201, valid.text
    assert valid.json()['usable'] is True

    uploaded = client.post(
        f'/v1/enterprise-assets/{valid.json()["id"]}/versions',
        files={
            'file': (
                'license.docx',
                _docx_bytes('安全生产许可证'),
                'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            ),
        },
        data={'notes': '初版'},
    )
    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.json()['version']['version'] == 1

    client.post(f'/v1/projects/{project_id}/assets/{expired.json()["id"]}/link')
    client.post(f'/v1/projects/{project_id}/assets/{valid.json()["id"]}/link')

    linked = client.get(f'/v1/projects/{project_id}/assets')
    assert linked.status_code == 200
    assert len(linked.json()['assets']) == 2
    assert len(linked.json()['expired']) >= 1
    usable = client.get(f'/v1/projects/{project_id}/assets?usable_only=true')
    assert usable.status_code == 200
    assert len(usable.json()['assets']) == 1
    assert usable.json()['assets'][0]['title'] == '安全生产许可证'

    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'use_llm': False},
    )
    assert review.status_code == 201, review.text
    titles = [item['title'] for item in review.json()['findings']]
    assert any('已过期' in title for title in titles)


def test_asset_expiry_dates_are_strictly_validated(client):
    for bad in ('未知', '2024/01/01', '2024-1-1', '2024-02-30'):
        created = client.post(
            '/v1/enterprise-assets',
            json={
                'category': 'qualification',
                'title': '非法日期证书',
                'status': 'active',
                'expires_on': bad,
            },
        )
        assert created.status_code == 400, created.text
        assert 'YYYY-MM-DD' in created.json()['detail'] or '有效日期' in created.json()['detail']

    valid = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': '日期校验证书',
            'status': 'active',
            'expires_on': '2030-01-01',
        },
    )
    assert valid.status_code == 201, valid.text
    asset_id = valid.json()['id']
    bad_patch = client.patch(f'/v1/enterprise-assets/{asset_id}', json={'expires_on': '未知'})
    assert bad_patch.status_code == 400, bad_patch.text
    assert client.get(f'/v1/enterprise-assets/{asset_id}').json()['expires_on'] == '2030-01-01'

    # Legacy rows that already contain an unreadable date must not stay usable.
    from bid_agent.repositories.platform import transaction

    with transaction(immediate=True) as conn:
        conn.execute(
            "UPDATE enterprise_assets SET expires_on='未知', status='active' WHERE id=?",
            (asset_id,),
        )
    legacy = client.get(f'/v1/enterprise-assets/{asset_id}').json()
    assert legacy['status'] == 'expired'
    assert legacy['validity_status'] == 'expired'
    assert legacy['expired'] is True
    assert legacy['usable'] is False


def test_expired_asset_combination_patch_requires_valid_future_expiry(client):
    created = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': '过期证书组合更新样例',
            'status': 'active',
            'expires_on': '2020-01-01',
        },
    )
    assert created.status_code == 201, created.text
    asset = created.json()
    assert asset['status'] == 'expired'
    assert asset['usable'] is False

    for payload in (
        {'clear_expires_on': True, 'status': 'active'},
        {'status': 'active'},
        {'status': 'active', 'expires_on': '2021-01-01'},
    ):
        blocked = client.patch(f'/v1/enterprise-assets/{asset["id"]}', json=payload)
        assert blocked.status_code == 400, blocked.text
        assert '合法且未过期' in blocked.json()['detail']
    still = client.get(f'/v1/enterprise-assets/{asset["id"]}').json()
    assert still['status'] == 'expired'
    assert still['usable'] is False
    assert still['expires_on'] == '2020-01-01'

    restored = client.patch(
        f'/v1/enterprise-assets/{asset["id"]}',
        json={'status': 'active', 'expires_on': '2030-01-01'},
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()['status'] == 'active'
    assert restored.json()['usable'] is True

    # Non-expired assets may still clear a future expiry while staying active.
    cleared = client.patch(
        f'/v1/enterprise-assets/{asset["id"]}',
        json={'clear_expires_on': True, 'status': 'active'},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()['expires_on'] is None
    assert cleared.json()['status'] == 'active'
    assert cleared.json()['usable'] is True


def test_sqlite_v11_asset_state_migration_backfills_dimensions(tmp_path, monkeypatch):
    import sqlite3

    from bid_agent.infrastructure import db_connection
    from bid_agent.infrastructure.database import init_database
    from bid_agent.repositories.platform import init_platform_schema

    monkeypatch.setattr(db_connection, 'DATABASE_URL', '')
    path = tmp_path / 'v12.db'
    init_database(path)
    init_platform_schema(path)
    with sqlite3.connect(path) as conn:
        conn.execute('ALTER TABLE enterprise_assets DROP COLUMN review_status')
        conn.execute('ALTER TABLE enterprise_assets DROP COLUMN enabled')
        conn.execute('ALTER TABLE enterprise_assets DROP COLUMN validity_status')
        conn.execute('DELETE FROM platform_migrations WHERE version=12')
        conn.execute(
            "INSERT OR IGNORE INTO users(id,username,password_hash,is_admin,created_at) "
            "VALUES('local','local','x',1,'2026-12-16')"
        )
        conn.execute(
            '''INSERT INTO enterprise_assets(
                 id,organization_key,category,title,subject_name,certificate_no,issuer,
                 issued_on,expires_on,status,review_notes,tags_json,metadata_json,
                 created_by,created_at,updated_by,updated_at)
               VALUES('ea_old','default','qualification','旧过期证书','','','','',
                      NULL,'expired','','[]','{}','local','2026-12-16','local','2026-12-16')'''
        )
        legacy_rows = [
            ('ea_old_disabled', 'disabled', '2020-01-01'),
            ('ea_old_draft', 'draft', '2020-01-01'),
            ('ea_old_pending', 'pending_review', '2020-01-01'),
            ('ea_old_active_expired', 'active', '2020-01-01'),
            ('ea_old_bad', 'active', '未知'),
        ]
        for row_id, status, expires_on in legacy_rows:
            conn.execute(
                '''INSERT INTO enterprise_assets(
                     id,organization_key,category,title,subject_name,certificate_no,issuer,
                     issued_on,expires_on,status,review_notes,tags_json,metadata_json,
                     created_by,created_at,updated_by,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    row_id, 'default', 'qualification', '旧状态样例', '', '', '', '',
                    expires_on, status, '', '[]', '{}', 'local', '2026-12-16',
                    'local', '2026-12-16',
                ),
            )
    init_platform_schema(path)
    # Simulate a database upgraded by the previous buggy v12 backfill: the
    # validity dimension is expired while the compat status is still active.
    with sqlite3.connect(path) as conn:
        conn.execute(
            "UPDATE enterprise_assets SET status='active' WHERE id='ea_old_active_expired'"
        )
    init_platform_schema(path)
    with sqlite3.connect(path) as conn:
        columns = [row[1] for row in conn.execute('PRAGMA table_info(enterprise_assets)').fetchall()]
        assert {'review_status', 'enabled', 'validity_status'} <= set(columns)
        row = conn.execute(
            'SELECT status,review_status,enabled,validity_status FROM enterprise_assets WHERE id=?',
            ('ea_old',),
        ).fetchone()
        assert row == ('expired', 'approved', 1, 'expired')
        backfilled = {
            item[0]: item[1:]
            for item in conn.execute(
                '''SELECT id,status,review_status,enabled,validity_status
                   FROM enterprise_assets WHERE id LIKE 'ea_old_%' '''
            ).fetchall()
        }
        assert backfilled == {
            'ea_old_disabled': ('disabled', 'approved', 0, 'expired'),
            'ea_old_draft': ('draft', 'draft', 0, 'expired'),
            'ea_old_pending': ('pending_review', 'pending_review', 0, 'expired'),
            'ea_old_active_expired': ('expired', 'approved', 1, 'expired'),
            'ea_old_bad': ('expired', 'approved', 1, 'expired'),
        }
        assert conn.execute('SELECT MAX(version) FROM platform_migrations').fetchone()[0] == 15


def test_manual_expired_state_survives_unrelated_edits_and_disable(client):
    created = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': '人工标记过期证书',
            'expires_on': '2030-06-30',
            'status': 'active',
        },
    )
    assert created.status_code == 201, created.text
    asset_id = created.json()['id']
    assert created.json()['status'] == 'active'

    manual = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'status': 'expired'},
    )
    assert manual.status_code == 200, manual.text
    assert manual.json()['status'] == 'expired'
    assert manual.json()['validity_status'] == 'expired'
    assert manual.json()['usable'] is False

    # Both a title-only edit and resubmitting the unchanged expiry date must not
    # clear the manual expired marker.
    edited = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'title': '人工标记过期证书（已核对）', 'expires_on': '2030-06-30'},
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()['status'] == 'expired'
    assert edited.json()['validity_status'] == 'expired'
    assert edited.json()['usable'] is False

    disabled = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'status': 'disabled'},
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()['status'] == 'disabled'
    assert disabled.json()['enabled'] is False
    assert disabled.json()['validity_status'] == 'expired'
    assert disabled.json()['usable'] is False

    # Explicit recovery with a known future expiry is allowed.
    restored = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'status': 'active'},
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()['status'] == 'active'
    assert restored.json()['validity_status'] == 'valid'
    assert restored.json()['usable'] is True

    # An actual expiry-date change also clears the expired validity state.
    manual_again = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'status': 'expired'},
    )
    assert manual_again.status_code == 200, manual_again.text
    assert manual_again.json()['validity_status'] == 'expired'
    renewed = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'expires_on': '2031-01-01'},
    )
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()['status'] == 'active'
    assert renewed.json()['validity_status'] == 'valid'
    assert renewed.json()['usable'] is True


def test_natural_expiry_updates_validity_dimension_for_all_statuses(client, monkeypatch):
    from bid_agent.repositories import assets as assets_repo

    future = (date.today() + timedelta(days=30)).isoformat()
    created = {}
    for status_value, title in (
        ('active', '将自然过期-启用'),
        ('draft', '将自然过期-草稿'),
        ('pending_review', '将自然过期-待审核'),
    ):
        response = client.post(
            '/v1/enterprise-assets',
            json={
                'category': 'qualification',
                'title': title,
                'expires_on': future,
                'status': status_value,
            },
        )
        assert response.status_code == 201, response.text
        created[status_value] = response.json()
    future_kept = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': '远期有效-保持',
            'expires_on': (date.today() + timedelta(days=3650)).isoformat(),
            'status': 'active',
        },
    )
    assert future_kept.status_code == 201, future_kept.text
    created['future'] = future_kept.json()
    assert created['future']['status'] == 'active'
    assert created['future']['validity_status'] == 'valid'

    disabled = client.patch(
        f'/v1/enterprise-assets/{created["active"]["id"]}',
        json={'status': 'disabled'},
    )
    assert disabled.status_code == 200, disabled.text
    created['disabled'] = disabled.json()

    monkeypatch.setattr(
        assets_repo, '_business_today',
        lambda: date.today() + timedelta(days=60),
    )

    refreshed_disabled = client.get(
        f'/v1/enterprise-assets/{created["disabled"]["id"]}'
    ).json()
    assert refreshed_disabled['status'] == 'disabled'
    assert refreshed_disabled['review_status'] == 'approved'
    assert refreshed_disabled['enabled'] is False
    assert refreshed_disabled['validity_status'] == 'expired'
    assert refreshed_disabled['expired'] is True
    assert refreshed_disabled['usable'] is False

    listed = client.get('/v1/enterprise-assets').json()['assets']
    by_id = {item['id']: item for item in listed}
    draft = by_id[created['draft']['id']]
    pending = by_id[created['pending_review']['id']]
    assert draft['status'] == 'draft'
    assert draft['review_status'] == 'draft'
    assert draft['enabled'] is False
    assert draft['validity_status'] == 'expired'
    assert draft['expired'] is True
    assert pending['status'] == 'pending_review'
    assert pending['review_status'] == 'pending_review'
    assert pending['enabled'] is False
    assert pending['validity_status'] == 'expired'
    assert pending['expired'] is True
    future = by_id[created['future']['id']]
    assert future['status'] == 'active'
    assert future['review_status'] == 'approved'
    assert future['enabled'] is True
    assert future['validity_status'] == 'valid'
    assert future['usable'] is True


def test_marking_expired_preserves_review_and_enabled_state(client):
    created = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': '草稿标记过期样例',
            'expires_on': '2030-01-01',
            'status': 'draft',
        },
    )
    assert created.status_code == 201, created.text
    asset_id = created.json()['id']
    assert created.json()['review_status'] == 'draft'
    assert created.json()['enabled'] is False

    marked = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'status': 'expired'},
    )
    assert marked.status_code == 200, marked.text
    marked_body = marked.json()
    assert marked_body['status'] == 'draft'
    assert marked_body['review_status'] == 'draft'
    assert marked_body['enabled'] is False
    assert marked_body['validity_status'] == 'expired'
    assert marked_body['usable'] is False

    # Updating only the expiry recalculates validity but must not implicitly
    # approve or enable the draft asset.
    revalidated = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'expires_on': '2030-06-30'},
    )
    assert revalidated.status_code == 200, revalidated.text
    revalidated_body = revalidated.json()
    assert revalidated_body['status'] == 'draft'
    assert revalidated_body['review_status'] == 'draft'
    assert revalidated_body['enabled'] is False
    assert revalidated_body['validity_status'] == 'valid'
    assert revalidated_body['usable'] is False

    approved = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'status': 'active'},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()['review_status'] == 'approved'
    assert approved.json()['enabled'] is True
    assert approved.json()['validity_status'] == 'valid'
    assert approved.json()['usable'] is True


def test_created_and_updated_expired_assets_share_semantics(client):
    created = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': '直接创建过期样例',
            'expires_on': '2030-01-01',
            'status': 'expired',
        },
    )
    assert created.status_code == 201, created.text
    asset = created.json()
    assert asset['status'] == 'expired'
    assert asset['review_status'] == 'approved'
    assert asset['enabled'] is True
    assert asset['validity_status'] == 'expired'
    assert asset['usable'] is False

    updated = client.patch(
        f'/v1/enterprise-assets/{asset["id"]}',
        json={'status': 'expired', 'expires_on': '2030-01-01'},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()['status'] == 'expired'
    assert updated.json()['review_status'] == 'approved'
    assert updated.json()['enabled'] is True
    assert updated.json()['validity_status'] == 'expired'
    assert updated.json()['usable'] is False


def test_expired_asset_without_expiry_cannot_reactivate_via_status_switch(client):
    created = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': '无到期日期过期证书样例',
            'status': 'expired',
        },
    )
    assert created.status_code == 201, created.text
    asset = created.json()
    assert asset['status'] == 'expired'
    assert asset['expires_on'] is None
    assert asset['review_status'] == 'approved'
    assert asset['enabled'] is True
    assert asset['validity_status'] == 'expired'
    assert asset['usable'] is False

    direct_active = client.patch(
        f'/v1/enterprise-assets/{asset["id"]}',
        json={'status': 'active'},
    )
    assert direct_active.status_code == 400, direct_active.text
    assert '合法且未过期' in direct_active.json()['detail']

    # The split enabled/validity dimensions let the asset be disabled while
    # preserving the expired marker, so re-activation is still rejected.
    disable = client.patch(
        f'/v1/enterprise-assets/{asset["id"]}',
        json={'status': 'disabled'},
    )
    assert disable.status_code == 200, disable.text
    disabled = disable.json()
    assert disabled['status'] == 'disabled'
    assert disabled['review_status'] == 'approved'
    assert disabled['enabled'] is False
    assert disabled['validity_status'] == 'expired'
    assert disabled['expires_on'] is None
    assert disabled['usable'] is False
    assert disabled['expired'] is True

    reactivate = client.patch(
        f'/v1/enterprise-assets/{asset["id"]}',
        json={'status': 'active'},
    )
    assert reactivate.status_code == 400, reactivate.text
    assert '合法且未过期' in reactivate.json()['detail']

    # Editing another field keeps disabled + expired, never silently restores.
    edited = client.patch(
        f'/v1/enterprise-assets/{asset["id"]}',
        json={'title': '无到期日期过期证书样例（已核对）'},
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()['status'] == 'disabled'
    assert edited.json()['validity_status'] == 'expired'
    assert edited.json()['usable'] is False

    still = client.get(f'/v1/enterprise-assets/{asset["id"]}').json()
    assert still['status'] == 'disabled'
    assert still['expires_on'] is None
    assert still['validity_status'] == 'expired'
    assert still['usable'] is False

    # A known unexpired date clears the stored expired validity flag.
    disabled_with_date = client.patch(
        f'/v1/enterprise-assets/{asset["id"]}',
        json={'status': 'disabled', 'expires_on': '2030-01-01'},
    )
    assert disabled_with_date.status_code == 200, disabled_with_date.text
    assert disabled_with_date.json()['status'] == 'disabled'
    assert disabled_with_date.json()['validity_status'] == 'valid'
    assert disabled_with_date.json()['usable'] is False
    restored = client.patch(
        f'/v1/enterprise-assets/{asset["id"]}',
        json={'status': 'active'},
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()['status'] == 'active'
    assert restored.json()['review_status'] == 'approved'
    assert restored.json()['enabled'] is True
    assert restored.json()['validity_status'] == 'valid'
    assert restored.json()['usable'] is True


def test_expired_asset_cannot_clear_expiry_via_disabled_status(client):
    created = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': '过期证书两步激活样例',
            'status': 'active',
            'expires_on': '2020-01-01',
        },
    )
    assert created.status_code == 201, created.text
    asset_id = created.json()['id']

    cleared_while_disabled = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'clear_expires_on': True, 'status': 'disabled'},
    )
    assert cleared_while_disabled.status_code == 400, cleared_while_disabled.text
    assert '不能清除原有到期日期' in cleared_while_disabled.json()['detail']

    disabled = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'status': 'disabled'},
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()['status'] == 'disabled'
    assert disabled.json()['expires_on'] == '2020-01-01'
    assert disabled.json()['usable'] is False

    reactivate = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'status': 'active'},
    )
    assert reactivate.status_code == 400, reactivate.text
    assert '合法且未过期' in reactivate.json()['detail']

    clear_disabled = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'clear_expires_on': True},
    )
    assert clear_disabled.status_code == 400, clear_disabled.text
    empty_disabled = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'expires_on': '', 'status': 'disabled'},
    )
    assert empty_disabled.status_code == 400, empty_disabled.text
    still = client.get(f'/v1/enterprise-assets/{asset_id}').json()
    assert still['status'] == 'disabled'
    assert still['expires_on'] == '2020-01-01'
    assert still['usable'] is False

    restored = client.patch(
        f'/v1/enterprise-assets/{asset_id}',
        json={'status': 'active', 'expires_on': '2030-01-01'},
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()['status'] == 'active'
    assert restored.json()['usable'] is True


def test_list_repairs_legacy_expired_status_projection(client):
    from bid_agent.repositories.platform import transaction

    title = '旧库过期状态投影修复样例'
    created = client.post(
        '/v1/enterprise-assets',
        json={
            'category': 'qualification',
            'title': title,
            'status': 'expired',
            'expires_on': '2030-01-01',
        },
    )
    assert created.status_code == 201, created.text
    asset_id = created.json()['id']
    # Make the test self-contained: if the q filter is ignored, these rows make
    # both list assertions fail even when this test runs alone.
    for distractor_title, distractor_status in (
        ('查询参数干扰启用资产', 'active'),
        ('查询参数干扰过期资产', 'expired'),
    ):
        distractor = client.post(
            '/v1/enterprise-assets',
            json={
                'category': 'qualification',
                'title': distractor_title,
                'status': distractor_status,
                'expires_on': '2030-01-01',
            },
        )
        assert distractor.status_code == 201, distractor.text
    with transaction(immediate=True) as conn:
        conn.execute(
            "UPDATE enterprise_assets SET status='active' WHERE id=?",
            (asset_id,),
        )

    active_list = client.get(
        '/v1/enterprise-assets', params={'status': 'active', 'q': title}
    )
    assert active_list.status_code == 200, active_list.text
    assert active_list.json()['assets'] == []

    expired_list = client.get(
        '/v1/enterprise-assets', params={'status': 'expired', 'q': title}
    )
    assert expired_list.status_code == 200, expired_list.text
    items = {item['id']: item for item in expired_list.json()['assets']}
    assert set(items) == {asset_id}
    assert items[asset_id]['status'] == 'expired'
    assert items[asset_id]['validity_status'] == 'expired'
    assert items[asset_id]['usable'] is False


def test_usable_only_list_excludes_draft_and_disabled(client):
    client.post(
        '/v1/enterprise-assets',
        json={'category': 'case', 'title': '草稿案例', 'status': 'draft'},
    )
    disabled = client.post(
        '/v1/enterprise-assets',
        json={'category': 'case', 'title': '停用案例', 'status': 'disabled'},
    )
    assert disabled.status_code == 201
    usable = client.get('/v1/enterprise-assets?usable_only=true')
    assert usable.status_code == 200
    titles = {item['title'] for item in usable.json()['assets']}
    assert '草稿案例' not in titles
    assert '停用案例' not in titles
