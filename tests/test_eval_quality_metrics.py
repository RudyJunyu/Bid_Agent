"""Evaluation helpers for offline quality metrics."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    path = ROOT / 'scripts' / f'{name}.py'
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_labeled_fact_rate_counts_placeholders_and_blank_values():
    module = _load_script('eval_quality_metrics')
    stats = module.labeled_fact_stats([
        '项目名称：甲市运维项目\n投标人名称：【待补充】\n投标总报价：100万元\n',
        '证书编号：\n- 服务期限：。【待补充】\n',
    ])
    assert stats['total'] == 5
    assert stats['missing'] == 3
    assert stats['rate'] == 0.6


def test_duplicate_paragraph_stats_detects_repeated_blocks():
    module = _load_script('eval_quality_metrics')
    repeated = '我方提供七乘二十四小时运维值班与应急响应服务，确保系统稳定运行。'
    stats = module.duplicate_paragraph_stats([
        f'{repeated}\n{repeated}\n唯一段落：我方还提供季度巡检、演练报告与培训服务。\n短行\n',
    ])
    assert stats['paragraphs'] == 3
    assert stats['duplicates'] == 1
    assert stats['ratio'] == 0.3333


def test_unevidenced_facts_flags_numbers_not_in_source_corpus():
    module = _load_script('eval_quality_metrics')
    stats = module.unevidenced_fact_stats(
        ['金额 50万元，服务期限 12个月，另承诺 99万元。'],
        '服务期限 12个月，预算 50万元。',
    )
    assert stats['total_fact_tokens'] == 3
    assert stats['unevidenced'] == 1
    assert stats['samples'] == ['99万元']


def test_scoring_rule_with_star_in_title_is_not_a_mandatory_clause():
    from bid_agent.compliance import checks

    scoring = {
        'id': 'req_score_star',
        'category': 'scoring',
        'title': '★项条款响应情况（第2包）',
        'normalized_value': '45分',
        'raw_text': '★项条款共有15项，每项3分，满分45分。',
        'review_status': 'confirmed',
    }
    assert checks._is_mandatory_marker_item(scoring) is False
    clause = {
        'id': 'req_star_clause',
        'category': 'technical',
        'title': '★实质性技术条款',
        'normalized_value': '★1、所投设备须满足射频参数要求',
        'raw_text': '',
        'review_status': 'confirmed',
    }
    assert checks._is_mandatory_marker_item(clause) is True


def test_mandatory_clause_stats_zero_denominator_is_not_100_percent():
    module = _load_script('eval_quality_metrics')
    scoring = {
        'id': 'req_score_star',
        'category': 'scoring',
        'title': '★项条款响应情况（第2包）',
        'normalized_value': '45分',
        'raw_text': '满分45分',
        'review_status': 'confirmed',
    }
    stats = module.mandatory_clause_stats([scoring], {'req_score_star': {'response_status': 'drafted'}})
    assert stats['total'] == 0
    assert stats['rate'] is None
    assert stats['status'] == 'not_detected'
    assert stats['display'] == '未检出／无法评估'
    rules = module.scoring_rule_stats([scoring], {'req_score_star': {'response_status': 'drafted'}})
    assert rules['total'] == 1
    assert rules['drafted'] == 1
    assert rules['draft_covered'] == 1
    assert rules['draft_coverage_rate'] == 1.0
    assert rules['formal_responded'] == 0
    assert rules['formal_response_rate'] == 0.0
    assert rules['waived'] == 0
    assert rules['content_material_complete'] is None
    assert rules['content_material_completeness_rate'] is None
    assert rules['evidence_sufficient_count'] is None
    assert rules['evidence_sufficient_rate'] is None


def test_scoring_rule_stats_separate_draft_formal_waived_and_evidence():
    module = _load_script('eval_quality_metrics')
    rules = [
        {
            'id': 's1', 'category': 'scoring', 'title': '评分1',
            'review_status': 'confirmed',
        },
        {
            'id': 's2', 'category': 'scoring', 'title': '评分2',
            'review_status': 'confirmed',
        },
        {
            'id': 's3', 'category': 'scoring', 'title': '评分3',
            'review_status': 'confirmed',
        },
        {
            'id': 's4', 'category': 'scoring', 'title': '评分4',
            'review_status': 'confirmed',
        },
    ]
    responses = {
        's1': {
            'response_status': 'drafted', 'section_id': 'sec1',
            'missing_materials_json': '[]',
        },
        's2': {
            'response_status': 'responded', 'section_id': 'sec2',
            'missing_materials_json': '[]',
        },
        's3': {
            'response_status': 'waived', 'section_id': '',
            'missing_materials_json': '',
        },
        's4': {
            'response_status': 'drafted', 'section_id': 'sec4',
            'missing_materials_json': '["缺少盖章页"]',
        },
    }
    sections = {
        'sec1': {'id': 'sec1', 'body_markdown': '已生成的实质正文内容。'},
        'sec2': {'id': 'sec2', 'body_markdown': '正式响应正文内容。'},
        'sec4': {'id': 'sec4', 'body_markdown': '正文仍含【待补充】。'},
    }
    stats = module.scoring_rule_stats(rules, responses, sections)
    assert stats['total'] == 4
    assert stats['draft_covered'] == 4
    assert stats['draft_coverage_rate'] == 1.0
    assert stats['formal_responded'] == 1
    assert stats['formal_response_rate'] == 0.25
    assert stats['waived'] == 1
    assert stats['valid_waiver_count'] == 0
    assert stats['invalid_waiver_count'] == 1
    assert stats['waived_rate'] == 0.25
    assert stats['content_material_complete'] == 2
    assert stats['content_material_completeness_rate'] == 0.5
    assert stats['evidence_sufficient_count'] == 0
    # The responded rule has body text but no traceable evidence -> manual review.
    assert stats['manual_review_count'] == 1
    assert stats['response_status_counts'] == {
        'drafted': 2, 'responded': 1, 'waived': 1,
    }


def test_scoring_rule_body_material_completeness_excludes_uncovered_and_renames_evidence():
    module = _load_script('eval_quality_metrics')
    rules = [
        {
            'id': 's1', 'category': 'scoring', 'title': '评分1',
            'review_status': 'confirmed',
        },
        {
            'id': 's2', 'category': 'scoring', 'title': '评分2',
            'review_status': 'confirmed',
        },
    ]
    responses = {
        's1': {
            'response_status': 'uncovered', 'section_id': 'sec1',
            'missing_materials_json': '[]',
        },
        's2': {
            'response_status': 'drafted', 'section_id': 'sec2',
            'missing_materials_json': '[]',
        },
    }
    sections = {
        'sec1': {'id': 'sec1', 'body_markdown': '我们将提供优质服务。'},
        'sec2': {'id': 'sec2', 'body_markdown': '我们将提供优质服务。'},
    }
    stats = module.scoring_rule_stats(rules, responses, sections)
    # Uncovered response is never counted as complete even if a section body
    # happens to exist; generic prose only measures body/material completeness,
    # not evidence sufficiency.
    assert stats['content_material_complete'] == 1
    assert stats['content_material_completeness_rate'] == 0.5
    # Evidence sufficiency is reported separately and stays 0: drafted prose
    # without linked evidence can never be "evidence sufficient".
    assert stats['evidence_sufficient_count'] == 0
    assert stats['evidence_sufficient_rate'] == 0.0
    assert 'evidence_sufficiency_rate' not in stats
    assert '不等同证据充分' in stats['note']


def test_mandatory_clause_stats_requires_matrix_response_and_text_check():
    module = _load_script('eval_quality_metrics')
    first = {
        'id': 'clause_1', 'category': 'technical', 'title': '★条款一',
        'normalized_value': '★条款一内容', 'raw_text': '', 'review_status': 'confirmed',
    }
    second = {
        'id': 'clause_2', 'category': 'commercial', 'title': '▲条款二',
        'normalized_value': '▲条款二内容', 'raw_text': '', 'review_status': 'confirmed',
    }
    stats = module.mandatory_clause_stats(
        [first, second],
        {'clause_1': {'response_status': 'responded'}, 'clause_2': {'response_status': 'drafted'}},
        star_missing_ids={'clause_2'},
    )
    assert stats['total'] == 2
    assert stats['responded'] == 1
    assert stats['missing'] == 1
    assert stats['rate'] == 0.5
    assert stats['status'] == 'evaluated'


def test_mandatory_clause_stats_splits_loose_formal_waived_and_content_evidence():
    module = _load_script('eval_quality_metrics')
    requirements = [
        {
            'id': 'c1', 'category': 'technical', 'title': '★草稿条款',
            'normalized_value': '★草稿条款', 'review_status': 'draft',
        },
        {
            'id': 'c2', 'category': 'technical', 'title': '★正式条款',
            'normalized_value': '★正式条款', 'review_status': 'draft',
        },
        {
            'id': 'c3', 'category': 'technical', 'title': '▲豁免条款',
            'normalized_value': '▲豁免条款', 'review_status': 'draft',
        },
    ]
    responses = {
        'c1': {
            'response_status': 'drafted', 'section_id': 's1',
            'missing_materials_json': '[]',
        },
        'c2': {
            'response_status': 'responded', 'section_id': 's2',
            'missing_materials_json': '[]',
        },
        'c3': {
            'response_status': 'waived', 'section_id': '',
            'missing_materials_json': '[]',
        },
    }
    sections = {
        's1': {'id': 's1', 'body_markdown': '草稿正文【待补充】'},
        's2': {'id': 's2', 'body_markdown': '正式响应正文完整。'},
    }
    stats = module.mandatory_clause_stats(
        requirements, responses, source_clause_total=4, sections_by_id=sections,
    )
    assert stats['total'] == 4
    assert stats['source_clause_total'] == 4
    assert stats['active_requirement_count'] == 3
    assert stats['requirement_stored_count'] == 3
    assert stats['requirement_storage_rate'] == 0.75
    assert stats['matrix_covered_count'] == 3
    assert stats['matrix_coverage_rate'] == 0.75
    assert stats['loose_response_covered'] == 3
    assert stats['loose_response_coverage_rate'] == 0.75
    assert stats['responded'] == 3
    assert stats['formal_responded'] == 1
    assert stats['formal_response_rate'] == 0.25
    assert stats['waived'] == 1
    # A bare waiver without reason/approval/operation record is not valid (P2).
    assert stats['valid_waiver_count'] == 0
    assert stats['invalid_waiver_count'] == 1
    assert stats['valid_waiver_rate'] == 0.0
    # Body exists but no evidence is linked and no proof material is
    # recognisable: "正式响应正文完整。" must NOT count as evidence sufficient.
    assert stats['body_valid_count'] == 1
    assert stats['clause_responded_count'] == 1
    assert stats['evidence_linked_count'] == 0
    assert stats['evidence_valid_count'] == 0
    assert stats['evidence_sufficient_count'] == 0
    assert stats['manual_review_count'] == 1
    assert stats['content_evidence_complete'] == 0
    assert stats['content_evidence_rate'] == 0.0
    assert stats['response_status_counts'] == {
        'drafted': 1, 'responded': 1, 'waived': 1,
    }
    assert stats['loose_display'] == '3/4（75%）'
    assert stats['formal_display'] == '1/4（25%）'
    assert stats['waived_display'] == '0/4（0%）'
    assert stats['content_evidence_display'] == '0/4（0%）'

    # A conflict/dropped clause must not shrink the fixed source denominator.
    stats_with_conflict = module.mandatory_clause_stats(
        [
            *requirements,
            {
                'id': 'c4', 'category': 'technical', 'title': '★冲突条款',
                'normalized_value': '★冲突条款', 'review_status': 'conflict',
            },
        ],
        responses,
        source_clause_total=4,
        sections_by_id=sections,
    )
    assert stats_with_conflict['total'] == 4
    assert stats_with_conflict['active_requirement_count'] == 3
    assert stats_with_conflict['loose_response_coverage_rate'] == 0.75

    # A formal response whose section still has placeholder or missing materials
    # is not counted as content+evidence complete.
    incomplete = module.mandatory_clause_stats(
        [requirements[1]],
        {'c2': {
            'response_status': 'responded', 'section_id': 's3',
            'missing_materials_json': '["授权书"]',
        }},
        source_clause_total=1,
        sections_by_id={'s3': {'id': 's3', 'body_markdown': '正文【待补充】'}},
    )
    assert incomplete['formal_responded'] == 1
    assert incomplete['content_evidence_complete'] == 0
    assert incomplete['content_evidence_rate'] == 0.0


def test_strict_evidence_limits_each_fact_type_to_its_allowed_source():
    module = _load_script('eval_quality_metrics')
    assert module.classify_fact_type('我公司具备5年以上项目经验。') == 'personnel_performance'
    assert module.classify_fact_type('我公司注册资本5000万元。') == 'enterprise_qualification'
    assert module.classify_fact_type('所投设备性能达到99.9%。') == 'technical_parameter'
    assert module.classify_fact_type('我方承诺故障响应时间不超过2小时。') == 'service_commitment'
    assert module.classify_fact_type('本项目交付期限为30天。') == 'tender_requirement'
    # Project-performance and qualification wording must not be misclassified as
    # tender facts merely because it mentions 履约经验／履约能力.
    assert module.classify_fact_type(
        '以已提供的运维服务项目合同（2024年）履约经验为基础组建团队。'
    ) == 'personnel_performance'
    assert module.classify_fact_type(
        '已提供 ISO9001 质量管理体系认证证书作为企业履约能力材料。'
    ) == 'enterprise_qualification'

    # Loose matching sees "5年" in the tender text; strict matching must not.
    tender_text = '投标人须具备5年以上项目经验，交付期限为30天，设备性能达到99.9%，故障响应时间不超过2小时。'
    bodies = ['我公司具备5年以上项目经验。']
    loose = module.unevidenced_fact_stats(bodies, tender_text)
    strict = module.strict_evidence_fact_stats(bodies, {
        'tender_original': tender_text,
        'personnel_performance': '',
    })
    assert loose['unevidenced'] == 0
    assert strict['unevidenced'] == 1
    assert strict['by_fact_type']['personnel_performance'] == {
        'total': 1, 'unevidenced': 1,
    }
    assert strict['unevidenced_items'][0]['fact_type'] == 'personnel_performance'

    passed_personnel = module.strict_evidence_fact_stats(bodies, {
        'tender_original': tender_text,
        'personnel_performance': '项目经理具备5年以上项目经验。',
    })
    assert passed_personnel['unevidenced'] == 0

    tech_bodies = ['所投设备性能达到99.9%。']
    assert module.strict_evidence_fact_stats(tech_bodies, {
        'tender_original': tender_text,
        'technical_material': '',
    })['unevidenced'] == 1
    assert module.strict_evidence_fact_stats(tech_bodies, {
        'tender_original': tender_text,
        'technical_material': '检测报告：设备性能达到99.9%。',
    })['unevidenced'] == 0

    qualification_bodies = ['我公司注册资本5000万元。']
    assert module.strict_evidence_fact_stats(qualification_bodies, {
        'tender_original': '注册资本5000万元。',
        'enterprise_qualification': '',
    })['unevidenced'] == 1
    assert module.strict_evidence_fact_stats(qualification_bodies, {
        'tender_original': '注册资本5000万元。',
        'enterprise_qualification': '营业执照：注册资本5000万元。',
    })['unevidenced'] == 0

    service_bodies = ['我方承诺故障响应时间不超过2小时。']
    assert module.strict_evidence_fact_stats(service_bodies, {
        'tender_original': tender_text,
        'confirmed_response': '',
    })['unevidenced'] == 1
    assert module.strict_evidence_fact_stats(service_bodies, {
        'tender_original': tender_text,
        'confirmed_response': '人工确认：故障响应时间不超过2小时。',
    })['unevidenced'] == 0

    tender_bodies = ['本项目交付期限为30天。']
    assert module.strict_evidence_fact_stats(tender_bodies, {
        'tender_original': tender_text,
    })['unevidenced'] == 0
    assert module.strict_evidence_fact_stats(tender_bodies, {
        'tender_original': '',
        'enterprise_qualification': '交付期限为30天。',
    })['unevidenced'] == 1


def test_source_clause_extraction_stats_skips_scoring_prose():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '★1、实质性要求一，须逐条响应。\n'
        '“★”号条款为实质性条款。\n'
        '★ 评分项，详见评分办法\n'
        '★项条款响应情况（第2包）\n'
    )
    snippets = module.source_mandatory_clause_snippets(markdown)
    assert snippets == ['实质性要求一须逐条响应']
    requirements = [{
        'id': 'clause_1', 'category': 'technical', 'title': '★实质性要求一',
        'normalized_value': '★1、实质性要求一，须逐条响应。',
        'raw_text': '', 'review_status': 'confirmed',
    }]
    stats = module.clause_extraction_stats(requirements, snippets)
    assert stats['source_clause_total'] == 1
    assert stats['extracted_clause_items'] == 1
    assert stats['matched_clause_count'] == 1
    assert stats['text_hit_count'] == 1
    assert stats['itemized_coverage_rate'] == 1.0


def test_extraction_coverage_rejects_unrelated_clause_and_keeps_shared_prefix():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '★投标人必须提供有效营业执照。\n'
        '★投标人必须提供近三年审计报告。\n'
    )
    snippets = module.source_mandatory_clause_snippets(markdown)
    assert len(snippets) == 2
    assert snippets[0] != snippets[1]

    unrelated = [{
        'id': 'clause_unrelated', 'category': 'technical', 'title': '★交货期30日',
        'normalized_value': '★交货期30日', 'raw_text': '★交货期30日',
        'review_status': 'confirmed',
    }]
    stats = module.clause_extraction_stats(unrelated, snippets)
    assert stats['source_clause_total'] == 2
    assert stats['extracted_clause_items'] == 1
    assert stats['matched_clause_count'] == 0
    assert stats['itemized_coverage_rate'] == 0.0
    assert stats['text_hit_count'] == 0
    assert stats['text_coverage_rate'] == 0.0

    partly_related = [{
        'id': 'clause_one', 'category': 'technical', 'title': '★营业执照要求',
        'normalized_value': '★投标人必须提供有效营业执照。', 'raw_text': '',
        'review_status': 'confirmed',
    }]
    partial = module.clause_extraction_stats(partly_related, snippets)
    assert partial['matched_clause_count'] == 1
    assert partial['itemized_coverage_rate'] == 0.5


def test_source_clause_extraction_preserves_long_text_and_leading_numbers():
    module = _load_script('eval_quality_metrics')
    snippets = module.source_mandatory_clause_snippets(
        '★10年质保服务。\n'
        '★20年质保服务。\n'
        '★120日历天投标有效期从提交截止之日起算。\n'
        '★1、实质性要求一，须逐条响应。\n'
        '★（2）实质性要求二，须逐条响应。\n'
    )
    assert snippets == [
        '10年质保服务',
        '20年质保服务',
        '120日历天投标有效期从提交截止之日起算',
        '实质性要求一须逐条响应',
        '实质性要求二须逐条响应',
    ]

    prefix = '投标人须提供完整的技术方案并覆盖全部服务内容实施计划培训安排保障措施' * 4
    long_snippets = module.source_mandatory_clause_snippets(
        f'★{prefix}甲要求。\n★{prefix}乙要求。\n'
    )
    assert len(long_snippets) == 2
    assert long_snippets[0] != long_snippets[1]
    assert long_snippets[0].endswith('甲要求')
    assert long_snippets[1].endswith('乙要求')


def test_clause_extraction_mapping_is_one_to_one_and_reports_source_locations():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '★必须提供原厂授权证明。\n'
        '★必须提供原厂授权证明及发票。\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert [item['line'] for item in clauses] == [1, 2]
    requirement = {
        'id': 'clause_invoice', 'category': 'technical', 'title': '★原厂授权',
        'normalized_value': '★必须提供原厂授权证明及发票。', 'raw_text': '',
        'review_status': 'confirmed',
    }
    stats = module.clause_extraction_stats([requirement], clauses)
    assert stats['source_clause_total'] == 2
    assert stats['extracted_clause_items'] == 1
    # One extracted item can map to only one source clause (exact match wins).
    assert stats['matched_clause_count'] == 1
    assert stats['itemized_coverage_rate'] == 0.5
    # Text-presence hits remain a separate, looser signal.
    assert stats['text_hit_count'] == 2
    assert stats['text_coverage_rate'] == 1.0
    matched = [item for item in stats['source_clauses'] if item['matched_item_id']]
    assert len(matched) == 1
    assert matched[0]['line'] == 2
    assert matched[0]['text'] == '必须提供原厂授权证明及发票'
    assert stats['extracted_items'][0]['matched_source_line'] == 2
    assert stats['extracted_items'][0]['matched_source_index'] == 1

    # Multiple extracted copies of one clause still only cover one source clause.
    duplicate_items = [
        requirement,
        {**requirement, 'id': 'clause_invoice_copy'},
    ]
    duplicate_stats = module.clause_extraction_stats(duplicate_items, clauses)
    assert duplicate_stats['extracted_clause_items'] == 2
    assert duplicate_stats['matched_clause_count'] == 1
    assert duplicate_stats['itemized_coverage_rate'] == 0.5


def test_manual_revision_ratio_compares_final_body_to_llm_version():
    module = _load_script('eval_quality_metrics')
    sections = [
        {'id': 's1', 'body_markdown': '人工改写后的正文内容'},
        {'id': 's2', 'body_markdown': '没有生成基线'},
    ]
    versions = {
        's1': [
            {'version': 1, 'change_source': 'llm_generate', 'body_markdown': '模型生成的正文内容'},
        ],
    }
    stats = module.manual_revision_ratio(sections, versions)
    assert stats['sections_with_generation_baseline'] == 1
    assert 0.0 < stats['ratio'] <= 1.0


def test_same_line_clauses_split_at_next_marker_table_cell_and_numbering():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '★必须提供原厂授权证明；▲必须提交发票原件。\n'
        '| 序号 | 要求 |\n| --- | --- |\n'
        '| 1 | 3、★必须提供设备检测报告。 ★必须提供售后服务承诺。 |\n'
        '1.★提供统一管理功能。2.支持自定义审批流程。3.★提供数据导出功能。\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert [item['text'] for item in clauses] == [
        '必须提供原厂授权证明',
        '必须提交发票原件',
        '必须提供设备检测报告',
        '必须提供售后服务承诺',
        '提供统一管理功能',
        '提供数据导出功能',
    ]
    assert all('★' not in item['raw'] and '▲' not in item['raw'] for item in clauses)

    requirements = [
        {'id': 'c1', 'category': 'technical', 'title': '★原厂授权证明',
         'normalized_value': '★必须提供原厂授权证明。', 'raw_text': '', 'review_status': 'confirmed'},
        {'id': 'c2', 'category': 'technical', 'title': '▲发票原件',
         'normalized_value': '▲必须提交发票原件。', 'raw_text': '', 'review_status': 'confirmed'},
    ]
    stats = module.clause_extraction_stats(requirements, clauses[:2])
    assert stats['matched_clause_count'] == 2
    assert stats['itemized_coverage_rate'] == 1.0


def test_cross_line_long_clauses_keep_continuation_differences():
    module = _load_script('eval_quality_metrics')
    prefix = '投标人须提供完整的技术方案并覆盖全部服务内容实施计划培训安排保障措施' * 4
    markdown = (
        f'★{prefix}\n甲要求。\n'
        f'★{prefix}\n乙要求。\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert len(clauses) == 2
    assert clauses[0]['text'].endswith('甲要求')
    assert clauses[1]['text'].endswith('乙要求')
    assert clauses[0]['text'] != clauses[1]['text']

    # Blank-line paragraph boundary stops continuation even without a full stop.
    separated = module.source_mandatory_clauses(
        f'★{prefix}\n甲要求\n\n下一段普通说明。\n'
    )
    assert len(separated) == 1
    assert separated[0]['text'].endswith('甲要求')
    assert '下一段' not in separated[0]['text']


def test_source_clause_offsets_map_back_to_original_markdown():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '<!-- page:1\n多行内部备注 -->\n\n'
        '前段。\n'
        '★必须提供原厂授权证明。\n'
        '<!-- page:2 -->\n'
        '▲必须提交发票原件。\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert len(clauses) == 2
    for clause in clauses:
        assert markdown[clause['offset']] == clause['marker']
        assert clause['line'] == markdown.count('\n', 0, clause['offset']) + 1
    assert clauses[0]['line'] == 5
    assert clauses[1]['line'] == 7


def test_multilevel_numbering_splits_inline_clause_without_polluting_tail():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '1.1.30★达到预计交付日期当日，若投标人存在未到记录则输出预警文件。'
        '（投标文件中提供功能截图证明） 1.1.31图书一次性接收支持订购验收。 '
        '1.1.32验收时支持检索查重。 1.1.33支持总签、分签、不签。\n'
        '1.1.42★支持批量导入验收（提供截图）。\n'
        '1.1.43支持自动查重。\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert [item['text'] for item in clauses] == [
        '达到预计交付日期当日若投标人存在未到记录则输出预警文件投标文件中提供功能截图证明',
        '支持批量导入验收提供截图',
    ]
    assert '图书' not in clauses[0]['text']
    assert '自动查重' not in clauses[1]['text']


def test_cross_page_clause_heals_over_page_marker_and_page_table_dump():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '<!-- page:30 -->\n'
        '★1、所投型号设备通过环境试验（冲击）检测，符合 GB/T2423.5-2019\n'
        '标准，投标文件中提供第三方检测机构出具的带有 CNAS 或CMA 标识的检\n'
        '\n'
        '<!-- table page=30 bbox=44.00,72.24,551.25,751.74 -->\n'
        '|  |  | 4、具有操作人员权限管理功能。 |\n'
        '| --- | --- | --- |\n'
        '|  |  |  |\n'
        '\n'
        '<!-- page:31 -->\n'
        '\n'
        '测报告扫描件。\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert len(clauses) == 1
    clause = clauses[0]
    assert clause['text'].endswith('标识的检测报告扫描件')
    assert clause['line'] == 2
    assert markdown[clause['offset']] == '★'
    assert clause['page'] == 30


def test_table_marker_column_adjacent_requirement_and_legend_distinction():
    module = _load_script('eval_quality_metrics')
    marked = (
        '| 序号 | 标记 | 技术要求 |\n'
        '| --- | --- | --- |\n'
        '| 1 | ★ | 必须提供原厂授权书 |\n'
    )
    clauses = module.source_mandatory_clauses(marked)
    assert [item['text'] for item in clauses] == ['必须提供原厂授权书']
    assert clauses[0]['line'] == 3
    assert marked[clauses[0]['offset']] == '★'

    reversed_columns = (
        '| 技术要求 | 标记 |\n'
        '| --- | --- |\n'
        '| 必须提供售后服务承诺 | ▲ |\n'
    )
    assert [item['text'] for item in module.source_mandatory_clauses(reversed_columns)] == [
        '必须提供售后服务承诺'
    ]

    legend = (
        '| 标识符号 | 代表意思 |\n'
        '| --- | --- |\n'
        '| ★ | 评分项，详见评分办法 |\n'
        '| ▲ | 重要指标项 |\n'
    )
    assert module.source_mandatory_clauses(legend) == []

    # A marker attached to the product-name column labels the item, not a clause.
    product_label = (
        '| 序号 | 货物名称 | 技术参数及要求 |\n'
        '| --- | --- | --- |\n'
        '| 1 | ▲核心产品名称 | ★必须提供原厂授权书 |\n'
    )
    assert [item['text'] for item in module.source_mandatory_clauses(product_label)] == [
        '必须提供原厂授权书'
    ]


def test_duplicate_parse_table_does_not_double_count_but_distinct_rows_do():
    module = _load_script('eval_quality_metrics')
    dual_parse = (
        '★必须提供原厂授权书。\n'
        '\n'
        '<!-- table page=3 bbox=0,0,1,1 -->\n'
        '|  |  | ★必须提供原厂授权书。 |\n'
        '| --- | --- | --- |\n'
        '|  |  |  |\n'
        '\n'
        '<!-- page:4 -->\n'
        '后续正文。\n'
    )
    assert len(module.source_mandatory_clauses(dual_parse)) == 1

    repeated_rows = (
        '第一项设备要求：\n★必须提供原厂授权书。\n'
        '第二项设备要求：\n★必须提供原厂授权书。\n'
    )
    clauses = module.source_mandatory_clauses(repeated_rows)
    assert len(clauses) == 2
    assert clauses[0]['offset'] != clauses[1]['offset']


def test_cross_package_identical_table_rows_are_kept_separate():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '| 包号 | 标记 | 技术要求 |\n'
        '| --- | --- | --- |\n'
        '| 1 | ★ | 必须提供原厂授权书 |\n'
        '| 2 | ★ | 必须提供原厂授权书 |\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert [item['text'] for item in clauses] == [
        '必须提供原厂授权书',
        '必须提供原厂授权书',
    ]
    assert clauses[0]['offset'] != clauses[1]['offset']
    assert [item['package'] for item in clauses] == ['第1包', '第2包']


def test_decimal_parameters_are_not_split_as_multilevel_clause_numbers():
    module = _load_script('eval_quality_metrics')
    assert [item['text'] for item in module.source_mandatory_clauses(
        '★响应时间不得超过\n1.5秒。\n'
    )] == ['响应时间不得超过1.5秒']
    assert [item['text'] for item in module.source_mandatory_clauses(
        '★系统可用性应达到\n99.9个百分点以上。\n'
    )] == ['系统可用性应达到99.9个百分点以上']
    assert [item['text'] for item in module.source_mandatory_clauses(
        '★响应时间不得超过\n<!-- page:2 -->\n1.5秒。\n'
    )] == ['响应时间不得超过1.5秒']
    assert [item['text'] for item in module.source_mandatory_clauses(
        '★响应时间不得超过。1.5秒。\n'
    )] == ['响应时间不得超过1.5秒']
    # A real two-segment clause number followed by non-unit Chinese still bounds.
    assert [item['text'] for item in module.source_mandatory_clauses(
        '2.30★支持电子资源库对比。\n2.31可自定义监控访问间隔时间。\n'
    )] == ['支持电子资源库对比']


def test_reverse_table_marker_column_with_note_falls_back_to_requirement():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '| 序号 | 技术要求 | 标记 | 备注 |\n'
        '| --- | --- | --- | --- |\n'
        '| 1 | 必须提供原厂授权书 | ★ | 无 |\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert [item['text'] for item in clauses] == ['必须提供原厂授权书']
    assert clauses[0]['line'] == 3
    assert markdown[clauses[0]['offset']] == '★'


def test_star_numbered_item_bounds_clause_across_newline_and_inline():
    module = _load_script('eval_quality_metrics')
    for markdown in (
        '★必须提供授权书\n＊4、须支持打印\n',
        '★必须提供授权书\n*4、须支持打印\n',
        '★必须提供授权书 ＊4、须支持打印\n',
        '★必须提供授权书 *4、须支持打印\n',
    ):
        assert [item['text'] for item in module.source_mandatory_clauses(
            markdown
        )] == ['必须提供授权书'], markdown


def test_golden_normalization_keeps_comparison_values_and_uses_ratio_threshold():
    module = _load_script('eval_quality_metrics')
    assert module._normalize_golden_text(
        '时延<10ms，带宽>100Mbps'
    ) != module._normalize_golden_text('时延<50ms，带宽>100Mbps')
    assert module._normalize_golden_text(
        '时延<10ms，带宽>100Mbps'
    ) == '时延<10ms带宽>100Mbps'
    assert module._normalize_golden_text(
        '必须提供<a href="http://example.test">授权书</a>'
    ) == '必须提供授权书'
    # 6/11 = 54.55% must not pass the 60% truncation threshold.
    assert module._golden_match_relation(
        '跨页条款完整内容甲乙丙', '跨页条款完整'
    ) is None
    relation = module._golden_match_relation('甲乙丙丁戊己庚辛壬癸', '甲乙丙丁戊己')
    assert relation is not None
    assert relation[0] == 'truncated'


def test_golden_clause_stats_reports_source_offset_match():
    module = _load_script('eval_quality_metrics')
    golden = {
        'dataset': 'clause-golden-v1',
        'clauses': [
            {'id': 'G1', 'text': '必须提供原厂授权书。', 'source_offset': 10},
            {'id': 'G2', 'text': '必须提交售后服务承诺。', 'source_offset': 50},
        ],
    }
    candidates = [
        {'line': 1, 'offset': 10, 'kind': 'prose', 'page': 1,
         'text': '必须提供原厂授权书'},
        {'line': 2, 'offset': 99, 'kind': 'prose', 'page': 1,
         'text': '必须提交售后服务承诺'},
    ]
    stats = module.golden_clause_stats('', golden, candidates)
    assert stats['source_offset_checked_count'] == 2
    assert stats['source_offset_matched_count'] == 1
    assert stats['source_offset_match_rate'] == 0.5
    flags = {
        item['clause_id']: item['source_offset_matched']
        for item in stats['matched_items']
    }
    assert flags == {'G1': True, 'G2': False}


def test_golden_clause_stats_distinguishes_exact_polluted_truncated_and_miss():
    module = _load_script('eval_quality_metrics')
    golden = {
        'dataset': 'clause-golden-v1',
        'clauses': [
            {'id': 'G1', 'clause_no': '1', 'text': '必须提供原厂授权书。'},
            {'id': 'G2', 'clause_no': '2', 'text': '所投设备通过环境试验检测并出具带有CMA标识的报告。'},
            {'id': 'G3', 'clause_no': '3', 'text': '跨页条款完整内容。'},
            {'id': 'G4', 'clause_no': '4', 'text': '没有任何候选的遗漏条款。'},
        ],
    }
    candidates = [
        {'line': 1, 'offset': 0, 'kind': 'prose', 'page': 1,
         'text': '必须提供原厂<a href="http://example.test">授权书</a>'},
        {'line': 2, 'offset': 10, 'kind': 'prose', 'page': 1,
         'text': '所投设备通过环境试验检测并出具带有CMA标识的报告另外还有后续无关要求'},
        {'line': 3, 'offset': 20, 'kind': 'table', 'page': 2,
         'text': '跨页条款完整'},
        {'line': 4, 'offset': 30, 'kind': 'prose', 'page': 2,
         'text': '完全无关的评分说明不得计入'},
    ]
    stats = module.golden_clause_stats('', golden, candidates)
    assert stats['golden_clause_count'] == 4
    assert stats['candidate_count'] == 4
    assert stats['matched_count'] == 3
    assert stats['exact_match_count'] == 1
    assert stats['false_positive_count'] == 1
    assert stats['false_negative_count'] == 1
    assert stats['precision'] == 0.25
    assert stats['recall'] == 0.75
    assert stats['completeness_rate'] == 0.25
    relations = {row['clause_id']: row['relation'] for row in stats['matched_items']}
    assert relations == {'G1': 'exact', 'G2': 'covered', 'G3': 'truncated'}
    assert [row['clause_id'] for row in stats['unmatched_clauses']] == ['G4']
    assert stats['false_positive_candidates'][0]['line'] == 4


def test_prose_clause_does_not_absorb_multiple_package_table_rows():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '★必须提供原厂授权书。\n'
        '\n'
        '| 包号 | 标记 | 技术要求 |\n'
        '| --- | --- | --- |\n'
        '| 1 | ★ | 必须提供原厂授权书 |\n'
        '| 2 | ★ | 必须提供原厂授权书 |\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert [item['text'] for item in clauses] == [
        '必须提供原厂授权书',
        '必须提供原厂授权书',
    ]
    # One-to-one dedup absorbs at most one row and keeps both package numbers.
    assert [item['package'] for item in clauses] == ['第1包', '第2包']
    assert clauses[0]['offset'] != clauses[1]['offset']


def test_measurement_word_units_do_not_swallow_next_clause_numbers():
    module = _load_script('eval_quality_metrics')
    for markdown in (
        '★必须提供授权书\n2.31安全要求必须符合规定。\n',
        '★必须提供授权书。2.31安装调试由厂家负责。\n',
        '★必须提供授权书\n2.31年度免费维护。\n',
        '★必须提供授权书。2.32元数据接口开放。\n',
        '★必须提供授权书。2.33度考核办法执行。\n',
    ):
        assert [item['text'] for item in module.source_mandatory_clauses(
            markdown
        )] == ['必须提供授权书'], markdown
    # Single-character units with a real measurement suffix still protect values.
    assert [item['text'] for item in module.source_mandatory_clauses(
        '★质保期不少于\n1.5年。\n'
    )] == ['质保期不少于1.5年']
    assert [item['text'] for item in module.source_mandatory_clauses(
        '★服务响应时间不超过。2.5秒。\n'
    )] == ['服务响应时间不超过2.5秒']


def test_requirement_header_priority_handles_composite_name_and_description_columns():
    module = _load_script('eval_quality_metrics')
    parameter_name = (
        '| 参数名称 | 标记 | 技术要求 |\n'
        '| --- | --- | --- |\n'
        '| 服务器响应时间 | ★ | 必须低于10ms |\n'
    )
    clauses = module.source_mandatory_clauses(parameter_name)
    assert [item['text'] for item in clauses] == ['必须低于10ms']
    assert clauses[0]['line'] == 3

    description_header = (
        '| 标记 | 技术参数说明 |\n'
        '| --- | --- |\n'
        '| ★ | 必须提供原厂授权书 |\n'
    )
    assert [item['text'] for item in module.source_mandatory_clauses(
        description_header
    )] == ['必须提供原厂授权书']

    # Explicit requirement header beats a bare ``参数`` header at the same distance.
    competing_headers = (
        '| 参数 | 标记 | 技术要求 |\n'
        '| --- | --- | --- |\n'
        '| 处理器型号 | ★ | 必须低于10ms |\n'
    )
    assert [item['text'] for item in module.source_mandatory_clauses(
        competing_headers
    )] == ['必须低于10ms']


def test_requirement_header_with_unit_annotation_is_not_metadata():
    module = _load_script('eval_quality_metrics')
    qualified_header = (
        '| 标记 | 技术要求（单位：ms） |\n'
        '| --- | --- |\n'
        '| ★ | 响应时间必须低于10ms |\n'
    )
    clauses = module.source_mandatory_clauses(qualified_header)
    assert [item['text'] for item in clauses] == ['响应时间必须低于10ms']
    assert clauses[0]['line'] == 3

    parenthesized_params = (
        '| 标记 | 技术参数(单位:mm) |\n'
        '| --- | --- |\n'
        '| ★ | 尺寸必须小于20mm |\n'
    )
    assert [item['text'] for item in module.source_mandatory_clauses(
        parenthesized_params
    )] == ['尺寸必须小于20mm']

    # Parenthetical notes are removed before metadata semantics are judged.
    annotated_metadata = (
        '| 标记 | 单位（万元） | 技术要求 |\n'
        '| --- | --- | --- |\n'
        '| ★ | 项 | 必须提供原厂授权书 |\n'
    )
    assert [item['text'] for item in module.source_mandatory_clauses(
        annotated_metadata
    )] == ['必须提供原厂授权书']


def test_cross_package_table_row_order_keeps_full_requirement_and_is_stable():
    module = _load_script('eval_quality_metrics')
    head = '★投标人必须提供设备生产厂家的有效授权证明。\n\n'
    long_row = '| 1 | ★ | 投标人必须提供设备生产厂家的有效授权证明及第三方检测报告 |\n'
    short_row = '| 2 | ★ | 投标人必须提供设备生产厂家的有效授权证明 |\n'
    header = '| 包号 | 标记 | 技术要求 |\n| --- | --- | --- |\n'
    forward = module.source_mandatory_clauses(head + header + long_row + short_row)
    swapped = module.source_mandatory_clauses(head + header + short_row + long_row)
    expected = {
        '第1包': ('★', '投标人必须提供设备生产厂家的有效授权证明及第三方检测报告'),
        '第2包': ('★', '投标人必须提供设备生产厂家的有效授权证明'),
    }
    for clauses in (forward, swapped):
        assert len(clauses) == 2
        assert {
            item['package']: (item['marker'], item['text']) for item in clauses
        } == expected
    # Even with only the longer table row, shorter prose must not overwrite it.
    only_long = module.source_mandatory_clauses(head + header + long_row)
    assert [item['text'] for item in only_long] == [
        '投标人必须提供设备生产厂家的有效授权证明及第三方检测报告'
    ]
    assert only_long[0]['package'] == '第1包'


def test_table_rows_with_different_markers_are_not_merged_into_prose():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '★必须提供原厂授权书。\n\n'
        '| 包号 | 标记 | 技术要求 |\n'
        '| --- | --- | --- |\n'
        '| 1 | ▲ | 必须提供原厂授权书 |\n'
        '| 2 | ★ | 必须提供原厂授权书 |\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert len(clauses) == 2
    mapping = {
        item['package']: (item['marker'], item['text']) for item in clauses
    }
    assert mapping == {
        '第1包': ('▲', '必须提供原厂授权书'),
        '第2包': ('★', '必须提供原厂授权书'),
    }

    only_opposite_marker = module.source_mandatory_clauses(
        '★必须提供原厂授权书。\n\n'
        '| 包号 | 标记 | 技术要求 |\n'
        '| --- | --- | --- |\n'
        '| 1 | ▲ | 必须提供原厂授权书 |\n'
    )
    assert {
        item['marker'] for item in only_opposite_marker
    } == {'★', '▲'}


def test_body_plus_duplicate_table_copies_does_not_change_clause_count():
    module = _load_script('eval_quality_metrics')
    table = (
        '| 包号 | 标记 | 技术要求 |\n'
        '| --- | --- | --- |\n'
        '| 1 | ★ | 必须提供原厂授权书 |\n'
    )
    body = '★必须提供原厂授权书。\n\n'
    assert len(module.source_mandatory_clauses(table)) == 1
    assert len(module.source_mandatory_clauses(body + table)) == 1
    assert len(module.source_mandatory_clauses(table + '\n' + table)) == 1
    with_two_copies = module.source_mandatory_clauses(
        body + table + '\n' + table
    )
    assert len(with_two_copies) == 1
    assert with_two_copies[0]['package'] == '第1包'


def test_multichar_units_do_not_swallow_following_clause_numbers():
    module = _load_script('eval_quality_metrics')
    for markdown in (
        '★必须提供授权书\n2.31像素要求不低于百万。\n',
        '★必须提供授权书。2.31像素要求不低于百万。\n',
        '★必须提供授权书\n2.31工作日内须提供服务。\n',
        '★必须提供授权书。2.31工作日内须提供服务。\n',
        '★必须提供授权书\n2.30支持电子资源库对比。\n2.31像素要求不低于百万。\n',
    ):
        assert [item['text'] for item in module.source_mandatory_clauses(
            markdown
        )] == ['必须提供授权书'], markdown
    # Values the preceding sentence is clearly waiting for stay intact.
    assert [item['text'] for item in module.source_mandatory_clauses(
        '★屏幕分辨率不低于\n2.31像素。\n'
    )] == ['屏幕分辨率不低于2.31像素']
    assert [item['text'] for item in module.source_mandatory_clauses(
        '★服务响应时间不超过\n2.31个工作日内须完成。\n'
    )] == ['服务响应时间不超过2.31个工作日内须完成']


def test_golden_clause_stats_prefers_offset_aligned_candidate_for_identical_text():
    module = _load_script('eval_quality_metrics')
    golden = {
        'dataset': 'clause-golden-v1',
        'clauses': [
            {'id': 'G1', 'text': '必须提供原厂授权书。', 'source_offset': 10},
            {'id': 'G2', 'text': '必须提供原厂授权书。', 'source_offset': 50},
        ],
    }
    one_candidate = [
        {'line': 2, 'offset': 50, 'kind': 'prose', 'page': 1,
         'text': '必须提供原厂授权书'},
    ]
    stats = module.golden_clause_stats('', golden, one_candidate)
    assert stats['matched_count'] == 1
    assert [item['clause_id'] for item in stats['matched_items']] == ['G2']
    assert [item['clause_id'] for item in stats['unmatched_clauses']] == ['G1']
    assert stats['source_offset_checked_count'] == 1
    assert stats['source_offset_matched_count'] == 1
    assert stats['source_offset_match_rate'] == 1.0
    assert stats['matched_items'][0]['source_offset_matched'] is True

    both_candidates = [
        {'line': 1, 'offset': 10, 'kind': 'prose', 'page': 1,
         'text': '必须提供原厂授权书'},
        {'line': 2, 'offset': 50, 'kind': 'prose', 'page': 1,
         'text': '必须提供原厂授权书'},
    ]
    paired = module.golden_clause_stats('', golden, both_candidates)
    assert paired['matched_count'] == 2
    assert paired['source_offset_matched_count'] == 2
    assert paired['source_offset_match_rate'] == 1.0


def test_golden_clause_dataset_files_cover_three_samples():
    module = _load_script('eval_quality_metrics')
    expected = {
        '01-anyang-service': 1,
        '02-anhui-goods': 25,
        '03-customs-docx': 17,
    }
    expected_excluded = {
        '01-anyang-service': 0,
        '02-anhui-goods': 15,
        '03-customs-docx': 12,
    }
    for slug, count in expected.items():
        golden = module.load_golden_clauses(slug)
        assert golden is not None, slug
        clauses = golden['clauses']
        assert len(clauses) == count
        assert len(golden.get('excluded_markers', [])) == expected_excluded[slug]
        ids = [item['id'] for item in clauses]
        assert len(set(ids)) == count
        offsets = [item['source_offset'] for item in clauses]
        assert offsets == sorted(offsets)
        assert all(item['text'] and item['marker'] in {'★', '▲'} for item in clauses)
        for dup in golden.get('duplicate_source_occurrences', []):
            assert dup['clause_id'] in ids
        for excluded in golden['excluded_markers']:
            assert excluded['reason']


def test_long_prose_with_explicit_package_stays_stable_across_row_order():
    module = _load_script('eval_quality_metrics')
    long_text = '投标人必须提供设备生产厂家的有效授权证明及第三方检测报告'
    short_text = '投标人必须提供设备生产厂家的有效授权证明'
    header = '| 包号 | 标记 | 技术要求 |\n| --- | --- | --- |\n'
    row1 = f'| 1 | ★ | {short_text} |\n'
    row2 = f'| 2 | ★ | {short_text} |\n'
    heads = (
        f'第1包：★{long_text}。\n\n',
        f'第1包：\n★{long_text}。\n\n',
    )
    expected = {
        '第1包': ('★', long_text),
        '第2包': ('★', short_text),
    }
    for head in heads:
        for rows in ((row1, row2), (row2, row1)):
            clauses = module.source_mandatory_clauses(head + header + ''.join(rows))
            assert len(clauses) == 2, (head, rows)
            assert {
                item['package']: (item['marker'], item['text'])
                for item in clauses
            } == expected


def test_ambiguous_multi_package_match_does_not_assign_package_by_offset():
    module = _load_script('eval_quality_metrics')
    long_text = '投标人必须提供设备生产厂家的有效授权证明及第三方检测报告'
    short_text = '投标人必须提供设备生产厂家的有效授权证明'
    head = f'★{long_text}。\n\n'
    header = '| 包号 | 标记 | 技术要求 |\n| --- | --- | --- |\n'
    row1 = f'| 1 | ★ | {short_text} |\n'
    row2 = f'| 2 | ★ | {short_text} |\n'
    for rows in ((row1, row2), (row2, row1)):
        clauses = module.source_mandatory_clauses(head + header + ''.join(rows))
        assert len(clauses) == 3
        assert sorted(
            (item['package'] or '', item['marker'], item['text'])
            for item in clauses
        ) == sorted([
            ('', '★', long_text),
            ('第1包', '★', short_text),
            ('第2包', '★', short_text),
        ])
        long_clause = [item for item in clauses if item['text'] == long_text]
        assert len(long_clause) == 1
        assert long_clause[0]['package'] is None


def test_duplicate_table_copies_keep_same_table_containment_rows_independent():
    module = _load_script('eval_quality_metrics')
    short_text = '投标人必须提供设备生产厂家的有效授权证明'
    long_text = '投标人必须提供设备生产厂家的有效授权证明及第三方检测报告'
    short_first = (
        '| 包号 | 技术要求 |\n'
        '| --- | --- |\n'
        f'| 1 | ★{short_text} |\n'
        f'| 1 | ★{long_text} |\n'
    )
    long_first = (
        '| 包号 | 技术要求 |\n'
        '| --- | --- |\n'
        f'| 1 | ★{long_text} |\n'
        f'| 1 | ★{short_text} |\n'
    )
    assert [
        item['text'] for item in module.source_mandatory_clauses(short_first)
    ] == [short_text, long_text]
    for copies in (2, 3):
        duplicated = '\n'.join([short_first] * copies)
        assert [
            item['text'] for item in module.source_mandatory_clauses(duplicated)
        ] == [short_text, long_text]
    assert [
        item['text'] for item in module.source_mandatory_clauses(long_first)
    ] == [long_text, short_text]
    duplicated_long_first = long_first + '\n' + long_first
    assert [
        item['text'] for item in module.source_mandatory_clauses(duplicated_long_first)
    ] == [long_text, short_text]


def test_deadline_and_unit_noun_parameters_are_not_truncated():
    module = _load_script('eval_quality_metrics')
    cases = (
        ('★设备应在\n1.5个工作日内完成安装。', '设备应在1.5个工作日内完成安装'),
        ('★投标人须在\n1.5工作日内完成安装。', '投标人须在1.5工作日内完成安装'),
        ('★屏幕要求不低于\n1.5英寸显示屏。', '屏幕要求不低于1.5英寸显示屏'),
    )
    for markdown, expected in cases:
        assert [
            item['text'] for item in module.source_mandatory_clauses(markdown)
        ] == [expected], markdown
    # Clause numbering protection still applies when no value is expected.
    assert [
        item['text'] for item in module.source_mandatory_clauses(
            '★必须提供授权书\n2.31像素要求不低于百万。'
        )
    ] == ['必须提供授权书']


def test_weak_measurement_suffix_tolerates_whitespace_before_clause_text():
    module = _load_script('eval_quality_metrics')
    for separator in (' ', '\t', '\u3000'):
        markdown = f'★必须提供授权书 2.31工作日内{separator}须提供服务。'
        assert [
            item['text'] for item in module.source_mandatory_clauses(markdown)
        ] == ['必须提供授权书'], repr(separator)


def test_flow_copy_of_table_product_label_is_not_a_prose_clause():
    module = _load_script('eval_quality_metrics')
    interleaved = (
        '<!-- page:37 -->\n'
        '（一）总体要求\n'
        '3. 系统应提供多租户的方式。\n'
        '▲文 4. 兼容性要求：系统必须兼容Google、火狐等主流浏 软件\n'
        '献管 览器，且提供浏览器兼容清单。 和信\n'
        '1 理系 备PC（WindowsXp）。 1项 息技\n'
        '统升 5.移动端标准：提供移动端APP客户端。 术服\n'
        '级 用支持安卓、IOS。 务业\n'
        '\n'
        '<!-- table page=37 bbox=0,0,1,1 -->\n'
        '| 序 号 | 货物 名称 | 技术参数及要求 | 数量 （单 位） | 所属 行业 |\n'
        '| --- | --- | --- | --- | --- |\n'
        '| 1 | ▲文 献管 理系 统升 级 | （一）总体要求 4. 兼容性要求：系统必须兼容Google、火狐等主流浏览器。 | 1项 | 软件和信息技术服务业 |\n'
    )
    assert module.source_mandatory_clauses(interleaved) == []

    with_real_prose = (
        '▲必须提供原厂授权书。\n'
        '\n'
        '<!-- table page=38 bbox=0,0,1,1 -->\n'
        '| 序 号 | 货物 名称 | 技术参数及要求 |\n'
        '| --- | --- | --- |\n'
        '| 1 | ▲核心产品 | 普通技术参数 |\n'
    )
    clauses = module.source_mandatory_clauses(with_real_prose)
    assert [item['text'] for item in clauses] == ['必须提供原厂授权书']


def test_product_label_filter_does_not_drop_obligation_clauses():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '<!-- page:1 -->\n'
        '▲服务器 必须支持双电源热插拔。\n'
        '\n'
        '<!-- table page=1 bbox=0,0,1,1 -->\n'
        '| 货物名称 | 技术要求 |\n'
        '| --- | --- |\n'
        '| ▲服务器 | 普通技术要求 |\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert [item['text'] for item in clauses] == ['服务器必须支持双电源热插拔']
    assert clauses[0]['marker'] == '▲'

    prefixed_label = (
        '<!-- page:1 -->\n'
        '▲服务器 支持双电源热插拔。\n'
        '\n'
        '<!-- table page=1 bbox=0,0,1,1 -->\n'
        '| 货物名称 | 技术要求 |\n'
        '| --- | --- |\n'
        '| ▲服务器设备 | 普通技术要求 |\n'
    )
    assert [
        item['text'] for item in module.source_mandatory_clauses(prefixed_label)
    ] == ['服务器支持双电源热插拔']


def test_inline_decimal_spec_and_range_parameters_keep_full_clause():
    module = _load_script('eval_quality_metrics')
    cases = (
        ('★应配备 1.5英寸显示屏。', '应配备1.5英寸显示屏'),
        ('★设备应配备 1.5英寸显示屏。', '设备应配备1.5英寸显示屏'),
        ('★设备应配置\t2.5英寸显示屏。', '设备应配置2.5英寸显示屏'),
        (
            '★设备应在1.4小时至 1.5小时内完成安装。',
            '设备应在1.4小时至1.5小时内完成安装',
        ),
        (
            '★设备应在 1.4 小时至\u30001.5 小时内完成安装。',
            '设备应在1.4小时至1.5小时内完成安装',
        ),
    )
    for markdown, expected in cases:
        assert [
            item['text'] for item in module.source_mandatory_clauses(markdown)
        ] == [expected], markdown


def test_package_token_normalization_ignores_title_device_counts():
    module = _load_script('eval_quality_metrics')
    cases = (
        ('第一包：3台服务器\n★必须提供原厂授权书。', '第1包'),
        ('第一包：3台服务器 ★必须提供原厂授权书。', '第1包'),
        ('第 1 包：3台服务器\n★必须提供原厂授权书。', '第1包'),
    )
    for markdown, expected_package in cases:
        clauses = module.source_mandatory_clauses(markdown)
        assert len(clauses) == 1, markdown
        assert clauses[0]['package'] == expected_package, markdown

    multi = module.source_mandatory_clauses(
        '第1包、第2包：★必须提供原厂授权书。'
    )
    assert len(multi) == 1
    assert multi[0]['package'] is None
    assert multi[0]['package_candidates'] == ['第1包', '第2包']


def test_section_and_single_package_document_package_inheritance():
    module = _load_script('eval_quality_metrics')
    sectioned = (
        '第1包读者服务设备升级：\n'
        '\n'
        '第一章 技术要求\n'
        '★必须提供原厂授权书。\n'
        '\n'
        '第2包文献管理系统升级：\n'
        '\n'
        '| 序号 | 标记 | 技术要求 |\n'
        '| --- | --- | --- |\n'
        '| 1 | ★ | 必须支持双电源热插拔。 |\n'
        '\n'
        '★必须提交售后服务承诺。\n'
    )
    clauses = module.source_mandatory_clauses(sectioned)
    assert [
        (item['text'], item['package'], item['kind']) for item in clauses
    ] == [
        ('必须提供原厂授权书', '第1包', 'prose'),
        ('必须支持双电源热插拔', '第2包', 'table'),
        ('必须提交售后服务承诺', '第2包', 'prose'),
    ]

    single_package = (
        '项目名称： 海关总署数据治理服务采购项目（包2）\n'
        '\n'
        '第一章 采购需求\n'
        '★必须提供原厂授权书。\n'
    )
    clauses = module.source_mandatory_clauses(single_package)
    assert [item['package'] for item in clauses] == ['第2包']

    budget_only = (
        '项目名称：某数据治理服务采购项目\n'
        '预算：其中包1为100万元，包2为200万元。\n'
        '★必须提供原厂授权书。\n'
    )
    clauses = module.source_mandatory_clauses(budget_only)
    assert [item['package'] for item in clauses] == [None]


def test_golden_clause_stats_checks_package_and_marker_consistency():
    module = _load_script('eval_quality_metrics')
    golden = {
        'dataset': 'clause-golden-v1',
        'clauses': [
            {'id': 'G1', 'text': '必须提供原厂授权书。', 'marker': '★',
             'package': '包2', 'source_offset': 10},
            {'id': 'G2', 'text': '必须支持双电源热插拔。', 'marker': '▲',
             'package': '第1包', 'source_offset': 50},
            {'id': 'G3', 'text': '不要求包号的条款。', 'marker': '★',
             'source_offset': 90},
        ],
    }
    candidates = [
        {'line': 1, 'offset': 10, 'kind': 'prose', 'page': 1, 'marker': '★',
         'package': '第2包', 'text': '必须提供原厂授权书'},
        {'line': 2, 'offset': 50, 'kind': 'prose', 'page': 1, 'marker': '★',
         'package': None, 'text': '必须支持双电源热插拔'},
        {'line': 3, 'offset': 90, 'kind': 'prose', 'page': 1, 'marker': '★',
         'package': None, 'text': '不要求包号的条款'},
    ]
    stats = module.golden_clause_stats('', golden, candidates)
    assert stats['package_checked_count'] == 2
    assert stats['package_recognized_count'] == 1
    assert stats['package_recognition_rate'] == 0.5
    assert stats['package_matched_count'] == 1
    assert stats['package_attribution_accuracy'] == 0.5
    assert stats['marker_checked_count'] == 3
    assert stats['marker_matched_count'] == 2
    assert stats['marker_consistency_rate'] == 0.6667
    assert stats['joint_exact_match_count'] == 2
    assert stats['joint_exact_match_rate'] == 0.6667
    matched = {item['clause_id']: item for item in stats['matched_items']}
    assert matched['G1']['package_matched'] is True
    assert matched['G1']['marker_matched'] is True
    assert matched['G1']['joint_exact_match'] is True
    assert matched['G2']['package_matched'] is False
    assert matched['G2']['marker_matched'] is False
    assert matched['G2']['joint_exact_match'] is False
    assert matched['G3']['package_matched'] is True
    assert matched['G3']['joint_exact_match'] is True


def test_delayed_page_table_copy_keeps_earlier_inherited_package():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '<!-- page:59 -->\n'
        '第2包文献管理系统升级：\n'
        '★3.4 支持管理员新建左侧菜单，配置名称、图标、打开方式。\n'
        '四、其他要求\n'
        '第1包：\n'
        '1. 商务要求。\n'
        '<!-- table page=59 bbox=0,0,1,1 -->\n'
        '|  |  | 3.个人空间管理： ★3.4 支持管理员新建左侧菜单，配置名称、图标、 打开方式。 |\n'
        '| --- | --- | --- |\n'
        '|  |  |  |\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert [
        (item['text'], item['package']) for item in clauses
    ] == [('支持管理员新建左侧菜单配置名称图标打开方式', '第2包')]


def test_general_scope_heading_terminates_package_inheritance():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '第2包 软件平台：\n'
        '★必须提供原型演示视频。\n'
        '\n'
        '第四部分 通用商务条款（不区分包号）\n'
        '★投标人须提交售后服务承诺函。\n'
        '\n'
        '第3包 运维服务：\n'
        '★必须提供驻场服务承诺。\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert [
        (item['text'], item['package'], item['package_candidates'])
        for item in clauses
    ] == [
        ('必须提供原型演示视频', '第2包', ['第2包']),
        ('投标人须提交售后服务承诺函', None, []),
        ('必须提供驻场服务承诺', '第3包', ['第3包']),
    ]

    package_prefixed_general = (
        '第1包 通用技术要求：\n'
        '★必须提供原厂授权书。\n'
    )
    clauses = module.source_mandatory_clauses(package_prefixed_general)
    assert [item['package'] for item in clauses] == ['第1包']


def test_trailing_paren_package_heading_only_applies_to_following_text():
    module = _load_script('eval_quality_metrics')
    before_only = (
        '★必须提供原厂授权书。\n'
        '\n'
        '## 技术参数（包2）\n'
        '★必须支持双电源热插拔。\n'
    )
    clauses = module.source_mandatory_clauses(before_only)
    assert [
        (item['text'], item['package']) for item in clauses
    ] == [
        ('必须提供原厂授权书', None),
        ('必须支持双电源热插拔', '第2包'),
    ]

    switched = (
        '第1包 硬件终端：\n'
        '★必须提供节能认证证书。\n'
        '\n'
        '## 技术参数（包2）\n'
        '★必须支持双电源热插拔。\n'
        '\n'
        '技术参数（第3包）\n'
        '★必须支持国产操作系统。\n'
    )
    clauses = module.source_mandatory_clauses(switched)
    assert [
        (item['text'], item['package']) for item in clauses
    ] == [
        ('必须提供节能认证证书', '第1包'),
        ('必须支持双电源热插拔', '第2包'),
        ('必须支持国产操作系统', '第3包'),
    ]


def test_table_general_package_cells_clear_inherited_section_package():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '第1包 硬件终端：\n'
        '| 包号 | 标记 | 技术要求 |\n'
        '| --- | --- | --- |\n'
        '| 所有包 | ★ | 必须支持双因子认证。 |\n'
        '| 全部标包 | ▲ | 必须支持日志审计。 |\n'
        '| 通用 | ★ | 必须提供培训服务。 |\n'
        '| 1-3 | ★ | 必须支持国密算法。 |\n'
        '|  | ★ | 必须提供原厂授权书。 |\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert [
        (item['text'], item['package'], item['package_candidates'],
         item['package_source'])
        for item in clauses
    ] == [
        ('必须支持双因子认证', None, [], 'general'),
        ('必须支持日志审计', None, [], 'general'),
        ('必须提供培训服务', None, [], 'general'),
        ('必须支持国密算法', None, ['第1包', '第2包', '第3包'], 'ambiguous'),
        ('必须提供原厂授权书', '第1包', ['第1包'], 'inherited'),
    ]


def test_chinese_package_numbers_and_range_candidates():
    module = _load_script('eval_quality_metrics')
    markdown = (
        '第1包 硬件终端：\n'
        '★必须提供节能认证证书。\n'
        '\n'
        '第十一包 软件平台：\n'
        '★必须提供软件著作权登记证书。\n'
        '\n'
        '第二十一包 运维服务：\n'
        '★必须提供驻场服务承诺。\n'
    )
    clauses = module.source_mandatory_clauses(markdown)
    assert [
        (item['package'], item['text']) for item in clauses
    ] == [
        ('第1包', '必须提供节能认证证书'),
        ('第11包', '必须提供软件著作权登记证书'),
        ('第21包', '必须提供驻场服务承诺'),
    ]

    ranged = (
        '第1包至第3包：★必须提供原厂授权书。\n'
        '第4包～第5包：▲必须支持国密算法。\n'
        '第2包至第4包、第6包：★必须提交服务方案。\n'
    )
    clauses = module.source_mandatory_clauses(ranged)
    assert [
        (item['package'], item['package_candidates'])
        for item in clauses
    ] == [
        (None, ['第1包', '第2包', '第3包']),
        (None, ['第4包', '第5包']),
        (None, ['第2包', '第3包', '第4包', '第6包']),
    ]


# ---------------------------------------------------------------------------
# P1-2 / P1-3 / P1-4 / P2 regressions (source-clause mapping, evidence split,
# boundary matching, waiver basis, project/version scoping)
# ---------------------------------------------------------------------------

def _clause_item(
    item_id: str,
    text: str,
    *,
    package: str | None = None,
    marker: str = '★',
    field_key: str | None = None,
    offset: int | None = None,
    line: int | None = None,
    doc: str = 'dv_cur',
    extractor: str = 'b07-rule-v2',
    review: str = 'draft',
    category: str = 'technical',
) -> dict:
    ref: dict = {'marker': marker, 'quote': text}
    if package:
        ref['package'] = package
        ref['package_candidates'] = [package]
        ref['package_source'] = 'prefix'
    if offset is not None:
        ref['offset'] = offset
    if line is not None:
        ref['line'] = line
    return {
        'id': item_id,
        'category': category,
        'title': f'{marker}{text}',
        'normalized_value': f'{marker}{text}',
        'raw_text': f'{marker}{text}',
        'field_key': field_key or f'clause:{package or "general"}:{marker}:{item_id}',
        'review_status': review,
        'source_refs': [ref],
        'document_version_id': doc,
        'extractor_version': extractor,
    }


def _active_asset(**overrides) -> dict:
    asset = {
        'id': 'a1',
        'title': '原厂授权书（甲厂）',
        'certificate_no': 'AUTH-2026-001',
        'category': 'qualification',
        'status': 'active',
        'validity_status': 'valid',
        'review_status': 'approved',
        'enabled': 1,
        'expires_on': '2028-12-31',
        'text': '原厂授权书 授权甲方产品参与本次投标',
    }
    asset.update(overrides)
    return asset


def test_mandatory_stats_duplicate_requirements_never_exceed_100_percent():
    module = _load_script('eval_quality_metrics')
    source = module.source_mandatory_clauses('第1包：★必须提供原厂授权书并加盖公章。')
    text = '必须提供原厂授权书并加盖公章'
    first = _clause_item(
        'c1', text, package='第1包',
        offset=source[0]['offset'], line=source[0]['line'],
    )
    duplicate = _clause_item(
        'c2', text, package='第1包',
        offset=source[0]['offset'], line=source[0]['line'],
    )
    responses = {
        'c1': {
            'response_status': 'responded', 'section_id': 's1',
            'missing_materials_json': '[]',
            'response_summary': '可用资产：原厂授权书（甲厂）',
        },
        'c2': {
            'response_status': 'responded', 'section_id': 's1',
            'missing_materials_json': '[]',
        },
    }
    sections = {
        's1': {'id': 's1', 'body_markdown': '已按招标要求提供原厂授权书并加盖公章。'},
    }
    stats = module.mandatory_clause_stats(
        [first, duplicate], responses, source_clauses=source,
        sections_by_id=sections,
        evidence_context={'as_of': '2026-12-19', 'assets': [_active_asset()]},
        document_version_id='dv_cur', extractor_version='b07-rule-v2',
    )
    # The old implementation produced 200% for every rate in this scenario.
    assert stats['total'] == 1
    assert stats['requirement_stored_count'] == 1
    assert stats['requirement_storage_rate'] == 1.0
    assert stats['matrix_coverage_rate'] == 1.0
    assert stats['loose_response_coverage_rate'] == 1.0
    assert stats['formal_response_rate'] == 1.0
    assert stats['content_evidence_rate'] == 1.0
    assert stats['duplicate_requirement_count'] == 1
    assert stats['unmatched_requirement_records'][0]['classification'] == 'duplicate'


def test_mandatory_stats_identity_packages_positions_wrong_package_and_stale():
    module = _load_script('eval_quality_metrics')
    source = module.source_mandatory_clauses(
        '第1包：★必须提供原厂授权书。\n'
        '第2包：★必须提供原厂授权书。\n'
        '第1包：▲必须支持国密算法。'
    )
    text = '必须提供原厂授权书'
    c1 = _clause_item(
        'c1', text, package='第1包',
        offset=source[0]['offset'], line=source[0]['line'],
    )
    c2 = _clause_item(
        'c2', text, package='第2包',
        offset=source[1]['offset'], line=source[1]['line'],
    )
    wrong_package = _clause_item(
        'c3', '必须支持国密算法', package='第2包', marker='▲',
        offset=source[2]['offset'], line=source[2]['line'],
    )
    stale_version = _clause_item(
        'c4', '必须支持国密算法', package='第1包', marker='▲', doc='dv_old',
    )
    orphan = _clause_item('c5', '必须提交完全无关的说明', package='第1包')
    stats = module.mandatory_clause_stats(
        [c1, c2, wrong_package, stale_version, orphan], {},
        source_clauses=source,
        document_version_id='dv_cur', extractor_version='b07-rule-v2',
    )
    assert stats['total'] == 3
    assert stats['requirement_stored_count'] == 2
    assert stats['requirement_storage_rate'] == 0.6667
    assert stats['wrong_package_requirement_count'] == 1
    assert stats['stale_version_requirement_count'] == 1
    assert stats['orphan_requirement_count'] == 1
    assert stats['missing_source_clause_count'] == 1
    classes = {
        record['requirement_id']: record['classification']
        for record in stats['unmatched_requirement_records']
    }
    assert classes == {
        'c3': 'wrong_package',
        'c5': 'orphan',
    }
    assert stats['unmatched_source_clauses'][0]['source_clause_index'] == 2


def test_mandatory_stats_same_text_different_positions_prefers_anchor():
    module = _load_script('eval_quality_metrics')
    source = [
        {
            'plain_text': '必须提供原厂授权书', 'marker': '★', 'package': '第1包',
            'package_candidates': ['第1包'], 'package_source': 'prefix',
            'line': 10, 'offset': 100,
        },
        {
            'plain_text': '必须提供原厂授权书', 'marker': '★', 'package': '第1包',
            'package_candidates': ['第1包'], 'package_source': 'prefix',
            'line': 40, 'offset': 500,
        },
    ]
    late = _clause_item(
        'c1', '必须提供原厂授权书', package='第1包', offset=500, line=40,
    )
    early = _clause_item(
        'c2', '必须提供原厂授权书', package='第1包', offset=100, line=10,
    )
    duplicate = _clause_item(
        'c3', '必须提供原厂授权书', package='第1包', offset=100, line=10,
    )
    stats = module.mandatory_clause_stats(
        [late, early, duplicate], {}, source_clauses=source,
    )
    assert stats['total'] == 2
    assert stats['requirement_stored_count'] == 2
    assert stats['duplicate_requirement_count'] == 1
    assert [item['id'] for item in stats['items']] == ['c2', 'c1']


def test_mandatory_stats_zero_source_clauses_is_not_detected():
    module = _load_script('eval_quality_metrics')
    stats = module.mandatory_clause_stats(
        [_clause_item('c1', '必须提供原厂授权书', package='第1包')],
        {}, source_clauses=[],
    )
    assert stats['total'] == 0
    assert stats['rate'] is None
    assert stats['status'] == 'not_detected'
    assert stats['display'] == '未检出／无法评估'
    assert stats['content_evidence_rate'] is None


def test_mandatory_stats_requires_traceable_valid_evidence_for_authorization():
    module = _load_script('eval_quality_metrics')
    clause = _clause_item(
        'c1', '必须提供授权书', package='第1包', marker='★',
        field_key='clause:第1包:★:auth',
    )
    sections = {'s1': {'id': 's1', 'body_markdown': '正式响应正文完整。'}}
    base_response = {
        'response_status': 'responded', 'section_id': 's1',
        'missing_materials_json': '[]',
    }

    # Reviewer counterexample: ordinary prose, empty missing_materials, no evidence.
    bare = module.mandatory_clause_stats(
        [clause], {'c1': base_response}, source_clause_total=1,
        sections_by_id=sections,
    )
    assert bare['body_valid_count'] == 1
    assert bare['clause_responded_count'] == 1
    assert bare['evidence_linked_count'] == 0
    assert bare['evidence_sufficient_count'] == 0
    assert bare['content_evidence_complete'] == 0
    item = bare['items'][0]
    assert item['body_valid'] is True
    assert item['clause_responded'] is True
    assert item['evidence_sufficient'] is False
    assert item['evidence_reason'] == 'evidence_not_linked'
    assert item['required_materials'] == ['原厂授权书']

    def _run(response: dict, assets: list[dict]) -> dict:
        return module.mandatory_clause_stats(
            [clause], {'c1': response}, source_clause_total=1,
            sections_by_id=sections,
            evidence_context={'as_of': '2026-12-19', 'assets': assets},
        )['items'][0]

    linked = {**base_response, 'response_summary': '可用资产：原厂授权书（甲厂）'}
    ok = _run(linked, [_active_asset()])
    assert ok['evidence_linked'] is True
    assert ok['evidence_valid'] is True
    assert ok['evidence_sufficient'] is True
    assert ok['evidence_status'] == 'sufficient'

    # Active status without independent expiry check would wrongly pass here.
    expired = _run(linked, [_active_asset(expires_on='2020-01-01')])
    assert expired['evidence_valid'] is False
    assert expired['evidence_sufficient'] is False
    assert expired['evidence_reason'] == 'evidence_invalid_or_expired'

    flagged_expired = _run(
        linked,
        [_active_asset(status='expired', validity_status='expired')],
    )
    assert flagged_expired['evidence_sufficient'] is False

    # Linked evidence does not prove a material the clause asks for.
    wrong_material = _run(
        {**base_response, 'response_summary': '可用资产：质量管理体系认证证书'},
        [_active_asset(
            id='a2', title='质量管理体系认证证书', certificate_no='ISO-2026-001',
            text='ISO9001 质量管理体系认证证书',
        )],
    )
    assert wrong_material['evidence_valid'] is True
    assert wrong_material['evidence_sufficient'] is False
    assert 'required_material_not_matched' in wrong_material['evidence_reason']

    # Clause without a recognisable proof-material requirement stays manual.
    generic = _clause_item(
        'c2', '必须满足商务条款', package='第1包', marker='▲',
        field_key='clause:第1包:▲:gen',
    )
    generic_item = module.mandatory_clause_stats(
        [generic],
        {'c2': {**base_response, 'response_summary': '可用资产：原厂授权书（甲厂）'}},
        source_clause_total=1, sections_by_id=sections,
        evidence_context={'as_of': '2026-12-19', 'assets': [_active_asset()]},
    )['items'][0]
    assert generic_item['evidence_valid'] is True
    assert generic_item['evidence_sufficient'] is False
    assert generic_item['manual_review'] is True
    assert generic_item['evidence_reason'] == 'no_proof_material_detected'


def test_waiver_validity_requires_basis_approval_and_non_mandatory_clause():
    module = _load_script('eval_quality_metrics')

    def _run(marker: str, text: str, response: dict) -> dict:
        clause = _clause_item(
            'w1', text, marker=marker,
            field_key=f'clause:general:{marker}:w1', category='commercial',
        )
        return module.mandatory_clause_stats(
            [clause], {'w1': response}, source_clause_total=1,
        )

    valid_response = {
        'response_status': 'waived',
        'response_summary': '采购人书面澄清该非实质性条款无需提供样品',
        'notes': '已取得采购人书面澄清函',
        'manual_fields_json': '["response_status","notes"]',
        'updated_by': 'u1',
        'updated_at': '2026-12-19T10:00:00+08:00',
        'deviation_status': 'negative',
        'deviation_description': '根据采购人澄清函第2条，无需提供样品',
        'deviation_confirmed_by': 'u2',
        'deviation_confirmed_at': '2026-12-19T10:05:00+08:00',
    }
    ok = _run('▲', '一般商务条款', valid_response)
    assert ok['waived'] == 1
    assert ok['valid_waiver_count'] == 1
    assert ok['invalid_waiver_count'] == 0

    self_approved = _run(
        '▲', '一般商务条款',
        {**valid_response, 'deviation_confirmed_by': 'u1'},
    )
    assert self_approved['valid_waiver_count'] == 0
    assert 'approval_separate_from_editor' in (
        self_approved['items'][0]['waiver_invalid_reasons']
    )

    unknown_status = _run(
        '▲', '一般商务条款',
        {**valid_response, 'deviation_status': 'approved'},
    )
    assert unknown_status['valid_waiver_count'] == 0
    assert 'missing_approval_status' in (
        unknown_status['items'][0]['waiver_invalid_reasons']
    )

    star = _run('★', '实质性条款', valid_response)
    assert star['valid_waiver_count'] == 0
    assert star['invalid_waiver_count'] == 1
    assert 'non_waivable_mandatory_clause' in star['items'][0]['waiver_invalid_reasons']

    bare = _run('▲', '一般商务条款', {'response_status': 'waived'})
    assert bare['valid_waiver_count'] == 0
    reasons = set(bare['items'][0]['waiver_invalid_reasons'])
    assert {
        'missing_waiver_reason', 'missing_operation_record', 'missing_operator',
        'missing_approval_record',
    } <= reasons


def test_strict_evidence_boundary_match_and_miss_reason_taxonomy():
    module = _load_script('eval_quality_metrics')
    bodies = ['我公司具备5年以上项目经验。']

    # P1-4: "5年" must not be proven by "15年".
    wrong_number = module.strict_evidence_fact_stats(bodies, {
        'tender_original': '',
        'personnel_performance': '项目经理具备15年以上项目经验。',
    })
    assert wrong_number['unevidenced'] == 1
    assert wrong_number['unevidenced_items'][0]['reason'] == 'text_match_failed'
    exact = module.strict_evidence_fact_stats(bodies, {
        'tender_original': '',
        'personnel_performance': '项目经理具备5年以上项目经验。',
    })
    assert exact['unevidenced'] == 0

    missing = module.strict_evidence_fact_stats(bodies, {
        'tender_original': '',
        'personnel_performance': '',
    })
    assert missing['unevidenced_items'][0]['reason'] == 'true_missing_evidence'

    unlinked = module.strict_evidence_fact_stats(
        bodies,
        {'tender_original': '', 'personnel_performance': ''},
        inactive_sources={'stale': '项目经理具备5年以上项目经验。'},
    )
    assert unlinked['unevidenced_items'][0]['reason'] == 'evidence_not_linked'

    cert_bodies = ['我公司通过ISO9001认证。']
    for bad in ('证书编号：ISO90012', '证书编号：ISO9001-2015'):
        result = module.strict_evidence_fact_stats(cert_bodies, {
            'tender_original': '',
            'enterprise_qualification': bad,
        })
        assert result['unevidenced'] == 1
    good = module.strict_evidence_fact_stats(cert_bodies, {
        'tender_original': '',
        'enterprise_qualification': '证书编号：ISO9001认证',
    })
    assert good['unevidenced'] == 0

    classification_error = module.strict_evidence_fact_stats(
        ['我方承诺故障响应时间不超过2小时。'],
        {
            'tender_original': '',
            'confirmed_response': '',
            'enterprise_qualification': '营业执照：响应时间不超过2小时',
        },
    )
    assert classification_error['unevidenced_items'][0]['reason'] == 'classification_error'

    manual = module.strict_evidence_fact_stats(
        ['系统改造投入500万元。'],
        {'tender_original': '其他内容', 'enterprise_qualification': '财务：投入100万元'},
    )
    assert manual['unevidenced_items'][0]['reason'] == 'manual_review'


def test_evaluate_sample_scopes_assets_versions_drafts_and_expiry(tmp_path):
    import json
    import sqlite3

    module = _load_script('eval_quality_metrics')
    db_path = tmp_path / 'storage' / 'data' / 'bid_agent.db'
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        '''
        CREATE TABLE parsed_documents (document_version_id TEXT, result_json TEXT);
        CREATE TABLE bid_sections (
            id TEXT, bid_version_id TEXT, section_key TEXT, title TEXT,
            sort_order INTEGER, body_markdown TEXT
        );
        CREATE TABLE bid_section_versions (
            section_id TEXT, version INTEGER, body_markdown TEXT, change_source TEXT
        );
        CREATE TABLE requirement_items (
            id TEXT, project_id TEXT, document_version_id TEXT, category TEXT,
            field_key TEXT, title TEXT, raw_text TEXT, normalized_value TEXT,
            review_status TEXT, source_refs_json TEXT, extractor_version TEXT,
            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE requirement_responses (
            requirement_item_id TEXT, bid_version_id TEXT, response_status TEXT,
            section_id TEXT, missing_materials_json TEXT, response_summary TEXT,
            notes TEXT, manual_fields_json TEXT, deviation_status TEXT,
            deviation_description TEXT, deviation_confirmed_by TEXT,
            deviation_confirmed_at TEXT, updated_by TEXT, updated_at TEXT
        );
        CREATE TABLE enterprise_assets (
            id TEXT, category TEXT, status TEXT, validity_status TEXT,
            subject_name TEXT, certificate_no TEXT, title TEXT, issuer TEXT,
            issued_on TEXT, expires_on TEXT, review_notes TEXT, tags_json TEXT,
            metadata_json TEXT, review_status TEXT, enabled INTEGER
        );
        CREATE TABLE project_asset_links (project_id TEXT, asset_id TEXT);
        CREATE TABLE enterprise_asset_versions (
            id TEXT, asset_id TEXT, version INTEGER, file_name TEXT
        );
        CREATE TABLE enterprise_asset_parses (
            asset_version_id TEXT, result_json TEXT
        );
        '''
    )
    markdown = (
        '第1包：★必须提供原厂授权书。\n'
        '第1包：▲服务承诺响应时间不超过2小时。'
    )
    source = module.source_mandatory_clauses(markdown)
    conn.execute(
        'INSERT INTO parsed_documents VALUES (?, ?)',
        ('dv1', json.dumps({'markdown': markdown}, ensure_ascii=False)),
    )
    sections = [
        ('s1', 'bid1', 'tech', '技术响应', 1, '针对★必须提供原厂授权书，已提供原厂授权书（甲厂）并加盖公章。'),
        ('s2', 'bid1', 'service', '服务响应', 2, '服务承诺响应时间不超过2小时。'),
    ]
    conn.executemany('INSERT INTO bid_sections VALUES (?,?,?,?,?,?)', sections)
    conn.executemany(
        'INSERT INTO bid_section_versions VALUES (?,?,?,?)',
        [('s1', 1, sections[0][5], 'generated'), ('s2', 1, sections[1][5], 'generated')],
    )
    refs1 = json.dumps([{
        'marker': '★', 'package': '第1包', 'package_candidates': ['第1包'],
        'package_source': 'prefix', 'offset': source[0]['offset'],
        'line': source[0]['line'], 'quote': '必须提供原厂授权书',
    }], ensure_ascii=False)
    refs2 = json.dumps([{
        'marker': '▲', 'package': '第1包', 'package_candidates': ['第1包'],
        'package_source': 'prefix', 'offset': source[1]['offset'],
        'line': source[1]['line'], 'quote': '服务承诺响应时间不超过2小时',
    }], ensure_ascii=False)
    conn.executemany(
        'INSERT INTO requirement_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
        [
            (
                'c1', 'p1', 'dv1', 'technical', 'clause:第1包:★:c1',
                '★必须提供原厂授权书', '★必须提供原厂授权书', '★必须提供原厂授权书',
                'draft', refs1, 'b07-rule-v2', '2026-12-19T10:00:00', '2026-12-19T10:00:00',
            ),
            (
                'c2', 'p1', 'dv1', 'commercial', 'clause:第1包:▲:c2',
                '▲服务承诺响应时间不超过2小时', '▲服务承诺响应时间不超过2小时',
                '▲服务承诺响应时间不超过2小时',
                'draft', refs2, 'b07-rule-v2', '2026-12-19T10:00:00', '2026-12-19T10:00:00',
            ),
        ],
    )
    conn.executemany(
        'INSERT INTO requirement_responses VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        [
            (
                'c1', 'bid1', 'responded', 's1', '[]',
                '可用资产：原厂授权书（甲厂）', '', '["response_status"]',
                'pending_review', '', '', '', 'u1', '2026-12-19T10:10:00',
            ),
            (
                'c2', 'bid1', 'drafted', 's2', '[]',
                '', '我方承诺故障响应时间不超过2小时。', '["notes"]',
                'pending_review', '', '', '', 'u1', '2026-12-19T10:10:00',
            ),
        ],
    )
    conn.executemany(
        'INSERT INTO enterprise_assets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        [
            ('a1', 'qualification', 'active', 'valid', '示例科技', 'AUTH-2026-001',
             '原厂授权书（甲厂）', '甲厂', '', '2028-12-31', '', '[]', '{}', 'approved', 1),
            ('a_expired', 'qualification', 'active', 'valid', '示例科技', 'OLD-001',
             '过期授权书', '甲厂', '', '2020-01-01', '', '[]', '{}', 'approved', 1),
            ('a_other', 'qualification', 'active', 'valid', '其他公司', 'OTHER-001',
             '原厂授权书（其他项目）', '乙厂', '', '2099-12-31', '', '[]', '{}', 'approved', 1),
        ],
    )
    conn.executemany(
        'INSERT INTO project_asset_links VALUES (?, ?)',
        [('p1', 'a1'), ('p1', 'a_expired')],
    )
    conn.executemany(
        'INSERT INTO enterprise_asset_versions VALUES (?,?,?,?)',
        [
            ('v1_old', 'a1', 1, 'old.pdf'), ('v1_new', 'a1', 2, 'new.pdf'),
            ('ve_1', 'a_expired', 1, 'expired.pdf'), ('vo_1', 'a_other', 1, 'other.pdf'),
        ],
    )
    conn.executemany(
        'INSERT INTO enterprise_asset_parses VALUES (?, ?)',
        [
            ('v1_old', json.dumps({'fields': ['旧版授权书 响应时间2小时 已过期']}, ensure_ascii=False)),
            ('v1_new', json.dumps({'fields': ['原厂授权书 有效期至2028-12-31']}, ensure_ascii=False)),
            ('ve_1', json.dumps({'fields': ['过期授权书 不应用于任何条款']}, ensure_ascii=False)),
            ('vo_1', json.dumps({'fields': ['其他项目授权书 期限5年']}, ensure_ascii=False)),
        ],
    )
    conn.commit()
    conn.close()
    sample_dir = tmp_path / 'samples' / '01-demo'
    sample_dir.mkdir(parents=True)
    (sample_dir / 'result.json').write_text(
        json.dumps({
            'slug': '01-demo', 'project_id': 'p1', 'bid_version_id': 'bid1',
            'document_version_id': 'dv1',
        }, ensure_ascii=False),
        encoding='utf-8',
    )
    sample = module.evaluate_sample(sample_dir, db_path)
    mandatory = sample['mandatory_clause_response']
    assert mandatory['total'] == 2
    assert mandatory['requirement_stored_count'] == 2
    assert mandatory['formal_responded'] == 1
    assert mandatory['evidence_sufficient_count'] == 1
    assert mandatory['manual_review_count'] == 0
    items = {item['id']: item for item in mandatory['items']}
    assert items['c1']['evidence_sufficient'] is True
    assert items['c1']['linked_asset_ids'] == ['a1']
    assert items['c2']['evidence_linked'] is False
    strict = sample['strict_evidence_facts']
    # Drafted response notes manually edited must not become confirmed_response;
    # the token is surfaced as evidence_not_linked triage instead.
    c2_items = [item for item in strict['unevidenced_items'] if item['token'] == '2小时']
    assert c2_items and c2_items[0]['reason'] == 'evidence_not_linked'


# ---------------------------------------------------------------------------
# GPT review counterexamples: negative notes, cross-package assets, material
# combination, clause-level binding / versioning and per-clause metrics
# ---------------------------------------------------------------------------

def test_clause_evidence_ignores_negative_notes_and_generic_prose():
    module = _load_script('eval_quality_metrics')
    clause = _clause_item('c1', '须提供厂家授权书', package='第1包')
    assets = [_active_asset(
        id='a_auth', title='厂家授权书', certificate_no='AUTH-001', issuer='甲厂',
        text='厂家授权书 授权甲方产品参与本次投标',
    )]
    sections = {'s1': {'id': 's1', 'body_markdown': (
        '本章对其他项目的服务流程进行详细说明，确保项目按时完成。'
    )}}
    response = {
        'response_status': 'responded', 'section_id': 's1',
        'missing_materials_json': '[]',
        'response_summary': '已按章节完成响应',
        'notes': '未提供厂家授权书，请勿使用',
    }
    item = module.mandatory_clause_stats(
        [clause], {'c1': response}, source_clause_total=1,
        sections_by_id=sections,
        evidence_context={'as_of': '2026-12-19', 'assets': assets},
    )['items'][0]
    assert item['body_valid'] is True
    assert item['clause_responded'] is True
    # Prose answers something else: not a substantive response to this clause.
    assert item['clause_response_present'] is True
    assert item['clause_substantive'] is False
    # Notes ("未提供…请勿使用") must never link the asset as positive proof.
    assert item['evidence_linked'] is False
    assert item['evidence_valid'] is False
    assert item['evidence_sufficient'] is False
    assert item['evidence_reason'] == 'evidence_not_linked'

    negative_summary = module.mandatory_clause_stats(
        [clause],
        {'c1': {**response, 'response_summary': '未提供厂家授权书，请勿使用', 'notes': ''}},
        source_clause_total=1, sections_by_id=sections,
        evidence_context={'as_of': '2026-12-19', 'assets': assets},
    )['items'][0]
    assert negative_summary['evidence_linked'] is False
    assert negative_summary['evidence_sufficient'] is False


def test_clause_evidence_rejects_cross_package_and_other_clause_attachments():
    module = _load_script('eval_quality_metrics')
    auth_clause = _clause_item('c1', '须提供厂家授权书', package='第1包')
    promise_clause = _clause_item('c2', '须提供售后服务承诺函', package='第1包', marker='▲')
    second_package_auth = _active_asset(
        id='a_pkg2', title='第2包厂家授权书', certificate_no='AUTH-P2',
        issuer='甲厂', text='第2包厂家授权书 授权甲方产品参与第2包投标',
    )
    first_package_auth = _active_asset(
        id='a_pkg1', title='原厂授权书（甲厂）', certificate_no='AUTH-2026-001',
        text='原厂授权书 授权甲方产品参与本次投标',
    )

    # Markers + explicit asset markers: cross-package asset inside the clause's
    # own block is still rejected by the shared applicability guard.
    marked_body = (
        '### 1. ★须提供厂家授权书\n'
        '<!-- evidence-bind requirement_id=c1 -->\n'
        '- **可关联材料**：第2包厂家授权书（甲厂）\n'
        '  <!-- evidence-asset requirement_id=c1 asset_id=a_pkg2 -->\n'
        '- **响应要点**：\n'
        '  - 已准备第2包厂家授权书用于本项目。\n'
    )
    stats = module.mandatory_clause_stats(
        [auth_clause],
        {'c1': {
            'response_status': 'responded', 'section_id': 's1',
            'missing_materials_json': '[]',
            'response_summary': '可用资产：第2包厂家授权书',
        }},
        source_clause_total=1,
        sections_by_id={'s1': {'id': 's1', 'body_markdown': marked_body}},
        evidence_context={'as_of': '2026-12-19', 'assets': [second_package_auth]},
    )
    item = stats['items'][0]
    assert item['clause_block_via_marker'] is True
    assert item['evidence_linked'] is False
    assert item['evidence_sufficient'] is False
    assert item['evidence_reason'] == 'evidence_scope_mismatch'
    assert item['inapplicable_asset_ids'] == ['a_pkg2']

    # Legacy body without markers: heading scoping means clause c2's 附件证据
    # line cannot be shared with clause c1.
    legacy_body = (
        '### 1. ★须提供厂家授权书\n'
        '- **响应要点**：\n'
        '  - 针对厂家授权书已准备相应说明。\n'
        '\n'
        '### 2. ▲须提供售后服务承诺函\n'
        '- **附件证据**：原厂授权书（甲厂） 授权甲方产品参与本次投标\n'
    )
    sections = {'s1': {'id': 's1', 'body_markdown': legacy_body}}
    c1_item = module.mandatory_clause_stats(
        [auth_clause],
        {'c1': {
            'response_status': 'responded', 'section_id': 's1',
            'missing_materials_json': '[]',
        }},
        source_clause_total=1, sections_by_id=sections,
        evidence_context={'as_of': '2026-12-19', 'assets': [first_package_auth]},
    )['items'][0]
    assert c1_item['clause_block_found'] is True
    assert c1_item['clause_block_via_marker'] is False
    assert c1_item['evidence_linked'] is False
    assert c1_item['evidence_reason'] == 'evidence_not_linked'

    # The same attachment line belongs to c2's own block (linked, but it is an
    # authorization letter while c2 demands a commitment letter).
    c2_item = module.mandatory_clause_stats(
        [promise_clause],
        {'c2': {
            'response_status': 'responded', 'section_id': 's1',
            'missing_materials_json': '[]',
        }},
        source_clause_total=1, sections_by_id=sections,
        evidence_context={'as_of': '2026-12-19', 'assets': [first_package_auth]},
    )['items'][0]
    assert c2_item['linked_asset_ids'] == ['a_pkg1']
    assert c2_item['evidence_sufficient'] is False
    assert 'required_material_not_matched' in c2_item['evidence_reason']


def test_clause_evidence_verifies_marker_version_and_requirement_identity():
    module = _load_script('eval_quality_metrics')
    clause = _clause_item('c1', '须提供厂家授权书', package='第1包')
    asset = _active_asset(
        id='a1', title='原厂授权书（甲厂）', issuer='甲厂',
        latest_version={'id': 'v_new', 'version': 2},
    )
    response = {
        'response_status': 'responded', 'section_id': 's1',
        'missing_materials_json': '[]',
    }

    def _run(marker: str) -> dict:
        body = (
            '### 1. ★须提供厂家授权书\n'
            '<!-- evidence-bind requirement_id=c1 -->\n'
            f'{marker}\n'
            '- **响应要点**：\n'
            '  - 已提供原厂授权书（甲厂）并加盖公章。\n'
        )
        return module.mandatory_clause_stats(
            [clause], {'c1': response}, source_clause_total=1,
            sections_by_id={'s1': {'id': 's1', 'body_markdown': body}},
            evidence_context={'as_of': '2026-12-19', 'assets': [asset]},
        )['items'][0]

    stale = _run('<!-- evidence-asset requirement_id=c1 asset_id=a1 asset_version_id=v_old -->')
    assert stale['clause_block_via_marker'] is True
    assert stale['evidence_linked'] is False
    assert stale['evidence_reason'] == 'stale_asset_version'
    assert stale['stale_asset_ids'] == ['a1']

    foreign = _run('<!-- evidence-asset requirement_id=c_other asset_id=a1 asset_version_id=v_new -->')
    # Marker bound to another clause id is ignored; legacy text in own block
    # still links the asset by its title.
    assert foreign['evidence_linked'] is True

    current = _run('<!-- evidence-asset requirement_id=c1 asset_id=a1 asset_version_id=v_new -->')
    assert current['evidence_linked'] is True
    assert current['evidence_sufficient'] is True
    assert current['evidence_status'] == 'sufficient'


def test_clause_evidence_requires_all_listed_certificates():
    module = _load_script('eval_quality_metrics')
    clause = _clause_item('c1', '须同时提供ISO9001和ISO14001认证证书', package='第1包')
    iso9001 = _active_asset(
        id='a_iso9001', title='ISO9001 质量管理体系认证证书',
        certificate_no='ISO-9001-001', text='ISO9001 质量管理体系认证证书',
    )
    sections = {'s1': {'id': 's1', 'body_markdown': (
        '- **响应要点**：\n  - 已按 ISO9001 和 ISO14001 认证要求提供体系证书材料。\n'
    )}}
    item = module.mandatory_clause_stats(
        [clause],
        {'c1': {
            'response_status': 'responded', 'section_id': 's1',
            'missing_materials_json': '[]',
            'response_summary': '可用资产：ISO9001 质量管理体系认证证书',
        }},
        source_clause_total=1, sections_by_id=sections,
        evidence_context={'as_of': '2026-12-19', 'assets': [iso9001]},
    )['items'][0]
    assert item['required_materials'] == [
        '质量管理体系认证证书（ISO9001）', '环境管理体系认证证书（ISO14001）',
    ]
    assert item['evidence_valid'] is True
    assert item['evidence_sufficient'] is False
    assert item['evidence_reason'] == (
        'required_material_not_matched:环境管理体系认证证书（ISO14001）'
    )


def test_clause_level_response_metrics_do_not_credit_shared_section_body():
    module = _load_script('eval_quality_metrics')
    c1 = _clause_item('c1', '须提供厂家授权书', package='第1包')
    c2 = _clause_item('c2', '须支持2小时故障响应', package='第1包', marker='▲')
    body = (
        '### 1. ★须提供厂家授权书\n'
        '<!-- evidence-bind requirement_id=c1 -->\n'
        '- **要求依据**：★须提供厂家授权书\n'
        '- **响应要点**：\n'
        '  - 已针对厂家授权书说明提交安排并加盖公章。\n'
        '\n'
        '### 2. ▲须支持2小时故障响应\n'
        '<!-- evidence-bind requirement_id=c2 -->\n'
        '- **要求依据**：▲须支持2小时故障响应\n'
    )
    stats = module.mandatory_clause_stats(
        [c1, c2],
        {
            'c1': {'response_status': 'responded', 'section_id': 's1', 'missing_materials_json': '[]'},
            'c2': {'response_status': 'responded', 'section_id': 's1', 'missing_materials_json': '[]'},
        },
        source_clause_total=2,
        sections_by_id={'s1': {'id': 's1', 'body_markdown': body}},
        evidence_context={'as_of': '2026-12-19', 'assets': []},
    )
    assert stats['total'] == 2
    # Whole section has effective content, so both clauses see section body valid.
    assert stats['body_valid_count'] == 2
    # Only c1 owns a substantive response block.
    assert stats['clause_response_count'] == 1
    assert stats['clause_response_rate'] == 0.5
    assert stats['clause_substantive_count'] == 1
    assert stats['clause_substantive_rate'] == 0.5
    items = {item['id']: item for item in stats['items']}
    assert items['c1']['clause_response_present'] is True
    assert items['c1']['clause_substantive'] is True
    assert items['c2']['clause_response_present'] is False
    assert items['c2']['clause_substantive'] is False
    assert items['c2']['evidence_sufficient'] is False


def test_scoring_rule_completeness_requires_own_clause_response_content():
    module = _load_script('eval_quality_metrics')
    s1 = _clause_item('s1', '实施方案完整', marker='★', package=None, category='scoring')
    s2 = _clause_item('s2', '售后保障完善', marker='★', package=None, category='scoring')
    body = (
        '### 1. ★实施方案完整\n'
        '<!-- evidence-bind requirement_id=s1 -->\n'
        '- **响应要点**：\n'
        '  - 针对实施方案完整提供详细实施计划与里程碑安排。\n'
        '\n'
        '### 2. ★售后保障完善\n'
        '<!-- evidence-bind requirement_id=s2 -->\n'
        '- **要求依据**：★售后保障完善\n'
    )
    stats = module.scoring_rule_stats(
        [s1, s2],
        {
            's1': {'response_status': 'drafted', 'section_id': 'sec', 'missing_materials_json': '[]'},
            's2': {'response_status': 'drafted', 'section_id': 'sec', 'missing_materials_json': '[]'},
        },
        {'sec': {'id': 'sec', 'body_markdown': body}},
    )
    # Whole-section body validity alone no longer counts the second rule complete.
    assert stats['content_material_complete'] == 1
    assert stats['clause_response_count'] == 1
    assert stats['clause_substantive_count'] == 1

def test_round5_legacy_titles_and_exclusive_markers():
    module = _load_script('eval_quality_metrics')
    title = '★' + '故障响应承诺' * 12
    short = title[1:49] + '…'
    body = f'### 1. ★ {short}\n第一条正文\n### 2. 价格\n价格正文\n## 附录\n其他证据'
    extract = module._extract_clause_block
    assert extract(body, {'title': title})[0].strip() == '第一条正文'
    assert extract(body, {'title': '价格'})[0].strip() == '价格正文'
    assert not extract(body + '\n' + body, {'title': title})[1]
    foreign = '<!-- evidence-bind requirement_id=b -->\n我方将在2小时内完成现场修复。'
    assert not extract(foreign, {'id': 'a'})[1]
    assert not extract(foreign + '\n' + foreign, {'id': 'b'})[1]
    assert '其他证据' not in extract(foreign + '\n## 附录\n其他证据', {'id': 'b'})[0]


def test_round5_numeric_direction_and_units():
    module = _load_script('eval_quality_metrics')
    for requirement, actual, expected in [
        ('故障须在2小时内修复', '12小时', False),
        ('故障须在2小时内修复', '90分钟', True),
        ('不超过2小时', '2天', False),
        ('不超过2小时', '至少1小时', False),
        ('不低于99.9%', '99.99%', True),
        ('不低于99.9%', '99%', False),
        ('质保不少于3年', '2年', False),
        ('质保不少于3年', '36个月', True),
        ('质保为5年', '15年', False),
        ('大于5年', '5年', False),
        ('符合GB/T2423.5-2019', 'GB/T2423.5-2019', True),
        ('符合GB/T2423.5-2019', 'GB/T2423.5-2020', False),
        ('符合ISO9001且质保至少2年', 'ISO90012并质保3年', False),
    ]:
        assert module._clause_substance(requirement, f'我方承诺实际指标为{actual}。') is expected


def test_round5_stale_reference_overrides_matching_summary():
    module = _load_script('eval_quality_metrics')
    result = module.evaluate_clause_evidence(
        {'id': 'r', 'title': '★提供厂家授权书'},
        {'response_status': 'responded', 'response_summary': '可用资产：厂家授权书'},
        {'body_markdown': '<!-- evidence-bind requirement_id=r -->\n我方已提交盖章的厂家授权书。\n'
                          '<!-- evidence-asset requirement_id=r asset_id=a asset_version_id=old -->'},
        evidence_context={'assets': [_active_asset(id='a', title='厂家授权书', latest_version={'id': 'new'})]},
    )
    assert result['evidence_reason'] == 'stale_asset_version'
    assert not result['evidence_sufficient'] and not result['linked_asset_ids']


def test_round7_quantities_bind_subject_and_reject_negation_restatement():
    module = _load_script('eval_quality_metrics')
    cases = [
        ('响应≤2小时，修复≤6小时', '1小时响应，12小时修复', False),
        ('响应≤2小时，修复≤6小时', '我方承诺响应1小时，修复4小时。', True),
        ('2小时内修复', '招标要求2小时，实际承诺12小时', False),
        ('2小时内修复', '我方承诺2小时内完成修复。', True),
        ('质保不少于3年', '无法提供3年质保，实际承诺1年', False),
        ('质保不少于3年', '我方承诺提供3年质保。', True),
    ]
    for requirement, reply, expected in cases:
        assert module._clause_substance(requirement, reply) is expected, (requirement, reply)


def test_round7_summary_and_body_references_check_their_own_timestamps():
    module = _load_script('eval_quality_metrics')
    clause = _clause_item('r', '★须提供厂家授权书', package='第1包', marker='★')
    asset = _active_asset(
        id='a', title='原厂授权书（甲厂）', latest_version={
            'id': 'v2', 'version': 2, 'created_at': '2026-12-19T00:00:00+00:00',
        },
    )
    response = {
        'response_status': 'responded', 'section_id': 's1',
        'missing_materials_json': '[]', 'response_summary': '可用资产：原厂授权书（甲厂）',
    }
    body = (
        '<!-- evidence-bind requirement_id=r -->\n'
        '我方已按招标要求提供厂家授权书并加盖公章。\n'
    )
    # Old summary (row 12-18) cannot borrow the chapter's later timestamp (12-20).
    old_summary = module.evaluate_clause_evidence(
        clause,
        {**response, 'updated_at': '2026-12-18T00:00:00+00:00'},
        {'id': 's1', 'body_markdown': body, 'updated_at': '2026-12-20T00:00:00+00:00'},
        evidence_context={'as_of': '2026-12-20', 'assets': [asset]},
    )
    assert old_summary['evidence_reason'] == 'stale_asset_version'
    assert not old_summary['evidence_sufficient']

    # Old chapter body (section 12-18) cannot borrow the row's later timestamp.
    body_with_title = body + '证明材料为原厂授权书（甲厂）。\n'
    old_body = module.evaluate_clause_evidence(
        clause,
        {**response, 'response_summary': '', 'updated_at': '2026-12-20T00:00:00+00:00'},
        {'id': 's1', 'body_markdown': body_with_title, 'updated_at': '2026-12-18T00:00:00+00:00'},
        evidence_context={'as_of': '2026-12-20', 'assets': [asset]},
    )
    assert old_body['evidence_reason'] == 'stale_asset_version'
    assert not old_body['evidence_sufficient']

    # Both references current -> valid link.
    current = module.evaluate_clause_evidence(
        clause,
        {**response, 'updated_at': '2026-12-20T00:00:00+00:00'},
        {'id': 's1', 'body_markdown': body_with_title, 'updated_at': '2026-12-20T00:00:00+00:00'},
        evidence_context={'as_of': '2026-12-20', 'assets': [asset]},
    )
    assert current['evidence_linked'] is True
    assert current['evidence_sufficient'] is True


def test_round7_versionless_marker_goes_to_manual_review():
    module = _load_script('eval_quality_metrics')
    asset = _active_asset(
        id='a', title='原厂授权书（甲厂）', latest_version={
            'id': 'v2', 'version': 2, 'created_at': '2026-12-19T00:00:00+00:00',
        },
    )
    body = (
        '### 1. ★须提供厂家授权书\n'
        '<!-- evidence-bind requirement_id=r -->\n'
        '<!-- evidence-asset requirement_id=r asset_id=a -->\n'
        '我方已按招标要求提供厂家授权书并加盖公章。\n'
    )
    result = module.evaluate_clause_evidence(
        {'id': 'r', 'title': '★须提供厂家授权书', 'package': '第1包'},
        {'response_status': 'responded', 'section_id': 's1', 'missing_materials_json': '[]'},
        {'id': 's1', 'body_markdown': body, 'updated_at': '2026-12-20T00:00:00+00:00'},
        evidence_context={'as_of': '2026-12-20', 'assets': [asset]},
    )
    assert result['evidence_reason'] == 'marker_missing_asset_version'
    assert result['manual_review'] is True
    assert result['evidence_sufficient'] is False
    assert result['linked_asset_ids'] == []


def test_scoring_substance_ignores_score_points_and_detects_template_replies():
    module = _load_script('eval_quality_metrics')
    clause_text = '25分：提供质保承诺，质保期不少于3年。'
    reply = '我方承诺质保期3年，并提供原厂售后服务承诺函。'
    # 普通条款仍需比较“25分”；评分规则只把分值当权重，不应要求正文复述分值。
    assert module._clause_substance(clause_text, reply) is False
    assert module._clause_substance(clause_text, reply, category='scoring') is True

    scoring = [
        _clause_item('s1', clause_text, marker='★', package=None, category='scoring'),
        _clause_item('s2', '售后服务完善 10分', marker='★', package=None, category='scoring'),
    ]
    body = (
        '### 1. ★25分：提供质保承诺，质保期不少于3年。\n'
        '<!-- evidence-bind requirement_id=s1 -->\n'
        '我方承诺质保期3年，并提供原厂售后服务承诺函。\n'
        '\n'
        '### 2. ★售后服务完善 10分\n'
        '<!-- evidence-bind requirement_id=s2 -->\n'
        '- 响应要点：\n'
        '  - 对照得分条件逐项说明响应措施、实施安排和可核实依据。\n'
    )
    stats = module.scoring_rule_stats(
        scoring,
        {
            's1': {'response_status': 'drafted', 'section_id': 'sec', 'missing_materials_json': '[]'},
            's2': {'response_status': 'drafted', 'section_id': 'sec', 'missing_materials_json': '[]'},
        },
        {'sec': {'id': 'sec', 'body_markdown': body}},
    )
    assert stats['clause_response_count'] == 2
    assert stats['clause_template_only_count'] == 1
    assert stats['clause_substantive_count'] == 1

    certificate_clause = _clause_item(
        's3', '产品节能降耗能力', marker='★', package=None, category='scoring',
    )
    certificate_body = (
        '### 1. ★产品节能降耗能力\n'
        '<!-- evidence-bind requirement_id=s3 -->\n'
        '- 认证要求（产品节能降耗能力）：按招标文件要求提供国家确定的认证机构出具的、'
        '处于有效期内的节能产品认证证书或强制性产品认证证书，证书所列产品型号须与所投产品一致。\n'
    )
    certificate_item = module.evaluate_clause_evidence(
        certificate_clause,
        {'response_status': 'drafted', 'section_id': 'sec'},
        {'id': 'sec', 'body_markdown': certificate_body},
    )
    assert certificate_item['clause_response_present'] is True
    assert certificate_item['clause_template_only'] is True
    assert certificate_item['clause_substantive'] is False


def test_mandatory_template_restatement_is_not_counted_as_substantive():
    module = _load_script('eval_quality_metrics')
    clause = _clause_item(
        'c1', '▲达到预计交付日期前通知采购人',
        package='第1包', marker='▲', category='commercial',
    )
    body = (
        '### 1. ▲达到预计交付日期前通知采购人\n'
        '<!-- evidence-bind requirement_id=c1 -->\n'
        '- **响应要点**：\n'
        '  - 针对“达到预计交付日期前通知采购人”按功能点准备系统实际操作截图或演示材料，'
        '清晰显示功能入口、操作路径与结果，由对应模块负责人复核并纳入实施/运维服务方案。\n'
    )
    stats = module.mandatory_clause_stats(
        [clause],
        {'c1': {
            'response_status': 'responded', 'section_id': 's1',
            'missing_materials_json': '[]',
        }},
        source_clause_total=1,
        sections_by_id={'s1': {'id': 's1', 'body_markdown': body}},
        evidence_context={'as_of': '2026-12-20', 'assets': []},
    )
    item = stats['items'][0]
    assert item['clause_response_present'] is True
    assert item['clause_template_only'] is True
    assert item['clause_substantive'] is False
    assert stats['clause_response_count'] == 1
    assert stats['clause_template_only_count'] == 1
    assert stats['clause_substantive_count'] == 0


def test_legacy_summary_link_after_new_asset_version_is_stale():
    module = _load_script('eval_quality_metrics')
    clause = _clause_item('c1', '须提供厂家授权书', package='第1包')
    asset = _active_asset(
        id='a1', title='原厂授权书（甲厂）',
        latest_version={'id': 'v2', 'version': 2, 'created_at': '2026-12-20T10:00:00+08:00'},
    )
    row = {
        'response_status': 'responded', 'section_id': 's1',
        'missing_materials_json': '[]', 'response_summary': '可用资产：原厂授权书（甲厂）',
        'updated_at': '2026-12-20T09:00:00+08:00',
    }
    old_section = {
        'id': 's1', 'updated_at': '2026-12-19T10:00:00+08:00',
        'body_markdown': '我方已提交原厂授权书（甲厂）并加盖公章。',
    }
    stale = module.evaluate_clause_evidence(
        clause, row, old_section,
        evidence_context={'as_of': '2026-12-20', 'assets': [asset]},
    )
    assert stale['evidence_reason'] == 'stale_asset_version'
    assert stale['stale_asset_ids'] == ['a1']
    assert stale['linked_asset_ids'] == []
    assert stale['evidence_sufficient'] is False

    current_section = {
        **old_section, 'updated_at': '2026-12-20T11:00:00+08:00',
    }
    current = module.evaluate_clause_evidence(
        clause, row, current_section,
        evidence_context={'as_of': '2026-12-20', 'assets': [asset]},
    )
    assert current['evidence_reason'] != 'stale_asset_version'
    assert current['linked_asset_ids'] == ['a1']


def test_round5_rescore_does_not_trust_empty_legacy_missing_list():
    module = _load_script('eval_quality_metrics')
    item = {'category': 'scoring', 'id': 'r', 'title': '同时提供ISO9001和ISO14001'}
    result = module.scoring_rule_stats(
        [item], {'r': {'section_id': 's', 'response_status': 'drafted', 'missing_materials_json': '[]'}},
        {'s': {'body_markdown': '我方已提供相关证书并加盖单位公章。'}},
        evidence_context={'assets': [_active_asset(id='a', title='ISO9001认证证书')]},
    )
    assert result['clause_response_count'] == 1
    assert result['content_material_complete'] == 0
