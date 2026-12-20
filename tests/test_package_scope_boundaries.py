"""P2-1 package scope boundary regressions (lists, ranges, 通用 false positives)."""
from bid_agent.analysis.mandatory_clauses import source_mandatory_clauses
from bid_agent.core.package_scope import (
    RANGE_TOO_LARGE_HINT,
    package_tokens,
    parse_text_scope,
    requirement_scope,
    section_allows_scope,
    section_scope_info,
    section_scope_pending,
)


def test_package_list_expressions_expand_all_members():
    assert package_tokens('第1、2包技术方案') == ['第1包', '第2包']
    assert package_tokens('第1包、2包') == ['第1包', '第2包']
    assert package_tokens('包1、包2') == ['第1包', '第2包']
    assert package_tokens('第一、二包') == ['第1包', '第2包']
    # Plain numeric list is not a package list.
    assert package_tokens('第1、2项') == []


def test_package_range_expands_or_marks_too_large_for_manual_confirmation():
    sixty = package_tokens('第1包至第60包')
    assert len(sixty) == 60
    assert sixty[0] == '第1包'
    assert sixty[-1] == '第60包'
    # Beyond MAX_EXPANDED_PACKAGE_RANGE: no endpoints-only guess.
    assert package_tokens('第1包至第500包') == []

    markdown = (
        '| 包号 | 要求 |\n'
        '| --- | --- |\n'
        '| 第1包至第500包 | ★必须提供原厂授权书。 |\n'
    )
    clauses = source_mandatory_clauses(markdown)
    assert clauses
    clause = clauses[0]
    assert clause['package'] is None
    assert clause['package_source'] == 'ambiguous'
    assert RANGE_TOO_LARGE_HINT in clause['package_candidates']

    small = source_mandatory_clauses(
        '| 包号 | 要求 |\n| --- | --- |\n| 第1包至第3包 | ★必须提供原厂授权书。 |\n'
    )[0]
    assert small['package_candidates'] == ['第1包', '第2包', '第3包']


def test_generic_ci_phrase_is_not_general_scope():
    assert parse_text_scope('通用串行总线技术方案')['scope'] == 'unknown'
    assert parse_text_scope('分包一年')['scope'] == 'unknown'
    assert parse_text_scope('适用于所有包 通用条款')['scope'] == 'general'
    assert parse_text_scope('第4包 通用技术要求：')['scope'] == 'single'


def test_package_5_clause_never_auto_matches_generic_bus_chapter():
    scope = requirement_scope({
        'field_key': 'clause:第5包:★:usb',
        'title': '★必须支持通用串行总线接口',
        'source_refs': [{'package': '第5包', 'marker': '★'}],
    })
    assert scope['scope'] == 'single'
    assert scope['packages'] == ['第5包']
    section = section_scope_info('通用串行总线技术方案')
    assert section['scope'] == 'unknown'
    assert section_allows_scope(scope, section) is False
    assert section_scope_pending(scope, section) is True

    # An explicitly general chapter still accepts any package clause.
    general_section = section_scope_info('通用技术条款')
    assert general_section['scope'] == 'general'
    assert section_allows_scope(scope, general_section) is True