"""Markdown to Word rendering for bid section bodies.

Section bodies are authored/stored as Markdown (headings, emphasis, lists,
tables).  Writing raw lines into Word left visible ``##`` / ``**`` markers,
HTML comments and page-marker debris in formal deliverables.  This module is a
small deterministic renderer that maps Markdown structure to native Word
paragraphs/tables and never emits raw markup syntax.
"""
from __future__ import annotations

import re

from docx.shared import Pt
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

# Complete HTML comments and known truncated parser markers share one scanner:
# a complete comment is removed as a whole, while an unclosed known marker only
# loses its marker token so following prose is preserved.
_TRUNCATED_INTERNAL_COMMENT_RE = re.compile(
    r'<!--[ \t]*(?:'
    r'page[ \t]*[:=][ \t]*(?:\d+|unknown)'
    r'|mineru_pages[ \t]*:[ \t]*[^\s<>]+'
    r'|table\b(?:[ \t]+page[ \t]*=[ \t]*\d+)?(?:[ \t]+bbox[ \t]*=[ \t]*[-0-9.,]+)?'
    r')',
    re.IGNORECASE,
)
_ORPHAN_COMMENT_END_RE = re.compile(r'(?::\s*\d+\s*)?-->')
# An orphan page-end fragment is only recognised as a standalone line (e.g.
# ``<!-- page:81\n正文\n:20-->``).  Prose ending in ``:123`` before ``-->`` on
# the same line belongs to a complete comment and must not be preserved.
_ORPHAN_PAGE_TAIL_RE = re.compile(r'\n[ \t]*:[ \t]*\d+[ \t]*$')
_PAGE_MARKER_RE = re.compile(r'\[\[\s*(?:page|PAGE|页码)[^\]]*\]\]')
_INTERNAL_RESIDUE_RE = re.compile(r'<!--|-->|\[\[\s*(?:page|PAGE|页码)[^\]]*\]\]')
_INLINE_RE = re.compile(
    r'(\*\*(?P<bold>.+?)\*\*|__(?P<bold2>.+?)__|`(?P<code>[^`]+)`|\*(?P<italic>[^*\n]+?)\*)',
    re.S,
)
_LINK_RE = re.compile(r'\[([^\]]+)\]\([^)]+\)')
_HEADING_RE = re.compile(r'^(#{1,6})\s*(.+?)\s*#*\s*$')
_BULLET_RE = re.compile(r'^(\s*)[-*+•]\s+(.*)$')
_ORDERED_RE = re.compile(r'^(\s*)(\d+)[.)]\s+(.*)$')
_HR_RE = re.compile(r'^\s*([-*_])(\s*\1){2,}\s*$')
_SEP_RE = re.compile(r'^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$')


def _is_truncated_marker_span(value: str, match: re.Match[str], close: int) -> bool:
    """Whether the ``-->`` at *close* is a later orphan end, not this comment's.

    Only a standalone ``:page`` line after the marker qualifies.  A normal
    comment whose prose happens to end with ``:123`` (for example
    ``<!--page:20 内部备注:123-->``) is a complete comment and is removed whole.
    """
    between = value[match.end():close]
    if '\n' not in between:
        return False
    return bool(_ORPHAN_PAGE_TAIL_RE.search(between))


def find_truncated_internal_markers(text: str | None) -> list[str]:
    """Return known parser markers whose closing ``-->`` was truncated away."""
    value = text or ''
    markers: list[str] = []
    for match in _TRUNCATED_INTERNAL_COMMENT_RE.finditer(value):
        next_open = value.find('<!--', match.end())
        close = value.find('-->', match.end())
        if close != -1 and (next_open == -1 or close < next_open):
            if not _is_truncated_marker_span(value, match, close):
                # A complete comment such as ``<!--page:3 -->`` or
                # ``<!-- table 内部备注 -->`` is not a truncated marker.
                continue
        markers.append(match.group(0).strip())
    return markers


def find_internal_markup_tokens(text: str | None) -> list[str]:
    """Return raw internal markup tokens visible in *text* without cleaning."""
    return _INTERNAL_RESIDUE_RE.findall(text or '')


def find_internal_markup_residue(text: str | None) -> list[str]:
    """Return internal markup fragments left after :func:`clean_internal_markup`."""
    return find_internal_markup_tokens(clean_internal_markup(text))


def _kept_markup_slices(value: str) -> list[tuple[int, int]]:
    """Return source slices kept by the lenient parser-markup cleaner."""
    slices: list[tuple[int, int]] = []
    pos = 0
    length = len(value)
    while pos < length:
        start = value.find('<!--', pos)
        if start == -1:
            slices.append((pos, length))
            break
        if start > pos:
            slices.append((pos, start))
        next_open = value.find('<!--', start + 4)
        close = value.find('-->', start + 4)
        has_close = close != -1 and (next_open == -1 or close < next_open)
        marker = _TRUNCATED_INTERNAL_COMMENT_RE.match(value, start)
        if not has_close:
            if marker is not None:
                # Keep prose after a truncated marker; drop only the marker.
                pos = marker.end()
            else:
                # Unknown unclosed opener: keep it for residue detection.
                slices.append((start, start + 4))
                pos = start + 4
            continue
        if marker is not None and _is_truncated_marker_span(value, marker, close):
            # Known marker was cut off and a later page-end fragment appears:
            # drop the marker token only, preserving the prose in between.
            pos = marker.end()
            continue
        # Complete HTML comment (with or without known-marker prefix).
        pos = close + 3
    return slices


def _remove_pattern_with_map(
    text: str,
    origins: list[int],
    pattern: re.Pattern[str],
) -> tuple[str, list[int]]:
    if not pattern.search(text):
        return text, origins
    parts: list[str] = []
    mapped: list[int] = []
    last = 0
    for match in pattern.finditer(text):
        parts.append(text[last:match.start()])
        mapped.extend(origins[last:match.start()])
        last = match.end()
    parts.append(text[last:])
    mapped.extend(origins[last:])
    return ''.join(parts), mapped


def clean_internal_markup(text: str | None) -> str:
    """Remove HTML comments and internal page markers before rendering.

    Complete HTML comments (including ones that begin with a known parser
    marker but contain extra text) are removed as a whole. Truncated
    ``<!-- page:N`` / ``<!-- table page=...`` fragments are removed only up to
    the end of the known marker token, so normal prose on the same line is
    preserved. Unknown unclosed comments are left for residue checks instead
    of deleting the remainder of the document.

    This lenient recovery is intended for parsed source Markdown. Model output
    and formal export use :func:`clean_internal_markup_strict` so ambiguous
    multiline comments cannot be mistaken for truncated parser markers.
    """
    value = text or ''
    cleaned = ''.join(value[start:end] for start, end in _kept_markup_slices(value))
    cleaned = _ORPHAN_COMMENT_END_RE.sub('', cleaned)
    cleaned = _PAGE_MARKER_RE.sub('', cleaned)
    return cleaned


def clean_internal_markup_with_map(text: str | None) -> tuple[str, list[int]]:
    """Return lenient-cleaned text plus each kept character's source index.

    The source map lets audit tooling report ``offset``/``line`` against the
    original Markdown before comments and page markers were removed.
    """
    value = text or ''
    slices = _kept_markup_slices(value)
    parts: list[str] = []
    origins: list[int] = []
    for start, end in slices:
        if end <= start:
            continue
        parts.append(value[start:end])
        origins.extend(range(start, end))
    cleaned = ''.join(parts)
    cleaned, origins = _remove_pattern_with_map(
        cleaned, origins, _ORPHAN_COMMENT_END_RE,
    )
    cleaned, origins = _remove_pattern_with_map(cleaned, origins, _PAGE_MARKER_RE)
    return cleaned, origins


def clean_internal_markup_strict(
    text: str | None,
    *,
    recover_truncated: bool = False,
) -> str:
    """Strict cleanup for model output and formal export text.

    Every ``<!-- ... -->`` span closed before the next opener is removed as a
    whole, even when it starts with a known parser marker and spans multiple
    lines (for example ``<!-- table 内部批注\\n:123-->``).  Unclosed markers are
    left as residual ``<!--`` tokens for the caller to reject instead of
    guessing that following text is prose.  ``recover_truncated`` keeps the
    parser-debris recovery for source-derived cells where a truncated known
    marker is expected, while still removing complete comments as a whole.
    """
    value = text or ''
    out: list[str] = []
    pos = 0
    length = len(value)
    while pos < length:
        start = value.find('<!--', pos)
        if start == -1:
            out.append(value[pos:])
            break
        out.append(value[pos:start])
        next_open = value.find('<!--', start + 4)
        close = value.find('-->', start + 4)
        has_close = close != -1 and (next_open == -1 or close < next_open)
        if has_close:
            # Complete HTML comment: always drop the entire span.
            pos = close + 3
            continue
        marker = _TRUNCATED_INTERNAL_COMMENT_RE.match(value, start)
        if recover_truncated and marker is not None:
            # Truncated parser marker in source-derived text: drop only token.
            pos = marker.end()
            continue
        # Leave unclosed opener visible so residue checks fail closed.
        out.append('<!--')
        pos = start + 4
    cleaned = ''.join(out)
    if recover_truncated:
        cleaned = _ORPHAN_COMMENT_END_RE.sub('', cleaned)
    cleaned = _PAGE_MARKER_RE.sub('', cleaned)
    return cleaned


def inline_plain_text(text: str) -> str:
    """Return visible text with inline Markdown markers stripped."""
    text = _LINK_RE.sub(r'\1', text or '')
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text, flags=re.S)
    text = re.sub(r'__(.+?)__', r'\1', text, flags=re.S)
    text = re.sub(r'`([^`]+)`', r'\1', text)
    text = re.sub(r'(?<!\*)\*([^*\n]+?)\*(?!\*)', r'\1', text)
    text = text.replace('**', '').replace('__', '')
    return text.strip()


def _add_inline_runs(paragraph, text: str) -> None:
    text = _LINK_RE.sub(r'\1', text or '')
    pos = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > pos:
            plain = _clean_plain_chunk(text[pos:match.start()])
            if plain:
                paragraph.add_run(plain)
        if match.group('bold') is not None or match.group('bold2') is not None:
            value = match.group('bold') if match.group('bold') is not None else match.group('bold2')
            run = paragraph.add_run(value)
            run.bold = True
        elif match.group('code') is not None:
            run = paragraph.add_run(match.group('code'))
            run.font.name = 'Consolas'
            run.font.size = Pt(10)
        elif match.group('italic') is not None:
            run = paragraph.add_run(match.group('italic'))
            run.italic = True
        pos = match.end()
    if pos < len(text):
        plain = _clean_plain_chunk(text[pos:])
        if plain:
            paragraph.add_run(plain)


def _clean_plain_chunk(text: str) -> str:
    text = _LINK_RE.sub(r'\1', text or '')
    return text.replace('**', '').replace('__', '').replace('`', '')


def _join_lines(lines: list[str]) -> str:
    result = ''
    for line in lines:
        piece = line.strip()
        if not piece:
            continue
        if not result:
            result = piece
            continue
        if _is_cjk(result[-1]) or _is_cjk(piece[0]):
            result += piece
        else:
            result += ' ' + piece
    return result


def _is_cjk(char: str) -> bool:
    return '\u3000' <= char <= '\u9fff' or '\uff00' <= char <= '\uffef'


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith('|'):
        stripped = stripped[1:]
    if stripped.endswith('|'):
        stripped = stripped[:-1]
    cells: list[str] = []
    current = ''
    escaped = False
    for char in stripped:
        if escaped:
            current += char
            escaped = False
        elif char == '\\':
            escaped = True
        elif char == '|':
            cells.append(current.strip())
            current = ''
        else:
            current += char
    cells.append(current.strip())
    return cells


def _set_repeat_header(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    if tr_pr.find(qn('w:tblHeader')) is None:
        header = OxmlElement('w:tblHeader')
        header.set(qn('w:val'), 'true')
        tr_pr.append(header)


def _add_markdown_table(doc, lines: list[str]) -> None:
    rows = [_split_table_row(line) for index, line in enumerate(lines) if index != 1]
    rows = [row for row in rows if any(cell for cell in row)]
    if not rows:
        return
    columns = max(len(row) for row in rows)
    table = doc.add_table(rows=0, cols=columns)
    table.style = 'Table Grid'
    for row_index, cells in enumerate(rows):
        row = table.add_row()
        for col_index in range(columns):
            cell = row.cells[col_index]
            paragraph = cell.paragraphs[0]
            value = cells[col_index] if col_index < len(cells) else ''
            _add_inline_runs(paragraph, value)
            if row_index == 0:
                for run in paragraph.runs:
                    run.bold = True
        if row_index == 0:
            _set_repeat_header(row)


def _is_table_start(lines: list[str], index: int) -> bool:
    if index + 1 >= len(lines):
        return False
    header = lines[index].strip()
    separator = lines[index + 1].strip()
    return '|' in header and bool(_SEP_RE.match(separator))


def _list_style(base: str, indent: int) -> str:
    level = min(3, max(1, indent // 2 + 1))
    return base if level == 1 else f'{base} {level}'


_MANUAL_CN_HEADING_PREFIX_RE = re.compile(
    r'^(?:'
    r'[（(][一二三四五六七八九十百]+[)）]\s*'
    r'|[（(]\d+[)）]\s*'
    r'|[一二三四五六七八九十百]+[、.．]\s*'
    r')'
)
_DOTTED_HEADING_PREFIX_RE = re.compile(
    r'^(?P<number>\d+(?:[.．]\d+)+)(?P<space>[ \t\u3000]*)(?P<rest>.*)$'
)
_SIMPLE_HEADING_PREFIX_RE = re.compile(
    r'^(?P<number>\d+)(?P<sep>[、.．])(?P<space>[ \t\u3000]*)(?P<rest>.*)$'
)
# Complete measurement / quantity units.  Recognised as full tokens (with a
# boundary) instead of bare character prefixes so ``1.5 MPa 设计压力`` keeps
# its value while ordinary headings such as ``1.1 安全管理`` / ``1.3 人力资源``
# still drop the chapter number (安/人/日 are also units when standing alone).
_HEADING_VALUE_UNITS = (
    'GHz', 'MHz', 'kHz', 'THz', 'Hz', 'km/h', 'm/s', 'MPa', 'kPa', 'GPa', 'hPa',
    'Pa', 'bar', 'psi', 'atm', 'mm²', 'cm²', 'm²', 'mm³', 'cm³', 'm³', 'm³/h',
    'm3/h', 'L/min', 'L/h', 'L/s', 'N·m', 'kN·m', 'r/min', 'rpm', 'kWh', 'MWh',
    'mAh', 'kVA', 'Mbps', 'Gbps', 'Kbps', 'fps', 'dpi', 'ppi', 'px',
    'mm', 'cm', 'dm', 'km', 'μm', 'um', 'nm', 'kg', 'mg', 'ms', 'μs', 'us', 'ns',
    'min', 'kW', 'MW', 'kV', 'mV', 'kA', 'mA', 'VA', 'GB', 'MB', 'TB', 'KB',
    'kN', 'Wh', '℃', '°C', '%', '％', 'V', 'A', 'W', 'm', 'g', 'L', 's',
    '个工作日', '工作日', '小时', '分钟', '英寸', '英尺', '平方米', '立方米',
    '平方千米', '万套', '万台', '万个', '万件', '万份', '万人次', '万平方米',
    '万公里', '千瓦时', '千瓦', '兆瓦', '公顷', '年', '月', '日', '天', '周',
    '秒', '米', '毫米', '厘米', '公里', '千米', '千克', '公斤', '克', '吨', '升',
    '度', '元', '万元', '亿元', '伏', '瓦', '安', '倍', '个', '台', '套', '件',
    '项', '条', '人', '名', '亩',
)
_ASCII_UNITS = tuple(sorted(
    (unit for unit in _HEADING_VALUE_UNITS if unit[0].isascii()), key=len, reverse=True,
))
_CJK_UNITS = tuple(sorted(
    (unit for unit in _HEADING_VALUE_UNITS if not unit[0].isascii()), key=len, reverse=True,
))
_UNIT_TOKEN_RE = re.compile(r'^[^\s，。；;、,:：（）()]+')


def _heading_rest_starts_with_unit(rest: str, space: str) -> bool:
    head = rest.lstrip()
    if not head:
        return False
    for unit in _ASCII_UNITS:
        if head.startswith(unit):
            tail = head[len(unit):len(unit) + 1]
            if not tail or not tail.isascii() or not tail.isalnum() or tail in '²³':
                return True
    if space:
        token_match = _UNIT_TOKEN_RE.match(head)
        token = token_match.group(0).rstrip('.,;') if token_match else ''
        if token in _HEADING_VALUE_UNITS:
            return True
    for unit in _CJK_UNITS:
        if not head.startswith(unit):
            continue
        tail = head[len(unit):len(unit) + 1]
        if len(unit) >= 2 or not tail or not ('\u4e00' <= tail <= '\u9fff'):
            return True
    return False


_YEAR_HEADING_RE = re.compile(r'^(?:19|20)\d{2}$')
# ``5.1 前交付`` is a deadline, not section 5.1.
_RELATIVE_DEADLINE_HEAD_RE = re.compile(
    r'^(?:前|后)(?:交付|完成|上线|实施|验收|启动|投入|启用|竣工|建设|提供|提交|安装|调试)'
)


def _dotted_heading_number_is_protected(number: str, space: str, rest: str) -> bool:
    """Whether a dotted number is a value/date rather than a chapter number."""
    parts = [part for part in re.split(r'[.．]', number) if part]
    if not parts:
        return True
    # 2026.12 / 2026.12.19 are dates, not section 2026.12.
    if _YEAR_HEADING_RE.match(parts[0]) and len(parts) >= 2 and len(parts[1]) <= 2:
        return True
    head = rest.lstrip()
    if space and _RELATIVE_DEADLINE_HEAD_RE.match(head):
        return True
    if _heading_rest_starts_with_unit(head, space):
        return True
    # ``2.4GHz`` / ``3.5mm``: a unit directly attached to the number.
    if rest and not space and rest[0].isascii() and rest[0].isalnum():
        return True
    return False


def _clean_heading_title(title: str) -> str:
    """Remove hand-written numbering now that Word supplies heading numbers.

    Technical values (``2.4GHz 无线通信`` / ``3.3 V 电源`` / ``1.5 MPa 设计压力``)
    and dates (``2026.12 交付计划``) are protected so numbering cleanup never
    deletes substantive content.  Units are matched as complete tokens or
    symbol prefixes with a boundary, never as bare Chinese characters.
    """
    raw = str(title or '')
    stripped = raw.strip()
    if not stripped:
        return raw
    cn_cleaned = _MANUAL_CN_HEADING_PREFIX_RE.sub('', stripped, count=1).strip()
    if cn_cleaned != stripped:
        return cn_cleaned or stripped
    dotted = _DOTTED_HEADING_PREFIX_RE.match(stripped)
    if dotted is not None:
        if _dotted_heading_number_is_protected(
            dotted.group('number'), dotted.group('space'), dotted.group('rest'),
        ):
            return raw
        cleaned = dotted.group('rest').strip()
        return cleaned or raw
    simple = _SIMPLE_HEADING_PREFIX_RE.match(stripped)
    if simple is not None:
        number = simple.group('number')
        rest = simple.group('rest').lstrip()
        if _YEAR_HEADING_RE.match(number):
            return raw
        if rest and _heading_rest_starts_with_unit(rest, simple.group('space')):
            return raw
        cleaned = simple.group('rest').strip()
        return cleaned or raw
    return raw


def render_markdown_body(
    doc,
    markdown: str | None,
    *,
    section_title: str | None = None,
) -> int:
    """Render a section body into *doc* and return paragraphs added.

    A leading level-1 heading equal to the section title is skipped because the
    document already emits the section title as a heading.
    """
    text = clean_internal_markup_strict(markdown)
    residue = find_internal_markup_tokens(text)
    if residue:
        raise ValueError(
            f'正文包含未清理的内部标记（{", ".join(sorted(set(residue)))}），已阻断导出'
        )
    lines = text.splitlines()
    paragraphs_added = 0
    i = 0
    in_fence = False
    fence_lines: list[str] = []
    plain_buffer: list[str] = []
    skipped_title = False

    def flush_plain():
        nonlocal paragraphs_added
        if not plain_buffer:
            return
        joined = _join_lines(plain_buffer)
        plain_buffer.clear()
        if joined.strip():
            paragraph = doc.add_paragraph()
            _add_inline_runs(paragraph, joined)
            paragraphs_added += 1

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith('```') or stripped.startswith('~~~'):
            flush_plain()
            if in_fence:
                paragraph = doc.add_paragraph()
                for code_line in fence_lines:
                    paragraph.add_run(code_line)
                    paragraph.add_run().add_break()
                paragraphs_added += 1
                fence_lines = []
                in_fence = False
            else:
                in_fence = True
            i += 1
            continue
        if in_fence:
            fence_lines.append(line)
            i += 1
            continue
        if not stripped:
            flush_plain()
            i += 1
            continue
        if _is_table_start(lines, i):
            flush_plain()
            block = [line, lines[i + 1]]
            j = i + 2
            while j < len(lines) and '|' in lines[j] and lines[j].strip():
                block.append(lines[j])
                j += 1
            _add_markdown_table(doc, block)
            paragraphs_added += 1
            i = j
            continue
        heading = _HEADING_RE.match(stripped)
        if heading:
            flush_plain()
            level = min(6, len(heading.group(1)))
            title = inline_plain_text(heading.group(2))
            if (
                level == 1
                and section_title
                and title == inline_plain_text(section_title)
                and not skipped_title
            ):
                skipped_title = True
                i += 1
                continue
            if title:
                cleaned_title = _clean_heading_title(title)
                try:
                    doc.add_heading(cleaned_title, level=level)
                except KeyError:
                    # Custom shells missing a specific Heading N style fall back gracefully.
                    doc.add_heading(cleaned_title, level=min(3, level))
                paragraphs_added += 1
            i += 1
            continue
        if _HR_RE.match(stripped):
            flush_plain()
            i += 1
            continue
        bullet = _BULLET_RE.match(line)
        if bullet and not stripped.startswith('**'):
            flush_plain()
            style = _list_style('List Bullet', len(bullet.group(1).replace('\t', '  ')))
            try:
                paragraph = doc.add_paragraph(style=style)
            except KeyError:
                paragraph = doc.add_paragraph(style='List Bullet')
            _add_inline_runs(paragraph, bullet.group(2))
            paragraphs_added += 1
            i += 1
            continue
        ordered = _ORDERED_RE.match(line)
        if ordered:
            flush_plain()
            style = _list_style('List Number', len(ordered.group(1).replace('\t', '  ')))
            try:
                paragraph = doc.add_paragraph(style=style)
            except KeyError:
                paragraph = doc.add_paragraph(style='List Number')
            _add_inline_runs(paragraph, ordered.group(3))
            paragraphs_added += 1
            i += 1
            continue
        if stripped.startswith('>'):
            flush_plain()
            paragraph = doc.add_paragraph()
            _add_inline_runs(paragraph, stripped.lstrip('>').strip())
            for run in paragraph.runs:
                run.italic = True
            paragraphs_added += 1
            i += 1
            continue
        plain_buffer.append(line)
        i += 1

    flush_plain()
    if in_fence and fence_lines:
        paragraph = doc.add_paragraph()
        for code_line in fence_lines:
            paragraph.add_run(code_line)
            paragraph.add_run().add_break()
        paragraphs_added += 1
    return paragraphs_added