"""Operator defaults, fact scrubbing, and account admin for a personal install."""
from bid_agent.services.evidence_section import scrub_unsupported_facts
from bid_agent.services import operator_settings


def test_scrub_replaces_facts_missing_from_evidence():
    corpus = '证书编号：已备案-1\n人员姓名：【待补充】'
    body = '证书编号：伪造-9\n人员姓名：李四\n金额：100元\n证书编号：已备案-1'
    cleaned = scrub_unsupported_facts(body, corpus)
    assert '伪造-9' not in cleaned
    assert '李四' not in cleaned
    assert '100元' not in cleaned
    assert '已备案-1' in cleaned
    assert cleaned.count('【待补充】') >= 2
    prose = scrub_unsupported_facts('项目经理张三，电话13800138000，报价80万元', corpus)
    assert '张三' not in prose
    assert '13800138000' not in prose
    assert '80万元' not in prose


def test_scrub_does_not_replace_ordinary_role_wording_with_placeholder():
    corpus = '证书编号：已备案-1'
    for text, kept in [
        ('联系人电话：13800138000', '联系人电话'),
        ('联系人方式', '联系人方式'),
        ('联系人信息', '联系人信息'),
        ('项目经理协调处理', '项目经理协调处理'),
        ('项目负责人应处置', '项目负责人应处置'),
    ]:
        cleaned = scrub_unsupported_facts(text, corpus)
        assert kept in cleaned, (text, cleaned)
    named = scrub_unsupported_facts('项目经理：李四', corpus)
    assert '李四' not in named
    assert '项目经理：【待补充】' == named


def test_operator_defaults_and_choices(tmp_path, monkeypatch):
    monkeypatch.setattr(operator_settings, '_OVERRIDE', tmp_path / 'operator_settings.json')
    loaded = operator_settings.load()
    assert loaded['rpo_hours'] == 24
    assert loaded['rto_hours'] == 2
    assert loaded['approval_levels'] == 1
    saved = operator_settings.update({'rpo_hours': 6, 'rto_hours': 8, 'approval_levels': 2})
    assert saved['rpo_hours'] == 6
    assert saved['rto_hours'] == 8
    assert saved['approval_levels'] == 2
    assert operator_settings.update({'rpo_hours': 3})['rpo_hours'] == 6


def test_admin_resets_password_and_disables_user(client, tmp_path, monkeypatch):
    monkeypatch.setattr(operator_settings, '_OVERRIDE', tmp_path / 'operator_settings.json')
    created = client.post('/auth/users', json={
        'username': 'writer_ops', 'password': 'long-password-1', 'is_admin': False,
    })
    assert created.status_code == 201, created.text
    user_id = created.json()['id']
    reset = client.post(f'/auth/users/{user_id}/password', json={'password': 'long-password-2'})
    assert reset.status_code == 200, reset.text
    disabled = client.post(f'/auth/users/{user_id}/disable')
    assert disabled.status_code == 200, disabled.text
    assert operator_settings.is_disabled(user_id)
    enabled = client.post(f'/auth/users/{user_id}/enable')
    assert enabled.status_code == 200
    assert not operator_settings.is_disabled(user_id)


def test_operator_settings_api(client, tmp_path, monkeypatch):
    monkeypatch.setattr(operator_settings, '_OVERRIDE', tmp_path / 'operator_settings.json')
    current = client.get('/v1/operator-settings')
    assert current.status_code == 200, current.text
    assert current.json()['rpo_hours'] == 24
    updated = client.put('/v1/operator-settings', json={'rpo_hours': 12, 'rto_hours': 4, 'approval_levels': 1})
    assert updated.status_code == 200, updated.text
    assert updated.json()['rpo_hours'] == 12
    assert updated.json()['rto_hours'] == 4
    assert 'cutover_note' in updated.json()
