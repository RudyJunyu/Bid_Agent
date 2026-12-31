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
    r'(?:不超过|不高于|不大于|至多|最多|不低于|不小于|不少于|至少|大于|高于|超过|小于|低于|少于|'
    r'以内|以下|以上|须|必须|应当|需要|要求|达到|承诺|保证|确保|提供|'
    r'我方|我公司|本公司|投标人|供应商|中标人|本项目|项目|并且|同时|以及|和|与|及|且|并|对|按|按照|符合|'
    r'时间|期限|周期|时长|能力|速率|指标|实际)+'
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


def response_template_only(response_text: str, item: dict[str, Any]) -> bool:
    """True when every response line is a known boilerplate/writing prompt."""
    lines = [line.strip() for line in str(response_text or '').splitlines() if line.strip()]
    if not lines:
        return False
    restatements = _restatements(item)
    for line in lines:
        compact = _meaningful_residual_for_line(line, restatements)
        if len(compact) >= 2 and not TEMPLATE_GENERIC_ONLY_RE.match(compact):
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


def _quantity_tuple(text: str, match: re.Match, *, ignore_score_points: bool = False):
    from decimal import Decimal

    prefix = text[:match.start()].rstrip()
    suffix = text[match.end():].lstrip()
    number = re.match(r'\d+(?:\.\d+)?', match.group())[0]
    unit = match.group()[len(number):].strip()
    if ignore_score_points and unit == '分':
        return None
    direction = '='
    for pattern, op in (
        (r'不超过|不高于|不大于|至多|最多|≤|<=', '<='),
        (r'不低于|不小于|不少于|至少|≥|>=', '>='),
        (r'大于|高于|超过|>', '>'), (r'小于|低于|少于|<', '<'),
    ):
        if re.search(f'(?:{pattern})$', prefix):
            direction = op
            break
    else:
        if suffix.startswith(('内', '以内', '以下')):
            direction = '<='
        elif suffix.startswith('以上'):
            direction = '>='
    base, multiplier = {
        '小时': ('秒', 3600), '分钟': ('秒', 60), '万元': ('元', 10000),
        '年': ('个月', 12), '个工作日': ('工作日', 1),
    }.get(unit, (unit, 1))
    return base, Decimal(number) * multiplier, direction


def _quantities(text: str, *, ignore_score_points: bool = False) -> list[tuple]:
    cleaned = re.sub(r'(?<=\d)[,，](?=\d{3}(?:\D|$))', '', str(text or '').replace('％', '%'))
    values = []
    for match in CLAUSE_NUMERIC_RE.finditer(cleaned):
        value = _quantity_tuple(cleaned, match, ignore_score_points=ignore_score_points)
        if value is not None:
            values.append(value)
    return values


def _subject_terms(segment: str, match: re.Match) -> frozenset[str]:
    leftover = (segment[:match.start()] + ' ' + segment[match.end():]).replace('★', ' ')
    terms: set[str] = set()
    for part in CONDITION_FILLER_RE.split(leftover):
        part = re.sub(r'^[0-9.%]+|[^0-9A-Za-z\u4e00-\u9fff]+', '', part)
        if len(part) < 2 or part in CLAUSE_GENERIC_TERMS:
            continue
        terms.add(part)
        if len(part) >= 3:
            for index in range(len(part) - 1):
                gram = part[index:index + 2]
                if gram not in CLAUSE_GENERIC_TERMS:
                    terms.add(gram)
    return frozenset(terms)


def _quantity_conditions(text: str, *, ignore_score_points: bool = False) -> list[dict[str, Any]]:
    """Numeric conditions paired with the metric subject they constrain."""
    cleaned = re.sub(r'(?<=\d)[,，](?=\d{3}(?:\D|$))', '', str(text or '').replace('％', '%'))
    conditions: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for segment in _split_condition_segments(cleaned):
        for match in CLAUSE_NUMERIC_RE.finditer(segment):
            value = _quantity_tuple(segment, match, ignore_score_points=ignore_score_points)
            if value is None:
                continue
            subjects = _subject_terms(segment, match)
            key = (*value, tuple(sorted(subjects)))
            if key in seen:
                continue
            seen.add(key)
            conditions.append({'value': value, 'subjects': subjects})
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
        offered_clauses: list[tuple[str, list[tuple]]] = []
        for segment in _split_condition_segments(offered_source):
            if OFFER_NEGATION_RE.search(segment):
                continue
            if RESTATEMENT_CLAUSE_RE.search(segment) and not COMMITMENT_CLAUSE_RE.search(segment):
                continue
            quantities = _quantities(segment)
            if quantities:
                offered_clauses.append((segment, quantities))
        if not offered_clauses:
            return False
        for condition in conditions:
            subjects = condition['subjects']
            candidates = [
                (segment, quantities) for segment, quantities in offered_clauses
                if subjects and any(term in segment for term in subjects)
            ]
            if not candidates and len(conditions) == 1:
                # Single-condition replies often state just “90分钟”.
                candidates = offered_clauses
            if not candidates:
                return False
            offered = [value for _segment, quantities in candidates for value in quantities]
            if not any(_meets_quantity(condition['value'], value) for value in offered):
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
