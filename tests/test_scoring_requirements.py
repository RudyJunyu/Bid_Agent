"""Canonical scoring identity, multi-package isolation and main-chain integration."""
import base64
import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from docx import Document

from bid_agent.core.identity import Principal
from bid_agent.repositories import requirements as requirement_repo
from bid_agent.repositories.platform import new_id, now, transaction
from bid_agent.services import evidence_section
from bid_agent.services.evidence_section import generate_from_evidence
from bid_agent.services.requirement_extract import extract_and_store
from bid_agent.services.score_coverage import (
    build_aligned_outline,
    compute_score_coverage,
    is_active_for_generation,
    parse_score_value,
    scoring_matrix_from_requirements,
)
from bid_agent.services.scoring_requirements import (
    merge_scoring_items,
    sync_scoring_requirements,
)
from bid_agent.services.scoring_table import scoring_items_from_blocks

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

    bid_payload = outline['bid_version']
    sections = bid_payload['sections']

    def _section(prefix):
        return next(section for section in sections if section['title'].startswith(prefix))

    pkg1_perf = _section('业绩（第1包）')
    pkg2_perf = _section('业绩（第2包）')
    pkg1_price = _section('价格分（第1包）')
    pkg2_price = _section('价格分（第2包）')
    perf_by_group = {
        row['requirement_field_key'].split(':')[1]: row for row in performance_rows
    }
    assert perf_by_group['第1包']['section_id'] == pkg1_perf['id']
    assert perf_by_group['第2包']['section_id'] == pkg2_perf['id']
    assert perf_by_group['第2包']['section_title'] == pkg2_perf['title']
    price_rows = [row for row in scoring_rows if row['requirement_title'].startswith('价格分（')]
    price_by_group = {
        row['requirement_field_key'].split(':')[1]: row for row in price_rows
    }
    assert price_by_group['第1包']['section_id'] == pkg1_price['id']
    assert price_by_group['第2包']['section_id'] == pkg2_price['id']
    coverage = bid_payload['score_coverage']
    assert coverage['field_key_mapping'][perf_by_group['第2包']['requirement_field_key']] == (
        pkg2_perf['section_key']
    )
    assert coverage['requirement_mapping'][perf_by_group['第2包']['requirement_item_id']] == (
        pkg2_perf['section_key']
    )

    evidence1 = evidence_section.collect_evidence(
        project_id, USER, bid=bid_payload, section=pkg1_perf,
    )
    evidence2 = evidence_section.collect_evidence(
        project_id, USER, bid=bid_payload, section=pkg2_perf,
    )
    titles1 = {item['title'] for item in evidence1['items']}
    titles2 = {item['title'] for item in evidence2['items']}
    assert titles1 == {'业绩（第1包）'}
    assert titles2 == {'业绩（第2包）'}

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
    assert '业绩（第2包）' not in body

    generated2 = generate_from_evidence(pkg2_perf['id'], USER)
    body2 = generated2['section']['body_markdown']
    assert '业绩（第2包）' in body2
    assert '业绩（第1包）' not in body2
    assert '业绩（第1包）' not in {item['title'] for item in generated2['evidence']['items']}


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


def _multi_package_performance_only_blocks():
    table = '\n'.join([
        '| 类别 | 评分内容 | 评分标准 | 分值范围 |',
        '| --- | --- | --- | --- |',
        '| 技术资信分 （70 分） | 业绩 | 每提供一个得1分，满分6分。提供合同扫描件。 | 0-6分 |',
    ])
    return [
        _text('第1 包：', bid='p1'),
        _table(table, bid='t1', page='64'),
        _text('本项目综合评分满分为 100 分。', bid='total', path=('第一章 招标公告',)),
    ]


def test_outline_preview_is_read_only_and_protects_linked_legacy_responses(client):
    project_id, version_id = _seed_project(client)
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
                'raw_text': '每提供一个得1分，最高得6分。',
                'normalized_value': '6分',
                'confidence': 0.7,
                'review_status': 'draft',
                'source_refs': [],
            },
            {
                'category': 'scoring',
                'title': '价格分',
                'raw_text': '低价优先法，满分30分。',
                'normalized_value': '30分',
                'confidence': 0.7,
                'review_status': 'draft',
                'source_refs': [],
            },
        ],
    )
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    legacy_outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert legacy_outline.status_code == 200, legacy_outline.text
    legacy_bid_id = legacy_outline.json()['bid_version']['id']
    rebuilt = client.post(f'/v1/bid-versions/{legacy_bid_id}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    legacy_rows = [
        row for row in rebuilt.json()['rows'] if row['requirement_category'] == 'scoring'
    ]
    assert len(legacy_rows) == 2
    legacy_ids = {row['requirement_item_id'] for row in legacy_rows}
    for row in legacy_rows:
        seeded = client.patch(
            f'/v1/bid-sections/{row["section_id"]}',
            json={'body_markdown': f'{row["requirement_title"]}响应正文：按评分标准编制完整方案并附对应说明材料。'},
        )
        assert seeded.status_code == 200, seeded.text
        patched = client.patch(
            f'/v1/requirement-responses/{row["id"]}',
            json={
                'response_status': 'responded',
                'response_summary': '保留人工响应',
                'notes': 'manual',
            },
        )
        assert patched.status_code == 200, patched.text

    _store_parsed_job(project_id, version_id, _multi_package_performance_only_blocks())
    # save=false must not touch requirements, responses or bid versions.
    preview = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id, 'save': False},
    )
    assert preview.status_code == 200, preview.text
    assert 'bid_version' not in preview.json()
    assert any('业绩' in section['title'] for section in preview.json()['sections'])

    requirements_after_preview = client.get(
        f'/v1/document-versions/{version_id}/requirements',
    ).json()['items']
    preview_scoring = [
        item for item in requirements_after_preview if item['category'] == 'scoring'
    ]
    assert {item['id'] for item in preview_scoring} == legacy_ids
    assert all(item['review_status'] == 'draft' for item in preview_scoring)
    bids_after_preview = client.get(f'/v1/projects/{project_id}/bid-versions').json()
    assert len(bids_after_preview['bid_versions']) == 1
    response_after_preview = client.get(
        f'/v1/bid-versions/{legacy_bid_id}/response-matrix',
    ).json()
    assert {
        row['requirement_item_id']: (row['response_status'], row['notes'])
        for row in response_after_preview['rows']
        if row['requirement_category'] == 'scoring'
    } == {req_id: ('responded', 'manual') for req_id in legacy_ids}

    # A saved generation upgrades canonical items but preserves legacy linked
    # requirements as conflict and keeps the historical bid response intact.
    saved = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id, 'save': True},
    )
    assert saved.status_code == 200, saved.text
    new_bid_id = saved.json()['bid_version']['id']
    assert new_bid_id != legacy_bid_id
    assert all(
        '价格分' not in section['title']
        for section in saved.json()['sections']
    )
    requirements_after_save = client.get(
        f'/v1/document-versions/{version_id}/requirements',
    ).json()['items']
    scoring_after_save = [
        item for item in requirements_after_save if item['category'] == 'scoring'
    ]
    preserved = [item for item in scoring_after_save if item['id'] in legacy_ids]
    assert {item['id'] for item in preserved} == legacy_ids
    assert all(item['review_status'] == 'conflict' for item in preserved)
    assert any(
        item['review_status'] == 'draft' and '业绩' in item['title']
        for item in scoring_after_save
        if item['id'] not in legacy_ids
    )
    assert sync_scoring_requirements(
        project_id=project_id, document_version_id=version_id, user=USER,
    ) is None
    old_matrix = client.get(
        f'/v1/bid-versions/{legacy_bid_id}/response-matrix',
    ).json()
    old_responses = {
        row['requirement_item_id']: row
        for row in old_matrix['rows'] if row['requirement_category'] == 'scoring'
    }
    for req_id in legacy_ids:
        assert req_id in old_responses
        assert old_responses[req_id]['response_status'] == 'responded'
        assert old_responses[req_id]['notes'] == 'manual'
    # Rebuilding the old matrix keeps protected manual responses even though the
    # preserved conflict rows are excluded from auto-generated matrix targets.
    rebuilt_again = client.post(f'/v1/bid-versions/{legacy_bid_id}/response-matrix/rebuild')
    assert rebuilt_again.status_code == 200, rebuilt_again.text
    assert {
        row['requirement_item_id']: (row['response_status'], row['notes'])
        for row in rebuilt_again.json()['rows']
        if row['requirement_item_id'] in legacy_ids
    } == {req_id: ('responded', 'manual') for req_id in legacy_ids}


def test_rejected_scoring_item_stays_excluded_and_confirmed_score_is_used(client):
    project_id, version_id = _seed_project(client)
    _store_parsed_job(project_id, version_id, _multi_package_blocks())
    requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='b07-rule-v2',
        user=USER,
        items=[{
            'category': 'qualification',
            'title': '营业执照',
            'raw_text': '提供有效营业执照副本复印件。',
            'normalized_value': '有效营业执照',
            'confidence': 0.9,
            'review_status': 'confirmed',
            'source_refs': [],
        }],
    )
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    bid_id = outline.json()['bid_version']['id']
    items = client.get(f'/v1/document-versions/{version_id}/requirements').json()['items']
    scoring_by_title = {
        item['title']: item for item in items if item['category'] == 'scoring'
    }
    first = scoring_by_title['业绩（第1包）']
    second = scoring_by_title['业绩（第2包）']
    confirmed = client.post(
        f'/v1/requirements/{first["id"]}/review',
        json={'review_status': 'confirmed', 'normalized_value': '8分'},
    )
    assert confirmed.status_code == 200, confirmed.text
    rejected = client.post(
        f'/v1/requirements/{second["id"]}/review',
        json={'review_status': 'rejected', 'normalized_value': '不纳入本次响应', 'review_note': '人工核对不属于本次项目适用范围'},
    )
    assert rejected.status_code == 200, rejected.text

    analysis = client.get(f'/v1/bid-versions/{bid_id}/scoring-analysis').json()
    titles = [row['title'] for row in analysis['items']]
    assert '业绩（第1包）' in titles
    assert '业绩（第2包）' not in titles
    assert analysis['summary']['total_items'] == 3
    assert analysis['summary']['total_score'] == 68.0
    assert analysis['summary']['rejected_items'] == 1
    assert any(
        entry['id'] == second['id'] and entry['review_status'] == 'rejected'
        for entry in analysis['rejected_requirement_scoring']
    )
    adjusted = next(row for row in analysis['items'] if row['title'] == '业绩（第1包）')
    assert adjusted['max_score'] == 8.0
    assert adjusted['score_text'] == '8分'
    assert adjusted['original_max_score'] == 6.0
    assert adjusted['original_score_text'] == '6分'
    assert adjusted['score_source'] == 'human_confirmed'
    assert adjusted['human_adjusted'] is True
    assert adjusted['human_confirmed_value'] == '8分'

    gaps = client.get(f'/v1/bid-versions/{bid_id}/material-gaps').json()
    assert all(
        gap.get('requirement_item_id') != second['id']
        for gap in gaps['gaps']
        if gap['category'] == 'scoring'
    )


def test_partial_scoring_table_preserves_unmatched_legacy_candidates(client):
    parsed_entries = [
        {'title': '业绩', 'group': '', 'max_score': 6, 'criteria_raw': '每提供一个得1分，满分6分。'}
    ]
    merged = merge_scoring_items(
        [
            {
                'id': 'old_perf',
                'category': 'scoring',
                'title': '业绩',
                'raw_text': '每提供一个得1分，满分6分。',
                'normalized_value': '6分',
                'confidence': 0.7,
                'review_status': 'draft',
                'source_refs': [],
            },
            {
                'id': 'old_price',
                'category': 'scoring',
                'title': '价格分',
                'raw_text': '低价优先法，满分30分。',
                'normalized_value': '30分',
                'confidence': 0.7,
                'review_status': 'draft',
                'source_refs': [],
            },
        ],
        parsed_entries,
    )
    merged_scoring = [item for item in merged if item['category'] == 'scoring']
    assert not any(item.get('id') == 'old_perf' for item in merged_scoring)
    preserved_price = next(item for item in merged_scoring if item.get('id') == 'old_price')
    assert preserved_price['review_status'] == 'conflict'

    project_id, version_id = _seed_project(client)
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
                'raw_text': '每提供一个得1分，满分6分。',
                'normalized_value': '6分',
                'confidence': 0.7,
                'review_status': 'draft',
                'source_refs': [],
            },
            {
                'category': 'scoring',
                'title': '价格分',
                'raw_text': '低价优先法，满分30分。',
                'normalized_value': '30分',
                'confidence': 0.7,
                'review_status': 'draft',
                'source_refs': [],
            },
        ],
    )
    blocks = _multi_package_performance_only_blocks()
    assert len(scoring_items_from_blocks(blocks)) == 1
    _store_parsed_job(project_id, version_id, blocks)
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id, 'save': True},
    )
    assert outline.status_code == 200, outline.text
    section_titles = [section['title'] for section in outline.json()['sections']]
    assert any('业绩' in title for title in section_titles)
    assert all('价格分' not in title for title in section_titles)

    items = client.get(f'/v1/document-versions/{version_id}/requirements').json()['items']
    scoring = [item for item in items if item['category'] == 'scoring']
    preserved = [item for item in scoring if item['title'] == '价格分']
    assert len(preserved) == 1
    assert preserved[0]['review_status'] == 'conflict'
    assert any(item['title'] == '业绩' and item['review_status'] == 'draft' for item in scoring)

    analysis = client.get(
        f'/v1/bid-versions/{outline.json()["bid_version"]["id"]}/scoring-analysis',
    ).json()
    assert analysis['summary']['source'] == 'parsed_table'
    assert analysis['summary']['total_items'] == 1
    assert analysis['summary']['total_score'] == 6.0
    unmatched = analysis['unmatched_requirement_scoring']
    assert any(
        entry['title'] == '价格分'
        and entry['review_status'] == 'conflict'
        and entry['raw_text'] == '低价优先法，满分30分。'
        for entry in unmatched
    )
    assert any(
        warning['code'] == 'legacy_scoring_pending_review'
        for warning in analysis['summary']['warnings']
    )
    gaps = client.get(
        f'/v1/bid-versions/{outline.json()["bid_version"]["id"]}/material-gaps',
    ).json()
    assert any(
        warning['code'] == 'legacy_scoring_pending_review'
        for warning in gaps['warnings']
    )


def test_compute_score_coverage_does_not_fuzzy_match_across_packages():
    rows = [
        {'item': '业绩（第1包）', 'field_key': 'score:第1包:aaa', 'score': 6.0},
        {'item': '业绩（第2包）', 'field_key': 'score:第2包:bbb', 'score': 6.0},
    ]
    sections = [
        {'section_key': 'score_1', 'title': '业绩（第1包）（6分）'},
        {'section_key': 'score_2', 'title': '业绩（第2包）（6分）'},
    ]
    coverage = compute_score_coverage(rows, sections)
    assert coverage['mapping'] == {
        '业绩（第1包）': 'score_1',
        '业绩（第2包）': 'score_2',
    }
    # A package-specific scoring row must stay uncovered rather than borrow
    # the same-titled section of another package.
    missing_second = compute_score_coverage([rows[1]], [sections[0]])
    assert missing_second['mapping'] == {}
    assert missing_second['covered'] == 0
    assert missing_second['uncovered']


def test_score_parsing_and_outline_titles_share_one_effective_value():
    assert parse_score_value('每提供一个得1分，满分6分。') == 6.0
    assert parse_score_value('未提供不得分') is None
    cases = [
        ('8', 8.0, '8分'),
        ('8分', 8.0, '8分'),
        ('0', 0.0, '0分'),
        ('0分', 0.0, '0分'),
        ('8.5分', 8.5, '8.5分'),
    ]
    for raw_value, expected, formatted in cases:
        rows = scoring_matrix_from_requirements([{
            'id': f'req-{raw_value}',
            'category': 'scoring',
            'title': '业绩',
            'raw_text': '每提供一个得1分，满分6分。',
            'normalized_value': raw_value,
            'review_status': 'confirmed',
        }])
        assert rows[0]['score'] == expected
        outline = build_aligned_outline(project_name='样例', scoring_rows=rows)
        score_section = next(
            section for section in outline['sections']
            if section['section_key'] == 'score_1'
        )
        assert f'（{formatted}）' in score_section['title']


def test_confirmed_plain_zero_and_decimal_scores_stay_consistent_across_modules(client):
    project_id, version_id = _seed_project(client)
    _store_parsed_job(project_id, version_id, _multi_package_blocks(include_total=False))
    requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='b07-rule-v2',
        user=USER,
        items=[{
            'category': 'qualification',
            'title': '营业执照',
            'raw_text': '提供有效营业执照副本复印件。',
            'normalized_value': '有效营业执照',
            'confidence': 0.9,
            'review_status': 'confirmed',
            'source_refs': [],
        }],
    )
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    initial = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert initial.status_code == 200, initial.text
    bid_id = initial.json()['bid_version']['id']
    items = client.get(f'/v1/document-versions/{version_id}/requirements').json()['items']
    target = next(
        item for item in items
        if item['category'] == 'scoring' and item['title'] == '业绩（第1包）'
    )

    for raw_value, expected_score, expected_text in [
        ('8', 8.0, '8分'),
        ('0分', 0.0, '0分'),
        ('8.5分', 8.5, '8.5分'),
    ]:
        confirmed = client.post(
            f'/v1/requirements/{target["id"]}/review',
            json={'review_status': 'confirmed', 'normalized_value': raw_value},
        )
        assert confirmed.status_code == 200, confirmed.text

        analysis = client.get(f'/v1/bid-versions/{bid_id}/scoring-analysis').json()
        adjusted = next(
            row for row in analysis['items'] if row['title'] == '业绩（第1包）'
        )
        assert adjusted['max_score'] == expected_score
        assert adjusted['score_text'] == expected_text
        assert adjusted['score_source'] == 'human_confirmed'

        new_outline = client.post(
            f'/v1/projects/{project_id}/outline/from-requirements',
            json={'document_version_id': version_id, 'save': True},
        )
        assert new_outline.status_code == 200, new_outline.text
        new_bid = new_outline.json()['bid_version']
        section = next(
            item for item in new_bid['sections']
            if item['title'].startswith('业绩（第1包）')
        )
        assert f'（{expected_text}）' in section['title']

        rebuilt = client.post(f'/v1/bid-versions/{new_bid["id"]}/response-matrix/rebuild')
        assert rebuilt.status_code == 200, rebuilt.text
        matrix_row = next(
            row for row in rebuilt.json()['rows']
            if row['requirement_item_id'] == target['id']
        )
        assert matrix_row['section_id'] == section['id']
        assert matrix_row['section_title'] == section['title']

        evidence = evidence_section.collect_evidence(
            project_id, USER, bid=new_bid, section=section,
        )
        matching = [item for item in evidence['items'] if item['id'] == target['id']]
        assert matching
        assert matching[0]['value'].startswith(expected_text)


def test_rebuild_preserves_manual_fields_on_mapped_response_rows(client):
    project_id, version_id = _seed_project(client)
    requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='b07-rule-v2',
        user=USER,
        items=[
            {
                'category': 'qualification',
                'title': '营业执照',
                'raw_text': '提供有效营业执照副本复印件。',
                'normalized_value': '有效营业执照',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [],
            },
            {
                'category': 'technical',
                'title': '售后回访沟通方式',
                'raw_text': '售后回访沟通方式可由投标人与客户协商约定。',
                'normalized_value': '售后回访沟通方式',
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
    bid = outline.json()['bid_version']
    commercial = next(
        section for section in bid['sections'] if section['section_key'] == 'commercial'
    )
    first = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert first.status_code == 200, first.text
    row = next(
        item for item in first.json()['rows']
        if item['requirement_title'] == '售后回访沟通方式'
    )
    assert row['response_status'] == 'mapped'
    # Non-qualification row starts is_mandatory=False (False -> True -> False must all survive rebuild).
    assert bool(row['is_mandatory']) is False
    patched = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={
            'response_status': 'mapped',
            'notes': 'note only',
            'response_summary': 'manual summary',
            'section_id': commercial['id'],
            'is_mandatory': True,
            'missing_materials': ['人工补充材料'],
        },
    )
    assert patched.status_code == 200, patched.text

    rebuilt = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    kept = next(
        item for item in rebuilt.json()['rows'] if item['id'] == row['id']
    )
    assert kept['response_status'] == 'mapped'
    assert kept['notes'] == 'note only'
    assert kept['response_summary'] == 'manual summary'
    assert kept['section_id'] == commercial['id']
    assert kept['section_title'] == commercial['title']
    assert kept['is_mandatory'] is True
    assert '人工补充材料' in kept['missing_materials']

    patched_back = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'is_mandatory': False},
    )
    assert patched_back.status_code == 200, patched_back.text
    rebuilt_again = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuilt_again.status_code == 200, rebuilt_again.text
    kept_false = next(
        item for item in rebuilt_again.json()['rows'] if item['id'] == row['id']
    )
    assert kept_false['is_mandatory'] is False


def test_rejected_scoring_item_is_traceable_but_not_used_for_generation(client, monkeypatch):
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
                'title': '服务方案',
                'raw_text': '服务方案完整可行得10分。',
                'normalized_value': '10分',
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
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    bid = outline.json()['bid_version']
    bid_id = bid['id']
    first = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert first.status_code == 200, first.text
    items = client.get(f'/v1/document-versions/{version_id}/requirements').json()['items']
    rejected_target = next(
        item for item in items
        if item['category'] == 'scoring' and item['title'] == '业绩（第2包）'
    )
    legacy_conflict = next(
        item for item in items
        if item['category'] == 'scoring' and item['title'] == '服务方案'
    )
    assert legacy_conflict['review_status'] == 'conflict'
    assert is_active_for_generation(rejected_target) is True
    assert is_active_for_generation(legacy_conflict) is False

    row = next(
        item for item in first.json()['rows']
        if item['requirement_item_id'] == rejected_target['id']
    )
    patched = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={
            'response_status': 'missing_material',
            'notes': '历史人工记录',
            'response_summary': '保留人工响应',
        },
    )
    assert patched.status_code == 200, patched.text
    rejected = client.post(
        f'/v1/requirements/{rejected_target["id"]}/review',
        json={'review_status': 'rejected', 'normalized_value': '不纳入本次响应', 'review_note': '人工核对不属于本次项目适用范围'},
    )
    assert rejected.status_code == 200, rejected.text

    rebuilt = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    historical = next(
        item for item in rebuilt.json()['rows']
        if item['requirement_item_id'] == rejected_target['id']
    )
    assert historical['response_status'] == 'missing_material'
    assert historical['notes'] == '历史人工记录'
    assert historical['response_summary'] == '保留人工响应'
    assert is_active_for_generation(historical) is False

    pkg2_section = next(
        section for section in bid['sections']
        if section['title'].startswith('业绩（第2包）')
    )
    direct = evidence_section.collect_evidence(
        project_id, USER, bid=bid, section=pkg2_section,
    )
    assert all(
        item['id'] not in {rejected_target['id'], legacy_conflict['id']}
        for item in direct['items']
    )

    # Retrieval fallback must apply the same active-status and package filters.
    fresh_items = client.get(f'/v1/document-versions/{version_id}/requirements').json()['items']
    hits = [
        {'source_type': 'requirement', 'source_id': item['id']}
        for item in fresh_items
        if item['category'] == 'scoring'
    ]
    monkeypatch.setattr(
        evidence_section.responses, 'list_for_section', lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(
        evidence_section.evidence_search, 'search',
        lambda *args, **kwargs: {'hits': hits},
    )
    fallback = evidence_section.collect_evidence(
        project_id, USER, bid=bid, section=pkg2_section,
    )
    fallback_titles = {item['title'] for item in fallback['items']}
    assert '业绩（第2包）' not in fallback_titles
    assert '业绩（第1包）' not in fallback_titles
    assert '服务方案' not in fallback_titles
    assert '价格分（第1包）' not in fallback_titles
    assert fallback_titles == {'价格分（第2包）'}


def test_direct_reextract_preserves_unmatched_old_scoring_candidate(client):
    project_id, version_id = _seed_project(client)
    requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='b07-rule-v2',
        user=USER,
        items=[{
            'category': 'scoring',
            'title': '价格分',
            'raw_text': '低价优先法，满分30分。',
            'normalized_value': '30分',
            'confidence': 0.7,
            'review_status': 'draft',
            'source_refs': [],
        }],
    )
    before = client.get(f'/v1/document-versions/{version_id}/requirements').json()['items']
    old_price = next(item for item in before if item['category'] == 'scoring')

    parsed = {'blocks': _multi_package_performance_only_blocks(), 'sections': []}
    saved, _extractor_version = extract_and_store(
        project_id, version_id, None, parsed, USER,
    )
    scoring = [item for item in saved if item['category'] == 'scoring']
    price = next(item for item in scoring if item['title'] == '价格分')
    assert price['id'] == old_price['id']
    assert price['review_status'] == 'conflict'
    assert price['normalized_value'] == '30分'
    performance = next(item for item in scoring if item['title'] == '业绩')
    assert performance['review_status'] == 'draft'
    assert performance['normalized_value'] == '6分'
    persisted = client.get(f'/v1/document-versions/{version_id}/requirements').json()['items']
    persisted_scoring = {
        item['title']: item for item in persisted if item['category'] == 'scoring'
    }
    assert persisted_scoring['价格分']['id'] == old_price['id']
    assert persisted_scoring['价格分']['review_status'] == 'conflict'
    assert persisted_scoring['业绩']['review_status'] == 'draft'


def _seed_outline_bid(client):
    project_id, version_id = _seed_project(client)
    _store_parsed_job(project_id, version_id, _multi_package_blocks())
    requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='b07-rule-v2',
        user=USER,
        items=[{
            'category': 'qualification',
            'title': '营业执照',
            'raw_text': '提供有效营业执照副本复印件。',
            'normalized_value': '有效营业执照',
            'confidence': 0.9,
            'review_status': 'confirmed',
            'source_refs': [],
        }],
    )
    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    return project_id, version_id, outline.json()['bid_version']


def test_rebuild_corrects_legacy_cross_package_mapping_and_warns_manual_conflict(client):
    _project_id, _version_id, bid = _seed_outline_bid(client)
    sections = bid['sections']
    pkg1_perf = next(section for section in sections if section['title'].startswith('业绩（第1包）'))
    pkg2_perf = next(section for section in sections if section['title'].startswith('业绩（第2包）'))
    first = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert first.status_code == 200, first.text
    pkg2_row = next(
        row for row in first.json()['rows']
        if row['requirement_title'].startswith('业绩（第2包）')
    )
    assert pkg2_row['section_id'] == pkg2_perf['id']
    assert pkg2_row['section_link_source'] == 'auto'

    # Simulate a pre-v13 row carrying an old wrong auto mapping (no provenance).
    with transaction(immediate=True) as conn:
        conn.execute(
            '''UPDATE requirement_responses
               SET section_id=?, manual_fields_json=NULL, response_status='drafted'
               WHERE id=?''',
            (pkg1_perf['id'], pkg2_row['id']),
        )
    # Read-only scoring analysis already ignores the package-conflicting row link.
    before = client.get(f'/v1/bid-versions/{bid["id"]}/scoring-analysis').json()
    pkg2_analysis = next(row for row in before['items'] if row['title'] == '业绩（第2包）')
    assert pkg2_analysis['section_id'] == pkg2_perf['id']

    rebuilt = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    fixed = next(
        row for row in rebuilt.json()['rows']
        if row['requirement_item_id'] == pkg2_row['requirement_item_id']
    )
    assert fixed['section_id'] == pkg2_perf['id']
    assert fixed['section_link_source'] == 'auto'
    assert fixed['section_group_conflict'] is False
    assert fixed['response_status'] == 'mapped'
    assert '章节正文待补充' in fixed['missing_materials']

    # Manual moves are explicit; a manual cross-package conflict is kept + warned.
    patched = client.patch(
        f'/v1/requirement-responses/{pkg2_row["id"]}',
        json={'section_id': pkg1_perf['id']},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()['row']['section_link_source'] == 'manual'
    assert patched.json()['row']['section_group_conflict'] is True

    rebuilt_again = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuilt_again.status_code == 200, rebuilt_again.text
    payload = rebuilt_again.json()
    kept = next(
        row for row in payload['rows']
        if row['requirement_item_id'] == pkg2_row['requirement_item_id']
    )
    assert kept['section_id'] == pkg1_perf['id']
    assert kept['section_link_source'] == 'manual'
    assert kept['section_group_conflict'] is True
    assert '已保留人工指定章节' in kept['section_link_warning']
    assert any(
        warning['code'] == 'section_group_conflict'
        and warning['response_id'] == pkg2_row['id']
        for warning in payload['warnings']
    )
    # Analysis still resolves the requirement's own package section.
    after = client.get(f'/v1/bid-versions/{bid["id"]}/scoring-analysis').json()
    pkg2_after = next(row for row in after['items'] if row['title'] == '业绩（第2包）')
    assert pkg2_after['section_id'] == pkg2_perf['id']


def test_manual_section_move_recomputes_status_and_missing_materials(client):
    _project_id, _version_id, bid = _seed_outline_bid(client)
    sections = bid['sections']
    pkg1_perf = next(section for section in sections if section['title'].startswith('业绩（第1包）'))
    commercial = next(section for section in sections if section['section_key'] == 'commercial')
    first = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert first.status_code == 200, first.text
    row = next(
        item for item in first.json()['rows']
        if item['requirement_title'].startswith('业绩（第1包）')
    )

    saved = client.patch(
        f'/v1/bid-sections/{pkg1_perf["id"]}',
        json={'body_markdown': '业绩（第1包）实质正文：提供合同扫描件与验收证明。'},
    )
    assert saved.status_code == 200, saved.text
    drafted = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert drafted.status_code == 200, drafted.text
    drafted_row = next(
        item for item in drafted.json()['rows']
        if item['id'] == row['id']
    )
    assert drafted_row['response_status'] == 'drafted'
    assert drafted_row['section_has_body'] is True
    assert '章节正文待补充' not in drafted_row['missing_materials']

    moved = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': commercial['id']},
    )
    assert moved.status_code == 200, moved.text
    moved_row = moved.json()['row']
    assert moved_row['section_id'] == commercial['id']
    assert moved_row['section_link_source'] == 'manual'
    assert moved_row['section_has_body'] is False
    assert moved_row['response_status'] == 'mapped'
    assert '章节正文待补充' in moved_row['missing_materials']

    rebuilt = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    rebuilt_row = next(
        item for item in rebuilt.json()['rows']
        if item['id'] == row['id']
    )
    assert rebuilt_row['section_id'] == commercial['id']
    assert rebuilt_row['section_has_body'] is False
    assert rebuilt_row['response_status'] == 'mapped'
    assert '章节正文待补充' in rebuilt_row['missing_materials']

    filled = client.patch(
        f'/v1/bid-sections/{commercial["id"]}',
        json={'body_markdown': '商务响应实质正文：逐条响应商务条款。'},
    )
    assert filled.status_code == 200, filled.text
    rebuilt_again = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuilt_again.status_code == 200, rebuilt_again.text
    final_row = next(
        item for item in rebuilt_again.json()['rows']
        if item['id'] == row['id']
    )
    assert final_row['section_id'] == commercial['id']
    assert final_row['response_status'] == 'drafted'
    assert final_row['section_has_body'] is True
    assert '章节正文待补充' not in final_row['missing_materials']


def test_section_has_body_consistent_between_matrix_and_single_response(client):
    _project_id, _version_id, bid = _seed_outline_bid(client)
    section = next(item for item in bid['sections'] if item['section_key'] == 'qualification')
    rebuilt = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    row = rebuilt.json()['rows'][0]

    placeholder = '# 资格审查响应\n<!-- generated section -->\n【待补充】\n'
    assert client.patch(f'/v1/bid-sections/{section["id"]}', json={
        'body_markdown': placeholder,
    }).status_code == 200
    linked = client.patch(f'/v1/requirement-responses/{row["id"]}', json={
        'section_id': section['id'], 'notes': '核对空正文一致性',
    })
    assert linked.status_code == 200, linked.text
    assert linked.json()['row']['section_has_body'] is False
    matrix = client.get(f'/v1/bid-versions/{bid["id"]}/response-matrix').json()
    matrix_row = next(item for item in matrix['rows'] if item['id'] == row['id'])
    assert matrix_row['section_has_body'] is False

    assert client.patch(f'/v1/bid-sections/{section["id"]}', json={
        'body_markdown': '营业执照复印件已附，证照在有效期内。',
    }).status_code == 200
    matrix = client.get(f'/v1/bid-versions/{bid["id"]}/response-matrix').json()
    matrix_row = next(item for item in matrix['rows'] if item['id'] == row['id'])
    assert matrix_row['section_has_body'] is True
    linked = client.patch(f'/v1/requirement-responses/{row["id"]}', json={
        'notes': '核对实正文一致性',
    })
    assert linked.status_code == 200, linked.text
    assert linked.json()['row']['section_has_body'] is True


def test_consecutive_reextract_preserves_uncovered_canonical_scoring_drafts(client):
    project_id, version_id = _seed_project(client)
    full_parsed = {'blocks': _multi_package_blocks(include_total=False), 'sections': []}
    first, _extractor = extract_and_store(project_id, version_id, None, full_parsed, USER)
    first_scoring = {
        item['field_key']: item for item in first if item['category'] == 'scoring'
    }
    assert len(first_scoring) == 4
    assert all(item['review_status'] == 'draft' for item in first_scoring.values())
    assert all(key.startswith('score:') for key in first_scoring)

    partial_parsed = {'blocks': _multi_package_performance_only_blocks(), 'sections': []}
    second, _extractor = extract_and_store(project_id, version_id, None, partial_parsed, USER)
    second_scoring = {
        item['field_key']: item for item in second if item['category'] == 'scoring'
    }
    pkg1_perf_key = next(
        key for key in first_scoring if '业绩（第1包）' in first_scoring[key]['title']
    )
    refreshed = second_scoring[pkg1_perf_key]
    assert refreshed['id'] == first_scoring[pkg1_perf_key]['id']
    assert refreshed['review_status'] == 'draft'
    assert refreshed['review_note'] == ''

    for field_key, original in first_scoring.items():
        if field_key == pkg1_perf_key:
            continue
        preserved = second_scoring[field_key]
        assert preserved['id'] == original['id']
        assert preserved['review_status'] == 'conflict'
        assert preserved['raw_text'] == original['raw_text']
        assert preserved['normalized_value'] == original['normalized_value']
        assert preserved['source_refs'] == original['source_refs']
        assert preserved['review_note']
        assert '待人工核对' in preserved['review_note']

    persisted = client.get(f'/v1/document-versions/{version_id}/requirements').json()['items']
    persisted_scoring = {
        item['field_key']: item for item in persisted if item['category'] == 'scoring'
    }
    assert len(persisted_scoring) == 4
    conflicts = [
        item for item in persisted_scoring.values() if item['review_status'] == 'conflict'
    ]
    assert len(conflicts) == 3
    assert all(item['review_note'] and item['source_refs'] for item in conflicts)

    # A third partial re-extraction keeps the preserved conflicts traceable.
    third, _extractor = extract_and_store(project_id, version_id, None, partial_parsed, USER)
    third_scoring = {
        item['field_key']: item for item in third if item['category'] == 'scoring'
    }
    assert set(third_scoring) == set(first_scoring)
    assert sum(1 for item in third_scoring.values() if item['review_status'] == 'conflict') == 3


def test_sqlite_v14_migration_adds_content_hash_and_deviation_fields(tmp_path, monkeypatch):
    import sqlite3

    from bid_agent.infrastructure import db_connection
    from bid_agent.infrastructure.database import init_database
    from bid_agent.repositories.platform import init_platform_schema

    monkeypatch.setattr(db_connection, 'DATABASE_URL', '')
    path = tmp_path / 'v14.db'
    init_database(path)
    init_platform_schema(path)
    with sqlite3.connect(path) as conn:
        conn.execute('ALTER TABLE requirement_responses DROP COLUMN manual_fields_json')
        conn.execute('ALTER TABLE requirement_items DROP COLUMN review_note')
        conn.execute('ALTER TABLE compliance_runs DROP COLUMN content_hash')
        conn.execute('ALTER TABLE requirement_responses DROP COLUMN deviation_status')
        conn.execute('ALTER TABLE requirement_responses DROP COLUMN deviation_description')
        conn.execute('ALTER TABLE requirement_responses DROP COLUMN deviation_confirmed_by')
        conn.execute('ALTER TABLE requirement_responses DROP COLUMN deviation_confirmed_at')
        conn.execute('ALTER TABLE requirement_responses DROP COLUMN deviation_edited_by')
        conn.execute('ALTER TABLE requirement_responses DROP COLUMN deviation_edited_at')
        conn.execute('DELETE FROM requirement_rejection_requests')
        conn.execute('DROP TABLE requirement_rejection_requests')
        conn.execute('DELETE FROM platform_migrations WHERE version IN (13, 14, 15, 16)')
    init_platform_schema(path)
    init_platform_schema(path)
    with sqlite3.connect(path) as conn:
        response_columns = {
            row[1] for row in conn.execute('PRAGMA table_info(requirement_responses)').fetchall()
        }
        item_columns = {
            row[1] for row in conn.execute('PRAGMA table_info(requirement_items)').fetchall()
        }
        run_columns = {
            row[1] for row in conn.execute('PRAGMA table_info(compliance_runs)').fetchall()
        }
        assert 'manual_fields_json' in response_columns
        assert 'review_note' in item_columns
        assert {'deviation_status', 'deviation_description', 'deviation_confirmed_by',
                'deviation_confirmed_at', 'deviation_edited_by',
                'deviation_edited_at'} <= response_columns
        assert 'content_hash' in run_columns
        assert conn.execute('SELECT MAX(version) FROM platform_migrations').fetchone()[0] == 16
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='requirement_rejection_requests'"
        ).fetchone() is not None


def test_patch_legacy_response_after_v13_upgrade_without_matrix_rebuild(client):
    _project_id, _version_id, bid = _seed_outline_bid(client)
    first = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert first.status_code == 200, first.text
    row = next(
        item for item in first.json()['rows']
        if item['requirement_title'].startswith('业绩（第1包）')
    )
    original_section = row['section_id']
    # Simulate a historical row migrated from SQLite v12 to v13: the tracking
    # column exists but holds NULL until the first rebuild or edit.
    with transaction(immediate=True) as conn:
        conn.execute(
            '''UPDATE requirement_responses
               SET manual_fields_json=NULL, response_status='mapped',
                   response_summary='旧摘要', notes='旧备注'
               WHERE id=?''',
            (row['id'],),
        )

    patched = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'notes': '升级后首次修改备注'},
    )
    assert patched.status_code == 200, patched.text
    updated = patched.json()['row']
    assert updated['notes'] == '升级后首次修改备注'
    assert updated['response_summary'] == '旧摘要'
    assert updated['response_status'] == 'mapped'
    assert updated['section_id'] == original_section
    assert 'notes' in updated['manual_fields']
    assert 'response_status' not in updated['manual_fields']


def test_workspace_diff_patch_move_preserves_summary_and_notes(client):
    _project_id, _version_id, bid = _seed_outline_bid(client)
    sections = bid['sections']
    pkg1_perf = next(section for section in sections if section['title'].startswith('业绩（第1包）'))
    commercial = next(section for section in sections if section['section_key'] == 'commercial')
    first = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert first.status_code == 200, first.text
    row = next(
        item for item in first.json()['rows']
        if item['requirement_title'].startswith('业绩（第1包）')
    )
    saved = client.patch(
        f'/v1/bid-sections/{pkg1_perf["id"]}',
        json={'body_markdown': '业绩（第1包）实质正文：提供合同扫描件与验收证明。'},
    )
    assert saved.status_code == 200, saved.text
    drafted = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert drafted.status_code == 200, drafted.text
    drafted_row = next(item for item in drafted.json()['rows'] if item['id'] == row['id'])
    assert drafted_row['response_status'] == 'drafted'

    annotated = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'response_summary': '人工摘要', 'notes': '人工备注'},
    )
    assert annotated.status_code == 200, annotated.text
    assert annotated.json()['row']['response_summary'] == '人工摘要'
    assert annotated.json()['row']['notes'] == '人工备注'

    # Exact diff payload emitted by the workspace when only the section changed.
    moved = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': commercial['id'], 'clear_section': False},
    )
    assert moved.status_code == 200, moved.text
    moved_row = moved.json()['row']
    assert moved_row['section_id'] == commercial['id']
    assert moved_row['section_has_body'] is False
    assert moved_row['response_status'] == 'mapped'
    assert '章节正文待补充' in moved_row['missing_materials']
    assert moved_row['response_summary'] == '人工摘要'
    assert moved_row['notes'] == '人工备注'
    assert 'response_summary' in moved_row['manual_fields']
    assert 'notes' in moved_row['manual_fields']
    assert 'section_id' in moved_row['manual_fields']
    assert 'response_status' not in moved_row['manual_fields']

    rebuilt = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    rebuilt_row = next(item for item in rebuilt.json()['rows'] if item['id'] == row['id'])
    assert rebuilt_row['section_id'] == commercial['id']
    assert rebuilt_row['response_status'] == 'mapped'
    assert '章节正文待补充' in rebuilt_row['missing_materials']
    assert rebuilt_row['response_summary'] == '人工摘要'
    assert rebuilt_row['notes'] == '人工备注'


def test_unchanged_status_in_legacy_workspace_body_still_recomputes(client):
    _project_id, _version_id, bid = _seed_outline_bid(client)
    sections = bid['sections']
    pkg1_perf = next(section for section in sections if section['title'].startswith('业绩（第1包）'))
    commercial = next(section for section in sections if section['section_key'] == 'commercial')
    first = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert first.status_code == 200, first.text
    row = next(
        item for item in first.json()['rows']
        if item['requirement_title'].startswith('业绩（第1包）')
    )
    saved = client.patch(
        f'/v1/bid-sections/{pkg1_perf["id"]}',
        json={'body_markdown': '业绩（第1包）实质正文：提供合同扫描件与验收证明。'},
    )
    assert saved.status_code == 200, saved.text
    drafted = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert drafted.status_code == 200, drafted.text
    assert next(item for item in drafted.json()['rows'] if item['id'] == row['id'])['response_status'] == 'drafted'

    # Older cached workbench bundles sent the unchanged status together with the
    # new section; an unchanged status must not count as a manual override.
    moved = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={
            'response_status': 'drafted',
            'section_id': commercial['id'],
            'clear_section': False,
        },
    )
    assert moved.status_code == 200, moved.text
    moved_row = moved.json()['row']
    assert moved_row['response_status'] == 'mapped'
    assert '章节正文待补充' in moved_row['missing_materials']
    assert 'response_status' not in moved_row['manual_fields']


def test_notes_only_patch_does_not_lock_status_or_section(client):
    _project_id, _version_id, bid = _seed_outline_bid(client)
    sections = bid['sections']
    pkg2_perf = next(section for section in sections if section['title'].startswith('业绩（第2包）'))
    first = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert first.status_code == 200, first.text
    row = next(
        item for item in first.json()['rows']
        if item['requirement_title'].startswith('业绩（第2包）')
    )
    assert row['manual_fields'] == []
    assert row['section_link_source'] == 'auto'

    noted = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'notes': '仅修改备注'},
    )
    assert noted.status_code == 200, noted.text
    noted_row = noted.json()['row']
    assert noted_row['notes'] == '仅修改备注'
    assert noted_row['response_summary'] == row['response_summary']
    assert noted_row['response_status'] == row['response_status']
    assert noted_row['section_id'] == pkg2_perf['id']
    assert noted_row['manual_fields'] == ['notes']
    assert noted_row['section_link_source'] == 'auto'

    summarized = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'response_summary': '人工摘要'},
    )
    assert summarized.status_code == 200, summarized.text
    assert summarized.json()['row']['notes'] == '仅修改备注'
    assert summarized.json()['row']['response_summary'] == '人工摘要'
    assert sorted(summarized.json()['row']['manual_fields']) == ['notes', 'response_summary']

    saved = client.patch(
        f'/v1/bid-sections/{pkg2_perf["id"]}',
        json={'body_markdown': '业绩（第2包）实质正文：提供本包合同与验收材料。'},
    )
    assert saved.status_code == 200, saved.text
    rebuilt = client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    final_row = next(item for item in rebuilt.json()['rows'] if item['id'] == row['id'])
    assert final_row['response_status'] == 'drafted'
    assert final_row['section_id'] == pkg2_perf['id']
    assert final_row['response_summary'] == '人工摘要'
    assert final_row['notes'] == '仅修改备注'


def test_workspace_matrix_patch_body_contract():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js 不可用，跳过前端请求体契约测试')
    root = Path(__file__).resolve().parents[1]
    module_path = root / 'frontend' / 'web' / 'matrix-patch.js'
    workspace_source = (root / 'frontend' / 'web' / 'workspace.js').read_text(encoding='utf-8')
    assert 'buildMatrixPatch(row,' in workspace_source
    assert 'response_summary: notes.value.trim()' not in workspace_source
    encoded = base64.b64encode(module_path.read_bytes()).decode('ascii')
    script = f"""
import('data:text/javascript;base64,{encoded}').then((mod) => {{
  const row = {{
    response_status: 'drafted',
    section_id: 'sec-1',
    response_summary: '人工摘要',
    notes: '人工备注',
  }};
  const cases = {{
    section: mod.buildMatrixPatch(row, {{status: 'drafted', sectionId: 'sec-2', summary: '人工摘要', notes: '人工备注'}}),
    clear: mod.buildMatrixPatch(row, {{status: 'drafted', sectionId: '', summary: '人工摘要', notes: '人工备注'}}),
    notes: mod.buildMatrixPatch(row, {{status: 'drafted', sectionId: 'sec-1', summary: '人工摘要', notes: '新备注'}}),
    summary: mod.buildMatrixPatch(row, {{status: 'drafted', sectionId: 'sec-1', summary: '新摘要', notes: '人工备注'}}),
    status: mod.buildMatrixPatch(row, {{status: 'responded', sectionId: 'sec-1', summary: '人工摘要', notes: '人工备注'}}),
    unchanged: mod.buildMatrixPatch(row, {{status: 'drafted', sectionId: 'sec-1', summary: '人工摘要', notes: '人工备注'}}),
  }};
  console.log(JSON.stringify(cases));
}});
"""
    result = subprocess.run(
        [node, '--input-type=module', '-e', script],
        capture_output=True,
        text=True,
        encoding='utf-8',
        check=True,
    )
    cases = json.loads(result.stdout)
    assert cases['section'] == {'section_id': 'sec-2', 'clear_section': False}
    assert cases['clear'] == {'section_id': None, 'clear_section': True}
    assert cases['notes'] == {'notes': '新备注'}
    assert cases['summary'] == {'response_summary': '新摘要'}
    assert cases['status'] == {'response_status': 'responded'}
    assert cases['unchanged'] == {}


def test_workspace_matrix_dom_state_contract():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js 不可用，跳过工作台矩阵状态 DOM 模拟测试')
    root = Path(__file__).resolve().parents[1]
    script = root / 'tests' / 'workspace_matrix_dom.test.mjs'
    result = subprocess.run(
        [node, str(script)],
        cwd=root,
        capture_output=True,
        text=True,
        encoding='utf-8',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload['ok'] is True


def _same_title_dimension_blocks():
    table = "\n".join([
        "| 评分维度 | 评分项 | 分值 | 评分标准 |",
        "| --- | --- | --- | --- |",
        "| 履约能力 | 业绩 | 5 | 企业业绩 |",
        "| 服务 | 业绩 | 10 | 项目经理个人业绩 |",
    ])
    return [_text('第1 包：', bid='p1'), _table(table, bid='t1', page='39')]


def test_same_title_different_dimensions_creates_two_requirements_and_matrix_rows(client):
    project_id, version_id = _seed_project(client)
    blocks = _same_title_dimension_blocks()
    _store_parsed_job(project_id, version_id, blocks)
    saved, _ = extract_and_store(
        project_id, version_id, None, {'blocks': blocks, 'sections': []}, USER,
    )
    scoring = [item for item in saved if item['category'] == 'scoring']
    assert sorted(
        (item['title'], item['normalized_value'], item['raw_text']) for item in scoring
    ) == sorted([
        ('业绩', '5分', '企业业绩'),
        ('业绩', '10分', '项目经理个人业绩'),
    ])
    assert len({item['field_key'] for item in scoring}) == 2
    assert sum(parse_score_value(item['normalized_value']) for item in scoring) == 15.0

    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    bid_id = outline.json()['bid_version']['id']
    rebuilt = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    scoring_rows = [
        row for row in rebuilt.json()['rows'] if row['requirement_category'] == 'scoring'
    ]
    assert len(scoring_rows) == 2
    analysis = client.get(f'/v1/bid-versions/{bid_id}/scoring-analysis').json()
    assert analysis['summary']['total_items'] == 2
    assert analysis['summary']['total_score'] == 15.0


def test_identity_upgrade_reuses_legacy_group_title_draft(client):
    import hashlib

    project_id, version_id = _seed_project(client)
    legacy_key = 'score:第1包:' + hashlib.sha1('第1包|业绩'.encode('utf-8')).hexdigest()[:10]
    requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='b07-rule-v2',
        user=USER,
        items=[{
            'id': 'legacy_perf',
            'category': 'scoring',
            'field_key': legacy_key,
            'title': '业绩',
            'raw_text': '企业业绩',
            'normalized_value': '5分',
            'confidence': 0.9,
            'review_status': 'draft',
            'source_refs': [],
        }],
    )
    blocks = _same_title_dimension_blocks()
    _store_parsed_job(project_id, version_id, blocks)
    saved, _ = extract_and_store(
        project_id, version_id, None, {'blocks': blocks, 'sections': []}, USER,
    )
    scoring = [item for item in saved if item['category'] == 'scoring']
    assert len(scoring) == 2
    reused = next(item for item in scoring if item['id'] == 'legacy_perf')
    assert reused['field_key'] != legacy_key
    assert reused['raw_text'] == '企业业绩'
    assert reused['normalized_value'] == '5分'
    assert all(item['review_status'] == 'draft' for item in scoring)
    assert not any(item['review_status'] == 'conflict' for item in scoring)


@pytest.mark.parametrize('target', ['second', 'first', 'reject_first'])
def test_human_review_of_same_title_scoring_item_never_merges_other_identity(client, target):
    project_id, version_id = _seed_project(client)
    blocks = _same_title_dimension_blocks()
    _store_parsed_job(project_id, version_id, blocks)
    saved, _ = extract_and_store(
        project_id, version_id, None, {'blocks': blocks, 'sections': []}, USER,
    )
    scoring = [item for item in saved if item['category'] == 'scoring']
    first = next(item for item in scoring if item['raw_text'] == '企业业绩')
    second = next(item for item in scoring if item['raw_text'] == '项目经理个人业绩')
    assert first['id'] != second['id']
    assert first['field_key'] != second['field_key']
    if target == 'first':
        reviewed = first
        status = 'confirmed'
    elif target == 'second':
        reviewed = second
        status = 'confirmed'
    else:
        reviewed = first
        status = 'rejected'
    response = client.post(
        f'/v1/requirements/{reviewed["id"]}/review',
        json={
            'review_status': status,
            'normalized_value': reviewed['normalized_value'],
            'review_note': '人工核对驳回该评分候选' if status == 'rejected' else None,
        },
    )
    assert response.status_code == 200, response.text

    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    bid_id = outline.json()['bid_version']['id']
    rebuilt = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    scoring_rows = [
        row for row in rebuilt.json()['rows'] if row['requirement_category'] == 'scoring'
    ]
    analysis = client.get(f'/v1/bid-versions/{bid_id}/scoring-analysis').json()
    items = client.get(f'/v1/document-versions/{version_id}/requirements').json()['items']
    scoring_after = [item for item in items if item['category'] == 'scoring']
    if target == 'reject_first':
        assert len(scoring_rows) == 1
        assert scoring_rows[0]['requirement_title'] == '业绩'
        assert analysis['summary']['total_score'] == 10.0
        assert analysis['summary']['rejected_items'] == 1
    else:
        assert len(scoring_rows) == 2
        assert sorted(row['requirement_value'] for row in scoring_rows) == ['10分', '5分']
        assert analysis['summary']['total_items'] == 2
        assert analysis['summary']['total_score'] == 15.0
        assert analysis['summary']['estimated_total_score'] == 15.0
        confirmed_id = second['id'] if target == 'second' else first['id']
        confirmed = next(item for item in scoring_after if item['id'] == confirmed_id)
        assert confirmed['review_status'] == 'confirmed'
        # The human-confirmed row keeps its exact 10/5 value and is never
        # duplicated by the other same-title item.
        expected_value = '10分' if target == 'second' else '5分'
        assert confirmed['normalized_value'] == expected_value
    assert sync_scoring_requirements(
        project_id=project_id, document_version_id=version_id, user=USER,
    ) is None


def _identity_conflict_blocks():
    table = "\n".join([
        "| 评分维度 | 评分项 | 分值 | 评分标准 |",
        "| --- | --- | --- | --- |",
        "| 技术 | 业绩 | 5 | 企业业绩 |",
        "| 技术 | 业绩 | 10 | 项目经理个人业绩 |",
    ])
    return [_text('第1 包：', bid='p1'), _table(table, bid='t1', page='39')]


def test_identity_conflict_scoring_items_require_human_review_before_generation(client):
    project_id, version_id = _seed_project(client)
    blocks = _identity_conflict_blocks()
    _store_parsed_job(project_id, version_id, blocks)
    saved, _ = extract_and_store(
        project_id, version_id, None, {'blocks': blocks, 'sections': []}, USER,
    )
    scoring = [item for item in saved if item['category'] == 'scoring']
    assert len(scoring) == 2
    assert all(item['review_status'] == 'conflict' for item in scoring)
    assert all('歧义' in (item.get('review_note') or '') for item in scoring)

    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    assert not any(
        str(section.get('section_key') or '').startswith('score_')
        for section in outline.json()['bid_version']['sections']
    )
    bid_id = outline.json()['bid_version']['id']
    rebuilt = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    assert not any(
        row['requirement_category'] == 'scoring' for row in rebuilt.json()['rows']
    )
    analysis = client.get(f'/v1/bid-versions/{bid_id}/scoring-analysis').json()
    assert analysis['summary']['total_items'] == 0
    assert analysis['summary']['total_score'] == 0
    assert analysis['summary']['estimated_total_score'] == 15.0
    assert analysis['summary']['confirmed_total_score'] == 0
    assert analysis['summary']['pending_review_items'] == 2
    assert analysis['summary']['pending_review_total_score'] == 15.0
    assert len(analysis['pending_review_scoring']) == 2
    assert any(
        warning['code'] == 'scoring_identity_conflict_pending_review'
        for warning in analysis['summary']['warnings']
    )

    first = next(item for item in scoring if item['raw_text'] == '企业业绩')
    confirmed = client.post(
        f'/v1/requirements/{first["id"]}/review',
        json={'review_status': 'confirmed', 'normalized_value': '5分'},
    )
    assert confirmed.status_code == 200, confirmed.text
    rebuilt = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert rebuilt.status_code == 200, rebuilt.text
    scoring_rows = [
        row for row in rebuilt.json()['rows'] if row['requirement_category'] == 'scoring'
    ]
    assert len(scoring_rows) == 1
    assert scoring_rows[0]['requirement_value'] == '5分'
    analysis = client.get(f'/v1/bid-versions/{bid_id}/scoring-analysis').json()
    assert analysis['summary']['total_items'] == 1
    assert analysis['summary']['total_score'] == 5.0
    assert analysis['summary']['confirmed_total_score'] == 5.0
    assert analysis['summary']['estimated_total_score'] == 15.0
    assert analysis['summary']['pending_review_items'] == 1
    assert len(analysis['pending_review_scoring']) == 1