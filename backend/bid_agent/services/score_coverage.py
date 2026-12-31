"""Map scoring requirements to outline sections and measure coverage."""
from __future__ import annotations

import math
import re
from typing import Any

from bid_agent.core.package_scope import (
    SCOPE_GENERAL,
    SCOPE_MULTI,
    SCOPE_SINGLE,
    SCOPE_UNKNOWN,
    parse_clause_field_key,
    package_tokens,
    requirement_scope,
    section_allows_scope,
    section_scope_info,
)


def parse_score_value(text: str | None, *, allow_bare: bool = True) -> float | None:
    """Parse a score from human-confirmed values, criteria, or titles.

    Returns ``None`` only when no numeric score exists; ``0`` is a valid score
    and callers must check ``is None`` instead of truthiness.
    ``allow_bare=False`` disables the bare-number fullmatch branch so section
    numbers in titles (``7.1`` / ``2.2.2``) are never read as score points.
    """
    raw = str(text or '').strip()
    if not raw:
        return None
    direct = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(分?)', raw)
    if direct and (allow_bare or direct.group(2) == '分'):
        return float(direct.group(1))
    for pattern in (
        r'满分\s*[:：]?\s*(\d+(?:\.\d+)?)\s*分?',
        r'最高(?:得|为)?\s*[:：]?\s*(\d+(?:\.\d+)?)\s*分?',
        r'(?:分值|得分|总分)\s*[:：]?\s*(\d+(?:\.\d+)?)',
        r'(\d+(?:\.\d+)?)\s*分',
    ):
        match = re.search(pattern, raw)
        if match:
            return float(match.group(1))
    return None


def format_score(score: float | int | None) -> str:
    if score is None:
        return ''
    value = float(score)
    if math.isnan(value) or math.isinf(value):
        return ''
    number = int(value) if value.is_integer() else round(value, 2)
    return f'{number}分'


def is_structured_scoring_item(item: dict) -> bool:
    """Whether a ``category=scoring`` record is an actionable scoring item.

    Canonical scoring-table items carry ``field_key=score:...``.  Non-table items
    (manual or LLM/refined entries) must carry an explicit score in their
    ``normalized_value`` or title.  Coarse section snippets classified as scoring
    (``field_key=None``, ``normalized_value=None``, e.g. ``7.1`` or ``1. 评标方法``)
    are chapter-level noise, not scoring criteria: keeping them out of scoring
    matrices, outlines and score coverage prevents fake scores like ``7.1分`` and
    keeps them from bypassing requirement checks as ``category='scoring'``.
    """
    category = item.get('category')
    if category is None:
        category = item.get('requirement_category')
    if category != 'scoring':
        return False
    field_key = str(item.get('field_key') or item.get('requirement_field_key') or '').strip()
    if field_key.startswith('score:'):
        return True
    value = item.get('normalized_value') if item.get('normalized_value') is not None else item.get('requirement_value')
    if parse_score_value(value) is not None:
        return True
    title = item.get('title') if item.get('title') is not None else item.get('requirement_title')
    return parse_score_value(title, allow_bare=False) is not None


def normalize_group(value: str | None) -> str:
    return re.sub(r'\s+', '', str(value or ''))


def group_from_field_key(field_key: str | None) -> str:
    raw = str(field_key or '')
    if raw.startswith('clause:'):
        info = parse_clause_field_key(raw)
        if info.get('scope') == SCOPE_SINGLE and info.get('packages'):
            return info['packages'][0]
        # Multi-package / general / unknown clauses have no single group label;
        # callers must use ``requirement_scope`` for structural comparisons.
        return ''
    if not raw.startswith('score:'):
        return ''
    parts = raw.split(':', 2)
    if len(parts) < 2:
        return ''
    group = normalize_group(parts[1])
    return '' if group in ('', 'default', 'general') else group


def group_from_title(title: str | None) -> str:
    info = section_scope_info(title)
    if info['scope'] == SCOPE_SINGLE and info['packages']:
        return info['packages'][0]
    if info['scope'] == SCOPE_MULTI and info['packages']:
        return ','.join(info['packages'])
    if info['scope'] == SCOPE_GENERAL:
        return '通用'
    if info['scope'] == SCOPE_UNKNOWN:
        return ''
    return ''


def is_active_for_generation(record: dict) -> bool:
    """Whether a requirement/matrix row may be used for current generation.

    Rejected rows and scoring candidates awaiting conflict review stay in
    history for auditability, but must not feed evidence or current responses.
    """
    category = record.get('category')
    if category is None:
        category = record.get('requirement_category')
    status = record.get('review_status')
    if status is None:
        status = record.get('requirement_review_status')
    if status == 'rejected':
        return False
    if category == 'scoring' and status == 'conflict':
        return False
    return True


def scoring_matrix_from_requirements(items: list[dict]) -> list[dict]:
    rows: list[dict] = []
    for index, item in enumerate(items):
        if item.get('category') != 'scoring':
            continue
        # Rejected decisions and preserved legacy candidates awaiting manual
        # confirmation (conflict) must not enter auto-generated outlines.
        if item.get('review_status') in {'rejected', 'conflict'}:
            continue
        if not is_structured_scoring_item(item):
            continue
        title = (item.get('title') or item.get('field_key') or f'评分项{index + 1}').strip()
        value = (item.get('normalized_value') or '').strip()
        criteria = (item.get('raw_text') or value).strip()
        score = parse_score_value(value)
        if score is None:
            score = parse_score_value(criteria, allow_bare=False)
        if score is None:
            score = parse_score_value(title, allow_bare=False)
        rows.append({
            'seq': len(rows) + 1,
            'requirement_item_id': item.get('id'),
            'field_key': item.get('field_key'),
            'item': title,
            'score': score,
            'criteria': criteria[:800],
            'suggested_section': _suggest_section(title, criteria[:800]),
            'review_status': item.get('review_status') or 'draft',
        })
    return rows


def clause_chapter(item: dict) -> tuple[str, str, str] | None:
    """Stable target for a scoped clause, under its existing volume."""
    if not str(item.get('field_key') or '').startswith('clause:') or not is_active_for_generation(item):
        return None
    info = requirement_scope(item)
    if info['scope'] not in {SCOPE_SINGLE, SCOPE_MULTI, SCOPE_GENERAL}:
        return None
    packages = sorted(set(info['packages']))
    group = '、'.join(packages) or '通用'
    parent = {
        'qualification': 'qualification', 'commercial': 'commercial', 'technical': 'technical',
        'rejection': 'other',
    }.get(item.get('category'), 'other')
    suffix = {'qualification': '资格', 'commercial': '商务', 'technical': '技术', 'other': '合规'}[parent]
    label = f'{group}{suffix}条款逐条响应' if packages else f'通用条款（{suffix}）逐条响应'
    return parent, f'{parent}_clauses_{group}', label


def build_aligned_outline(
    *,
    project_name: str,
    scoring_rows: list[dict],
    extra_sections: list[str] | None = None,
    clause_items: list[dict] | None = None,
) -> dict[str, Any]:
    chapters = [
        {'id': 'cover', 'title': '封面与投标函', 'level': 1, 'children': []},
        {'id': 'qualification', 'title': '资格证明文件', 'level': 1, 'children': []},
        {'id': 'commercial', 'title': '商务响应', 'level': 1, 'children': []},
        {'id': 'technical', 'title': '技术响应与实施方案', 'level': 1, 'children': []},
        {'id': 'pricing', 'title': '报价与价格组成', 'level': 1, 'children': []},
        {'id': 'other', 'title': '其他材料', 'level': 1, 'children': []},
    ]
    by_id = {item['id']: item for item in chapters}
    field_key_mapping: dict[str, str] = {}
    requirement_mapping: dict[str, str] = {}
    scoring_sections: dict[str, dict] = {}
    explicit_title_mapping: dict[str, str] = {}
    for row in scoring_rows:
        parent_id = row.get('suggested_section') or 'technical'
        parent = by_id.get(parent_id) or by_id['technical']
        child_id = f"score_{row['seq']}"
        score = row.get('score')
        score_suffix = f"（{format_score(score)}）" if score is not None else ''
        item_scope = requirement_scope({
            'field_key': row.get('field_key'),
            'title': row.get('item'),
            'category': 'scoring',
        })
        display_item = str(row['item'])
        if item_scope.get('scope') == SCOPE_SINGLE and item_scope.get('packages'):
            pkg_label = str(item_scope['packages'][0])
            title_packages = set(section_scope_info(display_item).get('packages') or [])
            if pkg_label not in title_packages:
                display_item = f'{display_item}（{pkg_label}）'
        parent['children'].append({
            'id': child_id,
            'title': f"{display_item}{score_suffix}",
            'level': 2,
            'children': [],
            'scoring_item': row['item'],
        })
        if row.get('field_key'):
            field_key_mapping[str(row['field_key'])] = child_id
        if row.get('requirement_item_id'):
            requirement_mapping[str(row['requirement_item_id'])] = child_id
        explicit_title_mapping[str(row['item'])] = child_id
        scoring_sections[child_id] = {
            'field_key': row.get('field_key'),
            'requirement_item_id': row.get('requirement_item_id'),
            'item': row.get('item'),
            'group': group_from_field_key(row.get('field_key')) or group_from_title(row.get('item')),
            'score': score,
        }
    targets = {target for item in clause_items or [] if (target := clause_chapter(item))}
    for parent, key, title in sorted(targets):
        by_id[parent]['children'].append({'id': key, 'title': title, 'level': 2, 'children': []})
    for title in extra_sections or []:
        if title and all(title not in chapter['title'] for chapter in chapters):
            chapters.append({
                'id': f'extra_{len(chapters) + 1}',
                'title': title,
                'level': 1,
                'children': [],
            })

    lines = [f'# {project_name or "未命名项目"} 投标文件目录（评分对齐）', '']
    section_flat: list[dict] = []
    counter = 0
    for chapter in chapters:
        counter += 1
        lines.append(f'{counter}. {chapter["title"]}')
        section_flat.append({
            'section_key': chapter['id'],
            'title': chapter['title'],
            'level': 1,
            'sort_order': len(section_flat),
            'body_markdown': '',
        })
        for child_index, child in enumerate(chapter.get('children') or [], start=1):
            lines.append(f'  {counter}.{child_index} {child["title"]}')
            section_flat.append({
                'section_key': child['id'],
                'title': child['title'],
                'level': 2,
                'sort_order': len(section_flat),
                'body_markdown': '',
            })
    lines.append('')
    coverage = compute_score_coverage(scoring_rows, section_flat)
    coverage['mapping'] = explicit_title_mapping
    valid_section_keys = {section['section_key'] for section in section_flat}
    uncovered = []
    for row in scoring_rows:
        target_key = None
        field_key = str(row.get('field_key') or '')
        req_id = str(row.get('requirement_item_id') or '')
        if field_key and field_key_mapping.get(field_key) in valid_section_keys:
            target_key = field_key_mapping[field_key]
        elif req_id and requirement_mapping.get(req_id) in valid_section_keys:
            target_key = requirement_mapping[req_id]
        elif explicit_title_mapping.get(str(row.get('item'))) in valid_section_keys:
            target_key = explicit_title_mapping[str(row.get('item'))]
        if target_key is None:
            uncovered.append({'item': row.get('item'), 'score': row.get('score')})
    covered = len(scoring_rows) - len(uncovered)
    total = len(scoring_rows)
    coverage['covered'] = covered
    coverage['total'] = total
    coverage['coverage_rate'] = round(covered / total, 4) if total else 1.0
    coverage['uncovered'] = uncovered
    coverage['field_key_mapping'] = field_key_mapping
    coverage['requirement_mapping'] = requirement_mapping
    coverage['scoring_sections'] = scoring_sections
    return {
        'outline_tree': {'chapters': chapters},
        'outline_markdown': '\n'.join(lines),
        'sections': section_flat,
        'scoring_matrix': scoring_rows,
        'score_coverage': coverage,
        'score_mapping': coverage.get('mapping') or {},
    }


def compute_score_coverage(scoring_rows: list[dict], sections: list[dict]) -> dict[str, Any]:
    titles = [str(section.get('title') or '') for section in sections]
    mapping: dict[str, str] = {}
    uncovered: list[dict] = []
    covered = 0
    for row in scoring_rows:
        item = str(row.get('item') or '')
        row_scope = requirement_scope({
            'field_key': row.get('field_key'),
            'title': item,
            'category': 'scoring',
        })
        best_key = None
        best_score = 0.0
        tokens = _tokens(item)
        for section in sections:
            title = str(section.get('title') or '')
            # Never fuzzy-match scoring items across packages and never treat
            # an unknown-scope section as public for a package-scoped item.
            if not section_allows_scope(row_scope, section_scope_info(title)):
                continue
            score = _overlap(tokens, _tokens(title))
            if item and item in title:
                score = max(score, 0.9)
            if score > best_score:
                best_score = score
                best_key = section.get('section_key') or title
        if best_score >= 0.3 and best_key:
            covered += 1
            mapping[item] = str(best_key)
        else:
            uncovered.append({'item': item, 'score': row.get('score'), 'best_score': best_score})
    total = len(scoring_rows)
    rate = (covered / total) if total else 1.0
    return {
        'coverage_rate': round(rate, 4),
        'covered': covered,
        'total': total,
        'uncovered': uncovered,
        'mapping': mapping,
        'section_titles': titles,
    }


def apply_identity_score_mappings(
    coverage: dict[str, Any],
    scoring_rows: list[dict],
    sections: list[dict],
    score_coverage: dict | None,
) -> dict[str, Any]:
    """Overlay persisted identity mappings onto title-based score coverage.

    Title matching alone cannot recognise a package-scoped item whose generated
    section title omitted ``（第X包）``.  Persisted ``requirement_mapping`` and
    ``field_key_mapping`` resolve such rows when the target section still exists
    and does not explicitly belong to a conflicting package.
    """
    from bid_agent.core.package_scope import section_conflicts_scope

    result = dict(coverage)
    section_list = list(sections or [])
    section_by_key = {
        str(section.get('section_key') or section.get('id') or ''): section
        for section in section_list
        if (section.get('section_key') or section.get('id'))
    }
    title_to_key: dict[str, str] = {}
    for section in section_list:
        title = str(section.get('title') or '')
        if title:
            title_to_key.setdefault(title, str(section.get('section_key') or title))

    title_mapping = dict(coverage.get('mapping') or {})
    previous_uncovered = {
        str(item.get('item') or ''): item
        for item in (coverage.get('uncovered') or [])
    }
    req_mapping = (score_coverage or {}).get('requirement_mapping') or {}
    fk_mapping = (score_coverage or {}).get('field_key_mapping') or {}

    merged_mapping: dict[str, str] = {}
    uncovered: list[dict] = []
    covered = 0
    for row in scoring_rows or []:
        label = str(row.get('item') or '')
        req_id = str(row.get('requirement_item_id') or '')
        fk = str(row.get('field_key') or '')
        row_scope = requirement_scope({
            'field_key': row.get('field_key'),
            'title': label,
            'category': 'scoring',
        })

        chosen_key = None
        # Prefer persisted identity mapping over fuzzy title mapping when valid.
        candidate_key = ''
        if req_id and str(req_mapping.get(req_id) or '') in section_by_key:
            candidate_key = str(req_mapping[req_id])
        elif fk and str(fk_mapping.get(fk) or '') in section_by_key:
            candidate_key = str(fk_mapping[fk])
        if candidate_key:
            sec_info = section_scope_info(str(section_by_key[candidate_key].get('title') or ''))
            if not section_conflicts_scope(row_scope, sec_info):
                chosen_key = candidate_key

        if chosen_key is None:
            existing = title_mapping.get(label)
            existing_key = str(existing or '')
            if existing_key in section_by_key:
                sec_info = section_scope_info(str(section_by_key[existing_key].get('title') or ''))
            elif existing_key in title_to_key:
                existing_key = title_to_key[existing_key]
                sec_info = section_scope_info(str(section_by_key[existing_key].get('title') or ''))
            else:
                existing_key = ''
                sec_info = None
            if existing_key and sec_info is not None and not section_conflicts_scope(row_scope, sec_info):
                chosen_key = existing_key

        if chosen_key:
            covered += 1
            merged_mapping[label] = chosen_key
        else:
            prev = previous_uncovered.get(label) or {}
            uncovered.append({
                'item': label,
                'score': row.get('score'),
                'best_score': prev.get('best_score', 0.0),
            })

    total = int(coverage.get('total') or len(scoring_rows or []))
    result.update({
        'mapping': merged_mapping,
        'covered': covered,
        'uncovered': uncovered,
        'coverage_rate': round((covered / total) if total else 1.0, 4),
    })
    return result


def _suggest_section(title: str, criteria: str) -> str:
    text = f'{title} {criteria}'
    if any(token in text for token in ('报价', '价格', '费用', '折扣')):
        return 'pricing'
    if any(token in text for token in ('资格', '资质', '业绩', '人员', '财务')):
        return 'qualification'
    if any(token in text for token in ('商务', '服务承诺', '售后', '质保')):
        return 'commercial'
    if any(token in text for token in ('技术', '方案', '实施', '功能', '性能', '系统')):
        return 'technical'
    return 'technical'


def _extract_score(text: str | None) -> float | None:
    return parse_score_value(text)


def _tokens(text: str) -> set[str]:
    raw = str(text or '')
    parts = re.findall(r'[\u4e00-\u9fff]{2,}|[A-Za-z0-9]{2,}', raw)
    tokens = {part.lower() for part in parts}
    for token in package_tokens(raw):
        tokens.add(f'package:{token}')
    return tokens


def _overlap(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    inter = len(left & right)
    return inter / max(len(left), 1)
