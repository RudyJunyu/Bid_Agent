"""Canonical package scope rules for requirements, sections and response matching.

This module is the **single** implementation of package/标段 parsing and scope
resolution.  Requirement extraction (`mandatory_clauses`), section titles,
response matrix suggestion/conflict checks, manual link validation, scoring
coverage, bid analysis and evidence-based generation all call into here.

A clause or section has one of four explicit scopes:

``single``
    exactly one package (``第1包`` / ``包1`` / ``第1标段`` / ``第一包`` ...)
``multi``
    a finite set of packages from a list or an expanded range
    (``第1包、第5包`` / ``第2包至第4包``)
``general``
    explicitly public (``通用商务条款`` / ``不分包`` / ``适用于所有包`` ...)
``unknown``
    no reliable package scope could be recognised.  Unknown is **not** public:
    it never auto-matches a package-scoped requirement and is surfaced for
    manual confirmation.

Non-clause legacy requirements keep ``unrestricted`` behaviour unless they
carry an explicit package group.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

SCOPE_SINGLE = 'single'
SCOPE_MULTI = 'multi'
SCOPE_GENERAL = 'general'
SCOPE_UNKNOWN = 'unknown'
SCOPE_UNRESTRICTED = 'unrestricted'

PACKAGE_NUMBER_PATTERN = r'(?:\d+|[零〇一二两三四五六七八九十百]+)'
_PACKAGE_UNIT = r'(?:包件|标包|标段|包)'
# ``分包一年`` / ``包2个月`` / ``总包三`` are contract terms, not packages.
_PACKAGE_PREFIX_GUARD = r'(?<![分总转承])'
_PACKAGE_NUMBER_TAIL = r'(?![年月日天周])'
PACKAGE_MENTION = (
    rf'(?:第\s*{PACKAGE_NUMBER_PATTERN}\s*{_PACKAGE_UNIT}|'
    rf'{_PACKAGE_PREFIX_GUARD}(?:包(?:件)?|标包|标段)\s*'
    rf'{PACKAGE_NUMBER_PATTERN}{_PACKAGE_NUMBER_TAIL})'
)
PACKAGE_MENTION_RE = re.compile(PACKAGE_MENTION)
PACKAGE_RANGE_RE = re.compile(
    rf'(?:'
    rf'第\s*(?P<start1>{PACKAGE_NUMBER_PATTERN})\s*{_PACKAGE_UNIT}?\s*'
    rf'(?:至|到|~|～|—|－|-)\s*'
    rf'(?:第\s*)?(?P<end1>{PACKAGE_NUMBER_PATTERN})\s*{_PACKAGE_UNIT}'
    rf'|'
    rf'{_PACKAGE_PREFIX_GUARD}(?:包(?:件)?|标包|标段)\s*'
    rf'(?P<start2>{PACKAGE_NUMBER_PATTERN})\s*'
    rf'(?:至|到|~|～|—|－|-)\s*'
    rf'(?:(?:包(?:件)?|标包|标段)\s*)?'
    rf'(?P<end2>{PACKAGE_NUMBER_PATTERN}){_PACKAGE_NUMBER_TAIL}\s*{_PACKAGE_UNIT}?'
    rf')'
)
# Package lists sharing one unit (``第1、2包`` / ``第1包、2包`` / ``包1、包2``).
# A bare number list without any package unit (``第1、2项``) is rejected by
# :func:`package_list_tokens`, so it never becomes a package scope.
_PACKAGE_LIST_SEP = r'[、,，/及和与]'
PACKAGE_LIST_RE = re.compile(
    rf'(?:第\s*{PACKAGE_NUMBER_PATTERN}\s*{_PACKAGE_UNIT}?'
    rf'|{_PACKAGE_PREFIX_GUARD}{_PACKAGE_UNIT}\s*{PACKAGE_NUMBER_PATTERN}'
    rf'|{PACKAGE_NUMBER_PATTERN}\s*{_PACKAGE_UNIT})'
    rf'(?:\s*{_PACKAGE_LIST_SEP}\s*'
    rf'(?:第\s*)?{PACKAGE_NUMBER_PATTERN}\s*{_PACKAGE_UNIT}?)+'
)
_PACKAGE_LIST_PART_RE = re.compile(
    rf'(?:第\s*{PACKAGE_NUMBER_PATTERN}\s*{_PACKAGE_UNIT}?'
    rf'|{_PACKAGE_UNIT}\s*{PACKAGE_NUMBER_PATTERN}'
    rf'|{PACKAGE_NUMBER_PATTERN}\s*{_PACKAGE_UNIT}?)'
)
# Ranges larger than this are not silently reduced to their endpoints: the
# clause keeps an explicit "待人工确认" marker instead of an invented scope.
MAX_EXPANDED_PACKAGE_RANGE = 200
RANGE_TOO_LARGE_HINT = '范围待确认'
PACKAGE_TRAILING_PAREN_RE = re.compile(
    r'[（(【\[]\s*(?P<token>[^（()）【】\[\]]{1,60})\s*[）)】\]]\s*$'
)
PACKAGE_PREFIX_LEAD_RE = re.compile(r'^[\s*＊\-+•（(【\[]*')
PACKAGE_EXPR_SEP_RE = re.compile(r'[\s、,，/及和与]+')
GENERAL_PACKAGE_CELL_RE = re.compile(
    r'^(?:适用于?|面向)?(?:所有|全部|全)(?:包|标包|标段)(?:通用)?$'
    r'|^(?:通用|不分包|不区分包号?|全包通用|各包通用|各标段通用|全项目通用)$'
)
# ``通用`` alone is too broad: product names such as ``通用串行总线技术方案``
# are not public chapters.  Only an explicit general-scope suffix or a
# standalone ``通用`` token counts.
_GENERAL_SUFFIX = (
    r'(?:商务|合同|条款|要求|技术参数|技术|采购|项目|服务|资格|资质|'
    r'部分|章节|内容|规定|说明|分册|附件|格式|规范)'
)
GENERAL_SCOPE_KEYWORD_RE = re.compile(
    rf'不区分包号?|不分包|适用于?(?:所有|全部|各)(?:包|标包|标段)|'
    rf'(?:所有|全部|各)(?:包|标包|标段)通用|全项目通用|全包通用|各包通用|各标段通用|'
    rf'(?<![非不])通用{_GENERAL_SUFFIX}|'
    rf'(?<![非不])通用(?=$|[\s:：、，,。;；)）(（【\[])'
)
GENERAL_SCOPE_SECTION_RE = re.compile(
    r'^(?:#'
    r'|[零〇一二两三四五六七八九十百\d]+[、.．]\s*'
    r'|第[零〇一二两三四五六七八九十百\d]+(?:部分|章|篇|节)(?:\s|[:：、.]|$)'
    r'|附件[零〇一二两三四五六七八九十百\d]*\s*[:：]?)'
)
_CN_DIGIT_VALUES = {
    '零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
    '五': 5, '六': 6, '七': 7, '八': 8, '九': 9,
}
_CN_UNIT_VALUES = {'十': 10, '百': 100}


def parse_package_number(text: str) -> int | None:
    """Parse an ASCII or Chinese package number (``11`` / ``十一`` / ``二十一``)."""
    value = (text or '').strip()
    if not value:
        return None
    if value.isdigit():
        number = int(value)
        return number if number > 0 else None
    total = 0
    current = 0
    for char in value:
        if char in _CN_DIGIT_VALUES:
            current = _CN_DIGIT_VALUES[char]
        elif char in _CN_UNIT_VALUES:
            unit = _CN_UNIT_VALUES[char]
            if current == 0:
                current = 1
            total += current * unit
            current = 0
        else:
            return None
    number = total + current
    return number if number > 0 else None


def range_package_tokens(start_text: str | None, end_text: str | None) -> list[str]:
    start = parse_package_number(start_text or '')
    end = parse_package_number(end_text or '')
    if start is None or end is None:
        return []
    if start > end:
        start, end = end, start
    if end - start + 1 > MAX_EXPANDED_PACKAGE_RANGE:
        # Never drop the middle of a large range silently.
        return []
    return [f'第{value}包' for value in range(start, end + 1)]


def package_list_tokens(text: str) -> list[str]:
    """Normalize a package list expression into package tokens.

    ``第1、2包`` -> ``['第1包', '第2包']``; ``第1包、2包`` -> same; a unit-less
    number list such as ``第1、2项`` or an ambiguous tail ``第1包、2`` returns
    ``[]`` instead of guessing.
    """
    raw = str(text or '').strip()
    if not raw:
        return []
    parts = [
        part.strip()
        for part in re.split(rf'\s*{_PACKAGE_LIST_SEP}\s*', raw)
        if part.strip()
    ]
    if len(parts) < 2:
        return []
    parsed: list[tuple[int, str | None]] = []
    for part in parts:
        if _PACKAGE_LIST_PART_RE.fullmatch(part) is None:
            return []
        number_match = re.search(
            rf'\d+|[零〇一二两三四五六七八九十百]+', part,
        )
        if number_match is None:
            return []
        number = parse_package_number(number_match.group(0))
        if number is None:
            return []
        unit_match = re.search(_PACKAGE_UNIT, part)
        parsed.append((number, unit_match.group(0) if unit_match else None))
    # A trailing shared unit (``第1、2包``) applies to every item to its left.
    shared_unit: str | None = None
    tokens: list[str] = []
    for number, unit in reversed(parsed):
        if unit:
            shared_unit = unit
        elif shared_unit is None:
            return []
        tokens.append(f'第{number}包')
    tokens.reverse()
    return list(dict.fromkeys(tokens))


def expand_package_range(match: re.Match[str]) -> list[str]:
    return range_package_tokens(
        match.group('start1') or match.group('start2'),
        match.group('end1') or match.group('end2'),
    )


def normalize_package_token(token: Any) -> str | None:
    """Normalize an explicit package token (``包2`` / ``第 11 包`` -> ``第N包``).

    Only the matched package mention is inspected when one is present, so a
    title-like fragment such as ``第一包：3台服务器`` can never leak the device
    count (``3``) into the package number.  Both Arabic and Chinese numerals
    (including ``十一`` / ``二十一``) and aliases (``标段`` / ``标包`` / ``包件``)
    are supported.
    """
    raw = str(token or '').strip()
    if not raw:
        return None
    mention = PACKAGE_MENTION_RE.search(raw)
    if mention is not None:
        scan = mention.group(0)
    elif re.fullmatch(
        rf'(?:第\s*)?{PACKAGE_NUMBER_PATTERN}\s*(?:{_PACKAGE_UNIT})?', raw,
    ):
        scan = raw
    else:
        return None
    digits = re.search(r'\d+', scan)
    if digits:
        number = int(digits.group(0))
        return f'第{number}包' if number > 0 else None
    chinese = re.search(r'[零〇一二两三四五六七八九十百]+', scan)
    if chinese:
        number = parse_package_number(chinese.group(0))
        if number is not None:
            return f'第{number}包'
    return None


def package_tokens(text: Any) -> list[str]:
    """Collect normalized packages in *text*, expanding ranges and package lists."""
    source = str(text or '')
    entries: list[tuple[int, str]] = []
    range_spans: list[tuple[int, int]] = []
    for match in PACKAGE_RANGE_RE.finditer(source):
        range_spans.append(match.span())
        for token in expand_package_range(match):
            entries.append((match.start(), token))
    list_spans: list[tuple[int, int]] = []
    for match in PACKAGE_LIST_RE.finditer(source):
        if any(start <= match.start() < end for start, end in range_spans):
            continue
        normalized_tokens = package_list_tokens(match.group(0))
        if not normalized_tokens:
            continue
        list_spans.append(match.span())
        for token in normalized_tokens:
            entries.append((match.start(), token))
    covered = [*range_spans, *list_spans]
    for match in PACKAGE_MENTION_RE.finditer(source):
        if any(start <= match.start() < end for start, end in covered):
            continue
        normalized = normalize_package_token(match.group(0))
        if normalized is not None:
            entries.append((match.start(), normalized))
    tokens: list[str] = []
    for _, token in sorted(entries, key=lambda item: item[0]):
        if token not in tokens:
            tokens.append(token)
    return tokens


def leading_package_expression(
    text: str,
    start: int = 0,
) -> tuple[int, list[str]]:
    """Consume a leading package mention/list/range at *start*.

    Returns ``(end_index, tokens)``; *end_index* stays at *start* when the text
    does not begin with an explicit package expression.
    """
    pos = start
    end = start
    tokens: list[str] = []
    while pos < len(text):
        next_pos = pos
        if tokens:
            sep = PACKAGE_EXPR_SEP_RE.match(text, pos)
            if sep is None:
                break
            next_pos = sep.end()
        range_match = PACKAGE_RANGE_RE.match(text, next_pos)
        if range_match is not None:
            expanded = expand_package_range(range_match)
            if not expanded:
                break
            tokens.extend(expanded)
            pos = range_match.end()
            end = pos
            continue
        list_match = PACKAGE_LIST_RE.match(text, next_pos)
        if list_match is not None:
            listed = package_list_tokens(list_match.group(0))
            if listed:
                tokens.extend(listed)
                pos = list_match.end()
                end = pos
                continue
        mention = PACKAGE_MENTION_RE.match(text, next_pos)
        if mention is not None:
            normalized = normalize_package_token(mention.group(0))
            if normalized is None:
                break
            tokens.append(normalized)
            pos = mention.end()
            end = pos
            continue
        break
    return end, list(dict.fromkeys(tokens))


def package_context_tuple(
    tokens: list[str],
) -> tuple[str | None, list[str]]:
    unique = list(dict.fromkeys(token for token in tokens if token))
    if len(unique) == 1:
        return unique[0], unique
    return None, unique


def normalize_package_set(values: Iterable[Any] | None) -> list[str]:
    """Return deduplicated normalized package tokens sorted by package number."""
    numbered: dict[int, str] = {}
    for value in values or []:
        token = normalize_package_token(value)
        if token is None:
            continue
        number = parse_package_number(token[1:-1])
        if number is not None:
            numbered.setdefault(number, token)
    return [numbered[number] for number in sorted(numbered)]


def _scope(scope: str, packages: Iterable[str] | None = None) -> dict[str, Any]:
    normalized = normalize_package_set(packages)
    return {
        'scope': scope,
        'packages': normalized,
        'package_label': ','.join(normalized),
        'pending': scope == SCOPE_UNKNOWN,
    }


def is_general_scope_text(text: Any) -> bool:
    raw = str(text or '').strip()
    if not raw:
        return False
    if GENERAL_PACKAGE_CELL_RE.match(raw):
        return True
    return bool(GENERAL_SCOPE_KEYWORD_RE.search(raw))


def parse_text_scope(text: Any) -> dict[str, Any]:
    """Resolve the package scope encoded in a title, heading or short passage.

    Supports Chinese numerals, aliases (``包`` / ``标段`` / ``标包`` / ``包件``),
    multi-package lists, inclusive ranges and explicit general chapters.
    Anything else is ``unknown`` — never silently treated as public.
    """
    raw = str(text or '')
    tokens = package_tokens(raw)
    if len(tokens) >= 2:
        return _scope(SCOPE_MULTI, tokens)
    if len(tokens) == 1:
        return _scope(SCOPE_SINGLE, tokens)
    if is_general_scope_text(raw):
        return _scope(SCOPE_GENERAL)
    return _scope(SCOPE_UNKNOWN)


def section_scope_info(title: Any) -> dict[str, Any]:
    """Canonical scope of a bid section title."""
    return parse_text_scope(title)


def package_from_text(text: Any) -> str | None:
    """Backward-compatible single-package accessor (None when multi/unknown)."""
    info = parse_text_scope(text)
    if info['scope'] == SCOPE_SINGLE and info['packages']:
        return info['packages'][0]
    return None


def coercion_scope(value: Any) -> dict[str, Any]:
    """Coerce a scope dict, legacy group string or None into a scope dict."""
    if isinstance(value, Mapping):
        scope = str(value.get('scope') or SCOPE_UNKNOWN)
        if scope in {
            SCOPE_SINGLE, SCOPE_MULTI, SCOPE_GENERAL,
            SCOPE_UNKNOWN, SCOPE_UNRESTRICTED,
        }:
            return _scope(scope, value.get('packages') or [])
        return _scope(SCOPE_UNKNOWN)
    if value is None:
        return _scope(SCOPE_UNKNOWN)
    text = str(value).strip()
    if not text:
        return _scope(SCOPE_UNKNOWN)
    if text in {'通用', 'general', 'GENERAL'}:
        return _scope(SCOPE_GENERAL)
    if text in {'待确认', '范围待确认', 'unknown'}:
        return _scope(SCOPE_UNKNOWN)
    if text == 'unrestricted':
        return _scope(SCOPE_UNRESTRICTED)
    return parse_text_scope(text)


# Kept as a private alias for callers that used the previous name.
_coerce_scope = coercion_scope


def classify_clause_fields(
    *,
    package: Any = None,
    package_candidates: Iterable[Any] | None = None,
    package_source: Any = None,
) -> dict[str, Any]:
    """Classify explicit clause package fields into one of the four scopes."""
    values = list(package_candidates or [])
    if package:
        values.append(package)
    packages = normalize_package_set(values)
    if len(packages) >= 2:
        return _scope(SCOPE_MULTI, packages)
    if len(packages) == 1:
        return _scope(SCOPE_SINGLE, packages)
    if str(package_source or '').strip().lower() == 'general':
        return _scope(SCOPE_GENERAL)
    return _scope(SCOPE_UNKNOWN)


def parse_clause_field_key(field_key: Any) -> dict[str, Any]:
    """Parse the scope encoded in a canonical ``clause:`` field key."""
    raw = str(field_key or '')
    if not raw.startswith('clause:'):
        return _scope(SCOPE_UNKNOWN)
    parts = raw.split(':', 4)
    if len(parts) >= 4 and parts[1] == 'multi' and len(parts) >= 5:
        packages = normalize_package_set(parts[2].split(','))
        if len(packages) >= 2:
            return _scope(SCOPE_MULTI, packages)
        if len(packages) == 1:
            return _scope(SCOPE_SINGLE, packages)
        return _scope(SCOPE_UNKNOWN)
    group = parts[1] if len(parts) > 1 else ''
    if group == 'general':
        return _scope(SCOPE_GENERAL)
    if group in {'unknown', ''}:
        return _scope(SCOPE_UNKNOWN)
    package = normalize_package_token(group)
    if package:
        return _scope(SCOPE_SINGLE, [package])
    return _scope(SCOPE_UNKNOWN)


def clause_group_token(scope_info: Mapping[str, Any]) -> str:
    """Stable identity segment for a clause field key."""
    scope = scope_info.get('scope')
    packages = list(scope_info.get('packages') or [])
    if scope == SCOPE_SINGLE and packages:
        return packages[0]
    if scope == SCOPE_MULTI and packages:
        return 'multi:' + ','.join(packages)
    if scope == SCOPE_GENERAL:
        return 'general'
    return 'unknown'


def _pick(record: Mapping[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in record and record.get(name) is not None:
            return record.get(name)
    return default


def _source_ref_scope(refs: Any) -> dict[str, Any] | None:
    if not isinstance(refs, list):
        return None
    for ref in refs:
        if not isinstance(ref, Mapping):
            continue
        package_source = ref.get('package_source')
        package = ref.get('package')
        candidates = ref.get('package_candidates') or []
        marker = ref.get('marker')
        if not (package or candidates or package_source or marker):
            continue
        info = classify_clause_fields(
            package=package,
            package_candidates=candidates,
            package_source=package_source,
        )
        if info['scope'] != SCOPE_UNKNOWN or package_source:
            return info
    return None


def requirement_scope(
    record: Mapping[str, Any],
    *,
    prefix: str = '',
) -> dict[str, Any]:
    """Resolve package scope for a requirement or flattened matrix row.

    ``prefix='requirement_'`` reads the joined matrix columns
    (``requirement_field_key`` / ``requirement_title`` /
    ``requirement_source_refs``).  Clause rows always get one of the four
    explicit scopes; other rows keep legacy ``unrestricted`` behaviour unless
    they carry an explicit package group.
    """
    names = (
        f'{prefix}field_key' if prefix else 'field_key',
        f'{prefix}title' if prefix else 'title',
        f'{prefix}source_refs' if prefix else 'source_refs',
        f'{prefix}category' if prefix else 'category',
    )
    field_key = _pick(record, names[0], 'field_key') or ''
    title = _pick(record, names[1], 'title') or ''
    refs = _pick(record, names[2], 'source_refs')
    category = _pick(record, names[3], 'category')

    ref_scope = _source_ref_scope(refs)
    is_clause = (
        str(field_key).startswith('clause:')
        or ref_scope is not None
        or (category in {'technical', 'commercial', 'qualification', 'rejection'}
            and ('★' in str(title) or '▲' in str(title)))
    )
    if is_clause:
        if ref_scope is not None:
            return ref_scope
        if str(field_key).startswith('clause:'):
            parsed = parse_clause_field_key(field_key)
            if parsed['scope'] != SCOPE_UNKNOWN:
                return parsed
        title_scope = parse_text_scope(title)
        if title_scope['scope'] in {SCOPE_SINGLE, SCOPE_MULTI, SCOPE_GENERAL}:
            return title_scope
        return _scope(SCOPE_UNKNOWN)

    # Legacy non-clause behaviour: score:<group>:<digest> or package in title.
    raw = str(field_key or '')
    if raw.startswith('score:'):
        parts = raw.split(':', 2)
        group = re.sub(r'\s+', '', parts[1]) if len(parts) > 1 else ''
        if group and group not in {'default', 'general'}:
            # A scoring field key may use a legacy table name (``评分表1``)
            # instead of a package token; that is not a package scope and must
            # not turn into a single-scope row with an empty package set.
            package = normalize_package_token(group)
            if package:
                return _scope(SCOPE_SINGLE, [package])
        return _scope(SCOPE_UNRESTRICTED)
    title_scope = parse_text_scope(title)
    if title_scope['scope'] in {SCOPE_SINGLE, SCOPE_MULTI}:
        return title_scope
    return _scope(SCOPE_UNRESTRICTED)


def section_allows_scope(
    scope_info: Mapping[str, Any],
    section_scope: Any,
) -> bool:
    """Whether an **automatic** section suggestion is legal for the requirement.

    Unknown-scope sections are never auto-treated as public for scoped clauses
    (single/multi/general); only an explicitly general section is public.
    """
    info = coercion_scope(scope_info)
    section = coercion_scope(section_scope)
    scope = info.get('scope')
    packages = set(info.get('packages') or [])
    section_scope_name = section.get('scope')
    section_packages = set(section.get('packages') or [])
    if scope == SCOPE_UNRESTRICTED:
        return True
    if scope == SCOPE_UNKNOWN:
        return False
    if section_scope_name == SCOPE_UNKNOWN:
        return False
    if section_scope_name == SCOPE_GENERAL:
        return True
    if scope == SCOPE_GENERAL:
        return False
    if section_scope_name not in {SCOPE_SINGLE, SCOPE_MULTI} or not section_packages:
        return False
    if scope == SCOPE_SINGLE:
        # The section must cover the required package (same package or a
        # multi-package chapter that includes it).
        return bool(packages) and packages <= section_packages
    if scope == SCOPE_MULTI:
        # The section must stay inside the requirement's package set.
        return bool(packages) and section_packages <= packages
    return False


def section_conflicts_scope(
    scope_info: Mapping[str, Any],
    section_scope: Any,
) -> bool:
    """Whether an explicit/manual section link explicitly violates the scope.

    Unknown-scope sections do not raise a hard conflict (they are pending
    manual confirmation); explicit cross-package packages always conflict.
    """
    info = coercion_scope(scope_info)
    section = coercion_scope(section_scope)
    scope = info.get('scope')
    packages = set(info.get('packages') or [])
    section_scope_name = section.get('scope')
    section_packages = set(section.get('packages') or [])
    if scope == SCOPE_UNKNOWN:
        # Undetermined requirement scope stays pending; an explicit package
        # section still cannot be assumed to be its public home.
        return section_scope_name in {SCOPE_SINGLE, SCOPE_MULTI} and bool(section_packages)
    if section_scope_name == SCOPE_UNKNOWN:
        return False
    if scope == SCOPE_GENERAL:
        return section_scope_name in {SCOPE_SINGLE, SCOPE_MULTI} and bool(section_packages)
    if section_scope_name == SCOPE_GENERAL:
        return False
    if not section_packages:
        return False
    if scope == SCOPE_SINGLE:
        return not (packages <= section_packages)
    if scope == SCOPE_MULTI:
        return not (section_packages <= packages)
    if scope == SCOPE_UNRESTRICTED:
        if not packages:
            return False
        return not (packages & section_packages) and not (section_packages <= packages)
    return False


def section_scope_pending(scope_info: Mapping[str, Any], section_scope: Any) -> bool:
    """Whether a scoped clause is linked to a section whose scope is unknown."""
    info = coercion_scope(scope_info)
    section = coercion_scope(section_scope)
    if info.get('scope') not in {SCOPE_SINGLE, SCOPE_MULTI, SCOPE_GENERAL}:
        return False
    return section.get('scope') == SCOPE_UNKNOWN