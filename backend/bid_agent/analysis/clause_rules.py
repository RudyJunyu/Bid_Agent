# -*- coding: utf-8 -*-
"""Deterministic recall of qualification / rejection clauses from parsed blocks.

LLM refinement only sees a bounded context window, so high-frequency statutory
clauses (sign/seal, over-budget, qualification failure, insufficient bidders,
joint-venture / import restrictions, ...) are frequently missed.  This module
scans parsed blocks (and sections as fallback) for a curated catalogue of
clause markers and returns one candidate per rule with a locatable quote.

Rules that can be phrased positively/negatively (for example "签署、盖章"
appearing in a passed formal review, or "无不良信用记录" in a declaration) use
explicit negation patterns or context requirements instead of bare keywords so
recall does not come at the cost of false promises.
"""
from __future__ import annotations

import re
from typing import Any, Iterable


CLAUSE_RULES: tuple[dict[str, Any], ...] = (
    # ---- qualification -------------------------------------------------
    {
        'id': 'gov_procurement_law_22',
        'category': 'qualification',
        'title': '资格条件：符合政府采购法第二十二条规定',
        'triggers': ('政府采购法》第二十二条', '政府采购法第二十二条'),
    },
    {
        'id': 'policy_qualification',
        'category': 'qualification',
        'title': '资格要求：落实政府采购政策需满足的资格要求',
        'triggers': ('无专项资格要求', '落实政府采购政策需满足的资格要求'),
    },
    {
        'id': 'credit_china_restriction',
        'category': 'qualification',
        'title': '资格限制：信用中国及失信被执行人查询',
        'triggers': ('信用中国', '失信被执行人', '重大税收违法'),
        # Bare footer/source labels such as "来源：信用中国网站" are not a query requirement.
        'context_regex': r'(?:查询|失信|信用记录|信用信息|不良信用|信用报告|限制|拒绝|不得参加|列入|名单|信誉|信用评价|截图)',
    },
    {
        'id': 'no_major_violation_record',
        'category': 'qualification',
        'title': '资格要求：参加政府采购活动前三年内无重大违法记录',
        'triggers': ('无重大违法记录', '重大违法记录'),
        # Require an actual qualification/declaration statement, not glossary definitions.
        'context_regex': (
            r'(?:无重大违法|没有重大违法|重大违法记录[^。；;]{0,16}(?:不得|不能|拒绝|无效|取消|禁止|资格|限制|要求|承诺|声明)'
            r'|(?:须|必须|需|应|应当|要求|提供|出具|承诺|声明)[^。；;]{0,16}重大违法记录)'
        ),
        'exclude_window_regex': r'重大违法记录(?:的)?(?:定义|释义|解释)见',
    },
    {
        'id': 'specific_qualification',
        'category': 'qualification',
        'title': '资格要求：特定资格要求及法律行政法规规定的其他条件',
        'triggers': ('特定资格要求', '法律、行政法规规定的其他条件'),
    },
    {
        'id': 'joint_venture_not_accepted',
        'category': 'qualification',
        'title': '资格条件：本项目不接受联合体投标',
        'triggers': ('不接受联合体',),
    },
    {
        'id': 'import_products_not_accepted',
        'category': 'qualification',
        'title': '资格条件：本项目不接受进口产品投标',
        'triggers': ('不接受进口产品',),
    },
    {
        'id': 'independent_legal_financial',
        'category': 'qualification',
        'title': '资格条件：依法获取招标文件且在法律和财务上独立',
        'triggers': ('法律上和财务上独立', '获取了招标文件'),
        'context_regex': r'(?:独立|利害关系|控股|管理关系|单位负责人|不得同时|不得与其他)',
    },
    # ---- rejection -----------------------------------------------------
    {
        'id': 'signature_seal_missing',
        'category': 'rejection',
        'title': '废标条款：投标文件未按招标文件规定要求签署、盖章',
        'triggers': (
            '未按照招标文件规定要求签署、盖章',
            '未按照招标文件规定格式、签署、盖章',
            '未按照招标文件规定签署、盖章',
            '未按招标文件要求签署、盖章',
            '未按要求签署、盖章',
            '未按规定签署、盖章',
            '未签署、盖章',
        ),
        'patterns': (
            r'未(?:按|按照|完成|按规定|按要求)[^。；;]{0,18}签署[、，]?盖章',
            r'未签署[、，]?盖章',
        ),
    },
    {
        'id': 'qualification_not_met',
        'category': 'rejection',
        'title': '废标条款：不具备招标文件规定的资格要求',
        'triggers': ('不具备招标文件中规定的资格要求', '未通过资格条件审查或符合性审查'),
    },
    {
        'id': 'price_over_cap',
        'category': 'rejection',
        'title': '废标条款：报价超过预算金额或最高限价',
        'triggers': (
            '报价超过招标文件规定的预算金额或者最高限价',
            '超过本项目公布的相关包号采购预算或最高限价',
            '预算金额或者最高限价',
            '采购预算或最高限价',
        ),
        'context_regex': r'(?:超过|超出|高于|无效投标|废标)',
    },
    {
        'id': 'price_over_budget_void',
        'category': 'rejection',
        'title': '废标条款：投标报价均超过采购预算',
        'triggers': ('均超过了采购预算', '超出本项目公布', '投标报价均超过'),
    },
    {
        'id': 'unacceptable_conditions',
        'category': 'rejection',
        'title': '废标条款：投标文件含采购人不能接受的附加条件',
        'triggers': ('采购人不能接受的附加条件',),
    },
    {
        'id': 'partial_package_response',
        'category': 'rejection',
        'title': '废标条款：仅响应所投包别中的部分内容',
        'triggers': ('仅响应所投包别中的部分内容',),
    },
    {
        'id': 'unmarked_params_fail',
        'category': 'rejection',
        'title': '废标条款：无标识项参数不满足要求',
        'triggers': ('无标识项参数',),
        'context_regex': r'(?:不满足|不符合|负偏离|无效|废标|拒绝|不予|取消|扣分|予以否决)',
        # Explicitly non-substantive / deviation-allowed notes must never become rejection grounds.
        'exclude_window_regex': r'(?:无标识项参数[^。；;]{0,24}(?:不视为|不作为|非实质性|允许偏离|允许负偏离|不作废标|不导致废标|不扣分)|(?:不视为|不作为)实质性(?:条款|要求)[^。；;]{0,16}(?:允许|可以)偏离)',
    },
    {
        'id': 'insufficient_suppliers_void',
        'category': 'rejection',
        'title': '废标条款：有效投标人不足三家作废标处理',
        'triggers': (
            '有效投标人不足三家',
            '有效投标人不足3家',
            '投标人不足三家',
            '投标人不足3家',
            '供应商不足三家',
            '供应商不足3家',
            '投标人不足规定数量',
            '不足规定数量',
            '对招标文件作实质响应的供应商不足',
            '不足三家',
            '不足3家',
        ),
    },
    {
        'id': 'false_materials',
        'category': 'rejection',
        'title': '废标条款：提供虚假材料谋取中标',
        'triggers': ('提供虚假材料', '虚假材料'),
    },
    {
        'id': 'bad_credit_invalid_bid',
        'category': 'rejection',
        'title': '废标条款：存在不良信用记录按无效投标处理',
        'triggers': ('不良信用记录',),
        # "无不良信用记录" is a qualification declaration, not a rejection
        # ground; require an actual invalidity consequence after the marker.
        'exclude_before_regex': r'(?:无|没有|未有|不存在)$',
        'context_regex': r'(?:无效投标|废标|拒绝|不得参加|资格审查不合格|取消投标资格)',
    },
    {
        'id': 'star_clause_not_met',
        'category': 'rejection',
        'title': '废标条款：不满足招标文件★号条款',
        'triggers': ('★号条款', '★条款', '★”号条款', '“★”号条款', '★号要求'),
        'exclude_before_regex': r'(?:不设|无|未设置)$',
        'context_regex': r'(?:不满足|不符合|负偏离|无效投标|投标无效|废标|拒绝)',
    },
    {
        'id': 'collusive_bidding',
        'category': 'rejection',
        'title': '废标条款：串通投标或恶意串通',
        'triggers': ('串通投标', '恶意串通'),
        'context_regex': r'(?:属于恶意串通|串通投标|投标无效|废标|中标无效)',
    },
    {
        'id': 'incomplete_signature',
        'category': 'rejection',
        'title': '废标条款：签章不完整',
        'triggers': ('签章不完整',),
    },
    {
        'id': 'abnormally_low_price',
        'category': 'rejection',
        'title': '废标条款：报价明显偏低且不能证明合理性',
        'triggers': ('明显低于其他', '不能证明其报价合理性'),
        'context_regex': r'(?:不能证明|有可能影响|无效投标|拒绝)',
        'exclude_window_regex': r'(?:已经?证明|能够证明|已提供)[^。；;]{0,12}(?:合理性|成本证明)',
    },
)

_WINDOW_BEFORE = 90
_WINDOW_AFTER = 190


def extract_clause_candidates(
    blocks: Iterable[Any],
    sections: Iterable[Any] = (),
) -> list[dict[str, Any]]:
    """Return one clause candidate per catalogue rule found in the document."""
    block_sources = []
    for block in blocks or []:
        text = str(getattr(block, 'text', '') or '')
        if not text.strip():
            continue
        block_sources.append(
            {
                'text': _compact(text),
                'block_id': getattr(block, 'id', None),
                'section_index': getattr(block, 'section_index', None),
                'section_path': list(getattr(block, 'section_path', None) or []),
                'page': getattr(block, 'page', None),
            }
        )
    section_sources = []
    for section in sections or []:
        text = str(
            getattr(section, 'markdown', '')
            or getattr(section, 'content', '')
            or ''
        )
        if not text.strip():
            continue
        metadata = getattr(section, 'metadata', None) or {}
        section_sources.append(
            {
                'text': _compact(text),
                'block_id': None,
                'section_index': getattr(section, 'index', None),
                'section_path': list(metadata.get('title_path') or [getattr(section, 'title', '') or '']),
                'page': metadata.get('page_start') or metadata.get('page'),
            }
        )

    candidates: list[dict[str, Any]] = []
    for rule in CLAUSE_RULES:
        match = _first_rule_hit(block_sources, rule)
        if match is None:
            match = _first_rule_hit(section_sources, rule)
        if match is None:
            continue
        source, index, trigger = match
        text = source['text']
        start = max(0, index - _WINDOW_BEFORE)
        end = min(len(text), index + len(trigger) + _WINDOW_AFTER)
        raw_text = text[start:end].strip()
        if len(raw_text) < 12:
            continue
        page = source.get('page')
        try:
            page = int(page) if page is not None else None
        except (TypeError, ValueError):
            page = None
        candidates.append(
            {
                'rule_id': rule['id'],
                'category': rule['category'],
                'title': rule['title'],
                'raw_text': raw_text[:800],
                'quote': raw_text[:240],
                'block_id': source.get('block_id'),
                'section_index': source.get('section_index'),
                'section_path': source.get('section_path') or [],
                'page': page if page and page > 0 else None,
            }
        )
    return candidates


def _candidate_spans(text: str, rule: dict[str, Any]) -> list[tuple[int, int, str]]:
    spans: dict[tuple[int, int], str] = {}
    for trigger in rule.get('triggers') or ():
        start = 0
        while True:
            index = text.find(trigger, start)
            if index < 0:
                break
            spans[(index, index + len(trigger))] = trigger
            start = index + max(1, len(trigger))
    for pattern in rule.get('patterns') or ():
        for match in re.finditer(pattern, text):
            if match.start() == match.end():
                continue
            spans[(match.start(), match.end())] = match.group(0)
    return sorted(
        ((index, end, token) for (index, end), token in spans.items()),
        key=lambda item: (item[0], -(item[1] - item[0])),
    )


def _context_allows(text: str, index: int, end: int, rule: dict[str, Any]) -> bool:
    before = text[max(0, index - 16):index]
    exclude_before = rule.get('exclude_before_regex')
    if exclude_before and re.search(exclude_before, before):
        return False
    window_start = max(0, index - 160)
    window_end = min(len(text), end + 200)
    window = text[window_start:window_end]
    context_regex = rule.get('context_regex')
    if context_regex:
        # Prefer context near the marker, but accept the whole local window so
        # multi-clause rejection paragraphs remain recallable.
        near = text[max(0, index - 40):min(len(text), end + 100)]
        if not (
            re.search(context_regex, near)
            or re.search(context_regex, window)
        ):
            return False
    exclude_window = rule.get('exclude_window_regex')
    if exclude_window and re.search(exclude_window, window):
        return False
    return True


def _first_rule_hit(sources: list[dict[str, Any]], rule: dict[str, Any]):
    for source in sources:
        text = source['text']
        for index, end, token in _candidate_spans(text, rule):
            if _context_allows(text, index, end, rule):
                return source, index, token
    return None


def _compact(text: str) -> str:
    return re.sub(r'\s+', '', text or '')