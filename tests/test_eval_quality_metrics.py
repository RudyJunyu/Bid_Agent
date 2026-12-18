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
    assert rules['evidence_sufficient'] is None
    assert rules['evidence_sufficiency_rate'] is None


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
    assert stats['evidence_sufficient'] == 2
    assert stats['evidence_sufficiency_rate'] == 0.5
    assert stats['response_status_counts'] == {
        'drafted': 2, 'responded': 1, 'waived': 1,
    }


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