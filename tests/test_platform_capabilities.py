"""S3 config, persistent vectors, custom templates, OIDC switch, and backup retry hosts."""
import importlib.util
import json
from pathlib import Path

import pytest

from bid_agent.infrastructure.s3_store import S3ConfigError, build_s3_store
from bid_agent.services import vector_index
from bid_agent.services.custom_templates import get_custom, register

_BACKUP = importlib.util.spec_from_file_location(
    'backup_data', Path(__file__).resolve().parents[1] / 'scripts' / 'backup_data.py',
)
backup_data = importlib.util.module_from_spec(_BACKUP)
_BACKUP.loader.exec_module(backup_data)


def test_s3_requires_endpoint(monkeypatch):
    monkeypatch.delenv('BID_S3_ENDPOINT', raising=False)
    monkeypatch.delenv('BID_S3_BUCKET', raising=False)
    monkeypatch.delenv('BID_S3_ACCESS_KEY', raising=False)
    monkeypatch.delenv('BID_S3_SECRET_KEY', raising=False)
    with pytest.raises(S3ConfigError):
        build_s3_store()


def test_vector_index_persists_and_matches(tmp_path, monkeypatch):
    monkeypatch.setattr(vector_index, 'directory', lambda: tmp_path)
    vector_index.save('idx_demo', [
        {'id': 'req:1', 'title': '运维值班', 'text': '提供7x24运维值班与应急预案', 'source_type': 'requirement', 'source_id': '1'},
        {'id': 'req:2', 'title': '货物清单', 'text': '服务器与交换机采购数量', 'source_type': 'requirement', 'source_id': '2'},
    ])
    loaded = vector_index.load('idx_demo')
    assert len(loaded) == 2
    query = vector_index.embed('运维值班应急')
    scores = [(item['id'], vector_index.cosine(query, item['vector'])) for item in loaded]
    scores.sort(key=lambda item: item[1], reverse=True)
    assert scores[0][0] == 'req:1'


def test_custom_template_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr('bid_agent.services.custom_templates._OVERRIDE', tmp_path / 'custom_templates.json')
    saved = register(template_id='tpl_demo', label='单位封面', object_key='ab/cd.docx', file_name='cover.docx')
    assert saved['source_key'] == 'ab/cd.docx'
    assert get_custom('tpl_demo')['label'] == '单位封面'
    assert json.loads((tmp_path / 'custom_templates.json').read_text(encoding='utf-8'))


def test_oidc_disabled_by_default(client):
    status = client.get('/auth/status')
    assert status.status_code == 200
    assert status.json()['oidc'] is False
    missing = client.get('/auth/oidc/start')
    assert missing.status_code == 404


def test_backup_tries_windows_pipes():
    assert 'npipe:////./pipe/docker_engine' in backup_data.WINDOWS_PIPES
    assert backup_data.WINDOWS_PIPES[0] == ''
