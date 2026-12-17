"""Cross-section consistency rule check."""
from bid_agent.compliance import checks
from bid_agent.compliance.runner import RULE_CHECKS
from bid_agent.compliance.types import CheckContext


def _section(section_id, key, title, body):
    return {
        'id': section_id,
        'section_key': key,
        'title': title,
        'body_markdown': body,
    }


def test_cross_section_consistency_flags_conflicting_facts():
    ctx = CheckContext(
        project_id='p1',
        bid_sections=[
            _section(
                's1', 'technical', '技术方案',
                '项目名称：政务信息化运维项目\n项目编号：CG-2026-001\n项目负责人：张三\n'
                '服务期限：12个月\n投标总报价：268万元\n投标人名称：示例科技有限公司\n',
            ),
            _section(
                's2', 'commercial', '商务响应',
                '项目名称：政务信息化运维项目\n项目编号：CG-2026-001\n项目负责人：李四\n'
                '服务期限：24个月\n投标总报价：280万元\n投标人名称：示例科技有限公司\n',
            ),
        ],
    )
    findings = checks.cross_section_consistency_check(ctx)
    titles = ' | '.join(finding.title for finding in findings)
    assert {finding.check_name for finding in findings} == {'cross_section_consistency'}
    assert '项目负责人' in titles
    assert '服务期限' in titles
    assert '投标总报价' in titles
    assert '投标人名称' not in titles
    assert '项目名称' not in titles
    assert '项目编号' not in titles
    assert all(finding.severity in {'high', 'medium'} for finding in findings)
    assert all(finding.detail and finding.evidence for finding in findings)


def test_cross_section_consistency_requires_two_drafted_sections():
    only_one = CheckContext(
        project_id='p2',
        bid_sections=[
            _section('s1', 'technical', '技术方案', '项目负责人：张三\n'),
            _section('s2', 'commercial', '商务响应', ''),
        ],
    )
    assert checks.cross_section_consistency_check(only_one) == []

    consistent = CheckContext(
        project_id='p3',
        bid_sections=[
            _section('s1', 'technical', '技术方案', '项目负责人：张三\n服务期限：12个月\n'),
            _section('s2', 'commercial', '商务响应', '项目负责人：张三\n服务期限：12个月\n'),
        ],
    )
    assert checks.cross_section_consistency_check(consistent) == []


def test_cross_section_check_is_registered_in_rule_checks():
    names = {name for name, _ in RULE_CHECKS}
    assert 'cross_section_consistency' in names