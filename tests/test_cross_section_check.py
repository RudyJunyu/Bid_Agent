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


def test_cross_section_consistency_ignores_same_section_variants():
    """Two different names inside one chapter are not a cross-section conflict."""
    ctx = CheckContext(
        project_id='p4',
        bid_sections=[
            _section('s1', 'technical', '技术方案', '项目负责人：张三\n项目经理：李四\n'),
            _section('s2', 'commercial', '商务响应', '本章不涉及负责人信息。\n'),
        ],
    )
    assert checks.cross_section_consistency_check(ctx) == []


def test_cross_section_consistency_normalizes_amount_and_period():
    ctx = CheckContext(
        project_id='p5',
        bid_sections=[
            _section(
                's1', 'technical', '技术方案',
                '投标总报价：100 万元\n服务期限：12个月\n项目编号：cg-2026-001\n',
            ),
            _section(
                's2', 'commercial', '商务响应',
                '投标总报价：100.00万元\n服务期限：1年\n项目编号：CG-2026-001\n',
            ),
        ],
    )
    assert checks.cross_section_consistency_check(ctx) == []

    months_vs_days = CheckContext(
        project_id='p6',
        bid_sections=[
            _section('s1', 'technical', '技术方案', '服务期限：30日历天\n'),
            _section('s2', 'commercial', '商务响应', '服务期限：30天\n'),
        ],
    )
    assert checks.cross_section_consistency_check(months_vs_days) == []


def test_cross_section_consistency_name_boundary_extracts_person_name():
    """“张三负责实施” must capture 张三, not 张三负责, and match “张三” in another chapter."""
    ctx = CheckContext(
        project_id='p7',
        bid_sections=[
            _section('s1', 'technical', '技术方案', '项目负责人：张三\n'),
            _section('s2', 'commercial', '商务响应', '项目负责人为张三负责实施。\n'),
        ],
    )
    assert checks.cross_section_consistency_check(ctx) == []

    conflict = CheckContext(
        project_id='p8',
        bid_sections=[
            _section('s1', 'technical', '技术方案', '项目负责人：张三\n'),
            _section('s2', 'commercial', '商务响应', '项目负责人为李四负责实施。\n'),
        ],
    )
    findings = checks.cross_section_consistency_check(conflict)
    assert [finding.title for finding in findings] == ['跨章节不一致：项目负责人（2 种写法）'] or any(
        '项目负责人' in finding.title for finding in findings
    )
    assert findings and findings[0].severity == 'high'


def test_pricing_check_ignores_reference_amounts_and_reports_distinct_values():
    reference_ctx = CheckContext(
        project_id='p9',
        outline_markdown=(
            '采购预算：300万元。投标总报价：268万元（大写：贰佰陆拾捌万元整）。'
            '合同金额：268万元；营业收入：5860万元。'
        ),
    )
    assert checks.pricing_check(reference_ctx) == []

    contract_only = CheckContext(
        project_id='p9b',
        outline_markdown='附件合同金额：268万元；审计报告营业收入：5860万元。',
    )
    assert checks.pricing_check(contract_only) == []

    conflict_ctx = CheckContext(
        project_id='p10',
        outline_markdown='投标总报价：268万元（大写：贰佰陆拾捌万元整）。报价总额：280万元。',
    )
    findings = checks.pricing_check(conflict_ctx)
    assert [finding.check_name for finding in findings] == ['pricing_check']
    assert '268' in findings[0].detail and '280' in findings[0].detail
    assert '2 种' in findings[0].detail


def test_cross_section_consistency_ignores_placeholders_and_linewrap_prefix():
    ctx = CheckContext(
        project_id='p13',
        bid_sections=[
            _section(
                's1', 'qualification', '资格证明文件',
                '项目名称：安徽水利水电职业技术学院文献管理\n> 系统升级和读者服务设备升级\n',
            ),
            _section(
                's2', 'commercial', '商务响应',
                '项目名称：安徽水利水电职业技术学院文献管理系统升级和读者服务设备升级\n',
            ),
            _section(
                's3', 'other', '其他材料',
                '项目名称：【待补充】）的招标文件（项目编号：【待补充】）\n',
            ),
        ],
    )
    assert checks.cross_section_consistency_check(ctx) == []


def test_cross_section_ignores_date_range_period_and_performance_project_names():
    ctx = CheckContext(
        project_id='p16',
        bid_sections=[
            _section(
                's1', 'cover', '封面与投标函',
                '项目名称：某市政务信息化运维项目\n服务期限：1年\n',
            ),
            _section(
                's2', 'score_1', '业绩（25分）',
                '### 业绩1\n- 项目名称：政务云平台运维服务项目\n'
                '- 合同编号：HT-2024-YS-018\n'
                '- 服务期限：2024年7月1日至2025年6月30日\n',
            ),
        ],
    )
    assert checks.cross_section_consistency_check(ctx) == []

    conflict = CheckContext(
        project_id='p17',
        bid_sections=[
            _section('s1', 'cover', '封面与投标函', '项目名称：某市政务信息化运维项目\n'),
            _section('s2', 'commercial', '商务响应', '项目名称：某市政务信息化运维二期项目\n'),
        ],
    )
    findings = checks.cross_section_consistency_check(conflict)
    assert any('项目名称' in finding.title for finding in findings)


def test_mandatory_check_ignores_scoring_prose_and_clause_catalog_labels():
    ctx = CheckContext(
        project_id='p14',
        requirements=[
            {
                'category': 'scoring',
                'review_status': 'conflict',
                'title': '1. 评标方法',
                'raw_text': '投标文件满足招标文件全部实质性要求……',
                'normalized_value': None,
            },
            {
                'category': 'scoring',
                'review_status': 'draft',
                'title': '2.3详细审查',
                'raw_text': '标注★的技术参数及要求，每满足或优于1项得3分……',
                'normalized_value': None,
            },
            {
                'category': 'commercial',
                'review_status': 'draft',
                'title': '（一）货物标识符号',
                'raw_text': '| 标识符号 | 代表意思 |\n| ★ | 评分项，详见评分办法 |',
                'normalized_value': None,
            },
            {
                'category': 'technical',
                'review_status': 'draft',
                'title': '7.系统扩展性要求：',
                'raw_text': '7.系统扩展性要求：\n（1）支持开放接口。\n| 1 | ▲文献管理系统升级 |',
                'normalized_value': None,
            },
            {
                'category': 'rejection',
                'review_status': 'draft',
                'title': '废标条款：不满足招标文件★号条款',
                'raw_text': '不满足招标文件★号条款的，投标无效。',
                'normalized_value': None,
            },
            {
                'category': 'qualification',
                'review_status': 'draft',
                'title': '资格要求：符合政府采购法第二十二条规定',
                'raw_text': '对招标文件的实质性要求作出响应……',
                'normalized_value': None,
            },
        ],
        bid_sections=[_section('s1', 'technical', '技术方案', '技术响应正文')],
    )
    assert checks.mandatory_star_check(ctx) == []


def test_mandatory_check_still_flags_missing_star_technical_requirement():
    ctx = CheckContext(
        project_id='p15',
        requirements=[{
            'category': 'technical',
            'review_status': 'draft',
            'title': '★故障响应时间',
            'normalized_value': '★故障响应时间不超过2小时',
            'raw_text': '★故障响应时间不超过2小时',
        }],
        bid_sections=[_section('s1', 'technical', '技术方案', '我方承诺快速响应。')],
    )
    findings = checks.mandatory_star_check(ctx)
    assert [finding.check_name for finding in findings] == ['mandatory_req_check']
    assert findings[0].severity == 'critical'

    structured = CheckContext(
        project_id='p18',
        requirements=[{
            'category': 'technical',
            'review_status': 'draft',
            'title': '故障响应时间',
            'normalized_value': '不超过2小时',
            'raw_text': '★故障响应时间不超过2小时',
        }],
        bid_sections=[_section('s1', 'technical', '技术方案', '我方承诺快速响应。')],
    )
    findings = checks.mandatory_star_check(structured)
    assert [finding.check_name for finding in findings] == ['mandatory_req_check']


def test_selfcheck_accepts_draft_requirements_without_false_noise():
    ctx = CheckContext(
        project_id='p11',
        requirements=[
            {'category': 'qualification', 'review_status': 'draft'},
            {'category': 'rejection', 'review_status': 'draft'},
        ],
        bid_sections=[
            {'id': 's1', 'title': '技术响应与实施方案', 'body_markdown': '正文'},
            {'id': 's2', 'title': '报价与价格组成', 'body_markdown': '正文'},
        ],
        response_matrix=[{'requirement_item_id': 'r1', 'response_status': 'responded'}],
    )
    assert checks.selfcheck_list(ctx) == []

    missing = CheckContext(
        project_id='p12',
        requirements=[{'category': 'qualification', 'review_status': 'draft'}],
        bid_sections=[
            {'id': 's1', 'title': '技术响应与实施方案', 'body_markdown': '正文'},
            {'id': 's2', 'title': '报价与价格组成', 'body_markdown': '正文'},
        ],
        response_matrix=[{'requirement_item_id': 'r1', 'response_status': 'responded'}],
    )
    findings = checks.selfcheck_list(missing)
    assert [finding.title for finding in findings] == ['自查未通过：废标条款已抽取']

def test_mandatory_check_flags_numbered_table_and_dotted_markers():
    ctx = CheckContext(
        project_id='p19',
        requirements=[
            {
                'category': 'technical',
                'review_status': 'draft',
                'title': '数据库双机热备',
                'raw_text': '1. ★数据库必须支持双机热备',
                'normalized_value': None,
            },
            {
                'category': 'technical',
                'review_status': 'draft',
                'title': '容灾能力',
                'raw_text': '3.2.1 ▲系统应具备容灾能力',
                'normalized_value': None,
            },
            {
                'category': 'commercial',
                'review_status': 'draft',
                'title': '（一）★数据库必须支持双机热备',
                'raw_text': '（一）★数据库必须支持双机热备',
                'normalized_value': None,
            },
            {
                'category': 'technical',
                'review_status': 'draft',
                'title': '安全要求',
                'raw_text': '| 12 | ★ | 必须满足…… |',
                'normalized_value': None,
            },
        ],
        bid_sections=[_section('s1', 'technical', '技术方案', '我方承诺快速响应。')],
    )
    findings = checks.mandatory_star_check(ctx)
    assert len(findings) == 4
    assert {finding.check_name for finding in findings} == {'mandatory_req_check'}
    assert all(finding.severity == 'critical' for finding in findings)
    assert all(not finding.detail.startswith(('1.', '3.2.1', '（一）', '|')) for finding in findings)

    # Numbered requirements that appear in drafted text are considered responded.
    responded = CheckContext(
        project_id='p20',
        requirements=[{
            'category': 'technical',
            'review_status': 'draft',
            'title': '数据库双机热备',
            'raw_text': '1. ★数据库必须支持双机热备',
            'normalized_value': '1. ★数据库必须支持双机热备',
        }],
        bid_sections=[_section('s1', 'technical', '技术方案', '数据库必须支持双机热备。')],
    )
    assert checks.mandatory_star_check(responded) == []


def test_cross_section_performance_context_does_not_mask_cover_or_bid_letter_conflict():
    ctx = CheckContext(
        project_id='p21',
        bid_sections=[
            _section('s1', 'cover', '封面', '项目名称：甲市运维项目\n'),
            _section(
                's2', 'cover', '投标函',
                '项目名称：乙市运维项目\n业绩证明见附件\n',
            ),
        ],
    )
    findings = checks.cross_section_consistency_check(ctx)
    assert any('项目名称' in finding.title for finding in findings)

    same_line = CheckContext(
        project_id='p22',
        bid_sections=[
            _section('s1', 'cover', '封面', '项目名称：甲市运维项目\n'),
            _section(
                's2', 'cover', '投标函',
                '项目名称：乙市运维项目，业绩证明见附件\n',
            ),
        ],
    )
    assert any(
        '项目名称' in finding.title
        for finding in checks.cross_section_consistency_check(same_line)
    )

    labeled_performance = CheckContext(
        project_id='p23',
        bid_sections=[
            _section('s1', 'cover', '封面与投标函', '项目名称：甲市运维项目\n'),
            _section(
                's2', 'technical', '技术方案',
                '- 业绩项目名称：丙市政务云运维项目（合同编号：HT-2024-001）\n',
            ),
        ],
    )
    assert checks.cross_section_consistency_check(labeled_performance) == []


def test_mandatory_check_ignores_leading_pipe_symbol_legend():
    ctx = CheckContext(
        project_id='p24',
        requirements=[{
            'category': 'technical',
            'review_status': 'draft',
            'title': '符号说明',
            'raw_text': '| ★ | 符号说明：表示实质性要求，不满足按无效投标处理 |',
            'normalized_value': None,
        }],
        bid_sections=[_section('s1', 'technical', '技术方案', '我方响应全部要求。')],
    )
    assert checks.mandatory_star_check(ctx) == []
