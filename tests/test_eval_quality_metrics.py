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
    assert 'evidence_sufficient' not in rules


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
    assert stats['waived_rate'] == 0.25
    assert stats['content_material_complete'] == 2
    assert stats['content_material_completeness_rate'] == 0.5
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
    assert 'evidence_sufficient' not in stats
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


def test_golden_clause_dataset_files_cover_three_samples():
    module = _load_script('eval_quality_metrics')
    expected = {
        '01-anyang-service': 1,
        '02-anhui-goods': 25,
        '03-customs-docx': 17,
    }
    for slug, count in expected.items():
        golden = module.load_golden_clauses(slug)
        assert golden is not None, slug
        clauses = golden['clauses']
        assert len(clauses) == count
        ids = [item['id'] for item in clauses]
        assert len(set(ids)) == count
        offsets = [item['source_offset'] for item in clauses]
        assert offsets == sorted(offsets)
        assert all(item['text'] and item['marker'] in {'★', '▲'} for item in clauses)
        for dup in golden.get('duplicate_source_occurrences', []):
            assert dup['clause_id'] in ids
        for excluded in golden['excluded_markers']:
            assert excluded['reason']