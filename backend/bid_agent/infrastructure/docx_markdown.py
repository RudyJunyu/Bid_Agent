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

# Complete HTML comments are removed only after known truncated parser markers
# are stripped, so an unclosed marker cannot pair with a later “-->” and
# swallow the prose in between.
_COMMENT_RE = re.compile(r'<!--(?:(?!-->|<!--).)*-->', re.S)
# Known parser-generated comment prefixes that may be cut off before “-->”.
_TRUNCATED_INTERNAL_COMMENT_RE = re.compile(
    r'<!--[ \t]*(?:'
    r'page[ \t]*[:=][ \t]*(?:\d+|unknown)'
    r'|mineru_pages[ \t]*:[ \t]*[^\s<>]+'
    r'|table\b(?:[ \t]+page[ \t]*=[ \t]*\d+)?(?:[ \t]+bbox[ \t]*=[ \t]*[-0-9.,]+)?'
    r')',
    re.IGNORECASE,
)
_ORPHAN_COMMENT_END_RE = re.compile(r'(?::\s*\d+\s*)?-->')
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


def find_truncated_internal_markers(text: str | None) -> list[str]:
    """Return known parser markers whose closing ``-->`` was truncated away."""
    value = text or ''
    markers: list[str] = []
    for match in _TRUNCATED_INTERNAL_COMMENT_RE.finditer(value):
        tail = value[match.end():match.end() + 8]
        if re.match(r'[ \t]*-->', tail):
            continue
        markers.append(match.group(0).strip())
    return markers


def find_internal_markup_residue(text: str | None) -> list[str]:
    """Return internal markup fragments left after :func:`clean_internal_markup`."""
    return _INTERNAL_RESIDUE_RE.findall(clean_internal_markup(text))


def clean_internal_markup(text: str | None) -> str:
    """Remove HTML comments and internal page markers before rendering.

    Truncated ``<!-- page:N`` / ``<!-- table page=...`` fragments are removed
    only up to the end of the known marker token, so normal prose on the same
    line is preserved. Unknown unclosed comments are left for residue checks
    instead of deleting the remainder of the document.
    """
    cleaned = _TRUNCATED_INTERNAL_COMMENT_RE.sub('', text or '')
    cleaned = _COMMENT_RE.sub('', cleaned)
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
    text = clean_internal_markup(markdown)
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
            level = min(3, len(heading.group(1)))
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
                doc.add_heading(title, level=level)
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