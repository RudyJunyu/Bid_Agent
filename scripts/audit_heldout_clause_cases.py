"""Audit ★／▲ clause extraction against a frozen held-out annotation fixture.

This script is intentionally read-only with respect to extraction logic: it
loads a JSON fixture of markdown snippets plus expected clauses and reports
text / marker / package / joint matches and extra or missing candidates.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys
from typing import Any


ROOT = Path(__file__).resolve().parents[1]


def _load_eval_module():
    path = ROOT / 'scripts' / 'eval_quality_metrics.py'
    spec = importlib.util.spec_from_file_location('eval_quality_metrics', path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _norm_candidates(values: list[str] | None) -> list[str]:
    return sorted(str(value).strip() for value in (values or []) if str(value).strip())


def audit_case(module, case: dict[str, Any]) -> dict[str, Any]:
    actual = module.source_mandatory_clauses(case['markdown'])
    expected = list(case.get('expected') or [])
    unmatched_actual = list(range(len(actual)))
    pairs: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for want in expected:
        found_index = None
        for index in unmatched_actual:
            if actual[index].get('text') == want.get('text'):
                found_index = index
                break
        if found_index is None:
            missing.append(want)
            continue
        unmatched_actual.remove(found_index)
        got = actual[found_index]
        want_marker = want.get('marker')
        got_marker = got.get('marker')
        want_package = module._package_key(want.get('package'))
        got_package = module._package_key(got.get('package'))
        want_candidates = _norm_candidates(want.get('package_candidates'))
        got_candidates = _norm_candidates(got.get('package_candidates'))
        marker_ok = want_marker == got_marker
        package_ok = want_package == got_package
        candidates_ok = want_candidates == got_candidates
        pairs.append({
            'text': want.get('text'),
            'expected': {
                'marker': want_marker,
                'package': want_package,
                'package_candidates': want_candidates,
            },
            'actual': {
                'marker': got_marker,
                'package': got_package,
                'package_candidates': got_candidates,
                'package_source': got.get('package_source'),
            },
            'marker_match': marker_ok,
            'package_match': package_ok,
            'candidates_match': candidates_ok,
            'joint_match': marker_ok and package_ok and candidates_ok,
        })
    extras = [actual[index] for index in unmatched_actual]
    return {
        'id': case.get('id'),
        'category': case.get('category'),
        'intent': case.get('intent'),
        'expected_count': len(expected),
        'actual_count': len(actual),
        'text_matched': len(pairs),
        'marker_matched': sum(1 for pair in pairs if pair['marker_match']),
        'package_matched': sum(1 for pair in pairs if pair['package_match']),
        'candidates_matched': sum(1 for pair in pairs if pair['candidates_match']),
        'joint_matched': sum(1 for pair in pairs if pair['joint_match']),
        'extra_count': len(extras),
        'missing_count': len(missing),
        'passed': (
            not missing
            and not extras
            and all(pair['joint_match'] for pair in pairs)
        ),
        'pairs': pairs,
        'missing': missing,
        'extras': [
            {
                'text': item.get('text'),
                'marker': item.get('marker'),
                'package': item.get('package'),
                'package_candidates': item.get('package_candidates'),
                'package_source': item.get('package_source'),
                'line': item.get('line'),
            }
            for item in extras
        ],
        'actual': [
            {
                'text': item.get('text'),
                'marker': item.get('marker'),
                'package': item.get('package'),
                'package_candidates': item.get('package_candidates'),
                'package_source': item.get('package_source'),
                'line': item.get('line'),
            }
            for item in actual
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--fixture',
        default=str(ROOT / 'tests' / 'fixtures' / 'clause_extraction_regression.json'),
        help='Path to clause extraction annotation JSON fixture.',
    )
    parser.add_argument('--json-out', help='Optional path to write full JSON results.')
    parser.add_argument(
        '--allow-mismatch', action='store_true',
        help='Exit zero even when any case fails (default exits non-zero).',
    )
    parser.add_argument('--quiet', action='store_true', help='Only print aggregate totals.')
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        # Child processes on Windows default stdout to the console code page;
        # force UTF-8 so subprocess callers decoding UTF-8 never fail on JSON.
        sys.stdout.reconfigure(encoding='utf-8')

    module = _load_eval_module()
    fixture = json.loads(Path(args.fixture).read_text(encoding='utf-8'))
    results = [audit_case(module, case) for case in fixture.get('cases') or []]
    summary = {
        'dataset': fixture.get('dataset'),
        'fixture': str(Path(args.fixture)),
        'cases': len(results),
        'cases_passed': sum(1 for item in results if item['passed']),
        'expected_clauses': sum(item['expected_count'] for item in results),
        'actual_clauses': sum(item['actual_count'] for item in results),
        'text_matched': sum(item['text_matched'] for item in results),
        'marker_matched': sum(item['marker_matched'] for item in results),
        'package_matched': sum(item['package_matched'] for item in results),
        'candidates_matched': sum(item['candidates_matched'] for item in results),
        'joint_matched': sum(item['joint_matched'] for item in results),
        'false_positives': sum(item['extra_count'] for item in results),
        'false_negatives': sum(item['missing_count'] for item in results),
    }
    payload = {'summary': summary, 'results': results}
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8',
        )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if not args.quiet:
        for item in results:
            status = 'PASS' if item['passed'] else 'FAIL'
            print(
                f"{status} {item['id']} {item['category']} "
                f"expected={item['expected_count']} actual={item['actual_count']} "
                f"joint={item['joint_matched']} fp={item['extra_count']} fn={item['missing_count']}"
            )
            if item['passed']:
                continue
            for pair in item['pairs']:
                if not pair['joint_match']:
                    print(f"  MISMATCH text={pair['text']!r} expected={pair['expected']} actual={pair['actual']}")
            for missing in item['missing']:
                print(f"  MISSING {missing}")
            for extra in item['extras']:
                print(f"  EXTRA {extra}")
    if args.allow_mismatch:
        return 0
    return 0 if summary['cases_passed'] == summary['cases'] else 1


if __name__ == '__main__':
    raise SystemExit(main())