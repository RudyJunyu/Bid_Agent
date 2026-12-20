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
  mandatory clauses must have their own substantive response block when the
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
    text = _strip_comments_for_check(str(title or ''))
    text = _TITLE_MARKER_RE.sub('', text)
    text = _TITLE_NUMBER_RE.sub('', text)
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
    """Split markdown into heading-owned blocks (deeper headings stay nested)."""
    lines = body.splitlines()
    blocks: list[dict] = []
    current: dict | None = None
    for line in lines:
        match = _HEADING_RE.match(line)
        if match:
            level = len(match.group(1))
            while current is not None and current['level'] >= level:
                current = current.get('parent')
            block = {
                'level': level,
                'title': match.group(2),
                'lines': [line],
                'parent': current,
            }
            blocks.append(block)
            current = block
        elif current is not None:
            current['lines'].append(line)
    for index, block in enumerate(blocks):
        nested: list[str] = []
        # Attach nested deeper blocks so a clause block keeps its sub-headings.
        for later in blocks[index + 1:]:
            node = later
            is_child = False
            while node.get('parent') is not None:
                node = node['parent']
                if node is block:
                    is_child = True
                    break
            if not is_child:
                break
            nested.extend(later['lines'])
        block['text'] = '\n'.join(block['lines'] + nested)
    return blocks


def _match_heading_titles(blocks: list[dict], requirement_title: str | None) -> list[dict]:
    target = _normalize_title(requirement_title)
    if len(target) < 4:
        return []
    hits: list[dict] = []
    for block in blocks:
        candidate = _normalize_title(block.get('title'))
        if len(candidate) < 4:
            continue
        shorter, longer = sorted((target, candidate), key=len)
        # Generated headings truncate long clause titles with an ellipsis;
        # require a meaningful prefix instead of an arbitrary substring hit.
        if len(shorter) >= 4 and (longer.startswith(shorter[: max(4, len(shorter) - 1)])
                                  or shorter[:16] == longer[:16]):
            hits.append(block)
    return hits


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
    heading_hits: list[dict] = []
    if not requirement_id and requirement_title:
        heading_hits = _match_heading_titles(blocks, requirement_title)
    elif requirement_title:
        heading_hits = _match_heading_titles(blocks, requirement_title)
    structured = bool(marker_ids) or any(
        _CLAUSE_STYLE_HEADING_RE.match(str(block.get('title') or ''))
        or '★' in str(block.get('title') or '')
        or '▲' in str(block.get('title') or '')
        for block in blocks
    )

    if requirement_id:
        hit_blocks = [
            block for block in blocks
            if requirement_id in _marker_requirement_ids(block.get('text') or '')
        ]
        if len(hit_blocks) == 1:
            return {
                'found': True,
                'via': 'marker',
                'text': hit_blocks[0].get('text') or '',
                'structured': True,
            }
        if len(hit_blocks) > 1:
            return {'found': False, 'via': 'ambiguous_marker', 'text': '', 'structured': True}
        if marker_ids:
            # Chapter uses explicit markers but none belongs to this clause.
            return {'found': False, 'via': None, 'text': '', 'structured': True}

    if heading_hits and len(heading_hits) == 1:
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
) -> str | None:
    """Return a stable problem code for a clause's own response block, or None."""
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
    return None


def formal_body_problem(
    body: Any,
    *,
    requirement_id: str | None = None,
    requirement_title: str | None = None,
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
    )


FORMAL_BODY_PROBLEM_LABELS: dict[str, str] = {
    'missing_section': '未关联响应章节',
    'missing_body': '章节正文为空',
    'placeholder_body': '章节仅为占位正文',
    'pending_placeholder': '章节仍含【待补充】占位',
    'missing_clause_block': '未找到本条要求自身的响应区块',
    'placeholder_clause_block': '本条响应区块仅为占位内容',
    'ambiguous_clause_block': '本条响应区块定位不唯一',
}


def formal_body_problem_label(code: str | None) -> str:
    return FORMAL_BODY_PROBLEM_LABELS.get(str(code or ''), str(code or '正文无效'))