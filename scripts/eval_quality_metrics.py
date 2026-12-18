#!/usr/bin/env python3
"""Offline quality metrics for a Bid_Agent acceptance run directory.

Reads the isolated SQLite database and exported DOCX files under ``--run-dir``
(e.g. ``.tmp-e2e/quality-20261218/round2``) and reports richer quality signals
than placeholder counts alone:

- missing labeled-fact rate (项目名称/报价/证书编号等标签后为【待补充】或空)
- mandatory ★／▲ effective response rate
- unevidenced numeric/date/certificate facts not found in requirements/assets
- duplicate paragraph ratio (length >= 20 normalized chars)
- empty/invalid section count
- dark-bid identity leak count across exported dark DOCX files
- placeholder count / density / zero-placeholder sections
- manual revision ratio against the latest LLM-generated section version

Usage:
  python scripts/eval_quality_metrics.py \\
    --run-dir .tmp-e2e/quality-20261218/round2 \\
    --bidder-name 示例科技有限公司 \\
    --json-out .tmp-e2e/quality-20261218/round2/quality-metrics.json
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from bid_agent.compliance import checks  # noqa: E402
from bid_agent.compliance.types import CheckContext  # noqa: E402
from bid_agent.infrastructure.docx_export import inspect_docx_structure  # noqa: E402
from bid_agent.infrastructure.docx_markdown import (  # noqa: E402
    _kept_markup_slices,
    clean_internal_markup_with_map,
)
from bid_agent.services import evidence_section  # noqa: E402

FACT_LABEL_RE = re.compile(
    r'(?m)^[\s>*\-•\d.、（）()]*'
    r'(项目名称|项目编号|采购编号|招标编号|投标人名称|投标总报价|投标报价|报价金额|'
    r'项目负责人|服务期限|质保期|证书编号|签发日期|有效期至)'
    r'\s*([:：])([^\n]*)'
)
NUMBER_FACT_RE = re.compile(
    r'\d+(?:\.\d+)?\s*(?:万元|元|%|％|年|个月|天|小时)'
    r'|\d{4}\s*年\s*\d{1,2}\s*月'
    r'|[A-Z]{2,}[-A-Z0-9]{4,}'
)

EFFECTIVE_RESPONSE_STATUSES = {'responded', 'waived', 'drafted'}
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
# (``1.1.31图书`` / ``1．1.1支持`` / ``2.31可自定义``); the latter needs at
# least one dotted segment so ordinary values such as ``120日历天`` stay intact.
_MULTI_LEVEL_NUMBER_LOOKAHEAD = r'\d+(?:[.．]\d+)+(?=[ \t\u3000]*[\u4e00-\u9fff★▲])'
_INLINE_CLAUSE_NUMBER = (
    r'(?:\d+(?:[.．]\d+)*(?:[、)）]|[.．](?!\d))|'
    rf'{_MULTI_LEVEL_NUMBER_LOOKAHEAD})'
)
_CLAUSE_NUMBER_PREFIX_RE = re.compile(
    r'^(?:\d+(?:[.．]\d+)*(?:[、)）]|[.．](?!\d))\s*|'
    r'\d+(?:[.．]\d+){2,}(?=[\u4e00-\u9fff\s])\s*|'
    r'\d+(?:[.．]\d+)+(?=\s)\s*)'
)
_PAREN_CLAUSE_NUMBER_RE = re.compile(r'^[（(]\s*\d+\s*[)）]\s*')

_CLAUSE_TERMINAL_PUNCT = '。；;！？!?）)'
_NEXT_CLAUSE_LINE_RE = re.compile(
    r'^\s*(?:[★▲]|#{1,6}\s|[|｜]|[-*+•]\s|'
    r'[（(]\s*\d+\s*[)）]|'
    r'\d+(?:[.．]\d+)*(?:[、)）]|[.．](?!\d))|'
    rf'{_MULTI_LEVEL_NUMBER_LOOKAHEAD}|'
    r'[一二三四五六七八九十百零〇]+[、.．])'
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


def _same_line_clause_boundary(text: str, body_start: int, line_end: int) -> int:
    """Find the next valid clause marker or table cell pipe on the same line."""
    boundary = line_end
    for candidate in _SOURCE_MARKER_RE.finditer(text, body_start, line_end):
        if not _marker_is_plausible_boundary(text, candidate):
            continue
        segment = text[body_start:candidate.start()]
        boundary = min(boundary, body_start + len(_trim_trailing_clause_number(segment)))
        break
    inline_item = _INLINE_NEXT_ITEM_RE.search(text, body_start, boundary)
    if inline_item is not None:
        boundary = inline_item.end()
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
        if _NEXT_CLAUSE_LINE_RE.match(next_line):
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


def _scan_table_clauses(
    source: str,
    blocks: list[dict[str, Any]],
    clauses: list[dict[str, Any]],
) -> None:
    """Scan ★／▲ markers inside Markdown table cells.

    Three structures are distinguished: marker and requirement in one cell;
    a marker alone in its column with the requirement in the adjacent cell;
    and legend/symbol tables or product-name (货物名称) marker labels, which
    are not clauses.
    """
    for block in blocks:
        rows = block['rows']
        sep_index = block['sep_index']
        parsed_rows = [
            _parse_table_row(row['text'], row['start']) for row in rows
        ]
        header_cells = parsed_rows[0] if sep_index == 1 else []
        is_header = sep_index == 1 and _looks_like_column_header(header_cells)
        header_labels = [
            _compact_clause(cell['text']) for cell in header_cells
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
            if label.endswith('名称') or label in {'货物', '产品', '品目', '标的', '服务'}
        }
        if is_legend:
            continue
        for row_index, cells in enumerate(parsed_rows):
            if row_index == sep_index or (is_header and row_index == 0):
                continue
            for column_index, cell in enumerate(cells):
                text = cell['text']
                if not text or not _SOURCE_MARKER_RE.search(text):
                    continue
                if column_index in name_columns:
                    # ``▲文献管理系统升级`` labels the product/item, not a clause.
                    continue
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
                        if (
                            column_index + 1 < len(cells)
                            and cells[column_index + 1]['text'].strip(
                                ' \t\u3000。；;，,、'
                            )
                        ):
                            requirement = cells[column_index + 1]['text']
                        elif column_index > 0:
                            previous_cell = cells[column_index - 1]['text']
                            if (
                                previous_cell.strip()
                                and not re.fullmatch(
                                    r'[\d\s.．、()（）-]+', previous_cell
                                )
                            ):
                                requirement = previous_cell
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
                    })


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
        clauses.append({
            'text': key,
            'raw': body,
            'line': source.count('\n', 0, source_offset) + 1,
            'offset': source_offset,
            'marker': match.group(0),
            'page': _page_at(source, source_offset),
            'kind': 'prose',
        })
    table_clauses: list[dict[str, Any]] = []
    _scan_table_clauses(source, blocks, table_clauses)
    # A PDF table is often emitted twice (flowing page text + Markdown table
    # block).  Keep the prose clause when table candidates duplicate, truncate
    # or over-extend it; genuine repeated clauses in different product rows are
    # separate occurrences and are not collapsed by global text equality.
    kept_table: list[dict[str, Any]] = []
    for candidate in table_clauses:
        table_text = candidate['text']
        if any(
            _candidate_texts_overlap(table_text, prose['text'])
            for prose in clauses
        ):
            continue
        if any(
            _candidate_texts_overlap(table_text, other['text'])
            for other in kept_table
        ):
            continue
        kept_table.append(candidate)
    clauses.extend(kept_table)
    clauses.sort(key=lambda item: item['offset'])
    return clauses


def _candidate_texts_overlap(left: str, right: str) -> bool:
    """Whether two candidates likely describe the same source clause."""
    if not left or not right:
        return False
    if left == right:
        return True
    if min(len(left), len(right)) <= 15:
        return False
    return left in right or right in left


def source_mandatory_clause_snippets(markdown: str) -> list[str]:
    """Return normalized ★／▲ clause snippets (compatibility helper)."""
    return [item['text'] for item in source_mandatory_clauses(markdown)]


def _requirement_clause_text(item: dict) -> str:
    parts = [
        str(item.get('title') or ''),
        str(item.get('normalized_value') or ''),
        str(item.get('raw_text') or ''),
    ]
    for ref in item.get('source_refs') or []:
        if isinstance(ref, dict):
            for key in ('quote', 'text', 'content'):
                if ref.get(key):
                    parts.append(str(ref[key]))
        elif isinstance(ref, str):
            parts.append(ref)
    return _compact_clause(' '.join(parts))


def _clause_match_score(snippet: str, candidate: str) -> float:
    """Score a source→extracted clause text match; 0 means no match."""
    snippet = _compact_clause(snippet)
    candidate = _compact_clause(candidate)
    if not snippet or not candidate:
        return 0.0
    if snippet == candidate:
        return 2.0
    if snippet in candidate:
        return len(snippet) / len(candidate)
    # Allow minor source-side tail differences (pagination/caption), but require
    # the extracted text to cover most of the source clause; mere count or a
    # shared subject prefix must not count as a match.
    if len(candidate) >= max(6, int(len(snippet) * 0.75)) and candidate in snippet:
        return 0.9 * len(candidate) / len(snippet)
    return 0.0


def _clause_text_matches(snippet: str, candidate: str) -> bool:
    """Whether a source clause is actually present in an extracted item text."""
    return _clause_match_score(snippet, candidate) > 0


def _strip_html_tags(text: str) -> str:
    return re.sub(r'<[^>]+>', '', text or '')


def _normalize_golden_text(text: str) -> str:
    return _compact_clause(_strip_html_tags(text))


def _golden_match_relation(golden_text: str, candidate_text: str) -> tuple[str, float] | None:
    """Classify candidate↔golden relation after HTML/whitespace normalization.

    ``exact`` means the candidate reproduces the whole annotated clause and
    nothing else; ``covered`` means the golden text is a proper substring of a
    longer candidate (tail polluted); ``truncated`` means the candidate is a
    substantial prefix/substring that lost text at the end.
    """
    if not golden_text or not candidate_text:
        return None
    if golden_text == candidate_text:
        return ('exact', 1.0)
    if golden_text in candidate_text:
        return ('covered', len(golden_text) / len(candidate_text))
    if candidate_text in golden_text and len(candidate_text) >= max(
        6, int(len(golden_text) * 0.6),
    ):
        return ('truncated', len(candidate_text) / len(golden_text))
    return None


def golden_clause_stats(
    markdown: str,
    golden: dict[str, Any],
    candidates: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Score heuristic clause extraction against an annotated golden dataset.

    - ``matched_count`` / ``recall``: golden clauses found by a candidate
      (exact, tail-polluted, or truncated with ≥60% coverage).
    - ``exact_match_count`` / ``completeness_rate``: golden clauses reproduced
      exactly after stripping HTML tags and punctuation/whitespace.
    - ``precision``: exact candidates divided by all candidates; a polluted
      candidate reduces precision even though it still counts toward recall.
    """
    if not isinstance(golden, dict) or not golden.get('clauses'):
        return None
    if candidates is None:
        candidates = source_mandatory_clauses(markdown)
    clauses = list(golden.get('clauses') or [])
    golden_norm = [
        _normalize_golden_text(str(item.get('text') or '')) for item in clauses
    ]
    candidate_norm = [
        _normalize_golden_text(str(item.get('text') or '')) for item in candidates
    ]
    pairs: list[tuple[int, int, int, float, str]] = []
    for gi, gtext in enumerate(golden_norm):
        for ci, ctext in enumerate(candidate_norm):
            relation = _golden_match_relation(gtext, ctext)
            if relation is None:
                continue
            kind, score = relation
            priority = 2 if kind == 'exact' else 1
            pairs.append((priority, gi, ci, score, kind))
    pairs.sort(key=lambda entry: (-entry[0], -entry[3], entry[1], entry[2]))
    matched_golden: dict[int, tuple[int, str]] = {}
    matched_candidate: dict[int, int] = {}
    for _, gi, ci, _, kind in pairs:
        if gi in matched_golden or ci in matched_candidate:
            continue
        matched_golden[gi] = (ci, kind)
        matched_candidate[ci] = gi
    exact_count = sum(1 for _, kind in matched_golden.values() if kind == 'exact')
    golden_total = len(clauses)
    candidate_total = len(candidates)
    matched_count = len(matched_golden)
    return {
        'dataset': golden.get('dataset') or 'clause-golden-v1',
        'golden_clause_count': golden_total,
        'candidate_count': candidate_total,
        'matched_count': matched_count,
        'exact_match_count': exact_count,
        'false_positive_count': candidate_total - matched_count,
        'false_negative_count': golden_total - matched_count,
        'precision': (
            round(exact_count / candidate_total, 4) if candidate_total else None
        ),
        'recall': round(matched_count / golden_total, 4) if golden_total else None,
        'completeness_rate': (
            round(exact_count / golden_total, 4) if golden_total else None
        ),
        'matched_items': [
            {
                'clause_id': clauses[gi].get('id'),
                'clause_no': clauses[gi].get('clause_no'),
                'package': clauses[gi].get('package'),
                'page': clauses[gi].get('page'),
                'golden_line': clauses[gi].get('source_line'),
                'relation': kind,
                'candidate_line': candidates[ci].get('line'),
                'candidate_offset': candidates[ci].get('offset'),
                'candidate_kind': candidates[ci].get('kind'),
            }
            for gi, (ci, kind) in sorted(matched_golden.items())
        ],
        'unmatched_clauses': [
            {
                'clause_id': clauses[gi].get('id'),
                'clause_no': clauses[gi].get('clause_no'),
                'source_line': clauses[gi].get('source_line'),
                'text': clauses[gi].get('text'),
            }
            for gi in range(golden_total) if gi not in matched_golden
        ],
        'false_positive_candidates': [
            {
                'line': candidates[ci].get('line'),
                'offset': candidates[ci].get('offset'),
                'kind': candidates[ci].get('kind'),
                'page': candidates[ci].get('page'),
                'text': candidates[ci].get('text'),
                'raw': candidates[ci].get('raw'),
            }
            for ci in range(candidate_total) if ci not in matched_candidate
        ],
    }


def load_golden_clauses(
    slug: str,
    golden_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Find the golden clause JSON whose ``baseline_slug`` matches ``slug``."""
    directory = golden_dir or (ROOT / 'docs' / 'samples' / 'golden')
    if not directory.is_dir():
        return None
    for path in sorted(directory.glob('*.clauses.json')):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get('baseline_slug') == slug:
            return data
    return None


def _normalize_clause_sources(
    source_snippets: list[Any],
) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    for entry in source_snippets:
        if isinstance(entry, dict):
            text = _compact_clause(str(entry.get('text') or entry.get('snippet') or ''))
            line = entry.get('line')
            offset = entry.get('offset')
        else:
            text = _compact_clause(str(entry or ''))
            line = None
            offset = None
        if text:
            sources.append({'text': text, 'line': line, 'offset': offset})
    return sources


def clause_extraction_stats(
    requirements: list[dict],
    source_snippets: list[Any],
) -> dict[str, Any]:
    """Compare concrete ★／▲ requirement items with source clauses.

    ``matched_clause_count`` and ``itemized_coverage_rate`` use a one-to-one
    bipartite mapping: a single extracted item can account for at most one
    source clause and vice versa, so substring reuse cannot fabricate 100%
    coverage. ``text_hit_count`` remains a separate looser text-presence signal.
    Source line/offset metadata is preserved so every mapping is auditable.
    """
    active = [
        item for item in requirements
        if item.get('review_status') not in {'rejected', 'conflict'}
    ]
    extracted_items = [item for item in active if checks._is_mandatory_marker_item(item)]
    extracted_texts = [_requirement_clause_text(item) for item in extracted_items]
    corpus = '\x00'.join(_requirement_clause_text(item) for item in active)
    sources = _normalize_clause_sources(source_snippets)
    source_total = len(sources)

    adjacency: list[list[int]] = []
    for candidate in extracted_texts:
        scored = []
        for source_index, source in enumerate(sources):
            score = _clause_match_score(source['text'], candidate)
            if score > 0:
                scored.append((score, len(source['text']), source_index))
        if scored:
            # Only the strongest source match(es) may claim this extracted
            # item. A shorter clause that is merely a prefix/substring of a
            # longer matched clause must not be covered by the same result.
            best_score = max(score for score, _, _ in scored)
            scored = [entry for entry in scored if entry[0] == best_score]
        scored.sort(reverse=True)
        adjacency.append([source_index for _, _, source_index in scored])

    matched_source: dict[int, int] = {}
    matched_item: dict[int, int] = {}

    def assign(item_index: int, visited: set[int]) -> bool:
        for source_index in adjacency[item_index]:
            if source_index in visited:
                continue
            visited.add(source_index)
            other = matched_source.get(source_index)
            if other is None or assign(other, visited):
                matched_source[source_index] = item_index
                matched_item[item_index] = source_index
                return True
        return False

    for item_index in range(len(extracted_items)):
        assign(item_index, set())

    text_hit_flags = []
    for source in sources:
        probe = source['text']
        needle = probe[:16] if len(probe) >= 16 else probe
        text_hit_flags.append(bool(needle) and needle in corpus)
    matched_count = len(matched_source)
    text_hits = sum(text_hit_flags)
    return {
        'source_clause_total': source_total,
        'extracted_clause_items': len(extracted_items),
        'matched_clause_count': matched_count,
        'itemized_coverage_rate': (
            round(matched_count / source_total, 4) if source_total else None
        ),
        'text_hit_count': text_hits,
        'text_coverage_rate': round(text_hits / source_total, 4) if source_total else None,
        'source_clauses': [
            {
                'index': source_index,
                'line': source['line'],
                'offset': source['offset'],
                'text': source['text'],
                'text_hit': text_hit_flags[source_index],
                'matched_item_id': (
                    extracted_items[matched_source[source_index]].get('id')
                    if source_index in matched_source else None
                ),
            }
            for source_index, source in enumerate(sources)
        ],
        'extracted_items': [
            {
                'id': item.get('id'),
                'title': item.get('title'),
                'matched_to_source': item_index in matched_item,
                'matched_source_index': matched_item.get(item_index),
                'matched_source_line': (
                    sources[matched_item[item_index]]['line']
                    if item_index in matched_item else None
                ),
            }
            for item_index, item in enumerate(extracted_items)
        ],
    }


def mandatory_clause_stats(
    requirements: list[dict],
    responses_by_req: dict[str, dict[str, Any]],
    star_missing_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Per-clause mandatory response stats; zero denominator is not 100%."""
    clauses = [
        item for item in requirements
        if item.get('review_status') not in {'rejected', 'conflict'}
        and checks._is_mandatory_marker_item(item)
    ]
    star_missing_ids = star_missing_ids or set()
    items: list[dict[str, Any]] = []
    missing = 0
    for item in clauses:
        item_id = str(item.get('id') or '')
        row = responses_by_req.get(item_id) or {}
        status = str(row.get('response_status') or 'uncovered')
        text_missing = item_id in star_missing_ids
        responded = status in EFFECTIVE_RESPONSE_STATUSES and not text_missing
        if not responded:
            missing += 1
        items.append({
            'id': item_id,
            'title': item.get('title') or '',
            'response_status': status,
            'text_check_missing': text_missing,
            'responded': responded,
        })
    total = len(clauses)
    if total:
        rate = round((total - missing) / total, 4)
        state = 'evaluated'
        display = f'{total - missing}/{total}（{rate:.0%}）'
    else:
        rate = None
        state = 'not_detected'
        display = '未检出／无法评估'
    return {
        'total': total,
        'responded': total - missing,
        'missing': missing,
        'rate': rate,
        'status': state,
        'display': display,
        'items': items,
    }


def _response_missing_materials(row: dict[str, Any]) -> bool:
    value = row.get('missing_materials_json')
    if isinstance(value, list):
        return bool(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return True
        return bool(parsed)
    return False


def scoring_rule_stats(
    requirements: list[dict],
    responses_by_req: dict[str, dict[str, Any]],
    sections_by_id: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Scoring criteria are tracked separately from concrete mandatory clauses.

    Draft coverage (having a generated draft/response), formal response
    (``responded``), waiver and body/material completeness are reported
    separately; a ``drafted`` row is never presented as a formal response.
    ``content_material_complete`` only means an effective response is linked to
    a section with substantive body, no ``【待补充】`` and no missing materials;
    it is NOT evidence sufficiency (per-rule evidence citations/sources are not
    persisted yet).
    """
    rules = [
        item for item in requirements
        if item.get('category') == 'scoring'
        and item.get('review_status') not in {'rejected', 'conflict'}
    ]
    status_counts: dict[str, int] = {}
    draft_covered = 0
    formal_responded = 0
    waived = 0
    content_material_complete = 0
    for item in rules:
        row = responses_by_req.get(str(item.get('id') or '')) or {}
        status = str(row.get('response_status') or 'uncovered')
        status_counts[status] = status_counts.get(status, 0) + 1
        if status in EFFECTIVE_RESPONSE_STATUSES:
            draft_covered += 1
        if status == 'responded':
            formal_responded += 1
        elif status == 'waived':
            waived += 1
        if sections_by_id is not None:
            section = sections_by_id.get(str(row.get('section_id') or '')) or {}
            body = str(section.get('body_markdown') or '')
            if (
                section
                and status in EFFECTIVE_RESPONSE_STATUSES
                and evidence_section._has_effective_content(body)
                and '【待补充】' not in body
                and not _response_missing_materials(row)
            ):
                content_material_complete += 1
    total = len(rules)
    draft_rate = round(draft_covered / total, 4) if total else None
    formal_rate = round(formal_responded / total, 4) if total else None
    waived_rate = round(waived / total, 4) if total else None
    completeness_rate = (
        round(content_material_complete / total, 4)
        if total and sections_by_id is not None else None
    )
    return {
        'total': total,
        'drafted': status_counts.get('drafted', 0),
        'draft_covered': draft_covered,
        'draft_coverage_rate': draft_rate,
        'formal_responded': formal_responded,
        'formal_response_rate': formal_rate,
        'waived': waived,
        'waived_rate': waived_rate,
        'content_material_complete': (
            content_material_complete if sections_by_id is not None else None
        ),
        'content_material_completeness_rate': completeness_rate,
        'response_status_counts': status_counts,
        'note': (
            '评分规则单独统计，不计入强制条款响应率；草稿覆盖包含 drafted/responded/waived，'
            '正式响应仅统计 responded，正文及材料完整要求响应已进入草稿／响应／豁免状态、'
            '关联章节有实质正文、无【待补充】且无缺失材料；该指标不等同证据充分，'
            '逐条证据引用与来源关联检查尚未接入'
        ),
    }


def _parsed_source_markdown(conn: sqlite3.Connection, document_version_id: str | None) -> str:
    if not document_version_id or not _table_exists(conn, 'parsed_documents'):
        return ''
    rows = conn.execute(
        'SELECT result_json FROM parsed_documents WHERE document_version_id=?',
        (document_version_id,),
    ).fetchall()
    if not rows or not rows[-1]['result_json']:
        return ''
    try:
        parsed = json.loads(rows[-1]['result_json'])
    except ValueError:
        return ''
    markdown = str(parsed.get('markdown') or '')
    if not markdown:
        markdown = '\n'.join(
            str(section.get('content') or '')
            for section in (parsed.get('sections') or [])
        )
    return markdown


def labeled_fact_stats(bodies: list[str]) -> dict[str, Any]:
    total = 0
    missing = 0
    for body in bodies:
        for match in FACT_LABEL_RE.finditer(body or ''):
            total += 1
            value = (match.group(3) or '').strip()
            if not value or value.startswith('【待补充】') or '【待补充】' in value[:24]:
                missing += 1
    return {
        'total': total,
        'missing': missing,
        'rate': round(missing / total, 4) if total else 0.0,
    }


def duplicate_paragraph_stats(bodies: list[str]) -> dict[str, Any]:
    paragraphs: list[str] = []
    for body in bodies:
        for raw_line in (body or '').splitlines():
            normalized = re.sub(r'[\s*_`~#>|\-]+', '', raw_line)
            if len(normalized) >= 20:
                paragraphs.append(normalized)
    seen: set[str] = set()
    duplicates = 0
    for paragraph in paragraphs:
        if paragraph in seen:
            duplicates += 1
        else:
            seen.add(paragraph)
    return {
        'paragraphs': len(paragraphs),
        'duplicates': duplicates,
        'ratio': round(duplicates / len(paragraphs), 4) if paragraphs else 0.0,
    }


def unevidenced_fact_stats(bodies: list[str], corpus: str) -> dict[str, Any]:
    corpus_compact = re.sub(r'\s+', '', corpus or '')
    tokens: list[str] = []
    for body in bodies:
        for match in NUMBER_FACT_RE.finditer(body or ''):
            tokens.append(re.sub(r'\s+', '', match.group(0)))
    unevidenced = [token for token in tokens if token not in corpus_compact]
    return {
        'total_fact_tokens': len(tokens),
        'unevidenced': len(unevidenced),
        'samples': sorted(set(unevidenced))[:10],
    }


def manual_revision_ratio(
    sections: list[dict[str, Any]],
    versions_by_section: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    weighted_diff = 0.0
    weighted_chars = 0
    covered = 0
    for section in sections:
        versions = versions_by_section.get(section['id']) or []
        generated = [
            item for item in versions if item.get('change_source') == 'llm_generate'
        ]
        if not generated:
            continue
        baseline = max(generated, key=lambda item: item.get('version') or 0)
        baseline_body = re.sub(r'\s+', '', baseline.get('body_markdown') or '')
        final_body = re.sub(r'\s+', '', section.get('body_markdown') or '')
        if not final_body:
            continue
        covered += 1
        ratio = 1.0 - difflib.SequenceMatcher(None, baseline_body, final_body).ratio()
        weighted_diff += ratio * len(final_body)
        weighted_chars += len(final_body)
    return {
        'sections_with_generation_baseline': covered,
        'ratio': round(weighted_diff / weighted_chars, 4) if weighted_chars else 0.0,
    }


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,),
    ).fetchone()
    return row is not None


def evaluate_sample(
    sample_dir: Path,
    db_path: Path,
    *,
    bidder_name: str | None = None,
    identity_terms: list[str] | None = None,
    golden_dir: Path | None = None,
) -> dict[str, Any]:
    result = json.loads((sample_dir / 'result.json').read_text(encoding='utf-8'))
    project_id = result['project_id']
    bid_version_id = result['bid_version_id']
    conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    try:
        section_rows = [
            dict(row) for row in conn.execute(
                'SELECT id, section_key, title, body_markdown FROM bid_sections '
                'WHERE bid_version_id=? ORDER BY sort_order',
                (bid_version_id,),
            )
        ]
        requirement_rows = [
            dict(row) for row in conn.execute(
                'SELECT id, category, title, raw_text, normalized_value, review_status, '
                'source_refs_json FROM requirement_items WHERE project_id=?',
                (project_id,),
            )
        ]
        asset_rows = [
            dict(row) for row in conn.execute(
                'SELECT subject_name, certificate_no, title FROM enterprise_assets',
            )
        ]
        versions_by_section: dict[str, list[dict[str, Any]]] = {}
        if _table_exists(conn, 'bid_section_versions'):
            for row in conn.execute(
                'SELECT section_id, version, body_markdown, change_source '
                'FROM bid_section_versions ORDER BY version',
            ):
                versions_by_section.setdefault(row['section_id'], []).append(dict(row))
        responses_by_req: dict[str, dict[str, Any]] = {}
        if _table_exists(conn, 'requirement_responses'):
            for row in conn.execute(
                'SELECT requirement_item_id, response_status, section_id, '
                'missing_materials_json FROM requirement_responses '
                'WHERE bid_version_id=?',
                (bid_version_id,),
            ):
                responses_by_req[str(row['requirement_item_id'])] = dict(row)
        source_markdown = _parsed_source_markdown(
            conn, result.get('document_version_id'),
        )
    finally:
        conn.close()

    bodies = [row.get('body_markdown') or '' for row in section_rows]
    total_chars = sum(len(body) for body in bodies)
    placeholder_total = sum(body.count('【待补充】') for body in bodies)
    zero_placeholder_sections = sum(1 for body in bodies if '【待补充】' not in body)
    empty_sections = sum(
        1 for body in bodies if not evidence_section._has_effective_content(body)
    )

    requirements = []
    for row in requirement_rows:
        refs = row.pop('source_refs_json', None)
        if refs:
            try:
                row['source_refs'] = json.loads(refs)
            except ValueError:
                row['source_refs'] = []
        requirements.append(row)
    ctx = CheckContext(
        project_id=project_id,
        requirements=requirements,
        bid_sections=section_rows,
    )
    mandatory_findings = checks.mandatory_star_check(ctx)
    star_missing_ids = {
        str(finding.requirement_item_id)
        for finding in mandatory_findings
        if getattr(finding, 'requirement_item_id', None)
    }
    mandatory_response = mandatory_clause_stats(
        requirements, responses_by_req, star_missing_ids,
    )
    source_clauses = source_mandatory_clauses(source_markdown)
    clause_extraction = clause_extraction_stats(
        requirements, source_clauses,
    )
    slug = result.get('slug') or sample_dir.name
    golden_doc = load_golden_clauses(slug, golden_dir)
    golden_clauses = (
        golden_clause_stats(source_markdown, golden_doc, source_clauses)
        if golden_doc is not None else None
    )
    sections_by_id = {str(row.get('id')): row for row in section_rows}
    scoring_rules = scoring_rule_stats(requirements, responses_by_req, sections_by_id)

    corpus_parts = []
    for item in requirements:
        corpus_parts.extend([
            item.get('title') or '',
            item.get('raw_text') or '',
            item.get('normalized_value') or '',
        ])
    for asset in asset_rows:
        corpus_parts.extend([
            asset.get('subject_name') or '',
            asset.get('certificate_no') or '',
            asset.get('title') or '',
        ])

    terms: list[str] = []
    for value in [bidder_name, *(identity_terms or [])]:
        text = str(value or '').strip()
        if len(text) >= 2 and text not in terms:
            terms.append(text)
    for asset in asset_rows:
        for field in ('subject_name', 'certificate_no'):
            text = str(asset.get(field) or '').strip()
            if len(text) >= 2 and text not in terms:
                terms.append(text)

    export_metrics: dict[str, dict[str, Any]] = {}
    dark_leaks = 0
    for docx_path in sorted(sample_dir.glob('export-*.docx')):
        template_id = docx_path.stem[len('export-'):]
        structure = inspect_docx_structure(
            docx_path.read_bytes(),
            forbidden_terms=terms if 'dark' in template_id else [],
        )
        export_metrics[template_id] = {
            'word_placeholders': structure['placeholder_count'],
            'identity_terms_checked': structure['identity_terms_checked'],
            'identity_leak_count': structure['identity_leak_count'],
            'identity_leaks': structure['identity_leaks'],
        }
        if 'dark' in template_id:
            dark_leaks += structure['identity_leak_count']

    matrix_missing = (
        (result.get('matrix_after_generation') or {}).get('missing_materials') or []
    )
    return {
        'slug': slug,
        'project_id': project_id,
        'sections': len(section_rows),
        'body_chars': total_chars,
        'placeholders': placeholder_total,
        'placeholder_density_per_kchar': (
            round(placeholder_total / total_chars * 1000, 2) if total_chars else 0.0
        ),
        'zero_placeholder_sections': zero_placeholder_sections,
        'empty_or_invalid_sections': empty_sections,
        'missing_labeled_fact_rate': labeled_fact_stats(bodies),
        'mandatory_clause_response': mandatory_response,
        'mandatory_clause_extraction': clause_extraction,
        'golden_clause_extraction': golden_clauses,
        'scoring_rules': scoring_rules,
        'star_check_findings': len(mandatory_findings),
        'unevidenced_facts': unevidenced_fact_stats(bodies, '\n'.join(corpus_parts)),
        'duplicate_paragraphs': duplicate_paragraph_stats(bodies),
        'dark_identity_leak_count': dark_leaks,
        'manual_revision_ratio': manual_revision_ratio(section_rows, versions_by_section),
        'missing_materials_count': len(matrix_missing),
        'review_initial_count': (result.get('review_initial') or {}).get('finding_count'),
        'exports': export_metrics,
    }


def aggregate(samples: list[dict[str, Any]]) -> dict[str, Any]:
    total_chars = sum(item['body_chars'] for item in samples)
    placeholders = sum(item['placeholders'] for item in samples)
    fact_total = sum(item['missing_labeled_fact_rate']['total'] for item in samples)
    fact_missing = sum(item['missing_labeled_fact_rate']['missing'] for item in samples)
    dup_total = sum(item['duplicate_paragraphs']['paragraphs'] for item in samples)
    dup_count = sum(item['duplicate_paragraphs']['duplicates'] for item in samples)
    mandatory_total = sum(
        item['mandatory_clause_response']['total'] for item in samples
    )
    mandatory_responded = sum(
        item['mandatory_clause_response']['responded'] for item in samples
    )
    mandatory_missing = sum(
        item['mandatory_clause_response']['missing'] for item in samples
    )
    source_clause_total = sum(
        item['mandatory_clause_extraction']['source_clause_total'] for item in samples
    )
    extracted_clause_items = sum(
        item['mandatory_clause_extraction']['extracted_clause_items'] for item in samples
    )
    matched_clause_items = sum(
        item['mandatory_clause_extraction'].get('matched_clause_count', 0)
        for item in samples
    )
    text_clause_hits = sum(
        item['mandatory_clause_extraction']['text_hit_count'] for item in samples
    )
    scoring_total = sum(item['scoring_rules']['total'] for item in samples)
    scoring_draft_covered = sum(item['scoring_rules']['draft_covered'] for item in samples)
    scoring_formal_responded = sum(
        item['scoring_rules']['formal_responded'] for item in samples
    )
    scoring_waived = sum(item['scoring_rules']['waived'] for item in samples)
    scoring_completeness_values = [
        item['scoring_rules'].get('content_material_complete') for item in samples
    ]
    scoring_content_material_total = (
        sum(value for value in scoring_completeness_values if value is not None)
        if all(value is not None for value in scoring_completeness_values)
        else None
    )
    if mandatory_total:
        mandatory_rate = round((mandatory_total - mandatory_missing) / mandatory_total, 4)
        mandatory_display = f'{mandatory_total - mandatory_missing}/{mandatory_total}（{mandatory_rate:.0%}）'
        mandatory_status = 'evaluated'
    else:
        mandatory_rate = None
        mandatory_display = '未检出／无法评估'
        mandatory_status = 'not_detected'
    golden_samples = [
        item['golden_clause_extraction'] for item in samples
        if item.get('golden_clause_extraction')
    ]
    golden_summary = None
    if golden_samples:
        golden_total = sum(g['golden_clause_count'] for g in golden_samples)
        golden_candidates = sum(g['candidate_count'] for g in golden_samples)
        golden_matched = sum(g['matched_count'] for g in golden_samples)
        golden_exact = sum(g['exact_match_count'] for g in golden_samples)
        golden_summary = {
            'samples': len(golden_samples),
            'golden_clause_count': golden_total,
            'candidate_count': golden_candidates,
            'matched_count': golden_matched,
            'exact_match_count': golden_exact,
            'false_positive_count': golden_candidates - golden_matched,
            'false_negative_count': golden_total - golden_matched,
            'precision': (
                round(golden_exact / golden_candidates, 4)
                if golden_candidates else None
            ),
            'recall': (
                round(golden_matched / golden_total, 4) if golden_total else None
            ),
            'completeness_rate': (
                round(golden_exact / golden_total, 4) if golden_total else None
            ),
        }
    return {
        'samples': len(samples),
        'sections': sum(item['sections'] for item in samples),
        'body_chars': total_chars,
        'placeholders': placeholders,
        'placeholder_density_per_kchar': (
            round(placeholders / total_chars * 1000, 2) if total_chars else 0.0
        ),
        'empty_or_invalid_sections': sum(
            item['empty_or_invalid_sections'] for item in samples
        ),
        'missing_labeled_fact_rate': round(fact_missing / fact_total, 4) if fact_total else 0.0,
        'mandatory_clause_response': {
            'total': mandatory_total,
            'responded': mandatory_responded,
            'missing': mandatory_missing,
            'rate': mandatory_rate,
            'status': mandatory_status,
            'display': mandatory_display,
        },
        'mandatory_clause_extraction': {
            'source_clause_total': source_clause_total,
            'extracted_clause_items': extracted_clause_items,
            'matched_clause_count': matched_clause_items,
            'itemized_coverage_rate': (
                round(matched_clause_items / source_clause_total, 4)
                if source_clause_total else None
            ),
            'text_hit_count': text_clause_hits,
            'text_coverage_rate': (
                round(text_clause_hits / source_clause_total, 4)
                if source_clause_total else None
            ),
        },
        'golden_clause_extraction': golden_summary,
        'scoring_rules': {
            'total': scoring_total,
            'drafted': sum(item['scoring_rules'].get('drafted', 0) for item in samples),
            'draft_covered': scoring_draft_covered,
            'draft_coverage_rate': (
                round(scoring_draft_covered / scoring_total, 4) if scoring_total else None
            ),
            'formal_responded': scoring_formal_responded,
            'formal_response_rate': (
                round(scoring_formal_responded / scoring_total, 4) if scoring_total else None
            ),
            'waived': scoring_waived,
            'waived_rate': (
                round(scoring_waived / scoring_total, 4) if scoring_total else None
            ),
            'content_material_complete': scoring_content_material_total,
            'content_material_completeness_rate': (
                round(scoring_content_material_total / scoring_total, 4)
                if scoring_total and scoring_content_material_total is not None else None
            ),
        },
        'unevidenced_facts': sum(
            item['unevidenced_facts']['unevidenced'] for item in samples
        ),
        'duplicate_paragraph_ratio': round(dup_count / dup_total, 4) if dup_total else 0.0,
        'dark_identity_leak_count': sum(
            item['dark_identity_leak_count'] for item in samples
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', required=True, help='质量验收运行目录（包含 samples/ 与 storage/）')
    parser.add_argument('--bidder-name', default='', help='暗标身份词中的投标人名称（可选）')
    parser.add_argument('--json-out', default='', help='可选：写入完整 JSON 结果')
    parser.add_argument(
        '--golden-dir', default='',
        help='可选：条款黄金标注目录（默认 docs/samples/golden）',
    )
    args = parser.parse_args(argv)
    golden_dir = Path(args.golden_dir).expanduser().resolve() if args.golden_dir else None

    run_dir = Path(args.run_dir).expanduser().resolve()
    db_path = run_dir / 'storage' / 'data' / 'bid_agent.db'
    if not db_path.exists():
        print(f'database not found: {db_path}', file=sys.stderr)
        return 2
    samples_dir = run_dir / 'samples'
    if not samples_dir.is_dir():
        print(f'samples directory not found: {samples_dir}', file=sys.stderr)
        return 2
    samples = []
    for sample_dir in sorted(path for path in samples_dir.iterdir() if path.is_dir()):
        if not (sample_dir / 'result.json').exists():
            continue
        samples.append(
            evaluate_sample(
                sample_dir, db_path, bidder_name=args.bidder_name,
                golden_dir=golden_dir,
            ),
        )
    if not samples:
        print(f'no samples under {samples_dir}', file=sys.stderr)
        return 2
    payload = {'run_dir': str(run_dir), 'samples': samples, 'aggregate': aggregate(samples)}
    for item in samples:
        mandatory = item['mandatory_clause_response']
        extraction = item['mandatory_clause_extraction']
        rules = item['scoring_rules']
        completeness_display = (
            f"{rules['content_material_complete']}/{rules['total']}"
            if rules.get('content_material_complete') is not None else '无法评估'
        )
        golden = item.get('golden_clause_extraction')
        if golden:
            golden_display = (
                f"{golden['exact_match_count']}exact/{golden['matched_count']}match/"
                f"{golden['golden_clause_count']}total "
                f"(P={golden['precision']}, R={golden['recall']}, "
                f"C={golden['completeness_rate']})"
            )
        else:
            golden_display = 'n/a'
        print(
            f"{item['slug']}: placeholders={item['placeholders']} "
            f"density={item['placeholder_density_per_kchar']}/k "
            f"empty={item['empty_or_invalid_sections']} "
            f"fact_missing={item['missing_labeled_fact_rate']['missing']}/"
            f"{item['missing_labeled_fact_rate']['total']} "
            f"mandatory_clause={mandatory['display']} "
            f"clause_extract={extraction['extracted_clause_items']}/"
            f"{extraction['source_clause_total']} "
            f"(matched={extraction.get('matched_clause_count', 0)}, "
            f"text_hit={extraction['text_hit_count']}) "
            f"golden={golden_display} "
            f"scoring_rules draft={rules['draft_covered']}/{rules['total']} "
            f"formal={rules['formal_responded']}/{rules['total']} "
            f"waived={rules['waived']}/{rules['total']} "
            f"content_material={completeness_display} "
            f"unevidenced={item['unevidenced_facts']['unevidenced']} "
            f"dup_ratio={item['duplicate_paragraphs']['ratio']} "
            f"dark_leaks={item['dark_identity_leak_count']} "
            f"manual_revision={item['manual_revision_ratio']['ratio']}"
        )
    print('aggregate:', json.dumps(payload['aggregate'], ensure_ascii=False))
    if args.json_out:
        out_path = Path(args.json_out).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8',
        )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())