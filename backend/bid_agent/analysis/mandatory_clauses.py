"""Deterministic ★／▲ mandatory-clause scanner shared by extraction and QA.

The scanner is a structural heuristic over parsed Markdown: it preserves
original source offsets, markers, package scope/range candidates, table
columns and cross-page continuation.  It is shared by the production
requirement extractor and the offline quality audit so both report the same
source-clause identity.
"""
from __future__ import annotations

import re
from typing import Any

from bid_agent.core.package_scope import (
    GENERAL_PACKAGE_CELL_RE as _GENERAL_PACKAGE_CELL_RE,
    GENERAL_SCOPE_KEYWORD_RE as _GENERAL_SCOPE_KEYWORD_RE,
    GENERAL_SCOPE_SECTION_RE as _GENERAL_SCOPE_SECTION_RE,
    PACKAGE_EXPR_SEP_RE as _PACKAGE_EXPR_SEP_RE,
    PACKAGE_MENTION as _PACKAGE_MENTION,
    PACKAGE_MENTION_RE as _PACKAGE_MENTION_RE,
    PACKAGE_NUMBER_PATTERN as _PACKAGE_NUMBER_PATTERN,
    PACKAGE_PREFIX_LEAD_RE as _PACKAGE_PREFIX_LEAD_RE,
    PACKAGE_RANGE_RE as _PACKAGE_RANGE_RE,
    PACKAGE_TRAILING_PAREN_RE as _PACKAGE_TRAILING_PAREN_RE,
    RANGE_TOO_LARGE_HINT as _RANGE_TOO_LARGE_HINT,
    expand_package_range as _expand_package_range,
    leading_package_expression as _leading_package_expression,
    normalize_package_token as _normalize_package_token,
    package_context_tuple as _package_context_tuple,
    package_tokens as _package_tokens,
    parse_package_number as _parse_package_number,
    range_package_tokens as _range_package_tokens,
)
from bid_agent.infrastructure.docx_markdown import _kept_markup_slices

_SOURCE_MARKER_RE = re.compile(r'[★▲]')
_MARKER_EXCLUDE_BEFORE_RE = re.compile(
    r'(?:标注|加|未加|带|标明|标识|其中|如|为)\s*[“"\'「]?\s*$'
)
_MARKER_EXCLUDE_AFTER_RE = re.compile(
    r'^\s*(?:[|｜]\s*)*(?:[”"\'」]|号|项|标记|标志|代表|评分项|评分办法|条款响应|'
    r'的条款|条款\s*的|如有其中)'
)
_CLAUSE_NOISE_RE = re.compile(r'[\s|｜，。；：、（）()“”"\'《》【】\[\]]+')
# A clause/heading number either ends with a delimiter (``1、`` / ``2.`` / ``3)``)
# or is a dotted multi-level number immediately followed by Chinese text
# (``1.1.31图书`` / ``1．1.1支持`` / ``2.31可自定义``).  The dotted form is only
# a candidate: decimals such as ``1.5秒`` or ``99.9个百分点`` also match the
# shape, so ``_dotted_number_is_clause_number`` rejects measurement values
# before a boundary is cut.
_DOTTED_NUMBER_LOOKAHEAD = r'\d+(?:[.．]\d+)+(?=[ \t\u3000]*[\u4e00-\u9fff★▲])'
_INLINE_CLAUSE_NUMBER = (
    r'(?:\d+(?:[.．]\d+)*(?:[、)）]|[.．](?!\d))|'
    rf'{_DOTTED_NUMBER_LOOKAHEAD})'
)
_CLAUSE_NUMBER_PREFIX_RE = re.compile(
    r'^(?:\d+(?:[.．]\d+)*(?:[、)）]|[.．](?!\d))\s*|'
    r'\d+(?:[.．]\d+){2,}(?=[\u4e00-\u9fff\s])\s*|'
    r'\d+(?:[.．]\d+)+(?=\s)\s*)'
)
_PAREN_CLAUSE_NUMBER_RE = re.compile(r'^[（(]\s*\d+\s*[)）]\s*')
# Measurement units/quantifiers that make a dotted number a technical value
# rather than a clause number (``1.5秒`` / ``99.9个百分点`` / ``2.5倍``).
# Multi-character units can also start a clause heading (``2.31像素要求…`` /
# ``2.31工作日内须…``), so they only count as units when followed by a
# boundary/measurement suffix and the surrounding syntax supports a value.
# Single-character units that begin ordinary words (``安全`` / ``安装`` /
# ``年度`` / ``元数据``) only count when followed by a boundary or measurement
# suffix (``1.5年。`` / ``5年以上``).
_MULTI_MEASUREMENT_UNIT_RE = re.compile(
    r'^[ \t\u3000]*(?:个百分点|百分点|个工作日|工作日|个月|个小时|毫秒|分钟|小时|'
    r'千瓦|千伏|毫安|毫克|毫升|毫米|厘米|公里|千米|千克|公斤|兆赫|千赫|吉赫|'
    r'赫兹|分贝|平方米|立方米|摄氏度|英寸|像素|字节|万元|亿元)'
)
_SAFE_SINGLE_MEASUREMENT_UNIT_RE = re.compile(
    r'^[ \t\u3000]*(?:秒|米|寸|倍|[%％℃])'
)
_MEASUREMENT_WORD_UNIT_RE = re.compile(
    r'^[ \t\u3000]*(?:天|年|月|日|周|瓦|伏|安|克|吨|升|度|元|万|亿)'
)
_MEASUREMENT_UNIT_FOLLOW_RE = re.compile(
    r'^(?:$|[\s，。；;、！？!?：:（）()【】\[\]“”"\'《》|｜/]|'
    r'以上|以下|以内|以外|及以上|及以下|左右|内|余|多|整|及|至|到|的|每|或|和|与|'
    r'[~～\-—]|\d)'
)
# ``内`` followed by more clause text (``2.31工作日内须…`` / ``工作日内 须…``)
# can be either a deadline suffix or the start of the next clause; this form is
# only treated as a measurement when the preceding sentence still expects a
# numeric value.  PDF parsing commonly inserts ordinary/full-width spaces or
# tabs between the deadline suffix and the following clause text.
_WEAK_MEASUREMENT_FOLLOW_RE = re.compile(
    r'^[ \t\u3000]*内(?=[ \t\u3000]*[^\s，。；;、！？!?：:（）()【】\[\]“”"\'《》|｜/])'
)
_VALUE_EXPECTING_TAIL_RE = re.compile(
    r'(?:为|约为|约|达到|达|至|到|超过|不超过|低于|不低于|小于|不小于|'
    r'大于|不大于|高于|不高于|最多|最少|至少|不少于|不多于|控制在|保持在|'
    r'(?:应当|必须|需要|应|须|需|要|可|能)(?:在|于)|'
    r'(?:应当|必须|需要|应|须|需|要|可|能)(?:配备|配置|采用|搭载|内置|'
    r'支持|具有|具备|提供|使用|选用|安装|包含|含)|'
    r'(?:配备|配置|采用|搭载|内置)|≤|≥|<|>|=)$'
)
_DOTTED_PAIR_NUMBER_RE = re.compile(r'^(\d+)[.．](\d+)$')
_PRECEDING_DOTTED_NUMBER_RE = re.compile(
    r'(?<![\d.．])(\d{1,3})[.．](\d{1,3})(?![\d.．])'
)


def _preceding_expects_value(preceding: str) -> bool:
    """Whether the text right before a number is an unfinished value slot."""
    stripped = re.sub(r'[\s。；;，,、！？!?]+$', '', preceding or '')
    if not stripped:
        return False
    return bool(_VALUE_EXPECTING_TAIL_RE.search(stripped))


def _dotted_number_follows_value_unit(after: str) -> bool:
    """Whether a dotted number is immediately followed by a value unit."""
    stripped = (after or '').lstrip(' \t\u3000')
    if not stripped:
        return False
    multi_unit = _MULTI_MEASUREMENT_UNIT_RE.match(stripped)
    if multi_unit is not None:
        rest = stripped[multi_unit.end():]
        return (
            bool(_MEASUREMENT_UNIT_FOLLOW_RE.match(rest))
            and not _WEAK_MEASUREMENT_FOLLOW_RE.match(rest)
        )
    if _SAFE_SINGLE_MEASUREMENT_UNIT_RE.match(stripped):
        return True
    word_unit = _MEASUREMENT_WORD_UNIT_RE.match(stripped)
    if word_unit is not None:
        return bool(_MEASUREMENT_UNIT_FOLLOW_RE.match(stripped[word_unit.end():]))
    return False


def _preceding_number_is_list_item(window: str, match: re.Match[str]) -> bool:
    """Whether a previous dotted number sits at an explicit list item start."""
    before = window[:match.start()]
    line_prefix = before.rsplit('\n', 1)[-1].strip(' \t\u3000*＊#-–—•>')
    if line_prefix and not line_prefix.endswith((
        '。', '；', ';', '！', '？', '!', '?', '：', ':', '、',
        '（', '(', '【', '[', '“', '”', '」', '』',
    )):
        # ``设备应在1.4小时至``: the previous number is an inline value,
        # not a numbered clause item.
        return False
    if _dotted_number_follows_value_unit(window[match.end():]):
        # ``1.4小时至`` is a measurement value, not the preceding list number.
        return False
    return True


def _preceding_continues_number(preceding: str, number: str) -> bool:
    """Whether *number* directly follows the previous dotted clause number."""
    current = _DOTTED_PAIR_NUMBER_RE.match(number or '')
    if current is None:
        return False
    window = (preceding or '')[-180:]
    previous = list(_PRECEDING_DOTTED_NUMBER_RE.finditer(window))
    if not previous:
        return False
    last_match = previous[-1]
    last_major, last_minor = last_match.groups()
    if not (
        int(current.group(1)) == int(last_major)
        and int(current.group(2)) == int(last_minor) + 1
    ):
        return False
    return _preceding_number_is_list_item(window, last_match)


def _starts_measurement_unit(
    following: str,
    preceding: str = '',
    number: str = '',
) -> bool:
    stripped = (following or '').lstrip(' \t\u3000')
    if not stripped:
        return False
    if _SAFE_SINGLE_MEASUREMENT_UNIT_RE.match(stripped):
        return True
    multi_unit = _MULTI_MEASUREMENT_UNIT_RE.match(stripped)
    if multi_unit is not None:
        rest = stripped[multi_unit.end():]
        if (
            _MEASUREMENT_UNIT_FOLLOW_RE.match(rest)
            and not _WEAK_MEASUREMENT_FOLLOW_RE.match(rest)
        ):
            return True
        # ``2.31工作日内须…`` or ``1.5英寸显示屏``: a unit followed directly by
        # clause/device text is only a value when the preceding sentence
        # explicitly waits for a value and the number does not continue a
        # dotted clause number; otherwise it starts the next numbered clause.
        if number and _preceding_continues_number(preceding, number):
            return False
        return _preceding_expects_value(preceding)
    word_unit = _MEASUREMENT_WORD_UNIT_RE.match(stripped)
    if word_unit is None:
        return False
    return bool(_MEASUREMENT_UNIT_FOLLOW_RE.match(stripped[word_unit.end():]))

_CLAUSE_TERMINAL_PUNCT = '。；;！？!?）)'
_NEXT_CLAUSE_LINE_RE = re.compile(
    r'^\s*(?:[★▲]|#{1,6}\s|[|｜]|[-*+•]\s|'
    r'[*＊]\s*\d+(?:[、)）]|[.．](?!\d))|'
    r'[（(]\s*\d+\s*[)）]|'
    r'\d+(?:[.．]\d+)*(?:[、)）]|[.．](?!\d))|'
    r'[一二三四五六七八九十百零〇]+[、.．])'
)
_NEXT_DOTTED_NUMBER_RE = re.compile(
    r'^\s*(?P<num>\d+(?:[.．]\d+)+)(?=[ \t\u3000]*[\u4e00-\u9fff★▲])'
)
_TRAILING_CLAUSE_NUMBER_RE = re.compile(
    r'(?P<num>[（(]\s*\d+\s*[)）]|\d+(?:[.．]\d+)*(?:[、)）]|[.．](?!\d))|'
    r'\d+(?:[.．]\d+)+)[ \t\u3000]*$'
)
# A same-line unmarked numbered item after a sentence terminator starts a new
# clause; sub-items like ``（1）...；（2）...`` are left inside the clause.
_INLINE_NEXT_ITEM_RE = re.compile(
    r'(?:[。！？!?][ \t\u3000]*|(?<=[）)])[ \t\u3000]*)'
    rf'(?=[*＊]?{_INLINE_CLAUSE_NUMBER})'
)
# ``*4、`` / ``＊4、`` marks the next star-numbered item even when the previous
# line/sentence has no terminal punctuation yet.
_INLINE_STAR_ITEM_RE = re.compile(
    r'[ \t\u3000]+(?=[*＊]\s*\d+(?:[、)）]|[.．](?!\d)))'
)
# A space-separated dotted clause number (``★必须提供授权书 2.31工作日内…``) is
# only split when ``_is_inline_item_start`` confirms it is not a decimal value.
_INLINE_DOTTED_ITEM_RE = re.compile(
    r'[ \t\u3000]+(?=\d+(?:[.．]\d+)+(?=[ \t\u3000]*[\u4e00-\u9fff★▲]))'
)
_TABLE_SEP_RE = re.compile(
    r'^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$'
)
_SOFT_COMMENT_RE = re.compile(
    r'<!--\s*(?:page\b|table\b|mineru_pages\b)', re.IGNORECASE
)
_ORPHAN_COMMENT_END_RE = re.compile(r'(?::\s*\d+\s*)?-->')
_FLOW_PAGE_MARKER_RE = re.compile(r'\[\[\s*(?:page|PAGE|页码)[^\]]*\]\]')
_PAGE_COMMENT_RE = re.compile(
    r'<!--\s*(?:page\s*[:=]\s*(\d+)|table\s+[^>]*?\bpage\s*=\s*(\d+))',
    re.IGNORECASE,
)


def _compact_clause(text: str) -> str:
    return _CLAUSE_NOISE_RE.sub('', text or '')


def _marker_before_text(text: str, start: int) -> str:
    line_start = text.rfind('\n', 0, start) + 1
    return re.sub(r'\s+', ' ', text[max(line_start, start - 24):start])


def _marker_is_plausible_boundary(text: str, match: re.Match[str]) -> bool:
    """Whether a marker on the current line starts another real clause."""
    start = match.start()
    line_end = text.find('\n', start)
    if line_end == -1:
        line_end = len(text)
    before = _marker_before_text(text, start)
    last = before.rstrip()[-1:]
    if last and last in '“"\'「':
        return False
    if _MARKER_EXCLUDE_BEFORE_RE.search(before):
        return False
    after_line = re.sub(r'\s+', ' ', text[start + 1:line_end])
    if _MARKER_EXCLUDE_AFTER_RE.match(after_line):
        return False
    return True


def _trim_trailing_clause_number(segment: str) -> str:
    """Drop the next clause's leading number from the previous clause tail."""
    match = _TRAILING_CLAUSE_NUMBER_RE.search(segment)
    if not match:
        return segment
    number_start = match.start('num')
    if number_start == 0 or segment[number_start - 1] in ' \t\u3000；;。!?！？\n':
        return segment[:number_start]
    return segment


def _dotted_number_is_clause_number(
    number: str,
    following: str,
    preceding: str = '',
) -> bool:
    """Distinguish ``1.1.31图书``/``2.31可自定义`` from decimals like ``1.5秒``."""
    segments = re.split(r'[.．]', number)
    if len(segments) >= 3:
        return True
    if not segments[0] or segments[0].strip('0') == '':
        return False
    return not _starts_measurement_unit(following, preceding, number)


def _is_inline_item_start(text: str, position: int) -> bool:
    """Whether *position* begins a same-line numbered item (not a decimal)."""
    tail = text[position:]
    if re.match(r'[*＊]?\d+(?:[.．]\d+)*(?:[、)）]|[.．](?!\d))', tail):
        return True
    match = re.match(
        r'[*＊]?(?P<num>\d+(?:[.．]\d+)+)(?=[ \t\u3000]*[\u4e00-\u9fff★▲])',
        tail,
    )
    if not match:
        return False
    preceding = text[max(0, position - 180):position]
    return _dotted_number_is_clause_number(
        match.group('num'), tail[match.end('num'):], preceding,
    )


def _is_next_clause_line(line: str, preceding: str = '') -> bool:
    """Whether a continuation line starts a new clause/heading/list item."""
    if _NEXT_CLAUSE_LINE_RE.match(line):
        return True
    match = _NEXT_DOTTED_NUMBER_RE.match(line)
    if not match:
        return False
    return _dotted_number_is_clause_number(
        match.group('num'), line[match.end('num'):], preceding,
    )


def _same_line_clause_boundary(text: str, body_start: int, line_end: int) -> int:
    """Find the next valid clause marker or table cell pipe on the same line."""
    boundary = line_end
    for candidate in _SOURCE_MARKER_RE.finditer(text, body_start, line_end):
        if not _marker_is_plausible_boundary(text, candidate):
            continue
        segment = text[body_start:candidate.start()]
        boundary = min(boundary, body_start + len(_trim_trailing_clause_number(segment)))
        break
    search_from = body_start
    while True:
        inline_item = _INLINE_NEXT_ITEM_RE.search(text, search_from, boundary)
        if inline_item is None:
            break
        if _is_inline_item_start(text, inline_item.end()):
            boundary = inline_item.end()
            break
        search_from = inline_item.end() + 1
    star_item = _INLINE_STAR_ITEM_RE.search(text, body_start, boundary)
    if star_item is not None:
        boundary = min(boundary, star_item.start())
    search_from = body_start
    while True:
        dotted_item = _INLINE_DOTTED_ITEM_RE.search(text, search_from, boundary)
        if dotted_item is None:
            break
        if _is_inline_item_start(text, dotted_item.end()):
            boundary = dotted_item.start()
            break
        search_from = dotted_item.end() + 1
    for index in range(body_start, boundary):
        if text[index] in '|｜' and (index == 0 or text[index - 1] != '\\'):
            boundary = index
            break
    return boundary


def _clause_is_terminated(body: str) -> bool:
    stripped = body.rstrip()
    return bool(stripped) and stripped[-1] in _CLAUSE_TERMINAL_PUNCT


def _clause_after_text(text: str, start: int) -> str:
    """Read the clause following a marker using structural boundaries.

    Same-line markers (and table cell pipes) bound the clause, including a
    numbering prefix immediately before the next marker.  PDF-wrapped
    continuation lines are joined until sentence-ending punctuation, a blank
    paragraph boundary, a new numbered/table/list item or the next marker;
    there is no fixed character cap, so distinct long clauses sharing a first
    line stay distinct and leading values such as ``120日历天`` survive.
    """
    body_start = start + 1
    line_end = text.find('\n', body_start)
    if line_end == -1:
        line_end = len(text)
    boundary = _same_line_clause_boundary(text, body_start, line_end)
    body = text[body_start:boundary]
    if boundary < line_end:
        return body
    current_line_start = text.rfind('\n', 0, start) + 1
    if text[current_line_start:start].lstrip().startswith(('|', '｜')):
        # Markdown table rows are self-contained lines.
        return body
    end = line_end
    while not _clause_is_terminated(body):
        next_start = end + 1
        if next_start >= len(text):
            break
        next_end = text.find('\n', next_start)
        if next_end == -1:
            next_end = len(text)
        next_line = text[next_start:next_end]
        if not next_line.strip():
            break
        if _is_next_clause_line(
            next_line, text[max(0, next_start - 180):next_start],
        ):
            break
        cut = _same_line_clause_boundary(text, next_start, next_end)
        if cut < next_end:
            body += text[next_start:cut]
            break
        body += next_line
        end = next_end
    return body


def _clause_key(body: str) -> str:
    key = _PAREN_CLAUSE_NUMBER_RE.sub('', body)
    key = _CLAUSE_NUMBER_PREFIX_RE.sub('', key)
    return _compact_clause(key)


def _page_at(source: str, offset: int) -> int | None:
    """Nearest parser page marker (``page:`` or ``table page=``) before *offset*."""
    page: int | None = None
    for match in _PAGE_COMMENT_RE.finditer(source, 0, max(0, offset)):
        number = match.group(1) or match.group(2)
        if number:
            page = int(number)
    return page


def _line_spans(source: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    pos = 0
    for line in source.splitlines(keepends=True):
        spans.append((pos, pos + len(line), line))
        pos += len(line)
    if pos < len(source):
        spans.append((pos, len(source), source[pos:]))
    return spans


def _parse_table_row(line_text: str, abs_start: int) -> list[dict[str, Any]]:
    """Split one Markdown table row into cells keeping source offsets."""
    raw = line_text.rstrip('\r\n')
    pipes = [
        index for index, char in enumerate(raw)
        if char in '|｜' and (index == 0 or raw[index - 1] != '\\')
    ]
    if not pipes:
        stripped = raw.strip(' \t\u3000')
        if not stripped:
            return []
        lead = len(raw) - len(raw.lstrip(' \t\u3000'))
        return [{
            'text': stripped,
            'start': abs_start + lead,
            'end': abs_start + lead + len(stripped),
        }]
    bounds: list[tuple[int, int]] = []
    if raw[:pipes[0]].strip(' \t\u3000'):
        bounds.append((0, pipes[0]))
    for left, right in zip(pipes, pipes[1:]):
        bounds.append((left + 1, right))
    if raw[pipes[-1] + 1:].strip(' \t\u3000'):
        bounds.append((pipes[-1] + 1, len(raw)))
    cells: list[dict[str, Any]] = []
    for left, right in bounds:
        segment = raw[left:right]
        stripped = segment.strip(' \t\u3000')
        lead = len(segment) - len(segment.lstrip(' \t\u3000'))
        start = abs_start + left + lead
        cells.append({
            'text': stripped,
            'start': start,
            'end': start + len(stripped),
        })
    return cells


def _table_blocks(source: str) -> list[dict[str, Any]]:
    """Return contiguous Markdown tables whose second line is a separator row."""
    lines = _line_spans(source)
    blocks: list[dict[str, Any]] = []
    index = 0
    while index < len(lines):
        line_start, _line_end, line_text = lines[index]
        if not line_text.lstrip().startswith(('|', '｜')):
            index += 1
            continue
        end_index = index
        while (
            end_index < len(lines)
            and lines[end_index][2].lstrip().startswith(('|', '｜'))
        ):
            end_index += 1
        block_lines = lines[index:end_index]
        sep_index = None
        for candidate in range(1, min(len(block_lines), 3)):
            if _TABLE_SEP_RE.match(block_lines[candidate][2].strip()):
                sep_index = candidate
                break
        if sep_index is not None and len(block_lines) >= 2:
            blocks.append({
                'start': block_lines[0][0],
                'end': block_lines[-1][1],
                'rows': [
                    {'start': span[0], 'text': span[2]} for span in block_lines
                ],
                'sep_index': sep_index,
            })
        index = end_index
    return blocks


def _remove_patterns_keep_points(
    text: str,
    origins: list[int],
    points: list[int],
    patterns: tuple[re.Pattern[str], ...],
) -> tuple[str, list[int], list[int]]:
    if not any(pattern.search(text) for pattern in patterns):
        return text, origins, points
    keep = [True] * len(text)
    for pattern in patterns:
        for match in pattern.finditer(text):
            for position in range(match.start(), match.end()):
                keep[position] = False
    prefix = [0] * (len(text) + 1)
    new_chars: list[str] = []
    new_origins: list[int] = []
    for position, char in enumerate(text):
        prefix[position] = len(new_origins)
        if keep[position]:
            new_chars.append(char)
            new_origins.append(origins[position])
    prefix[len(text)] = len(new_origins)
    return (
        ''.join(new_chars),
        new_origins,
        [prefix[min(max(point, 0), len(text))] for point in points],
    )


def _clean_flow_segment(segment: str, base: int) -> tuple[str, list[int], list[int]]:
    """Clean one non-table Markdown segment and report page-break positions."""
    if not segment:
        return '', [], []
    kept = _kept_markup_slices(segment)
    if not kept:
        return '', [], [0] if _SOFT_COMMENT_RE.search(segment) else []
    pieces: list[str] = []
    origins: list[int] = []
    soft_points: list[int] = []
    total = 0
    previous = 0
    for left, right in kept:
        if left > previous:
            gap = segment[previous:left]
            if _SOFT_COMMENT_RE.search(gap):
                soft_points.append(total)
        pieces.append(segment[left:right])
        origins.extend(range(base + left, base + right))
        total += right - left
        previous = right
    if previous < len(segment):
        gap = segment[previous:]
        if _SOFT_COMMENT_RE.search(gap):
            soft_points.append(total)
    text = ''.join(pieces)
    return _remove_patterns_keep_points(
        text,
        origins,
        soft_points,
        (_ORPHAN_COMMENT_END_RE, _FLOW_PAGE_MARKER_RE),
    )


def _collapse_soft_whitespace(
    text: str,
    origins: list[int],
    soft_points: list[int],
) -> tuple[str, list[int]]:
    """Collapse whitespace around page/table breaks to one newline.

    Page markers and page-level table blocks leave blank lines that are parser
    artifacts, not paragraph boundaries.  Collapsing each whitespace run that
    contains such a marker lets a clause cut across a page heal while true
    paragraph breaks (no soft point) still terminate continuation.
    """
    if not soft_points or not text:
        return text, origins
    whitespace = ' \t\r\n\u3000'
    length = len(text)
    spans: list[tuple[int, int]] = []
    for point in sorted(set(soft_points)):
        point = max(0, min(point, length))
        left = point
        while left > 0 and text[left - 1] in whitespace:
            left -= 1
        right = point
        while right < length and text[right] in whitespace:
            right += 1
        if spans and left <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], right))
        else:
            spans.append((left, right))
    new_chars: list[str] = []
    new_origins: list[int] = []
    previous = 0
    for left, right in spans:
        new_chars.append(text[previous:left])
        new_origins.extend(origins[previous:left])
        left_char = text[left - 1] if left > 0 else ''
        right_char = text[right] if right < length else ''
        if (
            left_char and right_char
            and left_char not in whitespace
            and right_char not in whitespace
        ):
            origin = origins[left - 1] if left > 0 else origins[min(right, length - 1)]
            new_chars.append('\n')
            new_origins.append(origin)
        previous = right
    new_chars.append(text[previous:])
    new_origins.extend(origins[previous:])
    return ''.join(new_chars), new_origins


def _build_flow_scan_text(
    source: str,
    blocks: list[dict[str, Any]],
) -> tuple[str, list[int]]:
    """Build page-healed prose text with Markdown tables removed.

    Tables are scanned separately cell-by-cell; removing them here lets a
    clause interrupted by a page-level table continue into the next page's
    prose instead of stopping on the table's pipe line.
    """
    parts: list[str] = []
    origins: list[int] = []
    soft_points: list[int] = []
    total = 0

    def append_segment(left: int, right: int) -> None:
        nonlocal total
        if right <= left:
            return
        text, mapped, points = _clean_flow_segment(source[left:right], left)
        if not text:
            return
        base_len = total
        parts.append(text)
        origins.extend(mapped)
        total += len(text)
        soft_points.extend(base_len + point for point in points)

    cursor = 0
    for block in blocks:
        append_segment(cursor, block['start'])
        window = source[
            max(0, block['start'] - 240):min(len(source), block['end'] + 240)
        ]
        if _SOFT_COMMENT_RE.search(window):
            soft_points.append(total)
        else:
            origin = min(block['start'], max(len(source) - 1, 0))
            parts.append('\n\n')
            origins.extend([origin, origin])
            total += 2
        cursor = block['end']
    append_segment(cursor, len(source))
    return _collapse_soft_whitespace(''.join(parts), origins, soft_points)


def _looks_like_column_header(cells: list[dict[str, Any]]) -> bool:
    nonempty = [cell['text'] for cell in cells if cell['text']]
    if len(nonempty) < 2:
        return False
    return max(len(text) for text in nonempty) <= 30


_STRONG_REQUIREMENT_HEADER_RE = re.compile(
    r'技术参数|技术要求|技术需求|技术规格|规格参数|参数要求|性能参数|功能要求|'
    r'性能要求|服务要求|采购需求|需求内容|规格要求|指标要求|配置要求'
)
_REQUIREMENT_HEADER_KEYWORD_RE = re.compile(
    r'技术参数|技术要求|技术需求|技术规格|规格参数|参数要求|性能参数|功能要求|'
    r'性能要求|服务要求|采购需求|需求内容|规格要求|指标要求|配置要求|'
    r'技术指标|技术说明|技术|参数|指标|规格|要求|需求|条款'
)
_METADATA_HEADER_KEYWORD_RE = re.compile(
    r'序号|编号|包号|标段|标包|标记|标志|符号|备注|数量|单位|单价|合价|预算|品牌|型号'
)
_HEADER_ANNOTATION_RE = re.compile(r'[（(【\[][^（()）【】\[\]]*[）)】\]]')
_DEFAULT_NAME_HEADERS = {'货物', '产品', '品目', '标的', '服务'}
_PACKAGE_HEADER_RE = re.compile(r'^(?:包号|包|标段|标包|分包)$')
_PLACEHOLDER_CELL_RE = re.compile(
    r'^(?:无|/|／|\\|-+|—+|–+|暂无|不涉及|无要求|无特殊要求)$'
)


def _strip_header_annotations(label: str) -> str:
    """Remove parenthetical notes such as ``技术要求（单位：ms）``."""
    text = label or ''
    previous = None
    while previous != text:
        previous = text
        text = _HEADER_ANNOTATION_RE.sub('', text)
    return text.strip()


def _header_label(text: str) -> str:
    return _compact_clause(_strip_header_annotations(_strip_html_tags(text)))


def _requirement_header_score(label: str) -> int:
    """Header priority: explicit requirement phrases beat bare name/metadata."""
    if not label:
        return 0
    label = _compact_clause(_strip_header_annotations(label))
    if label.endswith('名称') or label in _DEFAULT_NAME_HEADERS:
        return 0
    if _METADATA_HEADER_KEYWORD_RE.search(label):
        return 0
    if _STRONG_REQUIREMENT_HEADER_RE.search(label):
        return 3
    return 2 if _REQUIREMENT_HEADER_KEYWORD_RE.search(label) else 0


def _is_requirement_header(label: str) -> bool:
    return _requirement_header_score(label) > 0


def _is_metadata_header(label: str) -> bool:
    if not label or _is_requirement_header(label):
        return False
    return bool(
        _METADATA_HEADER_KEYWORD_RE.search(label)
        or '说明' in label
        or '名称' in label
        or label in _DEFAULT_NAME_HEADERS
    )


def _meaningful_requirement_cell(text: str) -> str:
    """Return *text* when it can stand as a requirement, else an empty string."""
    stripped = (text or '').strip(' \t\u3000。；;，,、')
    if not stripped or _PLACEHOLDER_CELL_RE.match(stripped):
        return ''
    if re.fullmatch(r'[\d\s.．、()（）-]+', stripped):
        return ''
    if len(_compact_clause(stripped)) < 4:
        return ''
    return text


_PROJECT_NAME_FIELD_RE = re.compile(
    r'^\s*(?:#{1,6}\s*)?(?:项目名称|招标项目名称|采购项目名称|项目全称)\s*[:：]'
)


def _document_package_context(source: str) -> tuple[str | None, list[str]]:
    """Package declared by an explicit single-package project name.

    ``项目名称：……（包2）`` names the only package of the whole document; a
    budget line mentioning several packages (``其中包1…包2…``) is ignored.
    Heading-level package annotations such as ``## 技术参数（包2）`` are scope
    changes at their own position, never document-wide defaults that could
    retroactively relabel earlier prose.
    """
    found: list[str] = []
    for line in source.splitlines()[:100]:
        stripped = line.strip()
        if not stripped or not _PROJECT_NAME_FIELD_RE.match(stripped):
            continue
        match = _PACKAGE_TRAILING_PAREN_RE.search(stripped)
        if match is None:
            continue
        for token in _package_tokens(match.group('token')):
            if token not in found:
                found.append(token)
    return _package_context_tuple(found)


def _package_heading_context(line: str) -> tuple[str | None, list[str]] | None:
    """Explicit package scope declared by a heading line.

    Supports leading/adjacent package lists and ranges (``第1包至第3包：``,
    ``第2包……：``) and heading titles with a trailing package annotation
    (``## 技术参数（包2）``).
    """
    stripped = (line or '').strip()
    if not stripped or stripped.startswith(('|', '｜')):
        return None
    heading = re.match(r'^(#{1,6})\s*', stripped)
    has_heading_mark = heading is not None
    body = stripped[heading.end():] if heading is not None else stripped
    body = re.sub(r'^[*＊]\s*', '', body).strip()
    if not body:
        return None
    end, tokens = _leading_package_expression(body)
    if tokens:
        rest = body[end:]
        rest_stripped = rest.lstrip(' \t\u3000')
        if not (
            has_heading_mark
            or rest_stripped.startswith(('：', ':'))
            or body.endswith(('：', ':'))
            or not rest.strip()
        ):
            return None
        if re.search(r'[。；;！？!?]', rest) or len(body) > 60:
            return None
        return _package_context_tuple(tokens)
    if '★' in body or '▲' in body:
        return None
    trailing = _PACKAGE_TRAILING_PAREN_RE.search(body)
    if trailing is None:
        return None
    if not has_heading_mark:
        if re.search(r'[。；;！？!?]', body) or len(body) > 60:
            return None
    tokens = _package_tokens(trailing.group('token'))
    if not tokens:
        return None
    return _package_context_tuple(tokens)


def _general_scope_heading(line: str) -> bool:
    """Whether *line* starts an explicit general/no-package section."""
    stripped = (line or '').strip()
    if not stripped or stripped.startswith(('|', '｜')):
        return False
    heading = re.match(r'^(#{1,6})\s*', stripped)
    has_heading_mark = heading is not None
    body = stripped[heading.end():] if heading is not None else stripped
    body = re.sub(r'^[*＊]\s*', '', body).strip()
    if not body or _package_tokens(body):
        return False
    if not _GENERAL_SCOPE_KEYWORD_RE.search(body):
        return False
    if (
        has_heading_mark
        or _GENERAL_SCOPE_SECTION_RE.match(stripped)
        or _GENERAL_SCOPE_SECTION_RE.match(body)
    ):
        return True
    if re.search(r'[。；;！？!?]', body):
        return False
    return len(body) <= 24


def _line_prefix_package_context(
    prefix: str,
) -> tuple[str | None, list[str]] | None:
    """Package explicitly attached to a same-line marker prefix."""
    text = (prefix or '').strip(' \t\u3000')
    if not text:
        return None
    heading = _package_heading_context(text)
    if heading is not None:
        return heading
    lead = _PACKAGE_PREFIX_LEAD_RE.match(text)
    body = text[lead.end():] if lead is not None else text
    end, tokens = _leading_package_expression(body)
    if not tokens:
        return None
    rest = body[end:].lstrip(' \t\u3000')
    if rest and rest[0] not in '：:、，,。.．-—）)】]':
        if not rest.rstrip().endswith(('：', ':')):
            return None
    return _package_context_tuple(tokens)


def _package_cell_context(text: str) -> tuple[str | None, list[str]] | None:
    """Package declared by a table package-column cell.

    ``所有包`` / ``通用`` explicitly clear an inherited section package, while
    blank or placeholder cells return ``None`` so the section package remains.
    """
    stripped = (text or '').strip()
    if not stripped:
        return None
    if _GENERAL_PACKAGE_CELL_RE.match(stripped):
        return None, []
    if _PLACEHOLDER_CELL_RE.match(stripped):
        return None
    tokens = _package_tokens(stripped)
    if tokens:
        return _package_context_tuple(tokens)
    range_match = re.fullmatch(
        r'第?\s*(\d+)\s*(?:包件|标包|标段|包)?\s*'
        r'(?:至|到|~|～|—|－|-)\s*'
        r'第?\s*(\d+)\s*(?:包件|标包|标段|包)?',
        stripped,
    )
    if range_match is not None:
        ranged = _range_package_tokens(range_match.group(1), range_match.group(2))
        if not ranged:
            # Range too large to expand: keep the clause pending for humans.
            return None, [_RANGE_TOO_LARGE_HINT]
        return _package_context_tuple(ranged)
    if re.fullmatch(r'\d+(?:\.0)?', stripped):
        return _package_context_tuple([f'第{int(float(stripped))}包'])
    if re.fullmatch(r'\d+(?:\s*[、,，/]\s*\d+)+', stripped):
        return _package_context_tuple([
            f'第{int(value)}包' for value in re.findall(r'\d+', stripped)
        ])
    return None


def _package_index(
    source: str,
) -> tuple[
    tuple[str | None, list[str]],
    list[tuple[int, str | None, list[str]]],
]:
    """Document package plus ordered section-heading package/general events."""
    initial = _document_package_context(source)
    events: list[tuple[int, str | None, list[str]]] = []
    pos = 0
    for raw_line in source.splitlines(keepends=True):
        line = raw_line.rstrip('\r\n')
        heading = _package_heading_context(line)
        if heading is not None:
            events.append((pos, heading[0], list(heading[1])))
        elif _general_scope_heading(line):
            events.append((pos, None, []))
        pos += len(raw_line)
    return initial, events


def _section_package_at(
    initial: tuple[str | None, list[str]],
    events: list[tuple[int, str | None, list[str]]],
    offset: int,
) -> tuple[str | None, list[str]]:
    package, candidates = initial
    for event_pos, event_package, event_candidates in events:
        if event_pos > offset:
            break
        package, candidates = event_package, event_candidates
    return package, list(candidates)


def _section_is_general(
    events: list[tuple[int, str | None, list[str]]],
    offset: int,
) -> bool:
    """Whether the active scope event before *offset* is a general heading."""
    active: tuple[str | None, list[str]] | None = None
    for event_pos, event_package, event_candidates in events:
        if event_pos > offset:
            break
        active = (event_package, event_candidates)
    return active is not None and active[0] is None and not active[1]


def _prose_package_context(
    source: str,
    offset: int,
    package_index: tuple[
        tuple[str | None, list[str]],
        list[tuple[int, str | None, list[str]]],
    ] | None = None,
) -> tuple[str | None, list[str], str]:
    """Package attached to a prose marker (``第1包：★…`` or section scope).

    Same-line package prefixes win; otherwise the nearest explicit package
    heading (or an explicit single-package project title) applies to the whole
    section, so clauses far below ``第2包文献管理系统升级：`` keep their package.
    Returns ``(package, candidates, source)`` where source is ``prefix`` or
    ``inherited``.
    """
    line_start = source.rfind('\n', 0, offset) + 1
    prefix_context = _line_prefix_package_context(source[line_start:offset])
    if prefix_context is not None:
        return prefix_context[0], prefix_context[1], 'prefix'
    if package_index is None:
        package_index = _package_index(source)
    package, candidates = _section_package_at(
        package_index[0], package_index[1], offset,
    )
    source = 'inherited'
    if (
        package is None
        and not candidates
        and _section_is_general(package_index[1], offset)
    ):
        source = 'general'
    return package, candidates, source




def _scan_table_clauses(
    source: str,
    blocks: list[dict[str, Any]],
    clauses: list[dict[str, Any]],
    package_index: tuple[
        tuple[str | None, list[str]],
        list[tuple[int, str | None, list[str]]],
    ] | None = None,
) -> None:
    """Scan ★／▲ markers inside Markdown table cells.

    Three structures are distinguished: marker and requirement in one cell;
    a marker alone in its column with the requirement in the header-identified
    requirement column (or a meaningful adjacent cell); and legend/symbol
    tables or product-name (货物名称) marker labels, which are not clauses.
    """
    if package_index is None:
        package_index = _package_index(source)
    initial_package, package_events = package_index
    for block in blocks:
        section_package, section_candidates = _section_package_at(
            initial_package, package_events, block['start'],
        )
        rows = block['rows']
        sep_index = block['sep_index']
        parsed_rows = [
            _parse_table_row(row['text'], row['start']) for row in rows
        ]
        header_cells = parsed_rows[0] if sep_index == 1 else []
        is_header = sep_index == 1 and _looks_like_column_header(header_cells)
        header_labels = [
            _header_label(cell['text']) for cell in header_cells
        ] if is_header else []
        is_legend = (
            any(
                label in {'标识符号', '符号', '图例', '符号说明'}
                for label in header_labels
            )
            and any(
                ('代表意思' in label or '说明' in label or '含义' in label)
                for label in header_labels
            )
        )
        name_columns = {
            index for index, label in enumerate(header_labels)
            if label.endswith('名称') or label in _DEFAULT_NAME_HEADERS
        }
        requirement_columns = [
            index for index, label in enumerate(header_labels)
            if index not in name_columns and _is_requirement_header(label)
        ]
        package_columns = [
            index for index, label in enumerate(header_labels)
            if _PACKAGE_HEADER_RE.match(label)
        ]
        if is_legend:
            continue
        for row_index, cells in enumerate(parsed_rows):
            if row_index == sep_index or (is_header and row_index == 0):
                continue
            row_package = section_package
            row_package_candidates = list(section_candidates)
            row_package_source = (
                'inherited'
                if section_package or section_candidates
                else (
                    'general'
                    if _section_is_general(package_events, block['start'])
                    else 'none'
                )
            )
            for package_column in package_columns:
                if package_column >= len(cells):
                    continue
                cell_context = _package_cell_context(
                    cells[package_column]['text']
                )
                if cell_context is not None:
                    row_package, row_package_candidates = cell_context
                    if row_package:
                        row_package_source = 'column'
                    elif row_package_candidates:
                        row_package_source = 'ambiguous'
                    else:
                        row_package_source = 'general'
                    break
            for column_index, cell in enumerate(cells):
                text = cell['text']
                if not text or not _SOURCE_MARKER_RE.search(text):
                    continue
                if column_index in name_columns:
                    # ``▲文献管理系统升级`` labels the product/item, not a clause.
                    continue
                row_context = _compact_clause(' '.join(
                    other['text'] for other_index, other in enumerate(cells)
                    if other_index != column_index
                ))
                for match in _SOURCE_MARKER_RE.finditer(text):
                    marker_index = match.start()
                    before_cell = text[:marker_index]
                    after_cell = text[marker_index + 1:]
                    before_norm = re.sub(r'\s+', ' ', before_cell[-24:])
                    last = before_norm.rstrip()[-1:]
                    if last and last in '“"\'「':
                        continue
                    if _MARKER_EXCLUDE_BEFORE_RE.search(before_norm):
                        continue
                    effective_after = after_cell.strip(
                        ' \t\u3000。；;，,、'
                    )
                    if effective_after:
                        boundary = _same_line_clause_boundary(
                            text, marker_index + 1, len(text)
                        )
                        raw_body = text[marker_index + 1:boundary]
                    elif len(_compact_clause(before_cell)) >= 4:
                        # Marker placed after the requirement inside the cell.
                        raw_body = before_cell
                    else:
                        requirement = None
                        header_options: list[tuple[int, int, str]] = []
                        for req_column in requirement_columns:
                            if req_column == column_index or req_column >= len(cells):
                                continue
                            candidate_text = _meaningful_requirement_cell(
                                cells[req_column]['text']
                            )
                            if candidate_text:
                                header_options.append((
                                    -_requirement_header_score(
                                        header_labels[req_column]
                                    ),
                                    abs(req_column - column_index),
                                    candidate_text,
                                ))
                        if header_options:
                            header_options.sort(
                                key=lambda item: (item[0], item[1])
                            )
                            requirement = header_options[0][2]
                        if requirement is None:
                            for neighbor in (column_index + 1, column_index - 1):
                                if neighbor < 0 or neighbor >= len(cells):
                                    continue
                                if neighbor in name_columns:
                                    continue
                                if (
                                    is_header
                                    and neighbor < len(header_labels)
                                    and _is_metadata_header(header_labels[neighbor])
                                ):
                                    continue
                                candidate_text = _meaningful_requirement_cell(
                                    cells[neighbor]['text']
                                )
                                if candidate_text:
                                    requirement = candidate_text
                                    break
                        if requirement is None:
                            continue
                        raw_body = requirement
                    after = re.sub(r'\s+', ' ', raw_body)
                    if _MARKER_EXCLUDE_AFTER_RE.match(after):
                        continue
                    body = re.sub(r'^[\s|｜]+', '', after).strip()
                    if len(_compact_clause(body)) < 4:
                        continue
                    key = _clause_key(body)
                    if len(key) < 4:
                        continue
                    marker_offset = cell['start'] + marker_index
                    clauses.append({
                        'text': key,
                        'raw': body,
                        'line': source.count('\n', 0, marker_offset) + 1,
                        'offset': marker_offset,
                        'marker': match.group(0),
                        'page': _page_at(source, marker_offset),
                        'kind': 'table',
                        'package': row_package,
                        'package_candidates': list(row_package_candidates),
                        'package_source': row_package_source,
                        'plain_text': _clause_key(_strip_html_tags(body)),
                        'table_start': block['start'],
                        'table_end': block['end'],
                        'row_index': row_index,
                        'column_index': column_index,
                        'row_context': row_context,
                    })


_FLOW_PRODUCT_LABEL_WINDOW = 3000


def _table_name_column_marker_labels(
    source: str,
    blocks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Collect product-name-column markers from header-identified tables."""
    labels: list[dict[str, Any]] = []
    for block in blocks:
        if block['sep_index'] != 1:
            continue
        parsed_rows = [
            _parse_table_row(row['text'], row['start']) for row in block['rows']
        ]
        if not parsed_rows or not _looks_like_column_header(parsed_rows[0]):
            continue
        header_labels = [_header_label(cell['text']) for cell in parsed_rows[0]]
        name_columns = {
            index for index, label in enumerate(header_labels)
            if label.endswith('名称') or label in _DEFAULT_NAME_HEADERS
        }
        if not name_columns:
            continue
        for row_index, cells in enumerate(parsed_rows):
            if row_index in {0, block['sep_index']}:
                continue
            for column_index in sorted(name_columns):
                if column_index >= len(cells):
                    continue
                cell_text = cells[column_index]['text']
                marker_match = _SOURCE_MARKER_RE.search(cell_text)
                if marker_match is None:
                    continue
                label = _compact_clause(cell_text[marker_match.end():])
                if not label:
                    continue
                labels.append({
                    'marker': marker_match.group(0),
                    'label': label,
                    'page': _page_at(source, block['start']),
                    'block_start': block['start'],
                })
    return labels


_FLOW_LABEL_OBLIGATION_RE = re.compile(
    r'^(?:必须|应当|不应|不得|严禁|禁止|须|需|应|要|可|能|支持|提供|具备|'
    r'具有|满足|符合|配备|配置|采用|内置|安装|兼容|达到|保证|确保|适用)'
)
_FLOW_LABEL_INTERLEAVE_RE = re.compile(
    r'^(?:[*＊]?\d+(?:[.．、)）]|[.．](?!\d))|'
    r'[（(]\s*\d+\s*[)）]|[一二三四五六七八九十]+[、.．])'
)


def _prose_marker_is_flow_product_label(
    source: str,
    offset: int,
    marker: str,
    labels: list[dict[str, Any]],
) -> bool:
    """Whether a prose marker is a column-interleaved copy of a product label.

    Page-level tables parsed as plain text can interleave the narrow product
    name column (``▲文 4. …`` / next line ``献管 …``) into the requirement
    flow while the same page also yields a Markdown table whose name cell
    carries the marker.  Such a prose marker is the product label, not a
    ★／▲ clause, so it is skipped only when the marker line shows explicit
    column-interleave evidence: a strict product-name fragment followed by a
    numbered clause item, never when the text after the token starts an
    obligation (``▲服务器 必须支持双电源热插拔。``).
    """
    if not labels or offset < 0 or offset >= len(source):
        return False
    if source[offset:offset + 1] != marker:
        return False
    line_start = source.rfind('\n', 0, offset) + 1
    if source[line_start:offset].strip(' \t\u3000'):
        return False
    token_match = re.match(
        r'([^\s]{1,6})(?=[ \t\u3000]|$)', source[offset + 1:],
    )
    if token_match is None:
        return False
    token = _compact_clause(token_match.group(1))
    if not token:
        return False
    line_end = source.find('\n', offset)
    if line_end == -1:
        line_end = len(source)
    remainder = source[
        offset + 1 + token_match.end():line_end
    ].lstrip(' \t\u3000')
    if _FLOW_LABEL_OBLIGATION_RE.match(remainder):
        return False
    if not _FLOW_LABEL_INTERLEAVE_RE.match(remainder):
        return False
    page = _page_at(source, offset)
    for label in labels:
        if label['marker'] != marker or label['page'] != page:
            continue
        distance = int(label['block_start']) - int(offset)
        if distance < 0 or distance > _FLOW_PRODUCT_LABEL_WINDOW:
            continue
        if len(token) < len(label['label']) and label['label'].startswith(token):
            return True
    return False


def source_mandatory_clauses(markdown: str) -> list[dict[str, Any]]:
    """Collect ★／▲ clause candidates with original-Markdown line/offset metadata.

    This is an audit heuristic, not a legal parser. Quoted references
    (``“★”号条款``), marker legends (``符号说明`` / ``★ 评分项``), product-name
    labels and scoring prose (``标注★的…得3分``) are skipped.  Prose and table
    cells are scanned separately: tables support both an inline marker and a
    dedicated marker column next to the requirement, while page markers and
    page-level table blocks become soft breaks so PDF-wrapped clauses heal
    across pages instead of ending at ``检查/检测`` boundaries.  Inline
    multi-level numbering such as ``1.1.31图书`` bounds the previous clause.
    Deduplication uses the full normalized clause. ``offset`` and ``line`` map
    back to the original (uncleaned) Markdown.
    """
    source = markdown or ''
    blocks = _table_blocks(source)
    text, origins = _build_flow_scan_text(source, blocks)
    flow_product_labels = _table_name_column_marker_labels(source, blocks)
    package_index = _package_index(source)
    clauses: list[dict[str, Any]] = []
    for match in _SOURCE_MARKER_RE.finditer(text):
        start = match.start()
        before = _marker_before_text(text, start)
        after_raw = _clause_after_text(text, start)
        if not after_raw.strip():
            continue
        after = re.sub(r'\s+', ' ', after_raw)
        last = before.rstrip()[-1:]
        if last and last in '“"\'「':
            continue
        if _MARKER_EXCLUDE_BEFORE_RE.search(before):
            continue
        if _MARKER_EXCLUDE_AFTER_RE.match(after):
            continue
        body = re.sub(r'^[\s|｜]+', '', after).strip()
        if len(body) < 4:
            continue
        key = _clause_key(body)
        if len(key) < 4:
            continue
        source_offset = origins[start] if start < len(origins) else start
        if _prose_marker_is_flow_product_label(
            source, source_offset, match.group(0), flow_product_labels,
        ):
            continue
        package, package_candidates, package_source = _prose_package_context(
            source, source_offset, package_index,
        )
        clauses.append({
            'text': key,
            'raw': body,
            'line': source.count('\n', 0, source_offset) + 1,
            'offset': source_offset,
            'marker': match.group(0),
            'page': _page_at(source, source_offset),
            'kind': 'prose',
            'package': package,
            'package_candidates': list(package_candidates),
            'package_source': package_source,
            'plain_text': _clause_key(_strip_html_tags(body)),
        })
    table_clauses: list[dict[str, Any]] = []
    _scan_table_clauses(source, blocks, table_clauses, package_index)
    # Pipeline order matters: collapse duplicate table parse copies first, so a
    # prose candidate consumed by the first copy still leaves the second copy
    # out of the result; then match prose against tables one-to-one using a
    # global quality order (exact text > containment, known package consistency,
    # closer source offset) so table row order cannot decide which substantive
    # requirement survives.  Markers must match exactly; a shorter prose clause
    # never replaces a fuller table clause.
    unique_tables = _dedupe_table_occurrences(table_clauses)
    clauses = _merge_prose_and_table_candidates(clauses, unique_tables)
    clauses.sort(key=lambda item: item['offset'])
    return clauses


_DUPLICATE_REGION_CHARS = 2000


def _same_source_region(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Whether two candidates refer to the same local source region."""
    left_offset = left.get('offset')
    right_offset = right.get('offset')
    if left_offset is None or right_offset is None:
        return False
    if abs(int(left_offset) - int(right_offset)) > _DUPLICATE_REGION_CHARS:
        return False
    left_page = left.get('page')
    right_page = right.get('page')
    if (
        left_page is not None
        and right_page is not None
        and left_page != right_page
    ):
        return False
    left_package = left.get('package')
    right_package = right.get('package')
    if left_package and right_package and left_package != right_package:
        return False
    return True


def _same_table_occurrence(
    candidate: dict[str, Any],
    other: dict[str, Any],
) -> bool:
    """Whether two table candidates are the same row parsed twice.

    Rows inside the same table block are always distinct occurrences (different
    packages may legitimately repeat the same requirement text).  Across table
    blocks only a nearby copy with the same marker, overlapping text and row
    context is a duplicate parse.  Different ★／▲ markers are never merged.
    """
    if candidate.get('table_start') == other.get('table_start'):
        return False
    if candidate.get('marker') != other.get('marker'):
        return False
    if not _candidate_texts_overlap(candidate['text'], other['text']):
        return False
    if candidate.get('row_context') != other.get('row_context'):
        return False
    return _same_source_region(candidate, other)


def _dedupe_table_occurrences(
    table_clauses: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Collapse duplicate table parse copies with one-to-one global matching.

    Exact-text pairs rank above containment pairs, and a row from one table
    block can pair with at most one row from another block.  A shorter row
    repeated in two copies therefore cannot swallow a longer independent row
    in the same table, nor can it be overwritten depending on row order.
    """
    count = len(table_clauses)
    if count <= 1:
        return [dict(item) for item in table_clauses]
    edges: list[tuple[int, float, int, int, int]] = []
    for left_index in range(count):
        left = table_clauses[left_index]
        for right_index in range(left_index + 1, count):
            right = table_clauses[right_index]
            if not _same_table_occurrence(left, right):
                continue
            match = _candidate_text_match(left['text'], right['text'])
            if match is None:
                continue
            priority, _, ratio = match
            distance = abs(
                int(left.get('offset') or 0) - int(right.get('offset') or 0)
            )
            edges.append((-priority, -ratio, distance, left_index, right_index))
    edges.sort()
    parent = list(range(count))
    group_tables = [
        {table_clauses[index].get('table_start')} for index in range(count)
    ]

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for _, _, _, left_index, right_index in edges:
        left_root = find(left_index)
        right_root = find(right_index)
        if left_root == right_root:
            continue
        # One-to-one across table blocks: two rows from the same block are
        # independent clauses and must never collapse into one another.
        if group_tables[left_root] & group_tables[right_root]:
            continue
        parent[right_root] = left_root
        group_tables[left_root] |= group_tables[right_root]
    groups: dict[int, list[int]] = {}
    for index in range(count):
        groups.setdefault(find(index), []).append(index)
    kept: list[dict[str, Any]] = []
    for indices in sorted(groups.values(), key=min):
        best_index = max(
            indices,
            key=lambda index: (len(table_clauses[index]['text']), -index),
        )
        representative = dict(table_clauses[best_index])
        if (
            not representative.get('package')
            and not representative.get('package_candidates')
            and representative.get('package_source') != 'general'
        ):
            for index in indices:
                package = table_clauses[index].get('package')
                if package:
                    representative['package'] = package
                    representative['package_candidates'] = list(
                        table_clauses[index].get('package_candidates')
                        or [package]
                    )
                    representative['package_source'] = table_clauses[
                        index
                    ].get('package_source')
                    break
        kept.append(representative)
    return kept


def _candidate_text_match(
    left: str,
    right: str,
) -> tuple[int, str, float] | None:
    """Rank text similarity: exact match beats containment."""
    if not left or not right:
        return None
    if left == right:
        return (2, 'exact', 1.0)
    if min(len(left), len(right)) <= 15:
        return None
    if left in right:
        return (1, 'contained', len(left) / len(right))
    if right in left:
        return (1, 'contains', len(right) / len(left))
    return None


def _package_match_rank(left: dict[str, Any], right: dict[str, Any]) -> int:
    """Known matching package beats unknown; conflicting packages never match."""
    left_package = left.get('package')
    right_package = right.get('package')
    if left_package and right_package:
        return 2 if left_package == right_package else -1
    return 1


def _is_inherited_duplicate_copy(
    left: dict[str, Any],
    right: dict[str, Any],
) -> bool:
    """Same-page duplicate parse copies whose inherited packages conflict.

    A delayed page-level table dump may appear in Markdown after a package
    heading that belongs to the following page (``第1包：`` before a page-59
    table dump).  Both packages were inherited rather than explicit row
    packages, so the duplicate copy must still collapse and the earlier
    candidate in the same page region keeps its package.
    """
    kinds = {left.get('kind'), right.get('kind')}
    if 'table' not in kinds:
        return False
    prose = left if left.get('kind') == 'prose' else right
    table = right if prose is left else left
    if table.get('package_source') != 'inherited':
        return False
    if prose.get('package_source') not in {'inherited', 'prefix'}:
        return False
    left_page = left.get('page')
    right_page = right.get('page')
    if left_page is None or right_page is None or left_page != right_page:
        return False
    left_offset = left.get('offset')
    right_offset = right.get('offset')
    if left_offset is None or right_offset is None:
        return False
    return abs(int(left_offset) - int(right_offset)) <= _DUPLICATE_REGION_CHARS


def _merge_prose_and_table_candidates(
    prose_clauses: list[dict[str, Any]],
    table_clauses: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """One-to-one prose/table merge that preserves the fuller clause text."""
    edges: list[tuple[Any, ...]] = []
    prose_candidates: list[list[tuple[int, int, float, int]]] = [
        [] for _ in prose_clauses
    ]
    for table_index, table in enumerate(table_clauses):
        for prose_index, prose in enumerate(prose_clauses):
            if table.get('marker') != prose.get('marker'):
                continue
            if _same_source_region(table, prose):
                package_rank = _package_match_rank(table, prose)
                if package_rank < 0:
                    continue
            elif _is_inherited_duplicate_copy(table, prose):
                package_rank = 2
            else:
                continue
            match = _candidate_text_match(table['text'], prose['text'])
            if match is None:
                continue
            priority, _, ratio = match
            distance = abs(
                int(table.get('offset') or 0) - int(prose.get('offset') or 0)
            )
            prose_candidates[prose_index].append(
                (priority, package_rank, ratio, table_index)
            )
            edges.append((
                -priority, -package_rank, -ratio, distance,
                table_index, prose_index,
            ))

    ambiguous_prose: set[int] = set()
    redundant_prose: set[int] = set()
    for prose_index, candidates in enumerate(prose_candidates):
        if not candidates:
            continue
        prose = prose_clauses[prose_index]
        if prose.get('package'):
            continue
        best_quality = max(
            (item[0], item[1], item[2]) for item in candidates
        )
        top_tables = [
            item for item in candidates
            if (item[0], item[1], item[2]) == best_quality
        ]
        packages = {
            table_clauses[item[3]].get('package')
            for item in top_tables
            if table_clauses[item[3]].get('package')
        }
        if len(packages) <= 1:
            continue
        # Multiple packages tie at the same match quality: offset distance
        # must not decide which package owns the prose clause.
        ambiguous_prose.add(prose_index)
        if all(
            len(table_clauses[item[3]]['text']) >= len(prose['text'])
            for item in top_tables
        ):
            # The table rows already carry the full text; drop the duplicate
            # prose copy without transferring its content to any package.
            redundant_prose.add(prose_index)
    if ambiguous_prose:
        edges = [
            edge for edge in edges if edge[5] not in ambiguous_prose
        ]
    edges.sort()
    used_prose: set[int] = set()
    used_table: set[int] = set()
    removed_prose: set[int] = set(redundant_prose)
    removed_table: set[int] = set()
    for _, _, _, _, table_index, prose_index in edges:
        if table_index in used_table or prose_index in used_prose:
            continue
        used_table.add(table_index)
        used_prose.add(prose_index)
        table = table_clauses[table_index]
        prose = prose_clauses[prose_index]
        inherited_conflict = (
            table.get('package') != prose.get('package')
            and _is_inherited_duplicate_copy(table, prose)
        )
        preferred_package: tuple[str | None, list[str], str] | None = None
        if inherited_conflict:
            earlier = (
                table
                if int(table.get('offset') or 0) <= int(prose.get('offset') or 0)
                else prose
            )
            package = earlier.get('package')
            preferred_package = (
                package,
                list(
                    earlier.get('package_candidates')
                    or ([package] if package else [])
                ),
                str(earlier.get('package_source') or 'inherited'),
            )
        if len(table['text']) > len(prose['text']):
            # The table row carries extra substantive text; keep the full
            # table clause instead of overwriting it with shorter prose.
            removed_prose.add(prose_index)
            kept = table
            if (
                not table.get('package')
                and not table.get('package_candidates')
                and table.get('package_source') != 'general'
                and prose.get('package_source') != 'general'
                and prose.get('package')
            ):
                table['package'] = prose['package']
                table['package_candidates'] = list(
                    prose.get('package_candidates') or [prose['package']]
                )
                table['package_source'] = prose.get('package_source')
        else:
            removed_table.add(table_index)
            kept = prose
            if (
                not prose.get('package')
                and not prose.get('package_candidates')
                and prose.get('package_source') != 'general'
                and table.get('package_source') != 'general'
                and table.get('package')
            ):
                prose['package'] = table['package']
                prose['package_candidates'] = list(
                    table.get('package_candidates') or [table['package']]
                )
                prose['package_source'] = table.get('package_source')
        if preferred_package is not None:
            kept['package'], kept['package_candidates'], kept['package_source'] = (
                preferred_package[0],
                preferred_package[1],
                preferred_package[2],
            )
    merged = [
        prose for index, prose in enumerate(prose_clauses)
        if index not in removed_prose
    ]
    merged.extend(
        table for index, table in enumerate(table_clauses)
        if index not in removed_table
    )
    return merged


def _candidate_texts_overlap(left: str, right: str) -> bool:
    """Whether two candidates likely describe the same source clause."""
    if not left or not right:
        return False
    if left == right:
        return True
    if min(len(left), len(right)) <= 15:
        return False
    return left in right or right in left


_HTML_TAG_RE = re.compile(
    r'<!--[\s\S]*?-->'
    r'|</?[A-Za-z][A-Za-z0-9:-]*'
    r'(?:\s+[A-Za-z_:][\w:.-]*(?:\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s"\'=<>`]+))?)*'
    r'\s*/?>'
)


def _strip_html_tags(text: str) -> str:
    """Remove explicit HTML tags/comments only; keep ``<10ms`` comparisons."""
    return _HTML_TAG_RE.sub('', text or '')
