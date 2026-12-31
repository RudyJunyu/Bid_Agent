"""预设虚构数据回归测试：导出模板/暗标词/PDF 持久化/Markdown 标题/MinerU Zip/对象存储/S3/PG 默认权限。"""
from __future__ import annotations

import io
import threading
import time
import zipfile

import pytest
from docx import Document

from bid_agent.core.identity import Principal


def _docx_bytes(*lines: str) -> bytes:
    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Custom templates & Markdown headings
# ---------------------------------------------------------------------------

def test_custom_template_clears_sample_body_and_exposes_template_flags(tmp_path, monkeypatch):
    from bid_agent.infrastructure.export_templates import get_template
    from bid_agent.infrastructure.object_store import LocalObjectStore
    from bid_agent.services import custom_templates

    store = LocalObjectStore(tmp_path / 'objects')
    shell = Document()
    shell.add_paragraph('模板示例残留文字-不应出现在导出标书')
    shell.sections[0].header.paragraphs[0].text = '预设模板页眉'
    shell_path = tmp_path / 'shell.docx'
    shell.save(shell_path)
    stored = store.put(io.BytesIO(shell_path.read_bytes()), '预设模板壳.docx')
    monkeypatch.setattr('bid_agent.infrastructure.object_store.object_store', store)
    monkeypatch.setattr(custom_templates, '_OVERRIDE', tmp_path / 'custom_templates.json')

    saved = custom_templates.register(
        template_id='tpl_dark_shell',
        label='预设暗标外壳',
        object_key=stored['object_key'],
        file_name=stored['file_name'],
        dark_bid=True,
    )
    assert saved['dark_bid'] is True
    template = get_template('tpl_dark_shell')
    for key in (
        'include_toc', 'include_page_numbers', 'include_matrix_appendix',
        'include_missing_appendix', 'include_deviation_tables', 'include_scoring_index',
        'deviation_categories', 'scoring_index_scoped', 'matrix_categories',
    ):
        assert key in template
    # Dark defaults avoid appending identity-bearing matrix/deviation tables unless asked.
    assert template['include_matrix_appendix'] is False
    assert template['include_deviation_tables'] is False
    assert template['include_scoring_index'] is False

    from bid_agent.infrastructure.docx_export import build_bid_docx

    content = build_bid_docx(
        project_name='预设演示项目',
        sections=[{
            'section_key': 'technical', 'title': '技术方案', 'level': 1,
            'sort_order': 0, 'body_markdown': '预设章节正文。',
        }],
        cover={'title': '预设演示项目', 'bidder_name': '预设演示集团有限公司'},
        template_id='tpl_dark_shell',
    )
    doc = Document(io.BytesIO(content))
    text = '\n'.join(p.text for p in doc.paragraphs)
    assert '模板示例残留文字' not in text
    assert '预设演示项目' in text and '预设章节正文' in text
    header_text = '\n'.join(p.text for s in doc.sections for p in s.header.paragraphs)
    assert '预设模板页眉' in header_text

    # Opt-in keep_template_body preserves sample content when explicitly requested.
    custom_templates.register(
        template_id='tpl_keep_shell',
        label='保留原内容模板',
        object_key=stored['object_key'],
        file_name=stored['file_name'],
        options={'keep_template_body': True, 'include_deviation_tables': True},
    )
    kept = build_bid_docx(
        project_name='预设演示项目',
        sections=[{
            'section_key': 'technical', 'title': '技术方案', 'level': 1,
            'sort_order': 0, 'body_markdown': '预设章节正文。',
        }],
        template_id='tpl_keep_shell',
    )
    kept_doc = Document(io.BytesIO(kept))
    kept_text = '\n'.join(p.text for p in kept_doc.paragraphs)
    assert '模板示例残留文字-不应出现在导出标书' in kept_text
    assert get_template('tpl_keep_shell')['include_deviation_tables'] is True


def test_markdown_h4_to_h6_map_to_real_word_levels_with_fallback():
    from bid_agent.infrastructure.docx_markdown import render_markdown_body
    from bid_agent.infrastructure.docx_export import build_bid_docx

    content = build_bid_docx(
        project_name='预设标题项目',
        sections=[{
            'section_key': 'technical', 'title': '技术方案', 'level': 1, 'sort_order': 0,
            'body_markdown': '#### 四级标题甲\n\n正文。\n\n##### 五级标题乙\n\n###### 六级标题丙',
        }],
        template_id='full',
    )
    doc = Document(io.BytesIO(content))
    levels = {p.text: p.style.name for p in doc.paragraphs}
    assert levels['四级标题甲'] == 'Heading 4'
    assert levels['五级标题乙'] == 'Heading 5'
    assert levels['六级标题丙'] == 'Heading 6'

    # A custom shell missing Heading 5 falls back to Heading 3 instead of KeyError.
    bare = Document()
    style_el = bare.styles['Heading 5'].element
    style_el.getparent().remove(style_el)
    render_markdown_body(bare, '##### 无样式五级标题')
    last = bare.paragraphs[-1]
    assert last.text == '无样式五级标题'
    assert last.style.name == 'Heading 3'


# ---------------------------------------------------------------------------
# Dark-bid identity terms
# ---------------------------------------------------------------------------

def test_dark_identity_extra_covers_person_phone_address_and_legacy_companies(client, monkeypatch):
    from bid_agent.repositories.platform import now, transaction
    from bid_agent.services import bid_export

    del client
    user = Principal('local', '__local__', True)
    ts = now()
    with transaction(immediate=True) as conn:
        conn.execute(
            '''INSERT INTO companies(
                id, company_name, short_name, credit_code, legal_representative,
                registered_capital, business_scope, address, contact_person, contact_phone,
                status, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (
                'preset-comp-dark-1', '预设星河演示集团有限公司', '星河预设简称', '91440300PRESET01X',
                '林预设', '1000万', '预设经营范围', '深圳市预设区演示路99号', '周预设',
                '138-0000-1234', '有效', ts, ts,
            ),
        )
        conn.execute(
            "INSERT INTO company_personnel(id, company_id, name, role, created_at) "
            "VALUES(?,?,?,?,?)",
            ('preset-person-dark-1', 'preset-comp-dark-1', '王预设', '项目经理', ts),
        )
    try:
        monkeypatch.setattr(bid_export.asset_repo, 'list_for_project', lambda *a, **k: [])
        terms = bid_export._collect_dark_identity_terms('preset-no-project', user, '预设投标主体甲公司')
        for expected in (
            '预设投标主体甲公司', '预设星河演示集团有限公司', '星河预设简称', '91440300PRESET01X',
            '林预设', '周预设', '王预设', '深圳市预设区演示路99号',
            '138-0000-1234', '13800001234',
        ):
            assert expected in terms
        for forbidden in ('项目经理', '法定代表人', '联系人', '联系电话', '地址', '集团'):
            assert forbidden not in terms
    finally:
        with transaction(immediate=True) as conn:
            conn.execute("DELETE FROM company_personnel WHERE id='preset-person-dark-1'")
            conn.execute("DELETE FROM companies WHERE id='preset-comp-dark-1'")


def test_dark_identity_pure_builder_filters_role_labels():
    from bid_agent.services.bid_export import build_dark_identity_terms

    terms = build_dark_identity_terms(
        '预设甲公司', [], [],
        [
            {'kind': 'person_name', 'value': '项目经理'},
            {'kind': 'contact_person', 'value': '联系人'},
            {'kind': 'person_name', 'value': '陈虚构'},
            {'kind': 'address', 'value': '联系地址'},
            {'kind': 'address', 'value': '深圳市预设路1号'},
            {'kind': 'contact_phone', 'value': '100'},
            {'kind': 'certificate_no', 'value': '1000'},
            {'kind': 'short_name', 'value': '建设'},
        ],
    )
    assert '陈虚构' in terms and '深圳市预设路1号' in terms
    assert '项目经理' not in terms and '联系人' not in terms
    assert '联系地址' not in terms and '100' not in terms and '1000' not in terms and '建设' not in terms


# ---------------------------------------------------------------------------
# PDF export atomicity & persisted checklist
# ---------------------------------------------------------------------------

def _stub_export_dependencies(monkeypatch, pdf_result):
    from bid_agent.services import bid_export

    snapshot = {
        'bid': {
            'id': 'preset-bid-1', 'project_id': 'preset-proj-1', 'title': '预设项目',
            'outline_tree': None, 'document_version_id': None,
            'sections': [{
                'section_key': 'technical', 'title': '技术方案',
                'level': 1, 'sort_order': 0, 'body_markdown': '预设正文。',
            }],
        },
        'requirements': [],
        'responses': [],
    }
    monkeypatch.setattr(bid_export.stages, 'ensure_project_exists', lambda *a, **k: None)
    monkeypatch.setattr(bid_export.approval_content, 'build_export_snapshot', lambda **k: snapshot)
    monkeypatch.setattr(bid_export, 'validate_export', lambda *a, **k: snapshot['bid'])
    monkeypatch.setattr(
        bid_export.response_matrix, 'matrix_payload',
        lambda *a, **k: {'missing_materials': [], 'rows': []},
    )
    created: list[dict] = []
    stored_files: list[str] = []

    def fake_create_artifact(project_id, user, **kwargs):
        import copy
        record = {
            'id': f'art-{len(created) + 1}',
            'kind': kwargs['kind'],
            'file_name': kwargs['file_name'],
            'parent_artifact_id': kwargs.get('parent_artifact_id'),
            'checklist': copy.deepcopy(kwargs['checklist']),
        }
        created.append(record)
        return record

    class _Store:
        def put(self, stream, filename):
            stored_files.append(filename)
            return {
                'file_name': filename, 'object_key': f'ab/{len(stored_files)}.bin',
                'sha256': '0' * 64, 'size_bytes': 10,
            }

    monkeypatch.setattr(bid_export.exports, 'create_artifact', fake_create_artifact)
    monkeypatch.setattr(bid_export, 'object_store', _Store())
    monkeypatch.setattr(bid_export, 'convert_docx_to_pdf', lambda content: pdf_result)
    return bid_export, created, stored_files


def test_pdf_success_persists_pdf_status_in_docx_artifact_checklist(monkeypatch):
    bid_export, created, _ = _stub_export_dependencies(
        monkeypatch, {'ok': True, 'pdf_bytes': b'%PDF-1.4\n%preset\n', 'reason': ''},
    )
    result = bid_export.export_docx(
        'preset-proj-1', Principal('local', '__local__', True),
        bid_version_id='preset-bid-1', convert_pdf=True, force_skip_gate=True, notes='预设测试',
    )
    assert len(created) == 2 and created[0]['kind'] == 'docx' and created[1]['kind'] == 'pdf'
    assert created[0]['checklist']['pdf_status'] == {'ok': True, 'reason': ''}
    assert result['artifact']['checklist']['pdf_status']['ok'] is True
    assert result['pdf_artifact']['parent_artifact_id'] == created[0]['id']


def test_pdf_failure_blocks_export_without_partial_artifacts(monkeypatch):
    bid_export, created, stored_files = _stub_export_dependencies(
        monkeypatch, {'ok': False, 'reason': '预设：LibreOffice 不可用'},
    )
    with pytest.raises(ValueError, match='PDF 转换失败'):
        bid_export.export_docx(
            'preset-proj-1', Principal('local', '__local__', True),
            bid_version_id='preset-bid-1', convert_pdf=True, force_skip_gate=True, notes='预设测试',
        )
    assert created == [] and stored_files == []


# ---------------------------------------------------------------------------
# MinerU archive safety
# ---------------------------------------------------------------------------

def _zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries:
            archive.writestr(name, payload)
    return buffer.getvalue()


def _mark_encrypted_in_zip(data: bytes) -> bytes:
    raw = bytearray(data)
    local = raw.find(b'PK\x03\x04')
    central = raw.find(b'PK\x01\x02')
    assert local >= 0 and central >= 0
    raw[local + 6] |= 1
    raw[central + 8] |= 1
    return bytes(raw)


@pytest.mark.parametrize('bad_name', [
    '../evil_outside.txt',
    '..\\evil_backslash.txt',
    '/abs_evil.txt',
    'C:/drive_evil.txt',
    'sub/../../up_evil.txt',
])
def test_mineru_zip_slip_entries_rejected_without_writing_outside(tmp_path, monkeypatch, bad_name):
    from bid_agent.infrastructure import mineru

    payload = _zip_bytes([(bad_name, b'evil'), ('full.md', '# 正常'.encode('utf-8'))])
    monkeypatch.setattr(mineru, '_download_bytes', lambda _url: payload)
    out_dir = tmp_path / 'work' / 'out'
    with pytest.raises(mineru.ArchiveSafetyError):
        mineru._download_markdown_from_zip('https://example.invalid/r.zip', str(out_dir))
    assert not (tmp_path / 'evil_outside.txt').exists()
    assert not (tmp_path / 'work' / 'evil_backslash.txt').exists()
    assert not (tmp_path / 'evil_backslash.txt').exists()
    assert not (tmp_path / 'drive_evil.txt').exists()
    assert not (tmp_path / 'work' / 'up_evil.txt').exists()


def test_mineru_zip_symlink_and_encryption_rejected(tmp_path, monkeypatch):
    from bid_agent.infrastructure import mineru

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        info = zipfile.ZipInfo('link.md')
        info.external_attr = (0o120777 << 16)
        archive.writestr(info, b'target')
        archive.writestr('full.md', '# 正文')
    monkeypatch.setattr(mineru, '_download_bytes', lambda _url: buffer.getvalue())
    with pytest.raises(mineru.ArchiveSafetyError, match='符号链接'):
        mineru._download_markdown_from_zip('https://example.invalid/r.zip', str(tmp_path / 'sym'))

    enc_bytes = _mark_encrypted_in_zip(_zip_bytes([('full.md', b'# secret')]))
    monkeypatch.setattr(mineru, '_download_bytes', lambda _url: enc_bytes)
    with pytest.raises(mineru.ArchiveSafetyError, match='加密'):
        mineru._download_markdown_from_zip('https://example.invalid/r.zip', str(tmp_path / 'enc'))


def test_mineru_zip_bomb_declared_and_actual_sizes_capped(tmp_path, monkeypatch):
    from bid_agent.infrastructure import mineru

    bomb = _zip_bytes([('full.md', ('预设重复文本' * 5000).encode('utf-8'))])
    monkeypatch.setenv('BID_MINERU_MAX_ZIP_EXPANDED_BYTES', '1024')
    monkeypatch.setattr(mineru, '_download_bytes', lambda _url: bomb)
    with pytest.raises(mineru.ArchiveSafetyError, match='上限'):
        mineru._download_markdown_from_zip('https://example.invalid/bomb.zip', str(tmp_path / 'b1'))

    # Forged small header file_size: streamed byte counter must still stop extraction.
    monkeypatch.setenv('BID_MINERU_MAX_ZIP_EXPANDED_BYTES', '100000')
    monkeypatch.setenv('BID_MINERU_MAX_ZIP_MEMBER_BYTES', '1024')
    real_infolist = zipfile.ZipFile.infolist

    def patched_infolist(self):
        infos = real_infolist(self)
        for info in infos:
            info.file_size = 10
        return infos

    monkeypatch.setattr(zipfile.ZipFile, 'infolist', patched_infolist)
    with pytest.raises(mineru.ArchiveSafetyError):
        mineru._download_markdown_from_zip('https://example.invalid/bomb2.zip', str(tmp_path / 'b2'))
    partial = tmp_path / 'b2' / 'full.md'
    assert (not partial.exists()) or partial.stat().st_size <= 1024


def test_mineru_download_size_limit_not_retried(monkeypatch):
    import requests
    from bid_agent.infrastructure import mineru

    calls = []

    class _Resp:
        status_code = 200
        content = b'x' * 4096
        text = ''

    def fake_get(url, timeout=None):
        calls.append((url, timeout))
        return _Resp()

    monkeypatch.setenv('BID_MINERU_MAX_ZIP_BYTES', '1024')
    monkeypatch.setattr(mineru.requests, 'get', fake_get)
    with pytest.raises(mineru.ArchiveSafetyError, match='下载大小限制'):
        mineru._download_bytes('https://example.invalid/big.zip')
    assert len(calls) == 1


def test_mineru_valid_zip_still_extracts_and_reads_markdown(tmp_path, monkeypatch):
    from bid_agent.infrastructure import mineru

    payload = _zip_bytes([
        ('result/full.md', '# 封面\n\n预设正文\n'.encode('utf-8')),
        ('result/images/a.png', b'fake-png-bytes'),
    ])
    monkeypatch.setattr(mineru, '_download_bytes', lambda _url: payload)
    markdown = mineru._download_markdown_from_zip('https://example.invalid/ok.zip', str(tmp_path))
    assert '# 封面' in markdown and '预设正文' in markdown
    assert (tmp_path / 'mineru_result.zip').is_file()
    assert (tmp_path / 'result' / 'images' / 'a.png').read_bytes() == b'fake-png-bytes'


# ---------------------------------------------------------------------------
# Local object store, S3 cache and PG default privileges
# ---------------------------------------------------------------------------

def test_local_object_store_long_name_keeps_suffix_and_duplicate_put_idempotent(tmp_path):
    from bid_agent.infrastructure.object_store import LocalObjectStore

    store = LocalObjectStore(tmp_path)
    data = _docx_bytes('预设文档正文')
    long_name = ('预设很长的文件名' * 60) + '.docx'
    first = store.put(io.BytesIO(data), long_name)
    second = store.put(io.BytesIO(data), long_name)
    assert first['file_name'].endswith('.docx') and len(first['file_name']) <= 240
    assert first['object_key'] == second['object_key']
    assert store.path(first['object_key']).is_file()
    assert list(tmp_path.rglob('.upload-*')) == []


def test_s3_cache_concurrent_path_calls_use_unique_temp_files(tmp_path):
    import hashlib
    from bid_agent.infrastructure.object_store import LocalObjectStore
    from bid_agent.infrastructure.s3_store import S3ObjectStore

    payload = b'hello-concurrent-s3-object'
    digest = hashlib.sha256(payload).hexdigest()
    key = f'{digest[:2]}/{digest}.pdf'
    store = S3ObjectStore(
        endpoint='http://example.invalid', bucket='bid', access_key='k', secret_key='s',
        cache=LocalObjectStore(tmp_path),
    )

    def slow_request(*args, **kwargs):
        time.sleep(0.05)
        return payload

    store._request = slow_request
    results: list = []
    errors: list = []

    def worker():
        try:
            results.append(store.path(key).read_bytes())
        except Exception as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert not errors
    assert results == [payload] * 4
    assert list(tmp_path.rglob('*.part')) == []


def test_provision_runtime_emits_default_privileges(monkeypatch):
    from bid_agent.infrastructure import db_migrations

    class _Result:
        def __init__(self, first=None, scalars=None):
            self._first = first
            self._scalars = scalars or []

        def first(self):
            return self._first

        def scalar_one(self):
            return False

        def one(self):
            return (False, False, False)

        def scalars(self):
            return self

        def all(self):
            return self._scalars

    class _RawConn:
        def __init__(self):
            self.sql_texts = []

        def execute(self, clause, *args):
            self.sql_texts.append(str(clause))

    class _Conn:
        def __init__(self):
            self.driver = _RawConn()
            self.connection = type('C', (), {'driver_connection': self.driver})()

        def exec_driver_sql(self, sql, params=None):
            if 'pg_roles WHERE rolname' in sql:
                return _Result(first=None)
            if 'pg_auth_members' in sql:
                return _Result(first=None)
            if 'pg_tables' in sql:
                return _Result(scalars=[])
            return _Result()

    conn = _Conn()

    class _BeginCtx:
        def __enter__(self):
            return conn

        def __exit__(self, *exc):
            return False

    class _Engine:
        url = type('U', (), {
            'host': 'localhost', 'port': 5432, 'database': 'bid', 'username': 'migration_owner',
        })()

        def begin(self):
            return _BeginCtx()

    monkeypatch.setattr(db_migrations, 'postgres_engine', lambda url=None: _Engine())
    db_migrations.provision_runtime(
        'postgresql+psycopg://runtime_app:pw@localhost:5432/bid',
        'postgresql+psycopg://migration_owner:pw@localhost:5432/bid',
    )
    default_priv = [s for s in conn.driver.sql_texts if 'ALTER DEFAULT PRIVILEGES' in s]
    assert len(default_priv) == 2
    assert any('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES' in s for s in default_priv)
    assert any('GRANT USAGE, SELECT ON SEQUENCES' in s for s in default_priv)
