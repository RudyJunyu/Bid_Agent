"""Regressions for compound same-unit numeric clauses found in real tender acceptance.

Sourced from the public sample ``CG2025-BJ-GK-FW-017-包2`` during the GPT-review
real-business verification: fixing single-metric conflict masking must not turn
legitimate multi-condition clauses (``12个月建设+24个月售后``, multi-package budget
amounts, ``5年含以上`` experience with ``近2年内`` lookback windows) into false
conflicts, nor parse ``包1人民币`` as ``1人``.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from bid_agent.core.body_validity import formal_body_problem
from bid_agent.core.clause_substance import _quantities, _quantity_conditions


def _bound_md(req_id: str, text: str) -> str:
    return f'### 专项响应：指标承诺\n\n<!-- evidence-bind requirement_id={req_id} -->\n\n{text}\n'


@pytest.mark.parametrize(
    ('req_id', 'clause', 'good_bodies', 'bad_bodies'),
    [
        (
            'req_compound_duration',
            '★自合同签订12个月内完成项目主要建设建设项目通过采购人验收后供应商提供24个月售后服务服务内容见七.1',
            [
                '我方郑重承诺：自合同签订12个月内完成项目主要建设并通过采购人验收，验收后供应商提供24个月售后服务，确保按期交付与持续售后保障。',
                '我方承诺自合同签订后12个月内完成项目主要建设并配合采购人验收，项目验收后提供24个月免费售后服务，服务期内安排专人对接。',
            ],
            [
                '我方承诺自合同签订12个月内完成项目主要建设，验收后提供12个月售后服务。',
                '我方承诺自合同签订24个月内完成项目主要建设，验收后提供24个月售后服务。',
            ],
        ),
        (
            'req_multi_package_budget',
            '★本项目预算金额合计总金额人民币9,600,000.00元其中包1人民币6,000,000.00元包2人民币3,600,000.00元',
            [
                '我方已知悉本项目预算总额为人民币9,600,000.00元，其中包1为人民币6,000,000.00元、包2为人民币3,600,000.00元。针对第2包，我方投标报价不超过第2包最高限价3,600,000.00元。',
            ],
            [
                '我方承诺本项目预算金额为人民币9,600,000.00元，其中包1为人民币6,000,000.00元、包2为人民币3,000,000.00元。',
                '我方承诺本项目总预算金额为人民币3,600,000.00元。',
            ],
        ),
        (
            'req_personnel_5y_2y',
            '★具有5年含以上数据管理相关项目工作经验并近2年内有数据治理等同类项目管理经验且承担过项目负责人角色',
            [
                '我方拟派项目经理具有6年数据管理相关项目工作经验，近2年内完成数据治理同类项目管理并承担项目负责人角色，相关履历与业绩证明随附。',
                '我方承诺拟派人员具有5年及以上数据管理相关项目工作经验，近2年内具有数据治理项目管理经验并担任项目负责人。',
            ],
            [
                '我方拟派人员具有2年数据管理相关项目工作经验。',
            ],
        ),
        (
            'req_personnel_5y_3y',
            '★具有5年含以上数据治理智能模型等同类相关项目工作经验并近3年内参与过至少2个数据治理项目具有数据智能助手同类项目的工作经历',
            [
                '我方拟派核心成员具有8年数据治理智能模型相关项目工作经验，近3年内参与过2个数据治理项目，具有数据智能助手同类项目工作经历，人员简历及证明附后。',
            ],
            [
                '我方拟派人员具有2年数据治理相关项目工作经验。',
            ],
        ),
    ],
)
def test_real_compound_clauses_accept_valid_and_reject_wrong(
    req_id: str, clause: str, good_bodies: list[str], bad_bodies: list[str],
):
    for body in good_bodies:
        assert formal_body_problem(
            _bound_md(req_id, body),
            requirement_id=req_id,
            requirement_title=clause,
            requirement_text=clause,
            category='technical',
        ) is None, body
    for body in bad_bodies:
        assert formal_body_problem(
            _bound_md(req_id, body),
            requirement_id=req_id,
            requirement_title=clause,
            requirement_text=clause,
            category='technical',
        ) == 'non_substantive_clause', body


def test_package_labels_are_not_extracted_as_headcount():
    tuples = _quantities('包1人民币6,000,000.00元，包2人民币3,600,000.00元，第3包100万元')
    assert not [v for v in tuples if v[0] == '人']
    # Real amounts survive with thousands separators stripped and package labels masked.
    yuan_values = [v[1] for v in tuples if v[0] == '元']
    assert Decimal('6000000.00') in yuan_values
    assert Decimal('3600000.00') in yuan_values
    assert Decimal('1000000') in yuan_values


def test_inclusive_years_direction_and_lookback_window_boundary():
    conds = _quantity_conditions('具有5年含以上工作经验')
    assert len(conds) == 1
    assert conds[0]['value'] == ('个月', Decimal('60'), '>=')
    # ``近3年内`` is a lookback window on past experience, not a <=36-month duration limit.
    assert _quantity_conditions('近3年内参与过同类项目') == []
    # Genuine duration bounds containing ``以内`` are still preserved.
    service_conds = _quantity_conditions('服务期2年以内')
    assert [c['value'] for c in service_conds] == [('个月', Decimal('24'), '<=')]


def test_calendar_year_and_clock_minutes_are_not_quantities():
    assert _quantity_conditions('2024年6月11日17时30分开标') == []
    assert _quantity_conditions('2025 年开标，递交截止 9:30 分') == []
    assert [c['value'] for c in _quantity_conditions('合同履行期限：1年')] == [('个月', Decimal('12'), '=')]


def test_colon_label_subjects_and_deduped_title_accept_exact_and_reject_conflict():
    req_title = '1.项目基本情况'
    req_text = (
        '1.项目基本情况 1.1项目编号：安财招标采购-2026-23 '
        '1.4预算金额：7293656元 1.5采购需求：运维服务 '
        '1.6合同履行期限：1年'
    )
    good = _bound_md(
        'req_colon_basic',
        '我方承诺本项目预算金额为7293656元，合同履行期限为1年，已知悉项目基本情况与采购范围。',
    )
    bad_duration = _bound_md(
        'req_colon_basic',
        '我方承诺本项目预算金额为7293656元，合同履行期限为2年，已知悉项目基本情况。',
    )
    assert formal_body_problem(
        good, requirement_id='req_colon_basic', requirement_title=req_title,
        requirement_text=req_text, category='technical',
    ) is None
    assert formal_body_problem(
        bad_duration, requirement_id='req_colon_basic', requirement_title=req_title,
        requirement_text=req_text, category='technical',
    ) == 'non_substantive_clause'
