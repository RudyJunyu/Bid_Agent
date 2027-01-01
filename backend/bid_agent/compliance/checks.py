"""Rule-first compliance checks; optional LLM helpers when enabled."""
from __future__ import annotations

import re
from typing import Iterable

from bid_agent.compliance.types import CheckContext, CheckFinding
from bid_agent.core.waivers import (
    is_star_requirement, item_view_from_row, star_response_pending, validate_waiver, waiver_error_message,
)


_PRICING_CONTEXT_EXCLUSIONS = (
    '预算', '最高限价', '控制价', '限价', '保证金', '评分', '分值', '满分', '扣分',
)


def pricing_check(ctx: CheckContext) -> list[CheckFinding]:
    """Flag genuinely conflicting 万元 amounts in pricing context.

    Amounts that are clearly reference figures (budget / ceiling / deposit / scoring)
    are excluded so quoted tender figures do not look like inconsistent bid prices.
    """
    text = ctx.bid_text or ctx.outline_markdown or ''
    findings: list[CheckFinding] = []
    price_amounts: list[float] = []
    for match in re.finditer(r'(\d+(?:\.\d+)?)\s*万元', text):
        value = float(match.group(1))
        clause = re.split(r'[。；;\n，,]', text[:match.start()])[-1][-24:]
        if any(token in clause for token in _PRICING_CONTEXT_EXCLUSIONS):
            continue
        # Only amounts in an explicit bid-price context count as quote totals; contract
        # amounts, revenue, deposits and budgets must not be compared against each other.
        if not any(token in clause for token in ('报价', '总价', '投标价', '开标价')):
            continue
        price_amounts.append(value)
    unique_prices = sorted({round(value, 2) for value in price_amounts})
    if len(unique_prices) >= 2 and unique_prices[-1] - unique_prices[0] > 0.01:
        findings.append(CheckFinding(
            check_name='pricing_check',
            severity='medium',
            title='文中出现多个不同“万元”金额',
            detail=(
                f'检测到 {len(unique_prices)} 种报价金额：'
                f'{", ".join(f"{v:g}" for v in unique_prices[:8])}（共 {len(price_amounts)} 处）。'
                '请核对大小写与分项合计。'
            ),
        ))
    if '大写' not in text and price_amounts:
        findings.append(CheckFinding(
            check_name='pricing_check',
            severity='low',
            title='未检测到金额大写表述',
            detail='若报价页需要大写金额，请补充并与阿拉伯数字一致。',
        ))
    return findings


def rejection_alignment_check(ctx: CheckContext) -> list[CheckFinding]:
    findings: list[CheckFinding] = []
    bid_blob = _bid_blob(ctx)
    for item in _confirmed(ctx.requirements, categories={'rejection'}):
        needle = (item.get('normalized_value') or item.get('raw_text') or item.get('title') or '').strip()
        short = needle[:40]
        if short and short not in bid_blob and not _tokens_hit(short, bid_blob):
            findings.append(CheckFinding(
                check_name='rejection_alignment',
                severity='high',
                title=f'废标项可能未响应：{item.get("title") or "未命名"}',
                detail=f'要求摘录：{needle[:240]}',
                requirement_item_id=item.get('id'),
                evidence=item.get('source_refs') or [],
            ))
    return findings


_MANDATORY_CATEGORIES = {'technical', 'commercial'}
_CLAUSE_RULE_TITLE_PREFIXES = ('废标条款：', '资格要求：', '资格条件：', '资格限制：')


def _strip_clause_prefixes(text: str) -> str:
    """Remove heading/list/table/clause numbering before a leading requirement marker."""
    value = str(text or '').strip()
    for _ in range(4):
        before = value
        value = re.sub(r'^#{1,6}\s*', '', value)
        value = re.sub(r'^[-*+•]\s+', '', value)
        # Table numbering cell like “12 | ★…” or numbered clause like “1. ★…”.
        value = re.sub(r'^\|?\s*\d+(?:\.\d+)*\s*(?:[.)、．:：]\s*|\|\s*)', '', value)
        # Dotted clause id with whitespace-only separator, e.g. “3.2.1 ▲…”.
        value = re.sub(r'^(\|?\s*)\d+(?:\.\d+)*\s+(?=[★▲])', '', value)
        value = re.sub(
            r'^\|?\s*[（(]\s*(?:[一二三四五六七八九十]+|\d+)\s*[)）]\s*[、.．:：]?\s*',
            '',
            value,
        )
        value = re.sub(r'^\|?\s*[一二三四五六七八九十]+\s*[、.．]\s*', '', value)
        value = re.sub(
            r'^\|?\s*第[一二三四五六七八九十\d]+[章节条款项]\s*[、.．:：]?\s*',
            '',
            value,
        )
        value = value.strip()
        if value == before:
            break
    return value


def _starts_with_mandatory_marker(text: str) -> bool:
    """True when a coarse section snippet leads with a numbered ★／▲ requirement."""
    return _strip_clause_prefixes(text).startswith(('★', '▲'))


def _is_mandatory_marker_item(item: dict) -> bool:
    """Whether an item is a concrete ★／▲／实质性 clause rather than prose.

    Legal rejection/qualification catalogue labels (“废标条款：…”) and generic
    scoring sentences such as “满足招标文件全部实质性要求” are not concrete
    mandatory items; treating them as missing requirements produced repeated
    critical false positives on real samples. Scoring rules (``category ==
    'scoring'``) are tracked by score coverage instead: a criterion titled
    “★项条款响应情况” or “标注★的技术参数…得3分” describes how the ★ clauses
    are scored, it is not itself a ★ clause to search in the bid body.
    """
    title = str(item.get('title') or '').strip()
    if title.startswith(_CLAUSE_RULE_TITLE_PREFIXES):
        return False
    category = str(item.get('category') or '')
    if category not in _MANDATORY_CATEGORIES:
        return False
    marker_text = f'{title} {item.get("normalized_value") or ""}'
    if '★' in marker_text or '▲' in marker_text:
        return True
    raw_text = str(item.get('raw_text') or '').strip()
    if str(item.get('normalized_value') or '').strip():
        if '★' in raw_text or '▲' in raw_text:
            return True
    elif _starts_with_mandatory_marker(raw_text):
        # Coarse section-level snippets (no normalized_value) often span a
        # symbol legend table or the next clause; require a leading marker
        # after any clause/table numbering, and ignore legends/overviews.
        return True
    return bool(re.search(
        r'实质性(?:要求|条款)\s*[：:]',
        f'{title} {item.get("normalized_value") or ""}',
    ))


def mandatory_star_check(ctx: CheckContext) -> list[CheckFinding]:
    findings: list[CheckFinding] = []
    bid_blob = _bid_blob(ctx)
    for item in ctx.requirements:
        if item.get('review_status') in {'rejected', 'conflict'}:
            continue
        if not _is_mandatory_marker_item(item):
            continue
        needle = _strip_clause_prefixes(
            (item.get('normalized_value') or item.get('title') or '').strip()
        )
        needle = re.sub(r'^[★▲\s|]+', '', needle)[:48]
        if needle and needle not in bid_blob and not _tokens_hit(needle, bid_blob):
            findings.append(CheckFinding(
                check_name='mandatory_req_check',
                severity='critical',
                title=f'实质性／★▲ 要求可能缺失：{item.get("title") or "未命名"}',
                detail=needle[:300],
                requirement_item_id=item.get('id'),
                evidence=item.get('source_refs') or [],
            ))
    return findings


def scoring_coverage_check(ctx: CheckContext) -> list[CheckFinding]:
    from bid_agent.services.score_coverage import (
        apply_identity_score_mappings,
        compute_score_coverage,
        scoring_matrix_from_requirements,
    )

    rows = scoring_matrix_from_requirements([
        item for item in ctx.requirements
        if item.get('review_status') not in {'rejected', 'conflict'}
    ])
    coverage = compute_score_coverage(rows, ctx.bid_sections or [])
    coverage = apply_identity_score_mappings(
        coverage, rows, ctx.bid_sections or [], ctx.score_coverage,
    )
    findings: list[CheckFinding] = []
    if coverage['total'] and coverage['coverage_rate'] < 0.7:
        findings.append(CheckFinding(
            check_name='score_coverage',
            severity='high',
            title=f'评分项覆盖率偏低（{coverage["coverage_rate"]:.0%}）',
            detail=f'已覆盖 {coverage["covered"]}/{coverage["total"]}；未覆盖：'
                   + '；'.join(item['item'] for item in coverage.get('uncovered', [])[:8]),
        ))
    for uncovered in coverage.get('uncovered') or []:
        findings.append(CheckFinding(
            check_name='score_coverage',
            severity='medium',
            title=f'评分项未映射到目录：{uncovered.get("item")}',
            detail='请调整章节标题或补充评分响应小节。',
        ))
    return findings


def expired_asset_check(ctx: CheckContext) -> list[CheckFinding]:
    findings: list[CheckFinding] = []
    for asset in ctx.linked_assets or []:
        if asset.get('status') == 'expired' or asset.get('expired'):
            findings.append(CheckFinding(
                check_name='expired_asset',
                severity='high',
                title=f'关联企业资产已过期：{asset.get("title") or "未命名"}',
                detail=(
                    f'类别 {asset.get("category")}；到期日 {asset.get("expires_on") or "未知"}。'
                    '过期材料不能默认用于生成，请更换有效版本或取消关联。'
                ),
            ))
        elif asset.get('status') == 'active' and not asset.get('latest_version'):
            findings.append(CheckFinding(
                check_name='expired_asset',
                severity='medium',
                title=f'有效资产缺少附件：{asset.get("title") or "未命名"}',
                detail='请上传不可变附件版本后再用于投标生成。',
            ))
    return findings


def response_matrix_check(ctx: CheckContext) -> list[CheckFinding]:
    findings: list[CheckFinding] = []
    rows = ctx.response_matrix or []
    if not rows:
        return findings
    for row in rows:
        status = row.get('response_status') or 'uncovered'
        title = row.get('requirement_title') or '未命名要求'
        if row.get('requirement_category') == 'scoring' or row.get('category') == 'scoring':
            # Scoring items must not silently sail through formal review with
            # placeholder / missing own-block bodies or unflagged proof gaps.
            if status == 'responded' and row.get('formal_body_problem'):
                from bid_agent.core.body_validity import formal_body_problem_label

                findings.append(CheckFinding(
                    check_name='response_matrix',
                    severity='high',
                    title=f'评分项正式响应正文未通过校验：{title}',
                    detail=formal_body_problem_label(row.get('formal_body_problem')),
                    requirement_item_id=row.get('requirement_item_id'),
                    section_key=row.get('section_key'),
                ))
            if status in {'responded', 'drafted', 'missing_material'}:
                from bid_agent.core.material_gaps import is_material_gap_entry

                scoring_gaps = (
                    list(row.get('authoritative_material_gaps') or [])
                    if 'authoritative_material_gaps' in row
                    else [m for m in (row.get('missing_materials') or []) if is_material_gap_entry(m)]
                )
                if scoring_gaps:
                    findings.append(CheckFinding(
                        check_name='required_materials',
                        severity='high',
                        title=f'评分项缺少证明材料：{title}',
                        detail=(
                            '；'.join(str(g) for g in scoring_gaps[:4])
                            + '；请关联有效企业证明材料，或由业务负责人确认是否接受该项失分风险'
                        ),
                        requirement_item_id=row.get('requirement_item_id'),
                        section_key=row.get('section_key'),
                    ))
            continue
        if status == 'waived':
            waiver_valid, waiver_reasons = validate_waiver(
                item_view_from_row(row), row,
            )
            if not waiver_valid:
                non_waivable = 'non_waivable_mandatory_clause' in waiver_reasons
                findings.append(CheckFinding(
                    check_name='waiver_validation',
                    severity='critical' if non_waivable else 'high',
                    title=f'豁免校验未通过：{title}',
                    detail=waiver_error_message(waiver_reasons),
                    requirement_item_id=row.get('requirement_item_id'),
                    section_key=row.get('section_key'),
                ))
            continue
        star = is_star_requirement(item_view_from_row(row))
        # Any row claimed as formally ``responded`` must have a valid formal body,
        # including non-mandatory non-star ordinary requirements; otherwise an
        # edit after marking ``responded`` would bypass review/approval gates.
        if status == 'responded' and row.get('formal_body_problem'):
            from bid_agent.core.body_validity import formal_body_problem_label
            findings.append(CheckFinding(
                check_name='response_matrix',
                severity='critical' if star else 'high',
                title=f'正式响应正文未通过校验：{title}',
                detail=formal_body_problem_label(row.get('formal_body_problem')),
                requirement_item_id=row.get('requirement_item_id'),
                section_key=row.get('section_key'),
            ))
            continue
        from bid_agent.core.material_gaps import is_material_gap_entry
        from bid_agent.core.material_obligations import is_hint_only_gap_label

        if not star and 'unmatched_proof_materials' in row:
            explicit_labels = list(row.get('unmatched_proof_materials') or [])
        else:
            raw_material_gaps = (
                list(row.get('authoritative_material_gaps') or [])
                if 'authoritative_material_gaps' in row
                else [m for m in (row.get('missing_materials') or []) if is_material_gap_entry(m)]
            )
            explicit_labels = [
                label for label in raw_material_gaps
                if is_material_gap_entry(label) and not is_hint_only_gap_label(label)
            ]
        if not star and explicit_labels:
            findings.append(CheckFinding(
                check_name='required_materials',
                severity='high',
                title=f'非★强制要求缺少证明材料：{title}',
                detail=(
                    '；'.join(f'待补证明材料：{label}' for label in explicit_labels[:4])
                    + '；须补齐关联企业证明材料或经双人偏离审批豁免（不可取消强制标记、调整状态或风险接受代替材料）'
                ),
                requirement_item_id=row.get('requirement_item_id'),
                section_key=row.get('section_key'),
            ))
            continue
        if not row.get('is_mandatory') and not star:
            continue
        if not star and row.get('is_mandatory') and status in {'responded', 'drafted', 'missing_material', 'mapped'}:
            hint_gaps = (
                list(row.get('authoritative_material_gaps') or [])
                if 'authoritative_material_gaps' in row
                else [m for m in (row.get('missing_materials') or []) if is_material_gap_entry(m)]
            )
            hint_gaps = [g for g in hint_gaps if is_hint_only_gap_label(g)]
            if hint_gaps:
                findings.append(CheckFinding(
                    check_name='required_materials',
                    severity='high',
                    title=f'非★强制要求材料匹配提示：{title}',
                    detail=(
                        '；'.join(str(g) for g in hint_gaps[:4])
                        + '；属普通资产匹配提示而非明确证明义务硬门禁，可由业务负责人核实后填写备注接受风险'
                    ),
                    requirement_item_id=row.get('requirement_item_id'),
                    section_key=row.get('section_key'),
                ))
                continue
        if status in {'responded', 'drafted'} and not (
            star and star_response_pending(row)
        ):
            continue
        if star and status in {'responded', 'drafted'}:
            severity = 'critical'
            detail = '★条款须人工正式响应并补齐正文和材料'
        elif status == 'missing_material':
            severity = 'high'
            detail = '；'.join(row.get('missing_materials') or []) or '标记为缺失材料'
        elif status == 'uncovered':
            severity = 'critical'
            detail = '强制条款尚未映射到响应章节'
        else:
            severity = 'high'
            detail = '已映射章节但正文仍空，或材料未闭环'
        findings.append(CheckFinding(
            check_name='response_matrix',
            severity=severity,
            title=f'响应矩阵未闭环：{title}',
            detail=detail,
            requirement_item_id=row.get('requirement_item_id'),
            section_key=row.get('section_key'),
        ))
    return findings


def selfcheck_list(ctx: CheckContext) -> list[CheckFinding]:
    # Presence-based checks: auto-extracted requirements stay drafts until a human
    # confirms them, so requiring review_status='confirmed' generated the same two
    # medium findings on every fresh bid and drowned out real review issues.
    active_items = [item for item in ctx.requirements if item.get('review_status') != 'rejected']
    checklist = [
        ('资格要求已抽取', any(item.get('category') == 'qualification'
                         for item in active_items)),
        ('废标条款已抽取', any(item.get('category') == 'rejection'
                         for item in active_items)),
        ('评分响应目录已生成', bool(ctx.bid_sections)),
        ('技术方案章节存在', any('技术' in (section.get('title') or '') for section in ctx.bid_sections)),
        ('报价相关章节存在', any(any(token in (section.get('title') or '') for token in ('报价', '价格'))
                         for section in ctx.bid_sections)),
        ('响应矩阵已构建', bool(ctx.response_matrix)),
    ]
    findings: list[CheckFinding] = []
    for title, ok in checklist:
        if not ok:
            findings.append(CheckFinding(
                check_name='selfcheck_list',
                severity='medium',
                title=f'自查未通过：{title}',
                detail='请完成对应材料或确认要求后再开启检查闸门。',
            ))
    return findings


_NAME_STOPWORDS = (
    '公司', '项目', '负责', '部门', '单位', '我方', '投标', '本项', '经理', '技术',
    '管理', '小组', '团队', '人员', '以上', '如下', '详见', '附件', '承诺', '指定',
    '委派', '担任', '姓名', '授权', '代表', '联系', '电话', '地址', '方案', '实施',
)
_NAME_BOUNDARY = r'(?=$|[\s，。；;、,（）()]|负责|同志|先生|女士|为|是|的|在|与|和|及|等)'
_CN_NUMERAL = r'[0-9一二两三四五六七八九十百]+(?:\.[0-9]+)?'

_CONSISTENCY_PATTERNS: tuple[tuple[str, str, str, str], ...] = (
    # label, regex, severity, advice
    (
        '项目负责人',
        r'(?:项目负责人|项目经理)\s*[：:为是]\s*([\u4e00-\u9fa5]{2,4}?)' + _NAME_BOUNDARY,
        'high',
        '请统一项目负责人在授权书、团队章节与技术方案中的姓名。',
    ),
    (
        '投标总报价',
        r'(?:投标总报价|投标总价|总报价|报价总额)\s*[：:为是]?\s*(?:人民币)?\s*'
        r'(' + _CN_NUMERAL + r'\s*(?:万元|亿元|元))',
        'high',
        '请核对开标一览表、投标函与报价明细中的总价是否一致。',
    ),
    (
        '投标人名称',
        r'投标人(?:名称)?\s*[：:]\s*([\u4e00-\u9fa5A-Za-z0-9（）() ]{4,40}?)\s*(?=[。；;\n，,]|$)',
        'medium',
        '请统一各章节中的投标人全称，与营业执照保持一致。',
    ),
    (
        '服务期限',
        r'(?:服务期限|服务期|合同履行期限|工期)\s*[：:为是]\s*(' + _CN_NUMERAL
        + r'\s*(?:个)?\s*(?:日历天|天|日|个月|月|年))',
        'medium',
        '请核对商务响应、技术方案与进度计划中的服务期限。',
    ),
    (
        '项目名称',
        r'项目名称\s*[：:]\s*([^。；;\n，,]{4,60}?)\s*(?=[。；;\n，,]|$)',
        'medium',
        '请核对封面、投标函与技术方案中的项目名称是否与招标文件一致。',
    ),
    (
        '项目编号',
        r'(?:项目编号|招标编号|采购编号)\s*[：:]\s*([A-Za-z0-9\-_（）()/－]{4,40})',
        'medium',
        '请核对投标函、封面与偏离表中的项目编号。',
    ),
)


_DATE_SUFFIX = re.compile(r'\s*[0-9一二三四五六七八九十]{1,2}\s*[月日]')
_PERFORMANCE_CONTEXT_TOKENS = (
    '业绩', '合同编号', '合同相对方', '承接单位', '合同金额', '合同签订', '合同名称',
    '类似项目', '历史项目',
)
_PERFORMANCE_SECTION_TOKENS = (
    '业绩', '类似项目', '同类项目', '案例', '项目经验', '履约能力', '过往项目',
)
_STRICT_PROJECT_SECTION_TOKENS = ('封面', '投标函', '开标一览表', '投标一览表')
_PERFORMANCE_LINE_RE = re.compile(
    r'(?:' + '|'.join(re.escape(token) for token in _PERFORMANCE_CONTEXT_TOKENS) + r')'
)


def _is_date_start(blob: str, end: int) -> bool:
    """Whether a matched “N年” is the start of a calendar date (2024年7月1日)."""
    return bool(_DATE_SUFFIX.match(blob[end:end + 8]))


def _performance_table_header(blob: str, line_start: int) -> str:
    """Return the header line of the Markdown table containing ``line_start``."""
    header = ''
    cursor = line_start
    while cursor > 0:
        previous_end = cursor - 1
        previous_start = blob.rfind('\n', 0, previous_end) + 1
        previous_line = blob[previous_start:previous_end].strip()
        if not previous_line.startswith('|'):
            break
        header = previous_line
        cursor = previous_start
    return header


def _in_performance_context(blob: str, start: int, section: dict) -> bool:
    """Past-performance listings name other projects; they are not the tender name.

    Cover/tender-letter project names always participate in consistency checks.
    Other sections opt out only when the section is a performance listing or the
    same line / Markdown table header carries an explicit performance label.
    """
    title = str(section.get('title') or '')
    if any(token in title for token in _STRICT_PROJECT_SECTION_TOKENS):
        return False
    if any(token in title for token in _PERFORMANCE_SECTION_TOKENS):
        return True
    line_start = blob.rfind('\n', 0, start) + 1
    line_end = blob.find('\n', start)
    line = blob[line_start:line_end if line_end != -1 else len(blob)]
    if _PERFORMANCE_LINE_RE.search(line):
        return True
    if line.lstrip().startswith('|'):
        header = _performance_table_header(blob, line_start)
        if header and _PERFORMANCE_LINE_RE.search(header):
            return True
    return False


def _cn_number(text: str) -> float | None:
    """Parse a small integer written in Chinese numerals (e.g. 十二, 二十四) or digits."""
    raw = (text or '').strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        pass
    digits = {'零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
    total = 0
    current = 0
    for char in raw:
        if char in digits:
            current = digits[char]
        elif char == '十':
            total += (current or 1) * 10
            current = 0
        elif char == '百':
            total += (current or 1) * 100
            current = 0
        else:
            return None
    total += current
    return float(total) if total else None


def _normalize_period(value: str) -> str:
    compact = re.sub(r'\s+', '', value)
    match = re.match(r'([0-9一二两三四五六七八九十百.]+)(?:个)?(日历天|天|日|个月|月|年)$', compact)
    if not match:
        return f'raw:{compact}'
    number = _cn_number(match.group(1))
    if number is None:
        return f'raw:{compact}'
    unit = match.group(2)
    if unit == '年':
        return f'months:{number * 12:g}'
    if unit in {'个月', '月'}:
        return f'months:{number:g}'
    return f'days:{number:g}'


def _normalize_amount(value: str) -> str:
    compact = re.sub(r'\s+', '', value)
    match = re.match(r'([0-9一二两三四五六七八九十百.]+)(万元|亿元|元)$', compact)
    if not match:
        return f'raw:{compact}'
    number = _cn_number(match.group(1))
    if number is None:
        return f'raw:{compact}'
    multiplier = {'元': 1, '万元': 10000, '亿元': 100000000}[match.group(2)]
    return f'yuan:{number * multiplier:.2f}'


def _normalize_plain(value: str) -> str:
    compact = re.sub(r'\s+', '', value)
    compact = compact.replace('（', '(').replace('）', ')').replace('“', '"').replace('”', '"')
    compact = compact.replace('－', '-').replace('—', '-')
    return compact


def _canonical_consistency_value(label: str, raw: str) -> str:
    if label == '项目负责人':
        return _normalize_plain(raw)
    if label == '投标总报价':
        return _normalize_amount(raw)
    if label == '服务期限':
        return _normalize_period(raw)
    if label == '项目编号':
        return _normalize_plain(raw).upper()
    return _normalize_plain(raw)


def cross_section_consistency_check(ctx: CheckContext) -> list[CheckFinding]:
    """Flag facts that disagree *across* drafted sections.

    Values are canonicalised before comparison (amounts, periods, punctuation/case);
    differences that only appear inside one section are not reported because they
    are not cross-section conflicts.
    """
    sections = [
        section for section in (ctx.bid_sections or [])
        if (section.get('body_markdown') or '').strip()
    ]
    if len(sections) < 2:
        return []
    blob_by_section = [
        (section, f'{section.get("title") or ""}\n{section.get("body_markdown") or ""}')
        for section in sections
    ]
    findings: list[CheckFinding] = []
    for label, pattern, severity, advice in _CONSISTENCY_PATTERNS:
        seen: dict[str, dict] = {}
        for section, blob in blob_by_section:
            section_id = section.get('id')
            for match in re.finditer(pattern, blob):
                raw = match.group(1) or ''
                if label == '项目负责人' and any(token in raw for token in _NAME_STOPWORDS):
                    continue
                if label == '服务期限' and _is_date_start(blob, match.end()):
                    # “服务期限：2024年7月1日至…” is a calendar date, not a duration.
                    continue
                if label == '项目名称' and _in_performance_context(blob, match.start(), section):
                    continue
                display = re.sub(r'\s+', '', raw)
                if not display or '待补充' in display:
                    # Placeholders are not filled facts and must not be compared as conflicting values.
                    continue
                key = _canonical_consistency_value(label, raw)
                if not key:
                    continue
                entry = seen.setdefault(key, {
                    'display': display,
                    'sections': {},
                })
                quote = match.group(0).strip()[:120]
                entry['sections'].setdefault(section_id, {
                    'section_id': section_id,
                    'section_key': section.get('section_key'),
                    'title': section.get('title') or '',
                    'quote': quote,
                })
        if label == '项目名称':
            # PDF / rendered line wraps can truncate a name to a prefix of its full form;
            # collapse a shorter prefix into the longer spelling instead of flagging both.
            collapsed: dict[str, dict] = {}
            for key in sorted(seen, key=len, reverse=True):
                entry = seen[key]
                holder = next((longer for longer in collapsed if longer.startswith(key)), None)
                if holder:
                    target = collapsed[holder]
                    for sid, item in entry['sections'].items():
                        target['sections'].setdefault(sid, item)
                else:
                    collapsed[key] = entry
            seen = collapsed
        if len(seen) < 2:
            continue
        keys = list(seen)
        # Conflict only when a variant appears in a section where another variant does not:
        # two different values living solely inside one section are not a cross-section issue.
        cross_section_conflict = any(
            (set(seen[first]['sections']) - set(seen[second]['sections']))
            or (set(seen[second]['sections']) - set(seen[first]['sections']))
            for i, first in enumerate(keys)
            for second in keys[i + 1:]
        )
        if not cross_section_conflict:
            continue
        variants = [(seen[key]['display'], list(seen[key]['sections'].values())) for key in keys[:5]]
        detail = '；'.join(
            f'《{items[0]["title"]}》写“{display}”' for display, items in variants
        ) + f'。{advice}'
        findings.append(CheckFinding(
            check_name='cross_section_consistency',
            severity=severity,
            title=f'跨章节不一致：{label}（{len(seen)} 种写法）',
            detail=detail[:800],
            evidence=[
                item for _, items in variants for item in items[:2]
            ],
        ))
    return findings


def risk_score(findings: Iterable[CheckFinding]) -> dict:
    weights = {'critical': 40, 'high': 25, 'medium': 12, 'low': 5, 'info': 1}
    score = 0
    by_sev = {key: 0 for key in weights}
    for finding in findings:
        by_sev[finding.severity] = by_sev.get(finding.severity, 0) + 1
        score += weights.get(finding.severity, 1)
    score = min(100, score)
    if score >= 70:
        level = 'critical'
    elif score >= 40:
        level = 'high'
    elif score >= 20:
        level = 'medium'
    else:
        level = 'low'
    return {'composite_score': score, 'risk_level': level, 'by_severity': by_sev}


def llm_disqualification_check(ctx: CheckContext) -> list[CheckFinding]:
    if not ctx.use_llm or ctx.llm is None:
        return []
    clauses = [
        f'- {item.get("title")}: {(item.get("normalized_value") or item.get("raw_text") or "")[:200]}'
        for item in _confirmed(ctx.requirements, categories={'rejection'})
    ][:20]
    if not clauses:
        return []
    prompt = (
        '你是投标合规助手。根据废标条款与投标目录／正文摘要，列出仍可能触发废标的缺口。'
        '只输出 JSON：{"items":[{"title":"...","detail":"...","severity":"high|medium|low"}]}。\n'
        f'废标条款：\n' + '\n'.join(clauses) + '\n'
        f'投标摘要：\n{(ctx.bid_text or ctx.outline_markdown)[:6000]}'
    )
    try:
        data = ctx.llm.collect_json(
            [{'role': 'user', 'content': prompt}],
            allow_llm_repair=False,
        )
    except Exception:  # noqa: BLE001
        return [CheckFinding(
            check_name='disqualification_check',
            severity='info',
            title='LLM 废标辅助检查跳过',
            detail='模型调用失败或返回无法解析，已保留规则检查结果。',
        )]
    findings: list[CheckFinding] = []
    for item in (data.get('items') if isinstance(data, dict) else None) or []:
        findings.append(CheckFinding(
            check_name='disqualification_check',
            severity=item.get('severity') if item.get('severity') in {'low', 'medium', 'high', 'critical'} else 'medium',
            title=str(item.get('title') or '废标风险'),
            detail=str(item.get('detail') or ''),
        ))
    return findings


def _confirmed(requirements: list[dict], *, categories: set[str]) -> list[dict]:
    return [
        item for item in requirements
        if item.get('category') in categories and item.get('review_status') == 'confirmed'
    ]


def _bid_blob(ctx: CheckContext) -> str:
    parts = [ctx.outline_markdown or '', ctx.bid_text or '']
    for section in ctx.bid_sections or []:
        parts.append(section.get('title') or '')
        parts.append(section.get('body_markdown') or '')
    return '\n'.join(parts)


def _tokens_hit(needle: str, haystack: str) -> bool:
    tokens = re.findall(r'[\u4e00-\u9fff]{2,}', needle)
    if not tokens:
        return False
    hits = sum(1 for token in tokens if token in haystack)
    return hits >= max(1, len(tokens) // 2)
