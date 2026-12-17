"""Evaluation helpers for scoring metrics and golden annotations."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    path = ROOT / 'scripts' / f'{name}.py'
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _item(title, *, group, score_text, text):
    return {
        'category': 'scoring',
        'title': title,
        'group': group,
        'normalized_value': score_text,
        'raw_text': text,
        'source_refs': [{'block_id': 'b1', 'page': 1}],
    }


def test_score_scoring_is_one_to_one_and_checks_score_and_group():
    module = _load_script('eval_requirement_recall')
    items = [
        _item('业绩（第1包）', group='第1包', score_text='6分', text='供货业绩每提供一个得1分'),
        _item('业绩（第2包）', group='第2包', score_text='6分', text='供货业绩每提供一个得1分'),
        _item('价格分（第1包）', group='第1包', score_text='30分', text='低价优先法'),
    ]
    specs = [
        {'id': 'p1', 'group': '第1包', 'score': 6, 'must_contain_any': ['供货业绩']},
        {'id': 'p2', 'group': '第2包', 'score': 6, 'must_contain_any': ['供货业绩']},
        {'id': 'price', 'group': '第1包', 'score': 30, 'must_contain_any': ['价格分', '低价优先法']},
        {'id': 'missing', 'group': '第1包', 'score': 5, 'must_contain_any': ['培训方案']},
    ]
    report = module.score_scoring(items, specs)
    assert report['total'] == 4
    assert report['hits'] == 3
    assert report['recall'] == 3 / 4
    assert report['one_to_one'] is True
    assert report['score_checked'] == 3
    assert report['score_correct'] == 3
    assert report['score_accuracy'] == 1.0
    assert report['group_checked'] == 3
    assert report['group_correct'] == 3
    assert report['group_accuracy'] == 1.0
    by_id = {row['id']: row for row in report['rows']}
    assert {by_id['p1']['title'], by_id['p2']['title']} == {'业绩（第1包）', '业绩（第2包）'}
    assert by_id['p1']['extracted_group'] != by_id['p2']['extracted_group']
    assert by_id['missing']['hit'] is False
    # Two same-title specs cannot consume the same item twice.
    hits_titles = [by_id['p1']['title'], by_id['p2']['title']]
    assert len(set(hits_titles)) == 2


def test_score_scoring_flags_wrong_score_and_blocks_cross_package_match():
    module = _load_script('eval_requirement_recall')
    items = [_item('业绩（第1包）', group='第1包', score_text='6分', text='供货业绩')]
    wrong_score = module.score_scoring(items, [
        {'id': 'p1', 'group': '第1包', 'score': 10, 'must_contain_any': ['供货业绩']},
    ])
    assert wrong_score['hits'] == 1
    assert wrong_score['score_checked'] == 1
    assert wrong_score['score_correct'] == 0
    assert wrong_score['score_accuracy'] == 0.0

    wrong_group = module.score_scoring(items, [
        {'id': 'p2', 'group': '第2包', 'score': 6, 'must_contain_any': ['供货业绩']},
    ])
    assert wrong_group['hits'] == 0
    assert wrong_group['group_checked'] == 0


def test_parsed_scoring_table_evaluator_reports_groups_and_proofs():
    module = _load_script('eval_layered_baseline')
    blocks = [
        {'id': 'p1', 'type': 'section', 'text': '第1 包：', 'page': None,
         'section_path': ['第四章 评标办法（综合评分法）']},
        {'id': 't1', 'type': 'table', 'page': '64',
         'section_path': ['第四章 评标办法（综合评分法）'],
         'text': '\n'.join([
             '| 类别 | 评分内容 | 评分标准 | 分值范围 |',
             '| --- | --- | --- | --- |',
             '| 技术资信分 （70 分） | 业绩 | 每提供一个得1分，满分6分。提供合同扫描件。 | 0-6分 |',
             '| 价格分 （30 分） | 价格分统一采用低价优先法，满分30分。 |  |  |',
         ])},
        {'id': 'p2', 'type': 'section', 'text': '第2 包：', 'page': None,
         'section_path': ['第四章 评标办法（综合评分法）']},
        {'id': 't2', 'type': 'table', 'page': '67',
         'section_path': ['第四章 评标办法（综合评分法）'],
         'text': '\n'.join([
             '| 类别 | 评分内容 | 评分标准 | 分值范围 |',
             '| --- | --- | --- | --- |',
             '| 技术资信分 （70 分） | 业绩 | 每提供一个得1分，满分6分。 | 0-6分 |',
             '| 价格分 （30 分） | 价格分统一采用低价优先法，满分30分。 |  |  |',
         ])},
    ]
    golden = {
        'scoring_items': [
            {'id': 'p1', 'group': '第1包', 'score': 6, 'must_contain_any': ['业绩']},
            {'id': 'p2', 'group': '第2包', 'score': 6, 'must_contain_any': ['业绩']},
            {'id': 'price1', 'group': '第1包', 'score': 30, 'must_contain_any': ['价格分']},
            {'id': 'price2', 'group': '第2包', 'score': 30, 'must_contain_any': ['价格分']},
        ],
    }
    report = module._evaluate_scoring_table(blocks, golden)
    assert report['item_count'] == 4
    assert report['total_score'] == 72.0
    assert report['group_count'] == 2
    assert report['proof_requirement_items'] >= 1
    assert report['golden']['hits'] == 4
    assert report['golden']['score_accuracy'] == 1.0
    assert report['golden']['group_accuracy'] == 1.0
    assert all(row['complete'] for row in report['group_completeness'])
    assert report['golden_total_score'] == 72.0
    assert report['total_matches_golden'] is True


def test_golden_scoring_annotations_include_calibrated_package_totals():
    anhui = json.loads((ROOT / 'docs/samples/golden/02-anhui-wenxianxitong.json').read_text(encoding='utf-8'))
    customs = json.loads((ROOT / 'docs/samples/golden/03-customs-shujuzhili.json').read_text(encoding='utf-8'))
    anhui_items = anhui['scoring_items']
    customs_items = customs['scoring_items']
    assert len(anhui_items) == 13
    assert sum(item['score'] for item in anhui_items) == 200
    for group in ('第1包', '第2包'):
        assert sum(item['score'] for item in anhui_items if item.get('group') == group) == 100
    assert all(item.get('group') for item in anhui_items)
    assert len(customs_items) == 9
    assert sum(item['score'] for item in customs_items) == 100
    assert all(item.get('group') == '第2包' for item in customs_items)