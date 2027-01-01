"""Shared clause-level response extraction, boilerplate and substance checks.

Both online formal-response gates (:mod:`bid_agent.core.body_validity`) and the
offline quality evaluator (``scripts/eval_quality_metrics.py``) import this
module so the two surfaces judge the same response block identically.
"""
from __future__ import annotations

import re
from typing import Any

NEGATIVE_EVIDENCE_RE = re.compile(
    r'未提供|未提交|未上传|未附|未取得|未获得|未检索到|未找到|未匹配|无有效|暂无|缺失|缺少|'
    r'待补|待提供|待上传|待补充|请勿|不得使用|不可使用|不能使用|不适用|不具备|没有|不含|'
    r'无法提供|未能提供|未盖章|未生效|无效|过期'
)
CLAUSE_RESPONSE_METADATA_RE = re.compile(
    r'^(?:[-*]\s*)?(?:\*\*)?'
    r'(?:适用范围|要求依据|原文摘录|响应状态|响应性质|证明材料要求|可关联材料|'
    r'附件证据|待补材料|支撑材料|评分响应|响应要点)(?:\*\*)?\s*[：:]?'
)
CLAUSE_LINKABLE_METADATA_RE = re.compile(
    r'^(?:[-*]\s*)?(?:\*\*)?(?:可关联材料|支撑材料|待补材料|附件证据)'
)
CLAUSE_NUMERIC_RE = re.compile(
    r'\d+(?:\.\d+)?\s*(?:个工作日|工作日|日历天|个月|小时|分钟|秒|天|年|%|％|万元|元|'
    r'GHz|MHz|kHz|mm|cm|km|kg|GB|MB|TB|Kbps|Mbps|Gbps|ms|台|套|人|次|路|分|bit)'
)
CLAUSE_CODE_RE = re.compile(
    r'(?:GB|HJ|JB|YY|GA|JGJ|CJJ|ISO|IEC|IEEE|ITSS)(?:/T)?\s*\d+(?:\.\d+)*(?:[-—－]\d{4})?',
    re.IGNORECASE,
)
CLAUSE_FILLER_RE = re.compile(
    r'^(?:必须|须|应当|应|需|需要|要求|提供|提交|出具|附|具备|具有|支持|满足|保证|确保|'
    r'投标人|供应商|中标人|采购人|本项目|项目|的|等|并|且|在|对|与|和|及|按|按照|符合|达到|'
    r'以上|以下|不少于|不低于|不超过|不高于|应为|须为|加盖公章的)+'
)
CLAUSE_GENERIC_TERMS = {
    '要求', '条款', '内容', '方案', '服务', '系统', '功能', '项目', '技术', '商务',
}
TEMPLATE_RESPONSE_PATTERNS = tuple(re.compile(pattern) for pattern in (
    r'按功能点准备系统实际操作截图或演示材料',
    r'清晰显示功能入口、操作路径与结果',
    r'由对应模块负责人复核',
    r'提供与所投产品名称、版本一致的知识产权证书',
    r'核对登记号、权利人及有效状态后附扫描件',
    r'纳入实施/运维服务方案',
    r'明确服务流程、责任岗位、交付物与验收记录',
    r'涉及时限或人员数量的，以招标要求及经确认的服务承诺为准',
    r'投标报价不超过招标文件规定的最高限价/预算控制价',
    r'按报价清单完整填报',
    r'报价口径与费用构成以招标文件及经确认的报价文件为准',
    r'按招标文件要求提供国家确定的认证机构出具的',
    r'处于有效期内的[^。；;]*认证证书(?:或[^。；;]*认证证书)?',
    r'证书所列产品型号须与所投产品一致',
    r'按招标文件规定格式和投标平台流程编制、签章并上传',
    r'确保签署位置、份数、附件及偏离说明完整一致',
    r'按招标文件要求通过指定渠道查询信用记录',
    r'如存在被列入失信名单或限制投标情形',
    r'按招标文件规定的格式、份数和签章要求提交资格审查材料',
    r'逐项核对证明材料的主体名称、有效期及适用范围',
    r'金额、形式与期限提交保证金或保函并留存凭证',
    r'具体金额、账户及退还条件以招标文件约定为准',
    r'在实施计划中设置关键节点与延期风险控制措施',
    r'起算日及顺延条件以招标文件及合同约定为准',
    r'取值以招标文件要求及经确认的报价文件、服务承诺或有效证明材料为准',
    r'逐项给出可核实响应值',
    r'逐项对照[^。；;]*的标准要求',
    r'对照得分条件逐项说明响应措施、实施安排和可核实依据',
    r'按得分条件组织正文与证明材料，未取得依据前不虚构得分事实',
    r'响应值以有效检测报告、认证证书或产品资料中的可核实数据为准',
    r'未取得依据前不填写未经检测的数值',
    r'围绕“?[^””。；;]{0,80}”?逐项(?:说明|给出|阐述)[^。；;]*',
    r'逐项说明实现方式[^。；;]*',
    r'逐项对照[^。；;]*',
    r'确保与招标要求逐条对应',
    r'按本条列明(?:量化约定)?[^。；;]*?及招标文件规定的',
    r'严格执行本条期限要求',
    r'按招标文件规定的(?:金额|流程|要求|格式)',
    # Residue left after quoted subject tags are removed from writing prompts.
    r'等量化要求',
))
# Strip a leading bullet label including optional parenthetical tag, e.g.
# ``- 保证金响应（保证金为5万元）：``.  Match label characters excluding parens
# first so the parenthetical group cannot be swallowed by ``[^：:]``.
TEMPLATE_LEAD_LABEL_RE = re.compile(
    r'^(?:[-*]\s*)?(?:\*\*)?[^：:（(\n]{1,32}(?:（[^）\n]{1,80}）|\([^)\n]{1,80}\))?(?:\*\*)?\s*[：:]\s*'
)
TEMPLATE_QUOTED_RE = re.compile(r'[“”"「」『』][^“”"「」『』]{1,200}[“”"「」『』]')
TEMPLATE_PAREN_RE = re.compile(r'[（(][^（()）]{1,80}[)）]')
TEMPLATE_GENERIC_ONLY_RE = re.compile(
    r'^(?:我方|我公司|本投标人|承诺|完全|实质|满足|响应|无偏离|偏离|如下|详见|具体|按照|按|依据|'
    r'根据|针对|围绕|将|对|在|并|相关|对应|要求|内容|工作|服务|方案|措施|安排|说明|如实|完整|一致|'
    r'有效|人工|确认|复核|准备|提供|提交|确保|逐项|给出|以|及|和|或|的|为|由|与|中|内|后|前|进行|'
    r'实施|执行|编制|组织|留存|核对|核对后)+$'
)

CONDITION_FILLER_RE = re.compile(
    r'(?:含以上|含以下|及以上|及以下|不超过|不高于|不大于|至多|最多|不低于|不小于|不少于|至少|'
    r'大于|高于|超过|小于|低于|少于|以内|以下|以上|须|必须|应当|需要|要求|达到|承诺|保证|确保|提供|'
    r'具有|具备|人民币|其中|我方|我公司|本公司|投标人|供应商|中标人|本项目|项目|并且|同时|以及|'
    r'和|与|及|且|并|对|按|按照|符合|为|内|的|时间|期限|周期|时长|耗时|用时|历时|花费|花了|用掉|用了|能力|速率|指标|实际|实测|实为|目前为|现阶段为)+'
)
OFFER_NEGATION_RE = re.compile(
    r'无法|不能|未能|未提供|未承诺|不满足|不符合|达不到|不具备|没有|拒绝|不含|不包含|'
    r'不可|不提供|不承诺|不支持|未达到|未满足'
)
RESTATEMENT_CLAUSE_RE = re.compile(
    r'招标(?:文件|人|要求|规定)|采购人(?:要求|规定)|评分标准(?:要求)?|用户需求'
)
COMMITMENT_CLAUSE_RE = re.compile(
    r'我方|我公司|本公司|投标人|承诺|实际|确保|保证|满足|完全响应|达到|提供'
)
PUNCT_STRIP_RE = re.compile(r'[，。；;：:、！!？?（）()“”"\'《》【】\[\]\s]+')


def strip_markdown_noise(text: Any) -> str:
    cleaned = re.sub(r'<!--.*?-->', ' ', str(text or ''), flags=re.S)
    cleaned = re.sub(r'[#*`>|_~\-]+', ' ', cleaned)
    return re.sub(r'\s+', '', cleaned)


def _restatements(item: dict[str, Any]) -> list[str]:
    values = [
        strip_markdown_noise(str(item.get(key) or ''))
        for key in ('title', 'normalized_value', 'raw_text')
    ]
    return [text for text in values if len(text) >= 6]


def clause_response_text(block: str, item: dict[str, Any]) -> str:
    """Response-only content of a clause block (metadata/restatement removed).

    Bullet lines under ``- **响应要点**：`` are response draft lines (they may be
    concrete prose or template prompts); ``response_template_only`` classifies
    whether those response lines are pure writing prompts.
    """
    kept: list[str] = []
    restatements = _restatements(item)
    for raw_line in str(block or '').splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith('#') or stripped.startswith('<!--'):
            continue
        if CLAUSE_RESPONSE_METADATA_RE.match(stripped):
            continue
        compact = strip_markdown_noise(stripped)
        if not compact:
            continue
        if any(compact == restatement or compact in restatement for restatement in restatements):
            continue
        kept.append(stripped)
    return '\n'.join(kept)


def _meaningful_residual_for_line(line: str, restatements: list[str]) -> str:
    cleaned = TEMPLATE_LEAD_LABEL_RE.sub('', re.sub(r'^[-*]\s*', '', line.strip()), count=1)
    cleaned = TEMPLATE_PAREN_RE.sub('', cleaned)
    cleaned = TEMPLATE_QUOTED_RE.sub('', cleaned)
    for pattern in TEMPLATE_RESPONSE_PATTERNS:
        cleaned = pattern.sub('', cleaned)
    cleaned = PUNCT_STRIP_RE.sub('', cleaned)
    compact = strip_markdown_noise(cleaned)
    for restatement in restatements:
        compact = compact.replace(restatement, '')
    return compact


def _line_has_concrete_value(cleaned_line: str) -> bool:
    if CLAUSE_CODE_RE.search(cleaned_line):
        return True
    normalized = _normalize_numeric_text(cleaned_line)
    for match in CLAUSE_NUMERIC_RE.finditer(normalized):
        if _quantity_tuple(normalized, match) is not None:
            return True
    return False


def response_template_only(response_text: str, item: dict[str, Any]) -> bool:
    """True when every response line is a known boilerplate/writing prompt."""
    lines = [line.strip() for line in str(response_text or '').splitlines() if line.strip()]
    if not lines:
        return False
    restatements = _restatements(item)
    for line in lines:
        # A concise commitment with concrete numbers/codes outside quotes and
        # parens is prose, not a writing prompt (even when restating the title).
        cleaned = TEMPLATE_LEAD_LABEL_RE.sub(
            '', re.sub(r'^[-*]\s*', '', line), count=1,
        )
        cleaned = TEMPLATE_PAREN_RE.sub('', cleaned)
        cleaned = TEMPLATE_QUOTED_RE.sub('', cleaned)
        for pattern in TEMPLATE_RESPONSE_PATTERNS:
            cleaned = pattern.sub('', cleaned)
        if _line_has_concrete_value(cleaned):
            return False
        compact = _meaningful_residual_for_line(line, restatements)
        if len(compact) >= 2 and not (
            TEMPLATE_GENERIC_ONLY_RE.match(compact)
            or GENERIC_ACK_COMPACT_RE.match(compact)
        ):
            return False
    return True


def _split_condition_segments(text: str) -> list[str]:
    return [
        segment.strip()
        for segment in re.split(
            r'[\n。；;]+|(?<!\d)[，,]|[，,](?!\d{3}(?:\D|$))|并且|同时|以及|且',
            str(text or ''),
        )
        if segment.strip()
    ]


PACKAGE_LABEL_RE = re.compile(
    r'(?:第\s*\d+\s*包|包\s*\d+|第\s*\d+\s*标段|标段\s*\d+)'
)
# ``：``/``:`` separates a label from its value (``预算金额：7293656元``), so it must not
# cut away the left-hand metric label.
LOCAL_WINDOW_SEP_RE = re.compile(r'[，,。；;、！!？?\n]+|并且|同时|以及')
_SUBJECT_TERM_STRIP_RE = re.compile(r'[^A-Za-z\u4e00-\u9fff]+')
_PACKAGE_TAG_RE = re.compile(r'^包[A-J]+$')
_PACKAGE_DIGIT_TO_ALPHA = str.maketrans('0123456789', 'ABCDEFGHIJ')


def _mask_package_labels(text: str) -> str:
    """Mask ``包1``/``第2包`` labels with equal-length spaces before numeric matching.

    Without this, ``包1人民币`` exposes the substring ``1人`` and extracts a bogus
    headcount condition ``('人', 1, '=')``.  Equal-length replacement keeps every
    match offset aligned with the original text.
    """
    return PACKAGE_LABEL_RE.sub(lambda m: ' ' * len(m.group(0)), str(text or ''))


def _normalize_numeric_text(text: Any) -> str:
    """Strip thousands separators and mask package labels before segmenting/matching.

    Stripping commas inside ``9,600,000.00`` first prevents the numeric regex from
    skipping ``9,600,`` and matching ``000.00元`` (value 0.00) in offered text.
    """
    without_commas = re.sub(
        r'(?<=\d)[,，](?=\d{3}(?:\D|$))', '', str(text or '').replace('％', '%'),
    )
    return _mask_package_labels(without_commas)


def _normalize_package_tokens(text: str) -> str:
    def tag(match: re.Match) -> str:
        digits = re.search(r'\d+', match.group()).group()
        return ' 包' + digits.translate(_PACKAGE_DIGIT_TO_ALPHA) + ' '

    return PACKAGE_LABEL_RE.sub(tag, text)


def _quantity_tuple(text: str, match: re.Match, *, ignore_score_points: bool = False):
    from decimal import Decimal

    prefix = text[:match.start()].rstrip()
    suffix = text[match.end():].lstrip()
    number = re.match(r'\d+(?:\.\d+)?', match.group())[0]
    unit = match.group()[len(number):].strip()
    if ignore_score_points and unit == '分':
        return None
    # Service coverage windows like ``7×24小时`` (and ``7*24``) describe duty
    # schedules rather than a metric value; likewise ``24小时值守/值班/待命``.
    if re.search(r'[×*]\s*$', prefix):
        return None
    if unit == '小时' and re.match(r'^(?:值守|值班|热线|待命)', suffix):
        return None
    # Calendar years (``2024年``) are dates, not durations of thousands of months.
    if unit == '年' and re.fullmatch(r'(?:19|20)\d{2}', number):
        return None
    # Clock timestamps like ``17时30分`` / ``9:30 分`` use ``分`` for minutes of the hour, not score points.
    if unit == '分' and re.search(r'(?:时|\d{1,2}\s*[:：])\s*$', prefix):
        return None
    # Lookback experience windows like ``近2年内`` / ``近3年以来`` specify when past
    # projects happened, not a maximum service-duration bound (<=24 months).
    if re.search(r'(?:近|最近)\s*$', prefix) and re.match(
        r'^(?:内|以内|之内|以来|有|参与|承担|完成)', suffix,
    ):
        return None
    direction = '='
    for pattern, op in (
        (r'不超过|不高于|不大于|至多|最多|≤|<=|含以下|及以下', '<='),
        (r'不低于|不小于|不少于|至少|≥|>=|含以上|及以上', '>='),
        (r'大于|高于|超过|>', '>'), (r'小于|低于|少于|<', '<'),
    ):
        if re.search(f'(?:{pattern})$', prefix):
            direction = op
            break
    else:
        if suffix.startswith(('内', '以内', '以下', '含以下', '及以下')):
            direction = '<='
        elif suffix.startswith(('以上', '含以上', '及以上')):
            direction = '>='
    base, multiplier = {
        '小时': ('秒', 3600), '分钟': ('秒', 60), '万元': ('元', 10000),
        '年': ('个月', 12), '个工作日': ('工作日', 1),
    }.get(unit, (unit, 1))
    return base, Decimal(number) * multiplier, direction


def _quantities(text: str, *, ignore_score_points: bool = False) -> list[tuple]:
    cleaned = _normalize_numeric_text(text)
    values = []
    for match in CLAUSE_NUMERIC_RE.finditer(cleaned):
        value = _quantity_tuple(cleaned, match, ignore_score_points=ignore_score_points)
        if value is not None:
            values.append(value)
    return values


def _local_context_bounds(
    segment: str, match: re.Match, matches: list[re.Match], index: int,
) -> tuple[int, int]:
    """Window around one numeric match bounded by adjacent numbers and punctuation."""
    prev_end = matches[index - 1].end() if index > 0 else 0
    next_start = matches[index + 1].start() if index + 1 < len(matches) else len(segment)
    start = max(prev_end, match.start() - 16)
    end = min(next_start, match.end() + 8)
    left_text = segment[start:match.start()]
    seps = list(LOCAL_WINDOW_SEP_RE.finditer(left_text))
    if seps:
        start = start + seps[-1].end()
    left_markers = list(re.finditer(r'[★▲]|\d+(?:\.\d+)+\s*', segment[start:match.start()]))
    if left_markers:
        start = start + left_markers[-1].end()
    right_raw = segment[match.end():end]
    msep = LOCAL_WINDOW_SEP_RE.search(right_raw)
    if msep:
        end = match.end() + msep.start()
    # A following sub-item lead-in or clause-number label (``其中包1...``, ``1.5采购需求``,
    # ``★下一项``) belongs to the next value, not this one.
    cut = re.search(
        r'[★▲]|其中|第\s*\d+\s*包|包\s*\d+|\d+(?:\.\d+)+\s*',
        segment[match.end():end],
    )
    if cut:
        end = match.end() + cut.start()
    return start, end


# Structured metric model: identity is (object, action, package tags), never
# two-character bigram overlap.  Specific action nouns distinguish metrics such
# as 备份/传输, 维修/清洁, 处理/响应, 响应/排查.
_SUFFIX_ACTIONS = tuple(sorted({
    '响应', '修复', '维修', '排查', '恢复', '备份', '传输', '处理', '处置',
    '清洁', '保养', '巡检', '配送', '送货', '交货', '交付', '付款', '支付',
    '培训', '验收', '质保', '保修', '休息', '开通', '安装', '调试', '授权',
}, key=len, reverse=True))
_DIRECT_ACTIONS = frozenset({
    '响应', '修复', '维修', '排查', '恢复', '备份', '传输', '清洁', '保养', '巡检', '安装', '调试',
})
_ACTION_CANONICAL = {'保修': '质保'}
_AUX_PREFIX_ON_ACTION = re.compile(r'^(?:完成|进行|开展|执行)')

_GENERIC_LABELS = frozenset({
    '', '指标', '参数', '数值', '要求', '标准', '响应值', '取值', '承诺指标', '指标值', '金额',
})
# Generic handling words with no domain object of their own: ``实际处理需8小时``
# continues the preceding metric rather than defining a new metric.
_GENERIC_CONTINUATION_LABELS = frozenset({
    '处理', '处置', '服务', '办理', '执行', '操作', '工作', '情况', '事项',
})

_LABEL_SYNONYM_REPLACEMENTS = (
    ('质保期', '质保'), ('保修期', '保修'), ('预算总额', '预算金额'),
)
_LEADING_LABEL_STRIP_RE = re.compile(
    r'^(?:郑重承诺|我方承诺|我公司承诺|本公司承诺|我方|我公司|本公司|我司|投标人|供应商|中标人|采购人|'
    r'本项目|该项目|其中|针对|关于|承诺|保证|确保|须|必须|应当|应该|应|需|需要|具有|具备|提供|在|'
    r'按|按照|根据|自合同签订后|自合同签订|合同签订后|合同签订|从)+'
)
_ADVERB_PREFIX_RE = re.compile(
    r'^(?:实际上|实际|实测|平均|通常|一般|往往|目前|现阶段|大致|约|大约|接近)+'
)
_DIRECTION_SUFFIX_RE = re.compile(
    r'(?:不超过|不高于|不大于|至多|最多|含以下|及以下|低于|小于|少于|高于|大于|超过|'
    r'不低于|不小于|不少于|至少|及以上|含以上|≥|≤|<=|>=|<|>)$'
)
_TRAILING_LABEL_STRIP_RE = re.compile(
    r'(?:人民币|承诺|保证|确保|需要|提供|具有|具备|达到|均|都|皆|通常|平均|往往|大约|花了|花费|用掉|花)$'
)
_AUX_SINGLE_SUFFIX_RE = re.compile(r'(?:为|是|在|须|应|需|要|用|到|达|有|了)$')
_CONNECTOR_PREFIX_RE = re.compile(r'^(?:但是|不过|然而|另外|但|而|且)+')
_SUFFIX_ADVERB_RE = re.compile(r'(?:通常|平均|一般|往往|目前|现阶段)$')
_TIME_SUFFIX_RE = re.compile(r'(?:时间|时长|时限|期限|周期|耗时|用时|历时)$')
_RIGHT_LEAD_STRIP_RE = re.compile(
    r'^(?:含以上|及以上|以内|含以下|及以下|以上|以下|之内|内|免费|的|约)+'
)
_RIGHT_LABEL_CUT_RE = re.compile(
    r'[，,。；;、！!？?\n]|其中|并且|同时|以及|且|并|后|见'
)
_PACKAGE_TAG_IN_TEXT_RE = re.compile(r'包[A-J]+')
_LEADING_SCOPE_PREFIX_RE = re.compile(r'^(?:售后|应急)(?=.{2,}$)')


def _canonical_label_text(text: str) -> str:
    cur = str(text or '').replace('人民币', '').replace('等同类', '').replace('相关', '')
    for old, new in _LABEL_SYNONYM_REPLACEMENTS:
        cur = cur.replace(old, new)
    if '预算' in cur and ('总额' in cur or '金额' in cur):
        return '预算金额'
    return cur


def _clean_left_label(raw: str) -> str:
    text = _normalize_package_tokens(str(raw or '').replace('★', ' ').replace('▲', ' '))
    text = re.sub(r'【[^】]*】', ' ', text)
    text = _PACKAGE_TAG_IN_TEXT_RE.sub(' ', text)
    colon_parts = re.split(r'[：:]', text)
    if len(colon_parts) > 1:
        after = colon_parts[-1]
        after_dir = _DIRECTION_SUFFIX_RE.sub('', after)
        if after.strip() and re.search(r'[\u4e00-\u9fffA-Za-z]', after_dir):
            text = after
        elif colon_parts[-2].strip():
            text = colon_parts[-2]
    text = re.sub(r'^.*?】', '', text, count=1)
    text = re.split(r'(?:其中|并且|同时|以及|且|(?<!售)后|(?<!事)前)', text)[-1]
    prev = None
    cur = text
    while cur != prev:
        prev = cur
        cur = _CONNECTOR_PREFIX_RE.sub('', cur)
        cur = _LEADING_LABEL_STRIP_RE.sub('', cur)
        cur = re.sub(r'^[方司](?=(?:郑重|特此)?(?:承诺|保证|确保))', '', cur)
        cur = _ADVERB_PREFIX_RE.sub('', cur)
        cur = re.sub(r'^(?:自|从)', '', cur)
        cur = _DIRECTION_SUFFIX_RE.sub('', cur)
        cur = _TRAILING_LABEL_STRIP_RE.sub('', cur)
        cur = _SUFFIX_ADVERB_RE.sub('', cur)
        if not any(cur.endswith(act) for act in _SUFFIX_ACTIONS):
            cur = _AUX_SINGLE_SUFFIX_RE.sub('', cur)
        cur = _TIME_SUFFIX_RE.sub('', cur)
        cur = _SUBJECT_TERM_STRIP_RE.sub('', cur)
    if cur in {'合同', '签订'}:
        return ''
    return _canonical_label_text(cur)


def _clean_right_label(raw: str) -> str:
    text = _normalize_package_tokens(str(raw or ''))
    text = _PACKAGE_TAG_IN_TEXT_RE.sub(' ', text)
    cut = _RIGHT_LABEL_CUT_RE.search(text)
    if cut:
        text = text[:cut.start()]
    prev = None
    cur = text
    while cur != prev:
        prev = cur
        cur = _RIGHT_LEAD_STRIP_RE.sub('', cur)
        cur = re.sub(r'(?:免费|的)+$', '', cur)
        cur = _SUBJECT_TERM_STRIP_RE.sub('', cur)
    return _canonical_label_text(cur)


def _parse_label_descriptor(phrase: str, pkgs: frozenset[str]) -> dict[str, Any]:
    label = str(phrase or '').strip()
    if (
        label in _GENERIC_LABELS
        or label in _GENERIC_CONTINUATION_LABELS
        or (label and all(part in _GENERIC_CONTINUATION_LABELS for part in re.split(r'[的与和及]', label) if part))
    ):
        return {
            'obj': '', 'action': '', 'phrase': label, 'pkgs': pkgs, 'generic': True,
        }
    for act in _SUFFIX_ACTIONS:
        if label.endswith(act):
            prefix = label[:-len(act)]
            if act in _DIRECT_ACTIONS:
                prefix = _AUX_PREFIX_ON_ACTION.sub('', prefix)
            else:
                prefix = re.sub(r'^(?:提供|安排)', '', prefix)
            return {
                'obj': prefix,
                'action': _ACTION_CANONICAL.get(act, act),
                'phrase': label,
                'pkgs': pkgs,
                'generic': False,
            }
    return {'obj': label, 'action': '', 'phrase': label, 'pkgs': pkgs, 'generic': False}


def _metric_descriptors_from_window(
    segment: str, lstart: int, match: re.Match, matches: list[re.Match], index: int,
    *, value_base: str = '',
) -> list[dict[str, Any]]:
    """Extract structured (obj, action, packages) descriptors for one number.

    Handles Chinese word orders: label-before-value (``故障响应时间不超过2小时``),
    duration/topic-after-value (``2小时内修复``, ``24个月售后服务``), value-first
    subject (``1小时响应``) and coordinated shared-bound subjects (``A及B均≤1小时``).
    """
    prev_end = matches[index - 1].end() if index > 0 else 0
    left_raw = segment[lstart:match.start()]
    window_pkg_src = segment[lstart:match.end()]
    pkgs = frozenset(
        _PACKAGE_TAG_IN_TEXT_RE.findall(_normalize_package_tokens(window_pkg_src)),
    )
    next_start = matches[index + 1].start() if index + 1 < len(matches) else len(segment)
    right_raw = segment[match.end():min(next_start, match.end() + 48)]
    left_label = _clean_left_label(left_raw)
    right_label = _clean_right_label(right_raw)

    label = ''
    if left_label and right_label:
        right_core = _AUX_PREFIX_ON_ACTION.sub('', right_label)
        # Duration units (months / working days) usually carry their topic
        # after the number (5年工作经验, 24个月售后), with an agent tail on the left.
        if value_base == '个月' or value_base == '工作日':
            label = right_label
        elif right_core in _SUFFIX_ACTIONS:
            label = left_label + right_core
        else:
            label = left_label
    else:
        label = left_label or right_label

    parts = [p for p in re.split(r'[及和与]', label) if p.strip()] if label else []
    descriptors: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for part in (parts or ['']):
        desc = _parse_label_descriptor(part, pkgs)
        key = (desc['obj'], desc['action'], desc['phrase'], tuple(sorted(desc['pkgs'])))
        if key not in seen:
            seen.add(key)
            descriptors.append(desc)
    return descriptors


class _Span:
    def __init__(self, start_pos: int, end_pos: int):
        self._start = start_pos
        self._end = end_pos

    def start(self) -> int:
        return self._start

    def end(self) -> int:
        return self._end


def _subject_terms_in_window(
    segment: str, start: int, end: int, match_start: int, match_end: int,
) -> frozenset[str]:
    """Compatibility helper returning structured subject labels in a window."""
    descs = _metric_descriptors_from_window(segment, start, _Span(match_start, match_end), [_Span(match_start, match_end)], 0)
    terms: set[str] = set()
    for d in descs:
        for key in ('obj', 'action', 'phrase'):
            if d.get(key):
                terms.add(d[key])
    return frozenset(terms)


def _quantity_conditions(text: str, *, ignore_score_points: bool = False) -> list[dict[str, Any]]:
    """Numeric conditions paired with structured metric identity."""
    cleaned = re.sub(r'(?<=\d)[,，](?=\d{3}(?:\D|$))', '', str(text or '').replace('％', '%'))
    conditions: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for segment in _split_condition_segments(cleaned):
        masked_segment = _mask_package_labels(segment)
        matches = list(CLAUSE_NUMERIC_RE.finditer(masked_segment))
        for index, match in enumerate(matches):
            value = _quantity_tuple(masked_segment, match, ignore_score_points=ignore_score_points)
            if value is None:
                continue
            lstart, lend = _local_context_bounds(segment, match, matches, index)
            descs = _metric_descriptors_from_window(
                segment, lstart, match, matches, index, value_base=value[0],
            )
            for desc in descs:
                key = (*value, desc['obj'], desc['action'], tuple(sorted(desc['pkgs'])))
                if key in seen:
                    continue
                seen.add(key)
                subjects = frozenset(
                    term for term in (desc['obj'], desc['action'], desc['phrase']) if term
                )
                conditions.append({'value': value, 'subjects': subjects, 'metric': desc})
    return conditions


def _meets_quantity(required: tuple, offered: tuple) -> bool:
    unit, limit, op = required
    other, value, bound = offered
    if unit != other:
        return False
    if op == '=':
        return bound == '=' and value == limit
    if bound != '=' and bound[0] != op[0]:
        return False
    if value == limit:
        return '=' in op or op == bound
    return value < limit if op.startswith('<') else value > limit


def _offered_text(response_text: str) -> str:
    """Remove quoted tender restatements (``“不超过2小时”``) before offer matching."""
    return TEMPLATE_QUOTED_RE.sub('', str(response_text or ''))


ACTUAL_ASSERTION_RE = re.compile(r'实际|实测|实为|目前为|现阶段为|平均|通常|往往')
BOUND_OFFER_MARKER_RE = re.compile(
    r'不超过|不高于|不大于|至多|最多|≥|<=|不低于|不小于|不少于|至少|≤|>=|'
    r'以内|含以上|含以下|及以上|及以下|以下|以上|承诺|保证|达到'
)
GENERIC_ACK_COMPACT_RE = re.compile(
    r'^(?:我方|我公司|本公司|我司|投标人|供应商)?(?:已|已经)?'
    r'(?:完全|全部|严格|全面|郑重|认真)?'
    r'(?:无偏离|响应|满足|符合|遵照|遵守)'
    r'(?:招标文件|采购文件|本招标文件|该项目|本项目|该条款|本条|上述)?(?:的)?'
    r'(?:全部|所有|各项)?(?:要求|条款|规定)?$'
)
_QUAL_STOP_BIGRAMS = {
    '要求', '条款', '内容', '项目', '文件', '招标', '投标', '提供', '相关',
    '进行', '保证', '确保', '工作', '以上', '以下', '规定', '采购', '必须',
    '应当', '具有', '具备', '服务', '我方', '公司', '满足', '响应', '符合',
    '有效', '按照', '针对', '以及', '或者', '能够', '可以', '确保',
}
_SYNONYM_GROUPS = (
    ('售后', '客服', '维修', '维保', '维护', '技术支持', '故障', '响应'),
    ('培训', '教学', '课程'),
    ('保密', '秘密', '信息安全', '数据安全'),
    ('工期', '交付', '交货', '进度', '实施周期'),
    ('质保', '保修', '质量保证期', '免费维修期'),
)


def _feature_set(text: str) -> set[str]:
    plain = PUNCT_STRIP_RE.sub('', strip_markdown_noise(text))
    features: set[str] = set()
    for index in range(len(plain) - 1):
        gram = plain[index:index + 2]
        if gram not in _QUAL_STOP_BIGRAMS:
            features.add(gram)
    for group_index, words in enumerate(_SYNONYM_GROUPS):
        if any(word in plain for word in words):
            features.add(f'__syn{group_index}')
    return features


def _qualitative_relevant(clause_text: str, response_plain: str) -> bool:
    clause_features = _feature_set(clause_text)
    if not clause_features:
        return True
    return bool(clause_features & _feature_set(response_plain))


def _canon_object(obj: str) -> str:
    return _LEADING_SCOPE_PREFIX_RE.sub('', str(obj or ''))


def _metrics_compatible(cond_metric: dict[str, Any], off_metric: dict[str, Any], *, is_single_condition: bool) -> bool:
    if cond_metric['pkgs'] != off_metric['pkgs']:
        return False
    req_pkgs = cond_metric['pkgs']
    # Package-only condition (e.g. 包1人民币600万元) matches values in that package.
    if req_pkgs and cond_metric['generic'] and not cond_metric['obj'] and not cond_metric['action']:
        return True
    # Generic/unattributed offered values bind to the sole condition on that unit.
    if off_metric['generic']:
        return is_single_condition or cond_metric['generic']
    if cond_metric['generic']:
        return is_single_condition

    req_obj, req_act = cond_metric['obj'], cond_metric['action']
    off_obj, off_act = off_metric['obj'], off_metric['action']
    left_phrase = cond_metric['phrase']
    right_phrase = off_metric['phrase']
    if (
        min(len(left_phrase), len(right_phrase)) >= 6
        and (left_phrase.startswith(right_phrase) or right_phrase.startswith(left_phrase))
    ):
        return True
    if req_act or off_act:
        if req_act != off_act:
            return False
        # Same explicit action; an omitted object noun on either side refers to
        # the local metric context, whereas an explicitly named different object
        # (投诉 vs 故障) never borrows values.
        if not req_obj or not off_obj:
            return True
        return _canon_object(req_obj) == _canon_object(off_obj)

    left, right = req_obj or cond_metric['phrase'], off_obj or off_metric['phrase']
    if not left or not right:
        return False
    if left == right:
        return True
    # Post-nominal Chinese topics expand rightwards (售后服务 -> 售后服务内容);
    # allow prefix relation only for substantial phrases (never 2-char bigrams).
    return min(len(left), len(right)) >= 4 and (left.startswith(right) or right.startswith(left))


def _resolve_elided_offered_subjects(offered_values: list[dict[str, Any]]) -> None:
    """Inherit omitted subjects from the nearest preceding non-generic metric.

    An offer like ``我方故障响应不超过2小时，实际处理需8小时`` has no explicit
    domain metric on ``处理需8小时`` (``处理`` is generic continuation), so it
    inherits ``(obj=故障, action=响应)`` and conflicts with the 2h promise.  An
    explicitly named other metric (``实际故障修复时间8小时`` / ``实际配送耗时8小时``)
    is non-generic and never inherits.
    """
    for index, entry in enumerate(offered_values):
        metric = entry['metric']
        if not metric['generic']:
            continue
        unit = entry['value'][0]
        prev = next(
            (
                e for e in reversed(offered_values[:index])
                if not e['metric']['generic'] and e['value'][0] == unit
            ),
            None,
        )
        if prev is None:
            continue
        inherited = {
            **metric,
            'obj': prev['metric']['obj'],
            'action': prev['metric']['action'],
            'phrase': prev['metric']['phrase'],
            'generic': False,
            'inherited': True,
        }
        entry['metric'] = inherited
        entry['metrics'] = [inherited]
        entry['subjects'] = frozenset(
            term for term in (inherited['obj'], inherited['action'], inherited['phrase']) if term
        )


def _quantity_condition_status(
    condition: dict[str, Any],
    offered_values: list[dict[str, Any]],
    *,
    is_single_condition: bool,
) -> str:
    """Return ``ok``, ``conflict`` (same-metric values contradictory) or ``fail``."""
    required_value = condition['value']
    req_unit = required_value[0]
    cond_metric = condition['metric']
    unit_items = [o for o in offered_values if o['value'][0] == req_unit]
    if not unit_items:
        return 'fail'
    primary: list[dict[str, Any]] = []
    for o in unit_items:
        matched = any(
            _metrics_compatible(cond_metric, m, is_single_condition=is_single_condition)
            for m in o['metrics']
        )
        if matched:
            primary.append(o)
    if not primary:
        return 'fail'
    satisfying = [o['value'] for o in primary if _meets_quantity(required_value, o['value'])]
    if not satisfying:
        return 'fail'
    if any(not _meets_quantity(required_value, o['value']) for o in primary):
        return 'conflict'
    return 'ok'


def ordinary_clause_substance(
    clause_text: str,
    response_text: str,
    *,
    category: str | None = None,
    item_view: dict[str, Any] | None = None,
) -> bool:
    """Substance gate for non-star, non-scoring clause formal responses.

    Pure acknowledgements (``我方完全响应招标文件的全部要求``) and rule writing
    prompts are rejected.  When the clause states quantitative bounds or standard
    codes the full ``clause_substance`` metric match (including conflict checks)
    applies; qualitative clauses require non-generic topical overlap rather than
    exact phrase restatement.
    """
    if category == 'scoring':
        return True
    offered_source = _offered_text(response_text)
    plain = PUNCT_STRIP_RE.sub('', strip_markdown_noise(offered_source))
    if not plain or GENERIC_ACK_COMPACT_RE.match(plain):
        return False
    if item_view is not None and response_template_only(response_text, item_view):
        return False
    has_codes = bool(CLAUSE_CODE_RE.search(clause_text))
    has_quantities = bool(_quantity_conditions(clause_text, ignore_score_points=False))
    if has_codes or has_quantities:
        return clause_substance(clause_text, response_text, category=category)
    return _qualitative_relevant(clause_text, plain)


def clause_substance(
    clause_text: str, response_text: str, *, category: str | None = None,
) -> bool:
    """Whether the clause's own response addresses its concrete conditions.

    Numeric conditions are matched one by one against unquoted response values
    paired with the metric subject they constrain; standard codes or distinctive
    subject terms are checked otherwise.  Restatements inside quotes (such as a
    prompt saying ``对“不超过2小时”逐项给出响应值``), negated statements and pure
    templates never count as an offered value.
    """
    offered_source = _offered_text(response_text)
    offered_source_normalized = re.sub(
        r'(?<=\d)[,，](?=\d{3}(?:\D|$))', '', offered_source.replace('％', '%'),
    )
    response_compact = strip_markdown_noise(offered_source)
    if len(response_compact) < 8:
        return False

    def codes(text: str) -> set[str]:
        return {
            re.sub(r'\s+', '', code).upper().replace('—', '-').replace('－', '-')
            for code in CLAUSE_CODE_RE.findall(text)
        }

    standards = codes(clause_text)
    if standards and not standards.issubset(codes(offered_source)):
        return False
    conditions = _quantity_conditions(
        clause_text, ignore_score_points=(category == 'scoring'),
    )
    if conditions:
        offered_values: list[dict[str, Any]] = []
        for segment in _split_condition_segments(offered_source_normalized):
            if OFFER_NEGATION_RE.search(segment):
                continue
            if RESTATEMENT_CLAUSE_RE.search(segment) and not COMMITMENT_CLAUSE_RE.search(segment):
                continue
            masked_segment = _mask_package_labels(segment)
            matches = list(CLAUSE_NUMERIC_RE.finditer(masked_segment))
            for index, match in enumerate(matches):
                value = _quantity_tuple(
                    masked_segment, match,
                    ignore_score_points=(category == 'scoring'),
                )
                if value is None:
                    continue
                lstart, lend = _local_context_bounds(segment, match, matches, index)
                descs = _metric_descriptors_from_window(
                    segment, lstart, match, matches, index, value_base=value[0],
                )
                v_ctx = segment[lstart:lend]
                # Keep local context window text also when it was shortened by
                # label extraction for assertion/has_bound detection.
                offered_values.append({
                    'value': value,
                    'metrics': descs,
                    'metric': descs[0],
                    'subjects': frozenset(
                        term for d in descs for term in (d['obj'], d['action'], d['phrase']) if term
                    ),
                    'ctx': v_ctx,
                    'has_bound': bool(BOUND_OFFER_MARKER_RE.search(v_ctx)),
                })
        _resolve_elided_offered_subjects(offered_values)
        if not offered_values:
            return False
        for condition in conditions:
            if _quantity_condition_status(
                condition, offered_values, is_single_condition=len(conditions) == 1,
            ) != 'ok':
                return False
        return True
    if standards:
        return True
    terms: list[str] = []
    raw = re.sub(r'[★▲\s]+', ' ', str(clause_text or ''))
    raw = re.sub(r'[，。；;：:、（）()“”"\'\-—/【】\[\]|]+', ' ', raw)
    for token in raw.split():
        cleaned = token
        previous = None
        while cleaned and previous != cleaned:
            previous = cleaned
            cleaned = CLAUSE_FILLER_RE.sub('', cleaned)
        if len(cleaned) < 2 or cleaned in CLAUSE_GENERIC_TERMS or cleaned in terms:
            continue
        terms.append(cleaned)
    terms.sort(key=len, reverse=True)
    for term in terms[:3]:
        if term in response_compact:
            return True
        probe = term[:8]
        if len(probe) >= 4 and probe in response_compact:
            return True
    return False
