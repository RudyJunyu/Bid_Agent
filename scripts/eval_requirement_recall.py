#!/usr/bin/env python3
"""Score B07 requirement extract drafts against sample golden annotations.

Usage:
  python scripts/eval_requirement_recall.py \\
    --golden docs/samples/golden/01-anyang-zhengwu-yunwei.json \\
    --requirements-json /tmp/req_anyang.json

  # or fetch from a running API:
  python scripts/eval_requirement_recall.py \\
    --golden docs/samples/golden/01-anyang-zhengwu-yunwei.json \\
    --base-url http://127.0.0.1:8080 \\
    --version-id dv_...
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding='utf-8'))


def fetch_requirements(base_url: str, version_id: str) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}/api/v1/document-versions/{version_id}/requirements"
    with urllib.request.urlopen(url, timeout=60) as response:
        return json.loads(response.read().decode('utf-8'))


def item_text(item: dict[str, Any]) -> str:
    parts = [
        str(item.get('field_key') or ''),
        str(item.get('title') or ''),
        str(item.get('raw_text') or ''),
        str(item.get('normalized_value') or ''),
    ]
    return '\n'.join(parts)


def has_evidence(item: dict[str, Any]) -> bool:
    refs = item.get('source_refs') or []
    return any(
        (ref.get('block_id') or ref.get('section_index') is not None or ref.get('page'))
        for ref in refs
        if isinstance(ref, dict)
    )


def match_needles(text: str, needles: list[str]) -> bool:
    compact_text = re.sub(r'\s+', '', text or '')
    return any(
        needle and re.sub(r'\s+', '', needle) in compact_text
        for needle in needles
    )


def score_overview(items: list[dict[str, Any]], specs: list[dict[str, Any]]) -> dict[str, Any]:
    overview = [item for item in items if item.get('category') == 'overview']
    rows = []
    for spec in specs:
        field_keys = set(spec.get('field_keys') or [])
        candidates = [
            item for item in overview
            if not field_keys or item.get('field_key') in field_keys
        ] or overview
        hit_item = None
        for item in candidates:
            if match_needles(item_text(item), list(spec.get('must_contain_any') or [])):
                hit_item = item
                break
        rows.append({
            'id': spec.get('id'),
            'optional': bool(spec.get('optional')),
            'hit': hit_item is not None,
            'evidence': has_evidence(hit_item) if hit_item else False,
            'value': (hit_item or {}).get('normalized_value') or (hit_item or {}).get('raw_text'),
        })
    required = [row for row in rows if not row['optional']]
    hits = [row for row in required if row['hit']]
    evid = [row for row in hits if row['evidence']]
    return {
        'total_required': len(required),
        'hits': len(hits),
        'recall': (len(hits) / len(required)) if required else 0.0,
        'evidence_on_hits': (len(evid) / len(hits)) if hits else 0.0,
        'rows': rows,
    }


def _count_matched_any(text: str, needles: list[str]) -> int:
    compact_text = re.sub(r'\s+', '', text or '')
    count = 0
    for needle in needles:
        cleaned = re.sub(r'\s+', '', str(needle or ''))
        if cleaned and cleaned in compact_text:
            count += 1
    return count


def _match_all_needles(text: str, needles: list[str]) -> bool:
    compact_text = re.sub(r'\s+', '', text or '')
    return all(bool(str(n or '').strip()) and re.sub(r'\s+', '', str(n)) in compact_text for n in needles)


def score_clauses(
    items: list[dict[str, Any]],
    default_category: str,
    specs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Score qualification/rejection clause recall with strict one-to-one matching.

    - A spec without ``categories`` searches only ``default_category`` (no silent
      cross-category fallback); an explicit ``categories`` list is honored.
    - One extracted item can satisfy at most one golden spec across the call, using
      original ``items`` indices so cross-category pools never double-count.
    - ``must_contain_any`` requires at least one needle and ranks candidates by more
      matched needles (then evidence presence); optional ``must_contain_all``
      additionally requires every listed needle.
    """
    default_pool = [item for item in items if item.get('category') == default_category]
    used: set[int] = set()
    rows = []
    for spec in specs:
        categories = list(spec.get('categories') or [default_category])
        needles_any = list(spec.get('must_contain_any') or [])
        needles_all = list(spec.get('must_contain_all') or [])
        candidates = []
        if needles_any or needles_all:
            for index, item in enumerate(items):
                if index in used or item.get('category') not in categories:
                    continue
                text_value = item_text(item)
                if needles_any and not match_needles(text_value, needles_any):
                    continue
                if needles_all and not _match_all_needles(text_value, needles_all):
                    continue
                any_count = _count_matched_any(text_value, needles_any)
                candidates.append((
                    -any_count,
                    0 if has_evidence(item) else 1,
                    index,
                    item,
                ))
        if candidates:
            candidates.sort(key=lambda entry: entry[:3])
            _, _, chosen_index, hit_item = candidates[0]
            used.add(chosen_index)
        else:
            hit_item = None
        rows.append({
            'id': spec.get('id'),
            'hit': hit_item is not None,
            'evidence': has_evidence(hit_item) if hit_item else False,
            'title': (hit_item or {}).get('title'),
            'category': (hit_item or {}).get('category'),
            'search_categories': categories,
        })
    hits = [row for row in rows if row['hit']]
    evid = [row for row in hits if row['evidence']]
    return {
        'total': len(rows),
        'hits': len(hits),
        'recall': (len(hits) / len(rows)) if rows else 0.0,
        'evidence_on_hits': (len(evid) / len(hits)) if hits else 0.0,
        'one_to_one': True,
        'pool_size': len(default_pool),
        'rows': rows,
    }


def _extract_item_score(item: dict[str, Any]) -> float | None:
    if item.get('max_score') is not None:
        try:
            return float(item['max_score'])
        except (TypeError, ValueError):
            pass
    for key in ('normalized_value', 'title'):
        match = re.search(r'(\d+(?:\.\d+)?)\s*分', str(item.get(key) or ''))
        if match:
            return float(match.group(1))
    return None


def _item_group(item: dict[str, Any]) -> str | None:
    group = str(item.get('group') or '').strip()
    if group:
        return re.sub(r'\s+', '', group)
    field_key = str(item.get('field_key') or '')
    match = re.match(r'score:([^:]+):', field_key)
    if match and match.group(1) not in {'', 'default'}:
        return re.sub(r'\s+', '', match.group(1))
    match = re.search(r'（\s*(第\s*[0-9一二三四五六七八九十]+\s*包)\s*）', str(item.get('title') or ''))
    if match:
        return re.sub(r'\s+', '', match.group(1))
    return None


def score_scoring(items: list[dict[str, Any]], specs: list[dict[str, Any]]) -> dict[str, Any]:
    """Score scoring-item recall with one-to-one matching, score and package checks.

    Metrics:
      recall          keyword-matched, one-to-one identity recall
      score_accuracy  among matched specs that declare a score, fraction whose
                      extracted score equals the golden score
      group_accuracy  among matched specs that declare a group, fraction matched
                      to an item carrying the same package group
      evidence_on_hits  fraction of hits with source evidence
    Pool is ``category=scoring`` (no category override). A parsed scoring item
    from a different known package is never matched to a spec for another package.
    """
    pool = [item for item in items if item.get('category') == 'scoring']
    used: set[int] = set()
    rows = []
    for spec in specs:
        needles = list(spec.get('must_contain_any') or [])
        spec_group = str(spec.get('group') or '').strip()
        spec_group = re.sub(r'\s+', '', spec_group) if spec_group else ''
        spec_score = spec.get('score')
        spec_score_value = float(spec_score) if spec_score is not None else None
        candidates = []
        for index, item in enumerate(pool):
            if index in used:
                continue
            if not match_needles(item_text(item), needles):
                continue
            item_group = _item_group(item)
            if spec_group and item_group and item_group != spec_group:
                continue
            group_match = None
            if spec_group:
                if item_group:
                    group_match = item_group == spec_group
                else:
                    group_match = spec_group in re.sub(r'\s+', '', item_text(item))
            extracted_score = _extract_item_score(item)
            score_match = None
            if spec_score_value is not None:
                score_match = (
                    extracted_score is not None
                    and abs(extracted_score - spec_score_value) <= 0.01
                )
            candidates.append((
                0 if group_match else 1,
                0 if score_match else 1,
                0 if has_evidence(item) else 1,
                index,
                item,
                group_match,
                score_match,
                extracted_score,
                item_group,
            ))
        if candidates:
            candidates.sort(key=lambda entry: entry[:4])
            _, _, _, chosen_index, hit_item, group_match, score_match, extracted_score, item_group = candidates[0]
            used.add(chosen_index)
        else:
            hit_item = None
            group_match = None
            score_match = None
            extracted_score = None
            item_group = None
        rows.append({
            'id': spec.get('id'),
            'group': spec.get('group'),
            'score': spec.get('score'),
            'hit': hit_item is not None,
            'evidence': has_evidence(hit_item) if hit_item else False,
            'title': (hit_item or {}).get('title'),
            'extracted_score': extracted_score,
            'score_correct': score_match,
            'extracted_group': item_group,
            'group_correct': group_match,
        })
    hits = [row for row in rows if row['hit']]
    evid = [row for row in hits if row['evidence']]
    score_rows = [row for row in hits if row['score'] is not None]
    group_rows = [row for row in hits if row['group']]
    score_correct = [row for row in score_rows if row['score_correct']]
    group_correct = [row for row in group_rows if row['group_correct']]
    return {
        'total': len(rows),
        'hits': len(hits),
        'recall': (len(hits) / len(rows)) if rows else 0.0,
        'evidence_on_hits': (len(evid) / len(hits)) if hits else 0.0,
        'one_to_one': True,
        'score_checked': len(score_rows),
        'score_correct': len(score_correct),
        'score_accuracy': (len(score_correct) / len(score_rows)) if score_rows else 0.0,
        'group_checked': len(group_rows),
        'group_correct': len(group_correct),
        'group_accuracy': (len(group_correct) / len(group_rows)) if group_rows else 0.0,
        'pool_size': len(pool),
        'rows': rows,
    }


def evaluate_clause_rule_negatives(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Precision / false-positive metric for deterministic clause rules.

    Each negative case names the rule ids that must *not* fire on that text.
    """
    from types import SimpleNamespace

    root = Path(__file__).resolve().parents[1]
    backend = str(root / 'backend')
    if backend not in sys.path:
        sys.path.insert(0, backend)
    from bid_agent.analysis.clause_rules import extract_clause_candidates

    false_positives = []
    for case in cases:
        block = SimpleNamespace(
            id='neg_block',
            text=case.get('text') or '',
            section_index=None,
            section_path=[],
            page=1,
        )
        hits = {
            candidate['rule_id']
            for candidate in extract_clause_candidates([block], [])
        }
        forbidden_hits = sorted(hits & set(case.get('forbidden_rules') or []))
        if forbidden_hits:
            false_positives.append({
                'id': case.get('id'),
                'forbidden_hits': forbidden_hits,
                'all_hits': sorted(hits),
            })
    total = len(cases)
    fp_cases = len(false_positives)
    return {
        'cases': total,
        'false_positive_cases': fp_cases,
        'false_positive_rate': (fp_cases / total) if total else 0.0,
        'precision': ((total - fp_cases) / total) if total else 1.0,
        'false_positives': false_positives,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--golden', required=True, type=Path)
    parser.add_argument('--requirements-json', type=Path)
    parser.add_argument('--base-url', default='http://127.0.0.1:8080')
    parser.add_argument('--version-id')
    parser.add_argument('--json-out', type=Path)
    args = parser.parse_args()

    if not args.requirements_json and not args.version_id:
        parser.error('provide --requirements-json or --version-id')

    golden = load_json(args.golden)
    payload = load_json(args.requirements_json) if args.requirements_json else fetch_requirements(
        args.base_url, args.version_id,
    )
    items = payload.get('items') or []
    # Prefer a single extractor generation when dumps mix historical drafts.
    preferred = payload.get('extractor_version')
    if preferred and preferred != 'all' and any(item.get('extractor_version') for item in items):
        filtered = [item for item in items if item.get('extractor_version') == preferred]
        if filtered:
            items = filtered
    by_cat: dict[str, int] = {}
    for item in items:
        cat = str(item.get('category') or 'unknown')
        by_cat[cat] = by_cat.get(cat, 0) + 1

    report = {
        'sample': golden.get('sample'),
        'extractor_version': preferred or (items[0].get('extractor_version') if items else None),
        'item_count': len(items),
        'counts': by_cat,
        'overview': score_overview(items, list(golden.get('overview') or [])),
        'qualification': score_clauses(items, 'qualification', list(golden.get('qualification_clauses') or [])),
        'rejection': score_clauses(items, 'rejection', list(golden.get('rejection_clauses') or [])),
        'scoring': score_scoring(items, list(golden.get('scoring_items') or [])),
    }

    if args.json_out:
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    ov = report['overview']
    qu = report['qualification']
    rj = report['rejection']
    print(f"sample={report['sample']} items={report['item_count']} extractor={report['extractor_version']}")
    print(f"counts={by_cat}")
    print(
        f"overview required recall={ov['hits']}/{ov['total_required']} "
        f"({ov['recall']:.0%}) evidence_on_hits={ov['evidence_on_hits']:.0%}"
    )
    for row in ov['rows']:
        flag = 'HIT' if row['hit'] else 'MISS'
        opt = ' (optional)' if row['optional'] else ''
        evid = 'evid' if row['evidence'] else 'no-evid'
        value = (row.get('value') or '')[:60]
        print(f"  [{flag}]{opt} {row['id']}: {evid} | {value}")
    print(
        f"qualification recall={qu['hits']}/{qu['total']} ({qu['recall']:.0%}) "
        f"pool={qu['pool_size']} evidence_on_hits={qu['evidence_on_hits']:.0%}"
    )
    for row in qu['rows']:
        print(f"  [{'HIT' if row['hit'] else 'MISS'}] {row['id']}: {row.get('title') or ''}")
    print(
        f"rejection recall={rj['hits']}/{rj['total']} ({rj['recall']:.0%}) "
        f"pool={rj['pool_size']} evidence_on_hits={rj['evidence_on_hits']:.0%}"
    )
    for row in rj['rows']:
        print(f"  [{'HIT' if row['hit'] else 'MISS'}] {row['id']}: {row.get('title') or ''}")
    sc = report['scoring']
    if sc['total']:
        print(
            f"scoring recall={sc['hits']}/{sc['total']} ({sc['recall']:.0%}) "
            f"pool={sc['pool_size']} evidence_on_hits={sc['evidence_on_hits']:.0%} "
            f"score_accuracy={sc['score_correct']}/{sc['score_checked']} ({sc['score_accuracy']:.0%}) "
            f"group_accuracy={sc['group_correct']}/{sc['group_checked']} ({sc['group_accuracy']:.0%})"
        )
        for row in sc['rows']:
            flags = []
            if row['score'] is not None:
                flags.append('score-ok' if row['score_correct'] else f"score={row['extracted_score']}")
            if row['group']:
                flags.append('group-ok' if row['group_correct'] else f"group={row['extracted_group']}")
            suffix = f" [{', '.join(flags)}]" if flags else ''
            print(f"  [{'HIT' if row['hit'] else 'MISS'}] {row['id']}: {row.get('title') or ''}{suffix}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
