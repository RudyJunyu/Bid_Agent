"""Rule-based scoring-table extraction from parsed tender documents.

Chinese tender scoring criteria usually live inside a 评分表（评标办法前附表 /
评分标准表） table rather than in prose headings. ``scoring_items_from_blocks``
reads pipe-table blocks (pdfplumber) and flattened table text (docx2python) from
the unified ``ParsedDocument`` and returns normalized scoring items with title,
max score, dimension, raw criteria, score tiers and proof requirements. It is
read-only and deterministic so it can be unit tested.
"""
from __future__ import annotations

import re

from bid_agent.core.package_scope import normalize_package_token, package_tokens

_SCORE_EXPR = re.compile(r'(扣|加|得|计)?\s*(\d+(?:\.\d+)?)\s*分')
_TIER_SPLIT = re.compile(r'[。；;\n]')

_PROOF_TOKENS = (
    '证书', '许可证', '营业执照', '合同', '验收', '审计报告', '财务报告', '社保证明', '社保',
    '人员证书', '职称', '复印件', '扫描件', '加盖公章', '承诺函', '检测报告', '测试报告',
    '证明材料', '案例',
)
_PROOF_VERBS = ('提供', '提交', '出具', '加盖', '须有', '需有', '须具备', '附')
_PROOF_HINTS = (
    (('业绩', '合同', '案例', '类似项目'), '类似项目合同、验收报告或业主证明'),
    (('人员', '团队', '项目经理', '职称', '社保'), '人员证书、劳动合同及社保证明'),
    (('认证', 'ISO', 'ITSS', '资质', '许可', '证书'), '有效资质／认证／许可证书复印件（加盖公章）'),
    (('财务', '审计', '纳税', '营收'), '财务审计报告或纳税证明'),
    (('售后', '服务承诺', '培训'), '售后服务承诺及培训方案'),
    (('方案', '实施', '设计', '技术'), '对应技术／实施方案章节'),
    (('报价', '价格'), '报价表及报价明细'),
)

_HEADER_TITLE = ('评分内容', '评审因素', '评分因素', '评审项目', '评分项目', '评分项', '评标因素', '评审内容')
_HEADER_CRITERIA = ('评分标准说明', '评分标准', '评审标准', '评分办法', '评标标准', '评审说明')
_HEADER_SCORE = ('分值范围', '分值', '分数', '满分')
_HEADER_DIMENSION = ('评分类别', '评分部分', '评分维度', '维度', '类别', '部分')
_HEADER_CLAUSE = ('条款号', '条款编号', '评标条款', '条款', '序号')

_SUBITEM_RE = re.compile(
    r'([\u4e00-\u9fa5A-Za-z0-9、“”"《》\-/（）()]{2,30}?)\s*[（(]\s*(\d+(?:\.\d+)?)\s*分\s*[）)]'
)
_RANGE_RE = re.compile(r'(\d+(?:\.\d+)?)\s*[-–—~至]\s*(\d+(?:\.\d+)?)\s*分')
_BARE_RANGE_RE = re.compile(r'^\s*(\d+(?:\.\d+)?)\s*[-–—~]\s*(\d+(?:\.\d+)?)\s*$')
_PAREN_RANGE_RE = re.compile(r'(?:区间打分|勾选打分|打分)\s*[（(]([^）)]{1,40})[）)]')
_MAX_RE = re.compile(r'(?:本项)?(?:最高|最多|满分)\s*(?:得|为)?\s*(\d+(?:\.\d+)?)\s*分')
_SCORE_IN_CELL_RE = re.compile(r'(\d+(?:\.\d+)?)\s*分')
_STANDALONE_SCORE_RE = re.compile(r'^\s*(?:满分\s*)?(\d+(?:\.\d+)?)\s*分\s*$')
_STANDALONE_PAREN_SCORE_RE = re.compile(r'^\s*[（(]\s*(\d+(?:\.\d+)?)\s*分\s*[）)]\s*$')
_NUMBERING_RE = re.compile(r'^\s*(?:\d+(?:\.\d+)*|[（(]\d+[）)]|[①-⑳])\s*[、.．]?\s*$')
_FLAT_SCORE_RE = re.compile(r'^(?:区间打分|勾选打分)\s*[（(]([^）)]{1,40})[）)]$')

_SKIP_TITLE_WORDS = (
    '分值构成', '总分', '合计', '评分标准', '评标标准', '评标因素', '评审因素', '评分因素',
    '评分内容', '条款号', '条款 号', '类别', '序号', '评标办法',
)
_CONTINUATION_HINTS = ('①', '②', '③', '④', '⑤', '⑥', '⑦', '⑧', '⑨', '⑩', '得', '最多得', '最高得', '本项')


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def parse_tiers(text: str, max_score: float | None) -> list[dict]:
    """Split a scoring criteria text into discrete score tiers."""
    text = re.sub(r'\s+', ' ', text or '').strip()
    tiers: list[dict] = []
    seen: set[str] = set()

    def _add(condition: str, match: re.Match) -> None:
        condition = condition.strip(' ，,')
        key = condition[:160]
        if not condition or key in seen or len(tiers) >= 8:
            return
        seen.add(key)
        is_deduct = (
            match.group(1) == '扣'
            or '扣分' in condition
            or bool(re.search(r'扣\s*\d+(?:\.\d+)?\s*分', condition))
        )
        tiers.append({
            'condition': condition[:200],
            'score': float(match.group(2)),
            'kind': 'deduct' if is_deduct else 'gain',
        })

    for sentence in _TIER_SPLIT.split(text):
        sentence = sentence.strip(' ，,')
        if not sentence:
            continue
        matches = list(_SCORE_EXPR.finditer(sentence))
        if not matches:
            continue
        if len(matches) == 1:
            _add(sentence, matches[-1])
            continue
        # Multiple score mentions ("每提供1个得2分，最高得10分"): split on commas so
        # each clause becomes its own tier.
        for clause in re.split(r'[，,]', sentence):
            clause_matches = list(_SCORE_EXPR.finditer(clause))
            if clause_matches:
                _add(clause, clause_matches[-1])
    if not tiers and max_score is not None:
        tiers.append({
            'condition': '原文未拆出明确档次，请按评分原文核对',
            'score': max_score,
            'kind': 'total',
        })
    return tiers


def extract_proof_requirements(text: str) -> list[str]:
    """Extract proof / supporting-material requirements from a criteria text."""
    hits: list[str] = []
    for clause in re.split(r'[。；;\n]', text or ''):
        clause = clause.strip(' ，,')
        if not clause:
            continue
        if not any(token in clause for token in _PROOF_TOKENS):
            continue
        has_verb = any(verb in clause for verb in _PROOF_VERBS)
        has_doc = any(token in clause for token in ('证书', '合同', '报告', '证明', '许可证', '营业执照'))
        if has_verb or has_doc:
            hits.append(clause[:160])
    if hits:
        return _dedupe(hits)[:4]
    for tokens, label in _PROOF_HINTS:
        if any(token in (text or '') for token in tokens):
            hits.append(label)
    return _dedupe(hits)[:3]


def _num(value: float | None):
    if value is None:
        return None
    return int(value) if float(value).is_integer() else round(float(value), 2)


def _collapse_cjk(text: str) -> str:
    cleaned = re.sub(r'(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])', '', text or '')
    cleaned = re.sub(r'(?<=[0-9])\s+(?=[\u4e00-\u9fa5])', '', cleaned)
    cleaned = re.sub(r'(?<=[\u4e00-\u9fa5])\s+(?=[0-9])', '', cleaned)
    cleaned = re.sub(r'\s+(?=[（(])', '', cleaned)
    cleaned = re.sub(r'(?<=[（(])\s+|\s+(?=[）)])', '', cleaned)
    return re.sub(r'\s+', ' ', cleaned).strip()


def _clean_title(text: str) -> str:
    return _collapse_cjk(text).strip(' 　:：,，、;；.。')


def _valid_title(title: str) -> bool:
    if not title or len(title) < 2 or len(title) > 30:
        return False
    if title in _SKIP_TITLE_WORDS or any(title == word for word in _SKIP_TITLE_WORDS):
        return False
    if _NUMBERING_RE.match(title):
        return False
    if any(bad in title for bad in ('最高', '最多', '满分', '得分', '分值')):
        return False
    if re.search(r'\d+(?:\.\d+)?\s*分', title):
        return False
    return True


def _split_cells(line: str) -> list[str]:
    stripped = line.strip()
    if not stripped.startswith('|'):
        return []
    return [cell.strip() for cell in stripped.strip('|').split('|')]


def _is_separator(cells: list[str]) -> bool:
    filled = [cell for cell in cells if cell]
    return bool(filled) and all(re.fullmatch(r':?-{2,}:?', cell.replace(' ', '')) for cell in filled)


def _parse_rows(text: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in (text or '').splitlines():
        cells = _split_cells(line)
        if not cells or _is_separator(cells):
            continue
        rows.append(cells)
    return rows


def _header_mapping(row: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for col, cell in enumerate(row):
        cleaned = re.sub(r'\s+', '', cell or '')
        if not cleaned:
            continue
        if 'title' not in mapping and any(hint in cleaned for hint in _HEADER_TITLE):
            mapping['title'] = col
        elif 'criteria' not in mapping and any(hint in cleaned for hint in _HEADER_CRITERIA):
            mapping['criteria'] = col
        elif 'score' not in mapping and any(hint in cleaned for hint in _HEADER_SCORE):
            mapping['score'] = col
        elif 'dimension' not in mapping and any(hint in cleaned for hint in _HEADER_DIMENSION):
            mapping['dimension'] = col
        elif 'clause' not in mapping and any(hint in cleaned for hint in _HEADER_CLAUSE):
            mapping['clause'] = col
    return mapping


def _find_header(rows: list[list[str]]) -> tuple[dict[str, int], int]:
    for index, row in enumerate(rows[:3]):
        if any(_SCORE_IN_CELL_RE.search(cell) for cell in row):
            continue
        mapping = _header_mapping(row)
        if 'title' in mapping or 'criteria' in mapping or 'score' in mapping:
            return mapping, index + 1
    return {}, 0


def _cell(cells: list[str], col: int | None) -> str:
    if col is None or col < 0 or col >= len(cells):
        return ''
    return cells[col] or ''


def _score_from_cell(text: str) -> float | None:
    text = (text or '').strip()
    if not text:
        return None
    values: list[float] = []
    for match in _PAREN_RANGE_RE.finditer(text):
        values.extend(float(num) for num in re.findall(r'\d+(?:\.\d+)?', match.group(1)))
    if values:
        return max(values)
    match = _BARE_RANGE_RE.match(text)
    if match:
        return float(match.group(2))
    match = _RANGE_RE.search(text)
    if match:
        return float(match.group(2))
    match = _STANDALONE_SCORE_RE.match(text) or _STANDALONE_PAREN_SCORE_RE.match(text)
    if match:
        return float(match.group(1))
    numbers = [float(num) for num in _SCORE_IN_CELL_RE.findall(text)]
    return max(numbers) if numbers else None


_BARE_NUMBER_RE = re.compile(r'^\s*(\d+(?:\.\d+)?)\s*$')


def _score_from_mapped_cell(text: str) -> float | None:
    """Score from an explicitly mapped 分值 cell; bare numbers count as points."""
    value = _score_from_cell(text)
    if value is not None:
        return value
    match = _BARE_NUMBER_RE.match(text or '')
    return float(match.group(1)) if match else None


def _score_from_text(text: str) -> float | None:
    values = [float(match.group(1)) for match in _MAX_RE.finditer(text or '')]
    if values:
        return max(values)
    range_match = _RANGE_RE.search(text or '')
    if range_match:
        return float(range_match.group(2))
    numbers = [float(num) for num in _SCORE_IN_CELL_RE.findall(text or '')]
    return max(numbers) if numbers else None


def _looks_like_score_cell(cell: str) -> float | None:
    stripped = (cell or '').strip()
    if not stripped or len(stripped) > 20:
        return None
    if any(punct in stripped for punct in '。；;，,'):
        return None
    return _score_from_cell(stripped)


def _find_score_cell_positional(cells: list[str]) -> float | None:
    found: float | None = None
    for cell in cells:
        value = _looks_like_score_cell(cell)
        if value is not None:
            found = value
    return found


def _looks_like_title_cell(cell: str) -> bool:
    cleaned = _clean_title(cell)
    if not cleaned or len(cleaned) > 14:
        return False
    if any(punct in cleaned for punct in '。；;，,：:'):
        return False
    if re.search(r'\d+(?:\.\d+)?\s*分', cleaned):
        return False
    if _NUMBERING_RE.match(cleaned) or _looks_like_score_cell(cleaned) is not None:
        return False
    if cleaned in _SKIP_TITLE_WORDS:
        return False
    return True


def _find_title_cell_positional(cells: list[str]) -> str:
    for cell in cells:
        if _looks_like_title_cell(cell):
            return cell
    return ''


def _package_label(raw: str) -> str:
    return normalize_package_token(raw) or f'第{raw}包'


_DUPLICATE_IDENTITY_NOTE = '同组同名评分项存在重复或歧义，已分别保留，请人工核对评分身份'


def _criteria_compatible(left: str, right: str) -> bool:
    a = re.sub(r'\s+', '', left or '')
    b = re.sub(r'\s+', '', right or '')
    if not a or not b:
        return True
    return a in b or b in a


def _finalize(entry: dict) -> dict:
    criteria = re.sub(r'\s+', ' ', entry.get('criteria_raw') or '').strip()
    max_score = entry.get('max_score')
    tiers = parse_tiers(criteria, max_score)
    proofs = extract_proof_requirements(f"{entry.get('title') or ''} {criteria}")
    source = {
        'block_id': entry.get('block_id'),
        'page': entry.get('page'),
        'section_path': entry.get('section_path') or [],
    }
    return {
        'title': entry['title'],
        'max_score': _num(max_score),
        'dimension': _clean_title(entry.get('dimension') or '') if entry.get('dimension') else '',
        'group': entry.get('group') or '',
        'clause': entry.get('clause') or '',
        'occurrence': entry.get('occurrence'),
        'identity_conflict': bool(entry.get('identity_conflict')),
        'review_note': entry.get('review_note') or '',
        'criteria_raw': criteria[:2000],
        'tiers': tiers,
        'proof_requirements': proofs,
        'source': source,
    }


_INLINE_TITLE_PAREN_SCORE_RE = re.compile(r'^(.{2,30}?)\s*[（(]\s*(\d+(?:\.\d+)?)\s*分?\s*[）)]\s*$')
_INLINE_TITLE_BANG_SCORE_RE = re.compile(r'^(.{2,30}?)\s*[：: ]+\s*(\d+(?:\.\d+)?)\s*分\s*$')
_INLINE_HEADER_SUBCELLS = {
    '序号', '主客观项', '分值', '评分标准', '评分标准说明', '分值范围',
    '评分因素', '评审标准', '评审因素', '权重', '满分', '分值设定',
}


def _has_inline_flat_header(text: str) -> bool:
    for raw in (text or '').splitlines():
        compact = re.sub(r'\s+', '', raw)
        if '|' in raw:
            continue
        if ('评审因素' in compact or '评分因素' in compact) and '分值' in compact and (
            '评分标准' in compact or '评审标准' in compact
        ):
            return True
    return False


def _is_flat_score_token(token: str) -> bool:
    value = token.strip()
    if _STANDALONE_SCORE_RE.match(value):
        return True
    if _BARE_NUMBER_RE.match(value):
        return 0 <= float(value) <= 100
    return False


def _flat_token_score(token: str) -> float | None:
    value = token.strip()
    match = _STANDALONE_SCORE_RE.match(value)
    if match:
        return float(match.group(1))
    if _BARE_NUMBER_RE.match(value):
        num = float(value)
        if 0 <= num <= 100:
            return num
    return None


def _looks_like_flat_caption(text: str) -> bool:
    value = (text or '').strip()
    if len(value) < 2 or len(value) > 30:
        return False
    if any(ch in value for ch in '。；;\n'):
        return False
    if _is_flat_score_token(value) or value in _INLINE_HEADER_SUBCELLS:
        return False
    if any(bad in value for bad in ('最高', '最多', '满分', '得分', '分值', '区间打分', '勾选打分')):
        return False
    return _valid_title(_clean_title(value))


def _match_inline_record_start(tokens: list[str], index: int, *, _seq_depth: int = 0):
    """Match one record start at ``index`` -> (title, dimension, score, criteria_start) | None."""
    if index >= len(tokens):
        return None
    token = tokens[index]
    if re.match(r'^注\s*[：:]', token):
        return None
    if _seq_depth < 2 and (
        re.match(r'^\d{1,3}[.、]?$', token) or _NUMBERING_RE.match(token)
    ) and index + 1 < len(tokens) and not _is_flat_score_token(tokens[index + 1]):
        nxt = tokens[index + 1]
        if not re.match(r'^注\s*[：:]', nxt) and nxt not in _INLINE_HEADER_SUBCELLS:
            return _match_inline_record_start(tokens, index + 1, _seq_depth=_seq_depth + 1)
    for pattern in (_INLINE_TITLE_PAREN_SCORE_RE, _INLINE_TITLE_BANG_SCORE_RE):
        m = pattern.match(token)
        if m and _looks_like_flat_caption(m.group(1)):
            return _clean_title(m.group(1)), '', float(m.group(2)), index + 1
    if _is_flat_score_token(token):
        return None
    if _looks_like_flat_caption(token):
        if index + 1 < len(tokens) and _is_flat_score_token(tokens[index + 1]):
            return _clean_title(token), '', _flat_token_score(tokens[index + 1]), index + 2
        if (
            index + 2 < len(tokens)
            and _is_flat_score_token(tokens[index + 2])
            and _looks_like_flat_caption(tokens[index + 1])
        ):
            second = tokens[index + 1]
            if re.search(r'(?:部分|类别|模块|方面|因素|评审)$', token) or not re.search(
                r'(?:部分|类别|模块|方面|因素|评审)$', second,
            ):
                return _clean_title(second), _clean_title(token), _flat_token_score(tokens[index + 2]), index + 3
    return None


def _items_from_inline_flat_lines(lines: list[str], header_pos: int) -> list[dict]:
    tokens = [line.strip() for line in lines[header_pos + 1:] if line.strip()]
    cut = len(tokens)
    for idx, token in enumerate(tokens):
        if re.match(r'^注\s*[：:]', token) or token == '注':
            cut = idx
            break
    tokens = tokens[:cut]
    lead = 0
    while lead < len(tokens) and tokens[lead] in _INLINE_HEADER_SUBCELLS:
        lead += 1
    tokens = tokens[lead:]

    entries: list[dict] = []
    cursor = 0
    current_dimension = ''
    while cursor < len(tokens):
        matched = _match_inline_record_start(tokens, cursor)
        if not matched:
            cursor += 1
            continue
        title, dimension, score, crit_start = matched
        dimension = dimension or current_dimension
        current_dimension = dimension or current_dimension
        crit_lines: list[str] = []
        j = crit_start
        while j < len(tokens):
            nxt = _match_inline_record_start(tokens, j)
            if nxt is not None:
                is_seq_boundary = bool(
                    re.match(r'^\d{1,3}[.、]?$', tokens[j]) or _NUMBERING_RE.match(tokens[j])
                )
                if crit_lines or is_seq_boundary:
                    break
            crit_lines.append(tokens[j])
            j += 1
        criteria = ' '.join(crit_lines).strip()
        if score is None:
            score = _score_from_text(criteria)
        if score is not None and _valid_title(title):
            entries.append({
                'title': title,
                'max_score': score,
                'dimension': dimension,
                'criteria_raw': criteria,
            })
        cursor = j if j > cursor else cursor + 1
    return entries


def _items_from_flat_block(block: dict) -> tuple[list[dict], str]:
    """Parse scoring table flattened into plain text (docx2python has no table blocks)."""
    text = block.get('text') or ''
    lines = [re.sub(r'\s+', ' ', line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    package = ''
    for prefix in lines[:10]:
        tokens = package_tokens(prefix)
        if len(prefix.strip()) <= 16 and tokens:
            package = tokens[-1]
            break
    inline_header_pos = next(
        (
            i for i, line in enumerate(lines)
            if '|' not in line and (
                ('评审因素' in line.replace(' ', '') or '评分因素' in line.replace(' ', ''))
                and '分值' in line.replace(' ', '')
                and ('评分标准' in line.replace(' ', '') or '评审标准' in line.replace(' ', ''))
            )
        ),
        -1,
    )
    if inline_header_pos >= 0:
        return _items_from_inline_flat_lines(lines, inline_header_pos), package
    try:
        header_pos = next(
            index for index, line in enumerate(lines)
            if line.replace(' ', '') == '评审因素' and any(
                '评分标准' in other or '分值' in other for other in lines[index:index + 4]
            )
        )
    except StopIteration:
        return [], ''
    start = header_pos + 1
    while start < len(lines) and lines[start].replace(' ', '') in {
        '主客观项', '评分标准说明', '分值范围', '评分因素', '评分标准', '评审标准', '分值', '序号',
    }:
        start += 1
    package = ''
    for line in lines[:header_pos]:
        tokens = package_tokens(line)
        if len(line.strip()) <= 16 and tokens:
            package = tokens[-1]

    entries: list[dict] = []
    pending_shorts: list[str] = []
    criteria_lines: list[str] = []
    dimension = ''

    def _flush(marker: str | None) -> None:
        nonlocal pending_shorts, criteria_lines, dimension
        if pending_shorts:
            title = pending_shorts[-1]
            if len(pending_shorts) >= 2:
                dimension = _clean_title(pending_shorts[-2])
            criteria = ' '.join(criteria_lines).strip()
            score: float | None = None
            if marker is not None:
                numbers = [float(num) for num in re.findall(r'\d+(?:\.\d+)?', marker)]
                score = max(numbers) if numbers else None
            if score is None:
                score = _score_from_text(criteria)
            cleaned_title = _clean_title(title)
            if score is not None and _valid_title(cleaned_title):
                entries.append({
                    'title': cleaned_title,
                    'max_score': score,
                    'dimension': dimension,
                    'criteria_raw': criteria,
                    'block_id': block.get('id'),
                    'page': block.get('page'),
                    'section_path': block.get('section_path') or [],
                })
        pending_shorts, criteria_lines = [], []

    for index, line in enumerate(lines[start:]):
        stripped = line.strip()
        if _FLAT_SCORE_RE.match(stripped):
            _flush(stripped)
            continue
        is_short = len(stripped) <= 24 and not any(punct in stripped for punct in '。；;')
        if is_short and not criteria_lines and not entries and not pending_shorts and stripped.startswith('注'):
            break
        if is_short and criteria_lines:
            next_line = lines[start + index + 1] if start + index + 1 < len(lines) else ''
            looks_new_title = (
                len(stripped) <= 14
                and _valid_title(_clean_title(stripped))
                and not re.match(r'^[（(]?\d+[.、)）]', stripped)
                and (len(next_line) > 24 or next_line.startswith(stripped))
            )
            if looks_new_title:
                _flush(None)
                pending_shorts.append(stripped)
                continue
        if is_short and not criteria_lines:
            pending_shorts.append(stripped)
        else:
            criteria_lines.append(stripped)
    if pending_shorts and criteria_lines:
        _flush(None)
    return entries, package


def _expand_inline_pipe_tables(blocks: list[dict]) -> list[dict]:
    """Also parse markdown-like ``| ... |`` rows embedded inside non-table blocks."""
    expanded: list[dict] = []
    for block in blocks or []:
        expanded.append(block)
        text = block.get('text') or ''
        if (block.get('type') or '') == 'table' or '|' not in text:
            continue
        pipe_lines = [
            line.strip() if line.strip().startswith('|') else f'| {line.strip()} |'
            for line in text.splitlines() if '|' in line and line.strip()
        ]
        if len(pipe_lines) < 2:
            continue
        pipe_text = '\n'.join(pipe_lines)
        rows = _parse_rows(pipe_text)
        mapping, start = _find_header(rows)
        if mapping and 'title' in mapping and 'score' in mapping and start < len(rows):
            expanded.append({
                **block,
                'id': f"{block.get('id') or 'blk'}_inline_table",
                'type': 'table',
                'text': pipe_text,
                'inline_table': True,
            })
    return expanded


def scoring_items_from_blocks(blocks: list[dict]) -> list[dict]:
    """Extract scoring items from parsed document blocks (deterministic, no LLM)."""
    blocks = _expand_inline_pipe_tables(blocks)
    entries: list[dict] = []
    by_key: dict[tuple[str, str, str, str], list[int]] = {}
    last_index: int | None = None
    last_block_index = -99
    pending_row: dict | None = None
    current_dimension = ''
    pending_package = ''
    current_group = ''
    group_index = 0
    group_has_items = False
    scoring_roots: set[str] = set()

    def _start_group(label: str = '') -> None:
        nonlocal group_index, current_group, group_has_items, pending_package, pending_row
        group_index += 1
        current_group = label or pending_package or f'评分表{group_index}'
        group_has_items = False
        pending_package = ''
        pending_row = None

    def _append(
        title: str, score: float, criteria: str, dimension: str, block: dict,
        block_index: int, *, clause: str = '',
    ) -> None:
        nonlocal last_index, last_block_index, group_has_items
        identity = (
            current_group,
            re.sub(r'\s+', '', dimension or ''),
            re.sub(r'\s+', '', clause or ''),
            re.sub(r'\s+', '', title or ''),
        )
        candidates = by_key.get(identity) or []
        for idx in candidates:
            existing = entries[idx]
            same_score = (
                existing.get('max_score') is not None
                and score is not None
                and float(existing['max_score']) == float(score)
            )
            if same_score and _criteria_compatible(existing.get('criteria_raw') or '', criteria):
                # Clearly the same item (repeated row / page-split duplicate): keep one.
                if len(criteria) > len(existing['criteria_raw']):
                    existing['criteria_raw'] = criteria[:2000]
                last_index = idx
                last_block_index = block_index
                return
        entry = {
            'title': title,
            'max_score': score,
            'dimension': dimension or '',
            'clause': clause or '',
            'group': current_group,
            'criteria_raw': criteria[:2000],
            'block_id': block.get('id'),
            'page': block.get('page'),
            'section_path': block.get('section_path') or [],
        }
        if candidates:
            # Same group/dimension/clause/title but incompatible score or criteria:
            # uncertain duplicate — keep every item and flag both for manual review.
            for position, idx in enumerate(candidates, start=1):
                entries[idx]['occurrence'] = position
                entries[idx]['identity_conflict'] = True
                if not entries[idx].get('review_note'):
                    entries[idx]['review_note'] = _DUPLICATE_IDENTITY_NOTE
            entry['occurrence'] = len(candidates) + 1
            entry['identity_conflict'] = True
            entry['review_note'] = _DUPLICATE_IDENTITY_NOTE
            candidates.append(len(entries))
        else:
            by_key[identity] = [len(entries)]
        entries.append(entry)
        group_has_items = True
        last_index = len(entries) - 1
        last_block_index = block_index

    for block_index, block in enumerate(blocks or []):
        text = block.get('text') or ''
        if (block.get('type') or '') != 'table':
            path = block.get('section_path') or []
            root = path[0] if path else ''
            if not root or any(key in root for key in ('评标', '评分', '评审', '定标')):
                found = package_tokens(text)
                if found:
                    pending_package = found[0]
            if '评审因素' in text and (
                '区间打分' in text or '勾选打分' in text or _has_inline_flat_header(text)
            ):
                flat_entries, package = _items_from_flat_block(block)
                if flat_entries:
                    _start_group(package)
                    for entry in flat_entries:
                        _append(
                            entry['title'], entry['max_score'], entry['criteria_raw'],
                            entry.get('dimension') or '', block, block_index,
                            clause=entry.get('clause') or '',
                        )
            continue
        if '|' not in text:
            continue
        if not any(keyword in text for keyword in ('分', '评分', '评审', '评标')):
            continue
        rows = _parse_rows(text)
        if not rows:
            continue
        path = block.get('section_path') or []
        root = path[0] if path else ''
        mapping, start = _find_header(rows)
        if mapping:
            if not block.get('inline_table') and root and not any(key in root for key in ('评标', '评分', '评审', '定标')):
                continue
            if group_has_items or not current_group:
                _start_group()
            pending_row = None
            if root:
                scoring_roots.add(root)
        elif root not in scoring_roots:
            continue
        for cells in rows[start:]:
            nonempty = [cell for cell in cells if cell and cell.strip()]
            if not nonempty:
                continue
            full_text = ' '.join(nonempty)
            title_cell = _cell(cells, mapping.get('title')) if mapping else ''
            score_cell = _cell(cells, mapping.get('score')) if mapping else ''
            dim_cell = _cell(cells, mapping.get('dimension')) if mapping else ''
            clause_cell = _cell(cells, mapping.get('clause')) if mapping else ''
            clause = re.sub(r'\s+', '', clause_cell)
            if any(word in title_cell for word in ('分值构成', '总分', '合计')):
                continue
            if dim_cell.strip():
                current_dimension = _clean_title(dim_cell)
            criteria_col = mapping.get('criteria') if mapping else None
            if criteria_col is not None and criteria_col < len(cells) and cells[criteria_col].strip():
                excluded = {
                    mapping.get('title'), mapping.get('score'),
                    mapping.get('dimension'), mapping.get('clause'),
                }
                criteria_cells = [
                    cell for index, cell in enumerate(cells)
                    if index >= criteria_col and index not in excluded and cell.strip()
                ]
                if not criteria_cells:
                    criteria_cells = [cells[criteria_col]]
            else:
                skip_cols = {
                    mapping.get('title'), mapping.get('score'),
                    mapping.get('dimension'), mapping.get('clause'),
                } if mapping else set()
                criteria_cells = [
                    cell for index, cell in enumerate(cells)
                    if index not in skip_cols and cell.strip()
                    and not _NUMBERING_RE.match(cell.strip().replace(' ', ''))
                ]
            structured_score = bool(score_cell.strip())
            focus_text = ' '.join(part for part in ([title_cell] if title_cell.strip() else []) + criteria_cells).strip()
            if not focus_text:
                continue

            if not structured_score:
                sub_matches = [
                    match for match in _SUBITEM_RE.finditer(focus_text)
                    if _valid_title(_clean_title(match.group(1)))
                ]
                if not sub_matches and focus_text != full_text:
                    sub_matches = [
                        match for match in _SUBITEM_RE.finditer(full_text)
                        if _valid_title(_clean_title(match.group(1)))
                    ]
                    if sub_matches:
                        focus_text = full_text
                if sub_matches:
                    row_dimension = dim_cell.strip() if dim_cell.strip() and not _SUBITEM_RE.search(dim_cell) else ''
                    prefix = focus_text[:sub_matches[0].start()].strip(' 　:：,，')
                    if prefix and 2 <= len(prefix) <= 8 and not re.search(r'\d', prefix):
                        row_dimension = prefix
                    if not row_dimension and title_cell.strip() and not _SUBITEM_RE.search(title_cell):
                        candidate = _clean_title(title_cell)
                        if len(candidate) <= 8 and _valid_title(candidate):
                            row_dimension = candidate
                    if row_dimension:
                        current_dimension = _clean_title(row_dimension)
                    for index, match in enumerate(sub_matches):
                        name = _clean_title(match.group(1))
                        score = float(match.group(2))
                        end = sub_matches[index + 1].start() if index + 1 < len(sub_matches) else len(focus_text)
                        criteria = focus_text[match.end():end].strip(' 　:：')
                        dimension = row_dimension or current_dimension
                        if any(key in name for key in ('价格', '报价')):
                            dimension = '价格'
                        _append(
                            name, score, criteria, dimension, block, block_index,
                            clause=clause,
                        )
                    pending_row = None
                    continue

            score = _score_from_mapped_cell(score_cell) if structured_score else None
            title = _clean_title(title_cell) if title_cell.strip() else ''
            if score is None or not _valid_title(title):
                positional_score = _find_score_cell_positional(cells)
                if score is None and positional_score is not None:
                    score = positional_score
                if not _valid_title(title):
                    positional_title = _find_title_cell_positional(cells)
                    if positional_title:
                        title = _clean_title(positional_title)
            if not _valid_title(title):
                # Continuation across a page-split table (e.g. 安徽 第1包 价格分:
                # title/criteria on p.66, "（30分）" and formula tail on p.67).
                if pending_row and block_index - pending_row['block_index'] <= 6:
                    cont_score = _find_score_cell_positional(cells)
                    cont_cells = [
                        cell for cell in cells
                        if cell.strip() and _looks_like_score_cell(cell) is None
                    ]
                    cont_text = ' '.join(cont_cells).strip()
                    if cont_score is None:
                        cont_score = _score_from_text(cont_text)
                    if cont_score is not None:
                        merged = f"{pending_row['criteria']} {cont_text}".strip()
                        dimension = pending_row['dimension']
                        if any(key in pending_row['title'] for key in ('价格', '报价')):
                            dimension = '价格'
                        _append(
                            pending_row['title'], cont_score, merged, dimension,
                            pending_row['block'], block_index,
                            clause=pending_row.get('clause') or '',
                        )
                        pending_row = None
                        continue
                # Continuation row from a page-split table (e.g. "⑤安全培训保障；每提供一项得1分").
                last_lines_like_price = bool(re.search(r'(统一采用|计算公式|基准价|评标基准值)', focus_text))
                looks_continuation = (
                    any(hint in focus_text for hint in _CONTINUATION_HINTS[:10])
                    or '得' in focus_text
                    or '本项' in focus_text
                )
                if (
                    looks_continuation and not last_lines_like_price
                    and last_index is not None and block_index - last_block_index <= 6
                ):
                    merged = f"{entries[last_index]['criteria_raw']} {focus_text}".strip()
                    entries[last_index]['criteria_raw'] = merged[:2000]
                elif pending_row and block_index - pending_row['block_index'] <= 4:
                    cont_cells = [
                        cell for cell in cells
                        if cell.strip() and _looks_like_score_cell(cell) is None
                    ]
                    extra = ' '.join(cont_cells).strip()
                    if len(extra) >= 8:
                        pending_row['criteria'] = f"{pending_row['criteria']} {extra}".strip()[:2000]
                continue
            if score is None:
                score = _score_from_text(full_text)
            if score is None:
                # Keep a truncated first-page row; a following table fragment may
                # carry the score cell and the rest of the criteria.
                criteria_text = ' '.join(criteria_cells).strip() or focus_text
                if criteria_text.startswith(title):
                    criteria_text = criteria_text[len(title):].strip(' 　:：') or focus_text
                if len(criteria_text) >= 8:
                    pending_row = {
                        'title': title,
                        'criteria': criteria_text[:2000],
                        'dimension': dim_cell.strip() or current_dimension,
                        'clause': clause,
                        'block': block,
                        'block_index': block_index,
                    }
                continue
            pending_row = None
            criteria = ' '.join(criteria_cells).strip()
            if not criteria:
                criteria = focus_text if focus_text != title else full_text
            _append(
                title, score, criteria, dim_cell.strip() or current_dimension,
                block, block_index, clause=clause,
            )

    return [_finalize(entry) for entry in entries]