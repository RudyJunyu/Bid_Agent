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