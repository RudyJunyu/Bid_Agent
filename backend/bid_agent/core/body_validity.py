"""Unified rules for substantive section bodies and clause-level responses.

Formal response approval cannot rely on a body being "non-empty": the seeded
placeholder template (``【待补充】请在此填写…``) is non-empty text yet contains
no response content.  The same rules are shared by the response matrix, formal
response writes, review approval, the check gate and export preflight so those
surfaces cannot disagree.

Two levels are deliberately kept separate:

- :func:`has_substantive_content` asks whether a chapter (or a clause block)
  has any real content besides headings, comments and placeholder guidance.
  Drafts with a remaining ``【待补充】`` annotation still count as drafted when
  other real prose exists.
- :func:`formal_body_problem` is the stricter gate for ``responded`` rows: the
  body must be substantive *and* contain no unresolved placeholder tokens, and
  non-scoring clauses (both mandatory/star and ordinary technical/business terms)
  must have their own non-generic, requirement-aligned response block when the
  chapter is structured into per-clause blocks.
"""
from __future__ import annotations

import re
from typing import Any

PLACEHOLDER_TOKENS = ('【待补充】', '[待补充]', '（待补充）', '(待补充)')
_PLACEHOLDER_GUIDANCE = (
    '请在此填写本章响应要点、证据引用与企业材料对应说明。',
    '请在此填写本章响应要点、证据引用与企业材料对应说明',
    '缺少企业侧事实时保留【待补充】，不要编造证书编号、金额或人员姓名。',
    '缺少企业侧事实时保留【待补充】，不要编造证书编号、金额或人员姓名',
    '缺少企业侧事实时保留，不要编造证书编号、金额或人员姓名。',
    '缺少企业侧事实时保留，不要编造证书编号、金额或人员姓名',
)
_COMMENT_RE = re.compile(r'<!--.*?-->', re.S)
_RESIDUE_TOKENS = ('<!--', '-->', '[[page', '[[/', ']]')
_HEADING_RE = re.compile(r'^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$')
_SEPARATOR_RE = re.compile(r'^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$')
_FENCE_RE = re.compile(r'^\s*(```|~~~)')
_LIST_MARKER_RE = re.compile(r'^\s*(?:[-*+•]\s+|\d+[.)、]\s+)')
_BIND_MARKER_RE = re.compile(r'<!--\s*evidence-bind\b([^>]*?)-->', re.S)
_ATTR_RE = re.compile(r'([a-zA-Z_][\w-]*)\s*=\s*("[^"]*"|\'[^\']*\'|[^\s>]+)')
_TITLE_MARKER_RE = re.compile(r'^[★▲\s]+')
_TITLE_NUMBER_RE = re.compile(r'^\s*(?:\d+(?:\.\d+)*[.、)）]?|[（(]\s*\d+\s*[)）]|[一二三四五六七八九十]+[、.．])\s*')
_MEANINGFUL_CHARS_RE = re.compile(r'[\u4e00-\u9fffA-Za-z0-9]')
_METADATA_LINE_RE = re.compile(
    r'^\s*(?:[-*+]\s*)?\**(适用范围|要求依据|原文摘录|响应状态)\**\s*[:：]'
)
_CLAUSE_STYLE_HEADING_RE = re.compile(r'^\s*\d+(?:\.\d+)*[.、)）]?\s*(?:[★▲]\s*)?')


def _strip_comments_for_check(text: str) -> str:
    """Remove complete HTML comments; any remaining marker token fails closed."""
    without = _COMMENT_RE.sub('', text)
    if any(token in without for token in _RESIDUE_TOKENS):
        return ''
    return without


def _strip_line_markdown(line: str) -> str:
    text = line.strip()
    if not text:
        return ''
    text = re.sub(r'^>+\s*', '', text)
    text = _LIST_MARKER_RE.sub('', text)
    for token in _PLACEHOLDER_GUIDANCE:
        text = text.replace(token, '')
    text = re.sub(r'[*_`~>|#]', '', text)
    return text.strip()


def _line_is_substantive(line: str) -> bool:
    raw = line.strip()
    if not raw:
        return False
    if _FENCE_RE.match(raw) or _SEPARATOR_RE.match(raw):
        return False
    if _HEADING_RE.match(raw):
        return False
    if raw.startswith('<!--') or raw.endswith('-->'):
        return False
    if _METADATA_LINE_RE.match(raw):
        return False
    text = _strip_line_markdown(raw)
    if not text:
        return False
    had_placeholder = any(token in text for token in PLACEHOLDER_TOKENS)
    for token in PLACEHOLDER_TOKENS:
        text = text.replace(token, '')
    text = re.sub(r'[\s，。；、：:,.!?！？\-—()（）\[\]【】]+', '', text)
    if not text:
        return False
    # A dangling label such as "响应时间：" is not a response value.
    if had_placeholder and re.search(r'[：:]\s*$', raw.strip('*_` ')):
        return False
    chars = _MEANINGFUL_CHARS_RE.findall(text)
    if had_placeholder:
        return len(chars) >= 6
    return len(chars) >= 1


def has_substantive_content(body: Any) -> bool:
    """True when *body* carries real content beyond headings/comments/placeholder."""
    text = _strip_comments_for_check(str(body or ''))
    if not text.strip():
        return False
    return any(_line_is_substantive(line) for line in text.splitlines())


def has_unresolved_placeholder(body: Any) -> bool:
    """True when a visible unresolved placeholder token remains in *body*."""
    text = _COMMENT_RE.sub('', str(body or ''))
    return any(token in text for token in PLACEHOLDER_TOKENS)


def _normalize_title(title: Any) -> str:
    text = _strip_comments_for_check(str(title or '')).strip()
    # Strip leading numbering and ★/▲ markers in any order (e.g. "1. ★ 标题").
    previous = None
    while text and previous != text:
        previous = text
        text = _TITLE_NUMBER_RE.sub('', text).strip()
        text = _TITLE_MARKER_RE.sub('', text).strip()
    text = re.sub(r'[\s*_`#:：,，。；;、()（）\[\]【】"“”\'‘’…]+', '', text)
    return text


def _marker_requirement_ids(text: str) -> list[str]:
    ids: list[str] = []
    for match in _BIND_MARKER_RE.finditer(text or ''):
        attrs = {}
        for attr in _ATTR_RE.finditer(match.group(1) or ''):
            value = attr.group(2).strip('\'"')
            attrs[attr.group(1)] = value
        req_id = str(attrs.get('requirement_id') or '').strip()
        if req_id:
            ids.append(req_id)
    return ids


def _split_heading_blocks(body: str) -> list[dict]:
    """Split markdown into heading-owned blocks with exact sibling boundaries.

    ``text`` is the contiguous slice from this heading up to (but excluding) the
    next heading of the same or a shallower level, so a clause keeps its own
    deeper sub-headings without absorbing following ``##`` sections.  It never
    includes ancestor headings, which previously made every marker under
    ``#``/``##`` appear in multiple ancestor blocks at once.
    """
    lines = body.splitlines(keepends=True)
    offsets: list[int] = []
    pos = 0
    for line in lines:
        offsets.append(pos)
        pos += len(line)
    total_len = len(body)
    headings: list[tuple[int, int, str]] = []  # (line_index, level, title)
    for idx, line in enumerate(lines):
        match = _HEADING_RE.match(line)
        if match:
            headings.append((idx, len(match.group(1)), match.group(2)))

    blocks: list[dict] = []
    for h_index, (line_idx, level, title) in enumerate(headings):
        start = offsets[line_idx]
        body_start = offsets[line_idx] + len(lines[line_idx])
        end = total_len
        for later_idx, later_level, _later_title in headings[h_index + 1:]:
            if later_level <= level:
                end = offsets[later_idx]
                break
        blocks.append({
            'level': level,
            'title': title,
            'start': start,
            'body_start': body_start,
            'end': end,
            'text': body[body_start:end],
        })
    return blocks


def _match_heading_titles(blocks: list[dict], requirement_title: str | None) -> list[dict]:
    target = _normalize_title(requirement_title)
    if len(target) < 2:
        return []
    hits: list[dict] = []
    for block in blocks:
        candidate = _normalize_title(block.get('title'))
        if len(candidate) < 2:
            continue
        if target == candidate:
            hits.append(block)
            continue
        shorter, longer = sorted((target, candidate), key=len)
        # Generated headings truncate long clause titles with an ellipsis;
        # require a meaningful prefix instead of an arbitrary substring hit.
        if len(shorter) >= 4 and (longer.startswith(shorter[: max(4, len(shorter) - 1)])
                                  or shorter[:16] == longer[:16]):
            hits.append(block)
    if not hits:
        return []
    # A parent heading containing the clause name must not compete with the
    # deeper per-clause heading; keep only innermost-level matches.
    deepest = max(block['level'] for block in hits)
    return [block for block in hits if block['level'] == deepest]


def _bind_occurrences(body: str, requirement_id: str) -> list[tuple[int, int]]:
    occurrences: list[tuple[int, int]] = []
    for match in _BIND_MARKER_RE.finditer(body):
        for attr in _ATTR_RE.finditer(match.group(1) or ''):
            value = attr.group(2).strip('\'"')
            if attr.group(1) == 'requirement_id' and value == requirement_id:
                occurrences.append((match.start(), match.end()))
                break
    return occurrences


def is_mandatory_marker_text(*values: Any) -> bool:
    """Whether title/value/raw text carries ★/▲ or an explicit substantive marker."""
    joined = ' '.join(str(value or '') for value in values)
    if '★' in joined or '▲' in joined:
        return True
    return bool(re.search(r'实质性(?:要求|条款)\s*[：:]', joined))


def extract_clause_block(
    body: Any,
    *,
    requirement_id: str | None = None,
    requirement_title: str | None = None,
) -> dict:
    """Locate a requirement's own response block inside a section body.

    Returns ``{'found', 'via', 'text', 'structured'}``.  ``structured`` is true
    when the chapter has explicit per-clause blocks (``evidence-bind`` markers
    or headings matching a requirement title); in that case a missing own
    block must not silently fall back to the whole chapter body.
    """
    raw = str(body or '')
    if not raw.strip():
        return {'found': False, 'via': None, 'text': '', 'structured': False}
    marker_ids = _marker_requirement_ids(raw)
    blocks = _split_heading_blocks(raw)
    heading_hits = _match_heading_titles(blocks, requirement_title) if requirement_title else []
    structured = bool(marker_ids) or any(
        _CLAUSE_STYLE_HEADING_RE.match(str(block.get('title') or ''))
        or '★' in str(block.get('title') or '')
        or '▲' in str(block.get('title') or '')
        for block in blocks
    )

    if requirement_id:
        occurrences = _bind_occurrences(raw, requirement_id)
        if len(occurrences) > 1:
            return {'found': False, 'via': 'ambiguous_marker', 'text': '', 'structured': True}
        if len(occurrences) == 1:
            m_start, m_end = occurrences[0]
            # Innermost heading whose span contains the marker owns the clause.
            owners = [
                block for block in blocks
                if block['body_start'] <= m_start and m_end <= block['end']
            ]
            if owners:
                owner = max(owners, key=lambda b: (b['level'], b['start']))
                return {
                    'found': True,
                    'via': 'marker',
                    'text': owner['text'],
                    'structured': True,
                }
            # Marker outside any heading: delimit by next marker or heading.
            next_stop = len(raw)
            next_marker = _BIND_MARKER_RE.search(raw, m_end)
            if next_marker:
                next_stop = min(next_stop, next_marker.start())
            heading_match = re.compile(r'(?m)^\s{0,3}#{1,6}\s+').search(raw, m_end)
            if heading_match:
                next_stop = min(next_stop, heading_match.start())
            return {
                'found': True,
                'via': 'marker',
                'text': raw[m_end:next_stop],
                'structured': True,
            }
        if marker_ids:
            # Chapter uses explicit markers but none belongs to this clause.
            return {'found': False, 'via': None, 'text': '', 'structured': True}

    if len(heading_hits) == 1:
        return {
            'found': True,
            'via': 'heading',
            'text': heading_hits[0].get('text') or '',
            'structured': True,
        }
    if len(heading_hits) > 1:
        return {'found': False, 'via': 'ambiguous_heading', 'text': '', 'structured': True}

    if structured:
        return {'found': False, 'via': None, 'text': '', 'structured': True}
    return {'found': True, 'via': 'whole_body', 'text': raw, 'structured': False}


def clause_response_problem(
    body: Any,
    *,
    requirement_id: str | None = None,
    requirement_title: str | None = None,
    requirement_text: str | None = None,
    category: str | None = None,
) -> str | None:
    """Return a stable problem code for a clause's own response block, or None."""
    from bid_agent.core.clause_substance import (
        clause_response_text,
        clause_substance,
        ordinary_clause_substance,
        response_template_only,
    )

    raw = str(body or '')
    if not raw.strip():
        return 'missing_body'
    block = extract_clause_block(
        raw,
        requirement_id=requirement_id,
        requirement_title=requirement_title,
    )
    if not block['found']:
        if block['via'] in {'ambiguous_marker', 'ambiguous_heading'}:
            return 'ambiguous_clause_block'
        if block['structured']:
            return 'missing_clause_block'
        return 'missing_body'
    text = block.get('text') or ''
    if not has_substantive_content(text):
        return 'placeholder_clause_block' if block['via'] != 'whole_body' else 'placeholder_body'
    if has_unresolved_placeholder(text):
        return 'pending_placeholder'
    clause_source = str(requirement_text or '').strip()
    is_star = category != 'scoring' and is_mandatory_marker_text(
        requirement_title, requirement_text,
    )
    if category != 'scoring' and (requirement_title or clause_source):
        item_view = {
            'title': requirement_title or '',
            'normalized_value': clause_source,
            'raw_text': clause_source,
        }
        response_text = clause_response_text(text, item_view)
        raw_parts = [str(requirement_title or '').strip(), clause_source]
        clause_parts = list(dict.fromkeys(
            piece
            for piece in raw_parts
            if piece and not any(other != piece and piece in other for other in raw_parts)
        ))
        clause_text = '\n'.join(clause_parts)
        if response_template_only(response_text, item_view):
            return 'non_substantive_clause'
        if is_star:
            if not clause_substance(clause_text, response_text, category=category):
                return 'non_substantive_clause'
        elif not ordinary_clause_substance(
            clause_text, response_text, category=category, item_view=item_view,
        ):
            return 'non_substantive_clause'
    return None


def formal_body_problem(
    body: Any,
    *,
    requirement_id: str | None = None,
    requirement_title: str | None = None,
    requirement_text: str | None = None,
    category: str | None = None,
    clause_required: bool = True,
) -> str | None:
    """Strict gate used for formal ``responded`` rows and review approvals."""
    raw = str(body or '')
    if not raw.strip():
        return 'missing_body'
    if not has_substantive_content(raw):
        return 'placeholder_body'
    if not clause_required:
        return 'pending_placeholder' if has_unresolved_placeholder(raw) else None
    # With per-clause blocks, another clause's pending placeholder belongs to
    # that clause; this clause is judged on its own response block.
    return clause_response_problem(
        raw,
        requirement_id=requirement_id,
        requirement_title=requirement_title,
        requirement_text=requirement_text,
        category=category,
    )


FORMAL_BODY_PROBLEM_LABELS: dict[str, str] = {
    'missing_section': '未关联响应章节',
    'missing_body': '章节正文为空',
    'placeholder_body': '章节仅为占位正文',
    'pending_placeholder': '章节仍含【待补充】占位',
    'missing_clause_block': '未找到本条要求自身的响应区块',
    'placeholder_clause_block': '本条响应区块仅为占位内容',
    'ambiguous_clause_block': '本条响应区块定位不唯一',
    'non_substantive_clause': '本条响应为通用写作提示、笼统套话、与要求无关，或量化承诺不满足要求/自相矛盾',
}


def formal_body_problem_label(code: str | None) -> str:
    return FORMAL_BODY_PROBLEM_LABELS.get(str(code or ''), str(code or '正文无效'))