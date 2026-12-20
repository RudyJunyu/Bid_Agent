"""Round 7 regressions: unified body validity and split matrix statistics."""
from bid_agent.core.body_validity import (
    formal_body_problem,
    has_substantive_content,
)
from bid_agent.services.response_matrix import summarize

PLACEHOLDER_BODY = (
    '## 技术响应与实施方案\n\n'
    '【待补充】请在此填写本章响应要点、证据引用与企业材料对应说明。'
    '缺少企业侧事实时保留【待补充】，不要编造证书编号、金额或人员姓名。'
)


def test_seed_placeholder_template_is_not_substantive_content():
    assert has_substantive_content(PLACEHOLDER_BODY) is False
    assert formal_body_problem(PLACEHOLDER_BODY) == 'placeholder_body'
    assert has_substantive_content(
        '## 技术响应与实施方案\n\n我方承诺7×24小时值守，故障响应时间不超过2小时。'
    ) is True
    assert formal_body_problem(
        '## 技术响应与实施方案\n\n我方承诺7×24小时值守，故障响应时间不超过2小时。'
    ) is None
    # A pending placeholder annotation still blocks a formal response.
    assert formal_body_problem(
        '## 技术响应与实施方案\n\n我方承诺故障响应时间不超过2小时。\n【待补充】盖章页页码。'
    ) == 'pending_placeholder'


def test_mandatory_clause_requires_its_own_substantive_response_block():
    body = (
        '### 1. ★故障响应时间不超过2小时\n'
        '<!-- evidence-bind requirement_id=r1 -->\n'
        '我方承诺7×24小时值守，故障响应时间不超过2小时并留有备件。\n\n'
        '### 2. ★维修恢复时间不超过6小时\n'
        '<!-- evidence-bind requirement_id=r2 -->\n'
        '【待补充】请在此填写本章响应要点、证据引用与企业材料对应说明。'
        '缺少企业侧事实时保留【待补充】，不要编造证书编号、金额或人员姓名。\n'
    )
    assert formal_body_problem(
        body,
        requirement_id='r1',
        requirement_title='★故障响应时间不超过2小时',
    ) is None
    assert formal_body_problem(
        body,
        requirement_id='r2',
        requirement_title='★维修恢复时间不超过6小时',
    ) == 'placeholder_clause_block'
    # Another clause's body must not be borrowed when this clause has no block.
    assert formal_body_problem(
        body,
        requirement_id='r3',
        requirement_title='★备件到场时间不超过12小时',
    ) == 'missing_clause_block'


def test_matrix_summary_splits_mapping_draft_formal_and_evidence_rates():
    rows = [
        {
            'is_mandatory': True, 'response_status': 'drafted', 'section_id': 's1',
            'section_has_body': True, 'formal_body_problem': 'pending_placeholder',
            'missing_materials': [],
        },
        {
            'is_mandatory': True, 'response_status': 'responded', 'section_id': 's1',
            'section_has_body': True, 'formal_body_problem': None,
            'missing_materials': [],
        },
        {
            'is_mandatory': False, 'response_status': 'mapped', 'section_id': None,
            'section_has_body': False, 'formal_body_problem': None,
        },
        {
            'is_mandatory': True, 'response_status': 'responded', 'section_id': 's2',
            'section_has_body': True, 'formal_body_problem': None,
            'missing_materials': ['厂家授权书'],
        },
    ]
    summary = summarize(rows)
    assert summary['section_mapping_rate'] == 0.75
    assert summary['draft_coverage_rate'] == 0.75
    assert summary['formal_response_rate'] == 0.5
    assert summary['evidence_sufficient_rate'] == 0.25
    assert summary['mandatory_total'] == 3
    # Drafted placeholder and missing-material response are NOT formally closed.
    assert summary['mandatory_open'] == 2


def test_drafted_placeholder_does_not_count_as_closed_mandatory():
    rows = [{
        'is_mandatory': True, 'response_status': 'drafted', 'section_id': 's1',
        'section_has_body': False, 'formal_body_problem': 'placeholder_body',
        'missing_materials': [],
    }]
    summary = summarize(rows)
    assert summary['draft_coverage_rate'] == 1.0
    assert summary['formal_response_rate'] == 0.0
    assert summary['mandatory_open'] == 1