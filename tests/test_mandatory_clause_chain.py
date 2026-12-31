"""Clause-level ★／▲ extraction → requirement store → response matrix trace."""
import importlib
import io

from docx import Document

from bid_agent.core.identity import Principal
from bid_agent.core.package_scope import (
    parse_text_scope,
    package_tokens,
    requirement_scope,
    section_allows_scope,
    section_conflicts_scope,
    section_scope_info,
    section_scope_pending,
)
from bid_agent.repositories import requirements as requirement_repo
from bid_agent.repositories import responses as response_repo
from bid_agent.repositories.platform import transaction
from bid_agent.services import requirement_extract, response_matrix, score_coverage
from bid_agent.services.requirement_extract import extract_and_store
from bid_agent.services.score_coverage import group_from_field_key

USER = Principal('local', '__local__', True)


def _seed_project(client):
    project = client.post('/v1/projects', json={'title': '强制条款链路样例'}).json()
    document = Document()
    document.add_heading('招标公告', 1)
    document.add_paragraph('项目名称：强制条款链路样例。技术要求 20分。')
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
    return project['id'], uploaded.json()['version']['id']


def _parsed_with_mandatory_clauses():
    markdown = (
        '第1包 软件平台：\n'
        '★必须提供原厂授权书。\n'
        '▲必须支持双电源热插拔。\n'
        '\n'
        '第2包 数据服务：\n'
        '★必须提供原型演示视频。\n'
        '\n'
        '第2包至第3包：★必须提供售后服务承诺函。\n'
        '\n'
        '第1包 软件平台：\n'
        '★必须提供原厂授权书。\n'
    )
    return {
        'markdown': markdown,
        'sections': [
            {
                'index': 1,
                'title': '第1包 软件平台',
                'level': 2,
                'content': markdown,
                'markdown': markdown,
                'metadata': {'title_path': ['技术要求', '第1包 软件平台'], 'page_start': 12},
            },
        ],
        'blocks': [
            {
                'id': 'block_clause',
                'type': 'section',
                'text': markdown,
                'section_index': 1,
                'section_path': ['技术要求'],
                'page': 12,
            },
        ],
    }


def test_extract_creates_clause_items_with_traceable_source_metadata():
    items = requirement_extract.extract_requirements_from_parsed(
        project_id='prj_demo',
        document_version_id='dv_demo',
        job_id=None,
        parsed=_parsed_with_mandatory_clauses(),
    )
    clauses = [
        item for item in items
        if (item.field_key or '').startswith('clause:')
    ]
    # Two identical occurrences in package 1 stay distinct by field_key/line;
    # the package-range clause is kept with candidates but no single package.
    assert len(clauses) == 5
    assert len({item.field_key for item in clauses}) == 5
    assert all(item.category in {'technical', 'commercial'} for item in clauses)
    assert all('★' in item.title or '▲' in item.title for item in clauses)
    assert all(item.source_refs for item in clauses)

    p1 = [item for item in clauses if ':第1包:' in (item.field_key or '')]
    assert len(p1) == 3
    p1_duplicate = [item for item in p1 if '原厂授权书' in item.title]
    assert len(p1_duplicate) == 2
    assert {item.source_refs[0].line for item in p1_duplicate} == {2, 11}
    assert all(
        item.source_refs[0].package == '第1包'
        and item.source_refs[0].marker == '★'
        and item.source_refs[0].offset is not None
        for item in p1_duplicate
    )

    ranged = next(item for item in clauses if '售后服务承诺函' in item.title)
    assert ranged.field_key.startswith('clause:multi:第2包,第3包:★:')
    ref = ranged.source_refs[0]
    assert ref.package is None
    assert ref.package_candidates == ['第2包', '第3包']
    assert ref.package_source == 'prefix'
    assert not ranged.title.startswith('第2包')
    assert group_from_field_key(ranged.field_key) == ''


def test_clause_items_enter_response_matrix_with_package_and_source_trace(client):
    project_id, version_id = _seed_project(client)
    saved, _ = extract_and_store(
        project_id,
        version_id,
        None,
        _parsed_with_mandatory_clauses(),
        USER,
    )
    clauses = [item for item in saved if (item.get('field_key') or '').startswith('clause:')]
    assert len(clauses) == 5

    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    bid_id = outline.json()['bid_version']['id']
    matrix = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert matrix.status_code == 200, matrix.text
    rows = [
        row for row in matrix.json()['rows']
        if (row.get('requirement_field_key') or '').startswith('clause:')
    ]
    assert len(rows) == 5
    assert all(row['is_mandatory'] is True for row in rows)
    assert all(row['requirement_source_refs'] for row in rows)
    assert all(row['requirement_marker'] in {'★', '▲'} for row in rows)
    assert all(row['requirement_source_line'] for row in rows)
    assert all(row['requirement_source_offset'] is not None for row in rows)
    p1_rows = [row for row in rows if row['requirement_package'] == '第1包']
    assert len(p1_rows) == 3
    ranged = next(row for row in rows if '售后服务承诺函' in row['requirement_title'])
    assert ranged['requirement_package'] is None
    assert ranged['requirement_package_candidates'] == ['第2包', '第3包']


def test_clause_scope_identity_distinguishes_four_scopes_and_is_order_stable():
    base = {
        'marker': '★',
        'plain_text': '必须提供原厂授权书',
    }
    multi_ab = requirement_extract._mandatory_clause_field_key({
        **base, 'package': None,
        'package_candidates': ['第2包', '第1包'], 'package_source': 'prefix',
    })
    multi_ba = requirement_extract._mandatory_clause_field_key({
        **base, 'package': None,
        'package_candidates': ['第1包', '第2包'], 'package_source': 'prefix',
    })
    single = requirement_extract._mandatory_clause_field_key({
        **base, 'package': '第1包', 'package_candidates': ['第1包'],
        'package_source': 'inherited',
    })
    general = requirement_extract._mandatory_clause_field_key({
        **base, 'package': None, 'package_candidates': [],
        'package_source': 'general',
    })
    unknown = requirement_extract._mandatory_clause_field_key({
        **base, 'package': None, 'package_candidates': [],
        'package_source': None,
    })
    assert multi_ab == multi_ba
    assert multi_ab.startswith('clause:multi:第1包,第2包:★:')
    assert general.startswith('clause:general:★:')
    assert single.startswith('clause:第1包:★:')
    assert unknown.startswith('clause:unknown:★:')
    assert len({multi_ab, single, general, unknown}) == 4


def test_same_clause_body_in_different_scopes_keeps_distinct_identities():
    markdown = (
        '第1包 软件平台：\n'
        '★必须提供原厂授权书。\n'
        '\n'
        '第2包 数据服务：\n'
        '★必须提供原厂授权书。\n'
        '\n'
        '通用商务条款（不区分包号）：\n'
        '★必须提供原厂授权书。\n'
        '\n'
        '第1包至第2包：★必须提供原厂授权书。\n'
    )
    parsed = {'markdown': markdown, 'sections': [], 'blocks': []}
    first = requirement_extract.extract_requirements_from_parsed(
        project_id='prj_demo', document_version_id='dv_demo', job_id=None,
        parsed=parsed,
    )
    first_keys = {
        item.field_key for item in first if (item.field_key or '').startswith('clause:')
    }
    assert len(first_keys) == 4
    assert any(key.startswith('clause:第1包:') for key in first_keys)
    assert any(key.startswith('clause:第2包:') for key in first_keys)
    assert any(key.startswith('clause:general:') for key in first_keys)
    assert any(key.startswith('clause:multi:第1包,第2包:') for key in first_keys)

    # Reordering independent blocks must not change clause identities.
    reordered_blocks = [
        '通用商务条款（不区分包号）：\n★必须提供原厂授权书。',
        '第1包至第2包：★必须提供原厂授权书。',
        '第1包 软件平台：\n★必须提供原厂授权书。',
        '第2包 数据服务：\n★必须提供原厂授权书。',
    ]
    second = requirement_extract.extract_requirements_from_parsed(
        project_id='prj_demo', document_version_id='dv_demo', job_id=None,
        parsed={'markdown': '\n\n'.join(reordered_blocks), 'sections': [], 'blocks': []},
    )
    second_keys = {
        item.field_key for item in second if (item.field_key or '').startswith('clause:')
    }
    assert second_keys == first_keys


def test_response_matrix_scope_matching_blocks_cross_package_auto_binding():
    sections = [
        {'id': 's5', 'section_key': 'technical_p5', 'title': '第5包 技术方案'},
        {'id': 's1', 'section_key': 'technical_p1', 'title': '第1包 技术方案'},
        {'id': 'spub', 'section_key': 'technical', 'title': '技术方案'},
        {'id': 'sgen', 'section_key': 'general', 'title': '通用商务条款'},
    ]
    by_key = {section['section_key']: section for section in sections}

    def make_item(candidates, source, field_key):
        return {
            'id': 'req_scope',
            'category': 'technical',
            'title': '★必须提供原厂授权书',
            'normalized_value': '★必须提供原厂授权书。',
            'raw_text': '★必须提供原厂授权书。',
            'field_key': field_key,
            'source_refs': [{
                'marker': '★', 'package': None,
                'package_candidates': candidates,
                'package_source': source,
            }],
        }

    multi = make_item(
        ['第1包', '第2包'], 'prefix',
        'clause:multi:第1包,第2包:★:aaaaaaaaaaaa',
    )
    assert response_matrix._suggest_section(multi, sections, by_key, {}) is None
    assert response_matrix._section_conflicts(multi, sections[0]) is True
    multi_other = make_item(
        ['第3包', '第4包'], 'prefix',
        'clause:multi:第3包,第4包:★:bbbbbbbbbbbb',
    )
    assert response_matrix._suggest_section(multi_other, sections, by_key, {}) is None
    assert response_matrix._section_conflicts(multi_other, sections[0]) is True

    general = make_item([], 'general', 'clause:general:★:cccccccccccc')
    suggested_general = response_matrix._suggest_section(general, sections, by_key, {})
    # Only an explicitly general section is public; a plain untagged title is
    # unknown scope and must not be auto-treated as a public chapter.
    assert suggested_general and suggested_general['id'] == 'sgen'
    assert response_matrix._section_conflicts(general, sections[0]) is True
    assert response_matrix._section_conflicts(general, sections[2]) is False
    assert section_allows_scope(requirement_scope(general), '技术方案') is False

    unknown = make_item([], None, 'clause:unknown:★:dddddddddddd')
    assert response_matrix._suggest_section(unknown, sections, by_key, {}) is None
    assert response_matrix._section_conflicts(unknown, sections[0]) is True
    assert response_matrix._section_conflicts(unknown, sections[2]) is False
    info = requirement_scope(unknown)
    assert info['scope'] == 'unknown' and info['pending'] is True
    assert section_conflicts_scope(info, '') is False

    single = make_item(['第1包'], 'inherited', 'clause:第1包:★:eeeeeeeeeeee')
    single['title'] = '★技术方案 必须提供原厂授权书'
    single['normalized_value'] = single['title'] + '。'
    single['raw_text'] = single['normalized_value']
    suggested_single = response_matrix._suggest_section(single, sections, by_key, {})
    assert suggested_single and suggested_single['id'] == 's1'
    assert response_matrix._section_conflicts(single, sections[0]) is True
    # Untagged ("技术方案") section is unknown scope, never auto-public.
    assert section_allows_scope(requirement_scope(single), '技术方案') is False
    assert section_conflicts_scope(requirement_scope(single), '技术方案') is False
    # Legacy non-clause requirements keep unrestricted matching.
    legacy = {'category': 'technical', 'title': '售后服务承诺', 'field_key': 'qual:service'}
    assert response_matrix._suggest_section(legacy, sections, by_key, {})

    # Flattened matrix rows use the same scope rules, including pending state
    # for an undetermined clause linked to a package section.
    multi_row = response_repo._decorate_clause_trace(response_repo._decorate_section_link({
        'requirement_field_key': multi['field_key'],
        'requirement_title': multi['title'],
        'requirement_source_refs': multi['source_refs'],
        'section_title': '第5包 技术方案',
    }))
    assert multi_row['section_group_conflict'] is True
    assert multi_row['requirement_scope'] == 'multi'
    assert multi_row['requirement_scope_packages'] == ['第1包', '第2包']
    assert '第5包' in multi_row['section_link_warning']
    unknown_row = response_repo._decorate_section_link({
        'requirement_field_key': unknown['field_key'],
        'requirement_title': unknown['title'],
        'requirement_source_refs': unknown['source_refs'],
        'section_title': '技术方案',
    })
    assert unknown_row['section_link_pending_scope'] is True
    assert unknown_row['section_group_conflict'] is False
    assert '待人工确认' in unknown_row['section_link_warning']
    # Scoped clause linked to an unknown-scope section is flagged as pending.
    scope_pending_row = response_repo._decorate_section_link({
        'requirement_field_key': single['field_key'],
        'requirement_title': single['title'],
        'requirement_source_refs': single['source_refs'],
        'section_title': '技术方案',
    })
    assert scope_pending_row['section_scope'] == 'unknown'
    assert scope_pending_row['section_link_scope_pending'] is True
    assert '未识别出包号作用域' in scope_pending_row['section_link_warning']


def test_package_scope_aliases_lists_ranges_and_cross_package_blocking():
    """Reviewer repro: 第1包 clause must never auto-match 包5/第5标段/第五包 chapters."""
    single_p1 = {
        'id': 'req_p1',
        'category': 'technical',
        'title': '★必须提供授权书',
        'normalized_value': '★必须提供授权书。',
        'raw_text': '★必须提供授权书。',
        'field_key': 'clause:第1包:★:111111111111',
        'source_refs': [{
            'marker': '★', 'package': '第1包',
            'package_candidates': ['第1包'], 'package_source': 'prefix',
        }],
    }
    for index, title in enumerate((
        '第5包 必须提供授权书',
        '第五包 必须提供授权书',
        '包5 必须提供授权书',
        '第5标段 必须提供授权书',
        '标段五 必须提供授权书',
    )):
        sections = [{'id': f's{index}', 'section_key': f's{index}', 'title': title}]
        by_key = {f's{index}': sections[0]}
        assert section_scope_info(title) == {
            'scope': 'single', 'packages': ['第5包'],
            'package_label': '第5包', 'pending': False,
        }
        assert response_matrix._suggest_section(single_p1, sections, by_key, {}) is None
        assert response_matrix._section_conflicts(single_p1, sections[0]) is True

    multi_title = '第1包、第5包 必须提供授权书'
    multi_info = section_scope_info(multi_title)
    assert multi_info['scope'] == 'multi'
    assert multi_info['packages'] == ['第1包', '第5包']
    sections = [
        {'id': 'sm', 'section_key': 'sm', 'title': multi_title},
        {'id': 's1', 'section_key': 's1', 'title': '第1包 技术方案'},
        {'id': 's5', 'section_key': 's5', 'title': '第5标段 技术方案'},
    ]
    by_key = {section['section_key']: section for section in sections}
    # 第1包 requirement is covered by the multi-package section and by 第1包,
    # but not by the 第5标段 chapter.
    assert section_allows_scope(requirement_scope(single_p1), multi_info) is True
    assert response_matrix._section_conflicts(single_p1, sections[2]) is True
    # 第5包 requirement is blocked from 第1包 section and allowed in 第1包、第5包.
    single_p5 = {**single_p1, 'field_key': 'clause:第5包:★:222222222222', 'source_refs': [{
        'marker': '★', 'package': '第5标段',
        'package_candidates': ['第5标段'], 'package_source': 'prefix',
    }]}
    assert requirement_scope(single_p5)['packages'] == ['第5包']
    assert section_allows_scope(requirement_scope(single_p5), multi_info) is True
    assert response_matrix._section_conflicts(single_p5, sections[1]) is True
    # Range expression expands inclusively to a multi scope.
    assert package_tokens('第2包至第4包 技术方案') == ['第2包', '第3包', '第4包']
    assert parse_text_scope('第2包至第4包 技术方案')['scope'] == 'multi'
    assert parse_text_scope('适用于所有包 通用条款')['scope'] == 'general'
    assert parse_text_scope('技术方案')['scope'] == 'unknown'


def test_scoring_coverage_and_evidence_generation_use_unified_scope(tmp_path):
    """Scoring coverage blocks cross-package matches and never treats unknown as public."""
    scoring_rows = [{
        'seq': 1,
        'requirement_item_id': 'req_score_p1',
        'field_key': 'score:第1包:abc123',
        'item': '项目实施方案',
        'score': 10.0,
        'criteria': '提供实施方案',
        'suggested_section': 'technical',
        'review_status': 'draft',
    }]
    sections = [
        {'section_key': 's5', 'title': '包5 项目实施方案'},
        {'section_key': 's1', 'title': '第1包 项目实施方案'},
        {'section_key': 'sp', 'title': '项目实施方案'},
    ]
    coverage = score_coverage.compute_score_coverage(scoring_rows, sections)
    assert coverage['mapping'] == {'项目实施方案': 's1'}
    assert section_allows_scope(
        requirement_scope({'field_key': 'score:第1标段:abc', 'title': '项目实施方案', 'category': 'scoring'}),
        section_scope_info('第1包 项目实施方案'),
    ) is True
    assert section_allows_scope(
        requirement_scope({'field_key': 'score:第1包:abc', 'title': '项目实施方案', 'category': 'scoring'}),
        section_scope_info('包5 项目实施方案'),
    ) is False

    # Evidence collection: an auto link from a 第1包 clause into an unknown-scope
    # chapter must not feed generation; manual links and preserved legacy links
    # (existing chapters flagged scope_pending in the matrix) stay usable, while
    # an explicit package mismatch is refused for every link source.
    evidence_section = importlib.import_module('bid_agent.services.evidence_section')
    section_info = section_scope_info('技术方案')
    linked = []
    for link_source in ('auto', 'legacy', 'manual'):
        row = {
            'requirement_field_key': 'clause:第1包:★:333333333333',
            'requirement_title': '★必须提供授权书',
            'requirement_source_refs': [{
                'marker': '★', 'package': '第1包',
                'package_candidates': ['第1包'], 'package_source': 'prefix',
                'quote': '★必须提供授权书。',
            }],
            'section_link_source': link_source,
        }
        if evidence_section.row_scope_allowed(row, section_info):
            linked.append(link_source)
    assert linked == ['legacy', 'manual']
    package5_section = section_scope_info('包5 技术方案')
    for link_source in ('auto', 'legacy', 'manual'):
        assert evidence_section.row_scope_allowed({
            'requirement_field_key': 'clause:第1包:★:333333333333',
            'requirement_title': '★必须提供授权书',
            'requirement_source_refs': [{
                'marker': '★', 'package': '第1包',
                'package_candidates': ['第1包'], 'package_source': 'prefix',
            }],
            'section_link_source': link_source,
        }, package5_section) is False


def _parsed_reordered_clauses():
    markdown = (
        '第2包至第3包：★必须提供售后服务承诺函。\n'
        '\n'
        '第2包 数据服务：\n'
        '★必须提供原型演示视频。\n'
        '\n'
        '第1包 软件平台：\n'
        '★必须提供原厂授权书。\n'
        '▲必须支持双电源热插拔。\n'
        '\n'
        '第1包 软件平台：\n'
        '★必须提供原厂授权书。\n'
    )
    return {
        'markdown': markdown,
        'sections': [{
            'index': 1,
            'title': '第1包 软件平台',
            'level': 2,
            'content': markdown,
            'markdown': markdown,
            'metadata': {'title_path': ['技术要求', '第1包 软件平台'], 'page_start': 12},
        }],
        'blocks': [{
            'id': 'block_clause',
            'type': 'section',
            'text': markdown,
            'section_index': 1,
            'section_path': ['技术要求'],
            'page': 12,
        }],
    }


def test_reextract_after_hybrid_and_mixed_conflict_keeps_matrix_rows_stable(client):
    project_id, version_id = _seed_project(client)
    parsed = _parsed_with_mandatory_clauses()
    saved, extractor = extract_and_store(
        project_id, version_id, None, parsed, USER,
    )
    assert extractor == 'b07-rule-v2'
    clauses = [
        item for item in saved if (item.get('field_key') or '').startswith('clause:')
    ]
    assert len(clauses) == 5
    clause_keys = {item['field_key'] for item in clauses}

    client.post(f'/v1/projects/{project_id}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project_id}/outline/from-requirements',
        json={'document_version_id': version_id},
    )
    assert outline.status_code == 200, outline.text
    bid_id = outline.json()['bid_version']['id']
    first_matrix = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert first_matrix.status_code == 200, first_matrix.text
    first_rows = [
        row for row in first_matrix.json()['rows']
        if (row.get('requirement_field_key') or '').startswith('clause:')
    ]
    assert len(first_rows) == 5

    human_item = next(item for item in clauses if '原厂授权书' in item['title'])
    reviewed = client.post(
        f'/v1/requirements/{human_item["id"]}/review',
        json={'review_status': 'confirmed'},
    )
    assert reviewed.status_code == 200, reviewed.text
    human_row = next(row for row in first_rows if row['requirement_item_id'] == human_item['id'])
    human_section_id = human_row.get('section_id') or next(
        section['id']
        for section in client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
        if section['section_key'] == 'technical'
    )
    saved_body = client.patch(
        f'/v1/bid-sections/{human_section_id}',
        json={'body_markdown': '我方郑重承诺：中标后合同签订前提供制造商出具的原厂授权书原件扫描件并加盖公章。'},
    )
    assert saved_body.status_code == 200, saved_body.text
    responded = client.patch(
        f'/v1/requirement-responses/{human_row["id"]}',
        json={
            'response_status': 'responded',
            'section_id': human_section_id,
            'response_summary': '人工确认响应内容',
            'notes': '人工复核保留',
        },
    )
    assert responded.status_code == 200, responded.text
    response_id = human_row['id']

    # Simulate a hybrid refinement pass over the rule extraction.
    hybrid = requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=version_id,
        job_id=None,
        extractor_version='b07-hybrid-v1',
        items=saved,
        user=USER,
    )
    assert any(item.get('extractor_version') == 'b07-hybrid-v1' for item in hybrid)
    assert requirement_repo.latest_extractor_version(version_id, USER) == 'b07-hybrid-v1'

    # Inject a stale old-version conflict with a future updated_at, mimicking
    # the historical mixed-version database that caused clause rows to vanish.
    sample = clauses[0]
    with transaction(immediate=True) as conn:
        conn.execute(
            '''INSERT INTO requirement_items(
                   id,project_id,document_version_id,job_id,category,field_key,
                   title,raw_text,normalized_value,confidence,review_status,
                   review_note,source_refs_json,extractor_version,created_at,updated_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (
                'req_stale_conflict', project_id, version_id, None,
                'technical', 'clause:第9包:★:stale0000000', '★历史冲突条目',
                '历史冲突条目', '历史冲突条目', 0.5, 'conflict', '',
                '[]', 'b07-old-v0',
                '2026-01-01T00:00:00+00:00', '2099-01-01T00:00:00+00:00',
            ),
        )

    # Re-run the rule extractor with reordered clauses after the hybrid pass.
    refreshed, extractor_after = extract_and_store(
        project_id, version_id, None, _parsed_reordered_clauses(), USER,
    )
    assert extractor_after == 'b07-rule-v2'
    assert requirement_repo.latest_extractor_version(version_id, USER) == 'b07-rule-v2'
    refreshed_clauses = [
        item for item in refreshed if (item.get('field_key') or '').startswith('clause:')
    ]
    assert len(refreshed_clauses) == 5
    assert {item['field_key'] for item in refreshed_clauses} == clause_keys
    human_after = next(item for item in refreshed if item['id'] == human_item['id'])
    assert human_after['review_status'] == 'confirmed'

    current = requirement_repo.list_for_version(
        version_id, USER,
        extractor_version=requirement_repo.latest_extractor_version(version_id, USER),
    )
    assert all(item['id'] != 'req_stale_conflict' for item in current)

    for _ in range(3):
        rebuilt = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
        assert rebuilt.status_code == 200, rebuilt.text
        rows = rebuilt.json()['rows']
        clause_rows = [
            row for row in rows
            if (row.get('requirement_field_key') or '').startswith('clause:')
        ]
        assert len(clause_rows) == 5
        assert len({row['requirement_item_id'] for row in clause_rows}) == 5
        assert {row['requirement_field_key'] for row in clause_rows} == clause_keys
        kept = next(row for row in rows if row['id'] == response_id)
        assert kept['requirement_item_id'] == human_item['id']
        assert kept['response_status'] == 'responded'
        assert kept['response_summary'] == '人工确认响应内容'
    audit_all = requirement_repo.list_for_version(
        version_id, USER, extractor_version=None,
    )
    assert any(item['id'] == 'req_stale_conflict' for item in audit_all)