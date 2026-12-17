"""Canonical scoring identity, multi-package isolation and main-chain integration."""
import io
import json

from docx import Document

from bid_agent.core.identity import Principal
from bid_agent.repositories import requirements as requirement_repo
from bid_agent.repositories.platform import new_id, now, transaction
from bid_agent.services.evidence_section import generate_from_evidence
from bid_agent.services.requirement_extract import extract_and_store

USER = Principal('local', '__local__', True)


def _docx_bytes():
    document = Document()
    document.add_heading('招标公告', 1)
    document.add_paragraph('项目名称：多包评分样例项目。')
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


def _seed_project(client):
    project = client.post('/v1/projects', json={'title': '多包评分隔离样例'}).json()
    uploaded = client.post(
        f'/v1/projects/{project["id"]}/documents',
        files={
            'file': (
                'tender.docx',
                _docx_bytes(),
                'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            ),
        },
        data={'kind': 'tender'},
    )
    assert uploaded.status_code == 201, uploaded.text
    return project['id'], uploaded.json()['version']['id']


def _table(text, *, bid, page='64'):
    return {
        'id': bid,
        'type': 'table',
        'text': text,
        'page': page,
        'section_path': ['第四章 评标办法（综合评分法）'],
    }


def _text(text, *, bid, path=('第四章 评标办法（综合评分法）',)):
    return {'id': bid, 'type': 'section', 'text': text, 'page': None, 'section_path': list(path)}


def _multi_package_blocks(*, include_total=True):
    first = '\n'.join([
        '| 类别 | 评分内容 | 评分标准 | 分值范围 |',
        '| --- | --- | --- | --- |',
        '| 技术资信分 （70 分） | 业绩 | 每提供一个得1分，满分6分。提供合同扫描件。 | 0-6分 |',
        '| 价格分 （30 分） | 价格分统一采用低价优先法，满分30分。 |  |  |',
    ])
    second = '\n'.join([
        '| 类别 | 评分内容 | 评分标准 | 分值范围 |',
        '| --- | --- | --- | --- |',
        '| 技术资信分 （70 分） | 业绩 | 每提供一个得1分，满分6分。 | 0-6分 |',
        '| 价格分 （30 分） | 价格分统一采用低价优先法，满分30分。 |  |  |',
    ])
    blocks = [
        _text('第1 包：', bid='p1'),
        _table(first, bid='t1', page='64'),
        _text('第2 包：', bid='p2'),
        _table(second, bid='t2', page='67'),
    ]
    if include_total:
        blocks.append(_text(
            '本项目综合评分满分为 100 分。',
            bid='t_total',
            path=('第一章 招标公告',),
        ))
    return blocks


def _store_parsed_job(project_id, version_id, blocks):
    job_id = new_id('job')
    timestamp = now()
    with transaction(immediate=True) as conn:
        conn.execute(
            '''INSERT INTO jobs(id,project_id,document_version_id,kind,status,options_json,
                   idempotency_key,request_hash,created_by,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
            (
                job_id, project_id, version_id, 'parse', 'succeeded', '{}',
                f'parse-{version_id}', f'hash-{version_id}', 'local', timestamp, timestamp,
            ),
        )
        conn.execute(
            '''INSERT INTO parsed_documents(id,job_id,document_version_id,parser_version,result_json,created_at)
               VALUES(?,?,?,?,?,?)''',
            (
                new_id('pd'), job_id, version_id, 'test-parser',
                json.dumps({'blocks': blocks, 'sections': [], 'warnings': []}, ensure_ascii=False),
                timestamp,
            ),
        )
    return job_id


def test_extract_and_store_merges_canonical_scoring_items_across_packages(client):
    project_id, version_id = _seed_project(client)
    parsed = {'blocks': _multi_package_blocks(include_total=False), 'sections': []}
    saved, extractor_version = extract_and_store(
        project_id, version_id, None, parsed, USER,
    )
    scoring = [item for item in saved if item['category'] == 'scoring']
    assert extractor_version == 'b07-rule-v2'
    assert sorted((item['title'], item['normalized_value'], item['field_key'].split(':')[1]) for item in scoring) == sorted([
        ('业绩（第1包）', '6分', '第1包'),
        ('价格分（第1包）', '30分', '第1包'),
        ('业绩（第2包）', '6分', '第2包'),
        ('价格分（第2包）', '30分', '第2包'),
    ])
    assert len({item['field_key'] for item in scoring}) == 4
    assert len({item['id'] for item in scoring}) == 4
    assert all(item['raw_text'] for item in scoring)
    assert all(any(ref.get('block_id') for ref in item['source_refs']) for item in scoring)


def test_outline_matrix_analysis_and_gaps_isolate_same_title_packages(client):
    project_id, version_id = _seed_project(client)
    _store_parsed_job(project_id, version_id, _multi_package_blocks())
    requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='b07-rule-v2',
        user=USER,
        items=[
            {
                'category': 'scoring',
                'title': '业绩',
                'raw_text': '供货业绩：每提供一个得1分，最高得6分。',
                'normalized_value': '6分',
                'confidence': 0.7,
                'review_status': 'draft',
                'source_refs': [],
            },
            {
                'category': 'qualification',
                'title': '营业执照',
                'raw_text': '提供有效营业执照副本复印件。',
                'normalized_value': '有效营业执照',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [],
            },
        ],
    )
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline_response = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline_response.status_code == 200, outline_response.text
    outline = outline_response.json()
    section_titles = [section['title'] for section in outline['sections']]
    assert any('业绩（第1包）' in title for title in section_titles)
    assert any('业绩（第2包）' in title for title in section_titles)
    assert any('价格分（第1包）' in title for title in section_titles)
    assert any('价格分（第2包）' in title for title in section_titles)
    bid_id = outline['bid_version']['id']

    matrix_response = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert matrix_response.status_code == 200, matrix_response.text
    matrix_rows = matrix_response.json()['rows']
    scoring_rows = [row for row in matrix_rows if row['requirement_category'] == 'scoring']
    performance_rows = [row for row in scoring_rows if row['requirement_title'].startswith('业绩（')]
    assert len(performance_rows) == 2
    assert len({row['requirement_item_id'] for row in performance_rows}) == 2
    assert {row['requirement_field_key'].split(':')[1] for row in performance_rows} == {'第1包', '第2包'}

    analysis = client.get(f'/v1/bid-versions/{bid_id}/scoring-analysis').json()
    summary = analysis['summary']
    assert summary['source'] == 'parsed_table'
    assert summary['total_items'] == 4
    assert summary['total_score'] == 72.0
    assert summary['group_count'] == 2
    assert {group['group']: group['total_score'] for group in summary['groups']} == {'第1包': 36.0, '第2包': 36.0}
    assert summary['warnings'] and summary['warnings'][0]['code'] == 'group_total_incomplete'
    assert len(summary['warnings']) == 2
    assert {warning['group']: warning['missing_score'] for warning in summary['warnings']} == {
        '第1包': 64.0, '第2包': 64.0,
    }
    assert analysis['unmatched_requirement_scoring'] == []
    performance_items = [row for row in analysis['items'] if row['title'].startswith('业绩（')]
    assert len({row['id'] for row in performance_items}) == 2
    assert len({row['requirement_item_id'] for row in performance_items}) == 2
    assert {row['group'] for row in performance_items} == {'第1包', '第2包'}

    gaps = client.get(f'/v1/bid-versions/{bid_id}/material-gaps').json()
    scoring_gaps = [gap for gap in gaps['gaps'] if gap['category'] == 'scoring']
    performance_gaps = [gap for gap in scoring_gaps if gap['title'].startswith('业绩（')]
    assert len(performance_gaps) == 2
    assert len({gap['id'] for gap in performance_gaps}) == 2
    assert len({gap['requirement_item_id'] for gap in performance_gaps}) == 2
    assert {gap['group'] for gap in performance_gaps} == {'第1包', '第2包'}
    assert gaps['warnings'] and len(gaps['warnings']) == 2
    assert {warning['missing_score'] for warning in gaps['warnings']} == {64.0}

    # Section generation must receive the scoring criteria (not just the score unit).
    target_section = next(
        section for section in outline['bid_version']['sections']
        if section['title'].startswith('业绩（第1包）')
    )
    generated = generate_from_evidence(target_section['id'], USER)
    body = generated['section']['body_markdown']
    assert '业绩（第1包）' in body
    assert '6分' in body
    assert '每提供一个得1分' in body and '提供合同扫描件' in body


def test_scoring_analysis_surfaces_unmatched_requirement_scoring_and_fallback(client):
    project_id, version_id = _seed_project(client)
    _store_parsed_job(project_id, version_id, _multi_package_blocks(include_total=False))
    requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='b07-rule-v2',
        user=USER,
        items=[
            {
                'category': 'scoring',
                'title': '价格分',
                'raw_text': '低价优先法，满分30分。',
                'normalized_value': '30分',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [],
            },
            {
                'category': 'qualification',
                'title': '营业执照',
                'raw_text': '提供有效营业执照副本复印件。',
                'normalized_value': '有效营业执照',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [],
            },
        ],
    )
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    bid_id = outline.json()['bid_version']['id']
    analysis = client.get(f'/v1/bid-versions/{bid_id}/scoring-analysis').json()
    assert analysis['summary']['source'] == 'parsed_table'
    unmatched = analysis['unmatched_requirement_scoring']
    assert any(entry['title'] == '价格分' and entry['normalized_value'] == '30分' for entry in unmatched)