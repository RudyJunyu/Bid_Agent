#!/usr/bin/env python3
"""Layer-by-layer evaluation of a full-pipeline baseline run directory.

Reads the artifacts written by the isolated baseline runner
(`samples/<slug>/{result,requirements,sections,parsed-summary,export-stats}.json`)
plus golden annotations, and reports metrics for five layers:

  parse → requirement extraction → enterprise-material match → section generation → DOCX export

Usage:
  python scripts/eval_layered_baseline.py \\
    --run-dir .tmp-e2e/baseline-20261217 \\
    --golden-dir docs/samples/golden \\
    --json-out docs/evaluation/2026-12-17-layered-eval.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_requirement_recall import (  # noqa: E402
    has_evidence,
    score_clauses,
    score_overview,
    score_scoring,
)


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding='utf-8'))


def _filter_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    items = payload.get('items') or []
    preferred = payload.get('extractor_version')
    if preferred and preferred != 'all' and any(item.get('extractor_version') for item in items):
        filtered = [item for item in items if item.get('extractor_version') == preferred]
        if filtered:
            items = filtered
    return items


def _evaluate_extract(payload: dict[str, Any], golden: dict[str, Any] | None) -> dict[str, Any]:
    items = _filter_items(payload)
    counts: dict[str, int] = {}
    for item in items:
        cat = str(item.get('category') or 'unknown')
        counts[cat] = counts.get(cat, 0) + 1
    evidence_items = [item for item in items if has_evidence(item)]
    report: dict[str, Any] = {
        'extractor_version': payload.get('extractor_version'),
        'item_count': len(items),
        'counts': counts,
        'evidence_coverage': round(len(evidence_items) / len(items), 4) if items else 0.0,
        'items_without_evidence': len(items) - len(evidence_items),
    }
    if golden:
        overview = score_overview(items, list(golden.get('overview') or []))
        qualification = score_clauses(items, 'qualification', list(golden.get('qualification_clauses') or []))
        rejection = score_clauses(items, 'rejection', list(golden.get('rejection_clauses') or []))
        scoring = score_scoring(items, list(golden.get('scoring_items') or []))
        report['golden'] = {
            'overview': overview,
            'qualification': qualification,
            'rejection': rejection,
            'scoring': scoring,
        }
    return report


def _evaluate_generate(sections: list[dict[str, Any]], result: dict[str, Any]) -> dict[str, Any]:
    total = len(sections)
    with_body = sum(1 for row in sections if (row.get('body_chars') or 0) > 0)
    placeholders = sum(int(row.get('placeholders') or 0) for row in sections)
    body_chars = sum(int(row.get('body_chars') or 0) for row in sections)
    zero_placeholder = sum(1 for row in sections if (row.get('body_chars') or 0) > 0 and not row.get('placeholders'))
    return {
        'total_sections': total,
        'sections_with_body': with_body,
        'completeness': round(with_body / total, 4) if total else 0.0,
        'total_placeholders': placeholders,
        'placeholder_per_1k_chars': round(placeholders * 1000 / body_chars, 2) if body_chars else 0.0,
        'sections_zero_placeholder': zero_placeholder,
        'zero_placeholder_rate': round(zero_placeholder / total, 4) if total else 0.0,
        'total_body_chars': body_chars,
        'avg_chars_per_section': round(body_chars / total, 1) if total else 0.0,
        'job_summary': (result.get('generation') or {}).get('summary'),
        'job_seconds': (result.get('generation') or {}).get('seconds'),
    }


def evaluate_sample(sample_dir: Path, golden: dict[str, Any] | None) -> dict[str, Any]:
    result_path = sample_dir / 'result.json'
    result = load_json(result_path) if result_path.is_file() else {}
    parsed_path = sample_dir / 'parsed-summary.json'
    parsed = load_json(parsed_path) if parsed_path.is_file() else {}
    requirements_path = sample_dir / 'requirements.json'
    requirements_payload = load_json(requirements_path) if requirements_path.is_file() else {}
    sections_path = sample_dir / 'sections.json'
    sections = load_json(sections_path) if sections_path.is_file() else []
    export_stats_path = sample_dir / 'export-stats.json'
    export_stats = load_json(export_stats_path) if export_stats_path.is_file() else {}

    parse_layer = {
        'parse_method': parsed.get('parse_method') or (result.get('parse') or {}).get('parse_method'),
        'parser_version': parsed.get('parser_version') or (result.get('parse') or {}).get('parser_version'),
        'sections': parsed.get('sections', 0),
        'blocks': parsed.get('blocks', 0),
        'table_blocks': parsed.get('table_blocks', 0),
        'image_blocks': parsed.get('image_blocks', 0),
        'markdown_chars': parsed.get('markdown_chars', 0),
        'warnings': len(parsed.get('warnings') or []),
        'fallback_used': (result.get('parse') or {}).get('fallback_used'),
        'seconds': (result.get('parse') or {}).get('seconds'),
    }
    extract_layer = _evaluate_extract(requirements_payload, golden) if requirements_payload else {}
    matrix_summary = (result.get('matrix_after_generation') or {}).get('summary') or {}
    match_layer = {
        'assets_usable': (result.get('assets') or {}).get('usable'),
        'assets_expired': (result.get('assets') or {}).get('expired'),
        'matrix_summary': matrix_summary,
        'missing_materials': len((result.get('matrix_after_generation') or {}).get('missing_materials') or []),
    }
    generate_layer = _evaluate_generate(sections, result) if sections else {}
    export_layer = {
        'exported': bool(export_stats),
        'export_seconds': (result.get('export') or {}).get('seconds'),
        **(export_stats or {}),
    }
    review = result.get('review') or {}
    runtime_layer = {
        'ok': result.get('ok'),
        'error': result.get('error'),
        'total_seconds': result.get('total_seconds'),
        'stage_seconds': result.get('stage_seconds'),
        'llm': result.get('llm'),
    }
    return {
        'slug': sample_dir.name,
        'golden_sample': (golden or {}).get('sample'),
        'layers': {
            'parse': parse_layer,
            'extract': extract_layer,
            'match': match_layer,
            'generate': generate_layer,
            'export': export_layer,
            'review': {
                'finding_count': review.get('finding_count'),
                'by_severity': review.get('by_severity'),
                'by_check': review.get('by_check'),
            },
            'runtime': runtime_layer,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', required=True, type=Path)
    parser.add_argument('--golden-dir', type=Path, default=Path('docs/samples/golden'))
    parser.add_argument('--json-out', type=Path)
    args = parser.parse_args()

    goldens_by_slug: dict[str, dict[str, Any]] = {}
    if args.golden_dir.is_dir():
        for path in sorted(args.golden_dir.glob('*.json')):
            data = load_json(path)
            slug = data.get('baseline_slug')
            if slug:
                goldens_by_slug[slug] = data

    samples_dir = args.run_dir / 'samples'
    reports = []
    for sample_dir in sorted(path for path in samples_dir.iterdir() if path.is_dir()):
        reports.append(evaluate_sample(sample_dir, goldens_by_slug.get(sample_dir.name)))

    summary = {'run_dir': str(args.run_dir), 'goldens': sorted(goldens_by_slug), 'samples': reports}
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    for sample in reports:
        layers = sample['layers']
        parse_layer = layers['parse']
        extract_layer = layers['extract']
        gen_layer = layers['generate']
        export_layer = layers['export']
        runtime = layers['runtime']
        print(f"== {sample['slug']} ==")
        print(
            f"  parse: method={parse_layer.get('parse_method')} sections={parse_layer.get('sections')} "
            f"tables={parse_layer.get('table_blocks')} chars={parse_layer.get('markdown_chars')} "
            f"warnings={parse_layer.get('warnings')} ({parse_layer.get('seconds')}s)"
        )
        if extract_layer:
            golden = extract_layer.get('golden')
            line = (
                f"  extract: items={extract_layer.get('item_count')} counts={extract_layer.get('counts')} "
                f"evidence_coverage={extract_layer.get('evidence_coverage'):.0%}"
            )
            print(line)
            if golden:
                for key in ('overview', 'qualification', 'rejection', 'scoring'):
                    part = golden.get(key) or {}
                    if not part.get('total') and not part.get('total_required'):
                        continue
                    total = part.get('total', part.get('total_required'))
                    print(
                        f"    {key}: {part.get('hits')}/{total} recall={part.get('recall'):.0%} "
                        f"evidence_on_hits={part.get('evidence_on_hits'):.0%}"
                    )
        if gen_layer:
            print(
                f"  generate: {gen_layer.get('sections_with_body')}/{gen_layer.get('total_sections')} sections "
                f"placeholders={gen_layer.get('total_placeholders')} "
                f"per1k={gen_layer.get('placeholder_per_1k_chars')} "
                f"zero_placeholder={gen_layer.get('zero_placeholder_rate'):.0%} "
                f"({gen_layer.get('job_seconds')}s)"
            )
        if export_layer:
            print(
                f"  export: exported={export_layer.get('exported')} placeholders={export_layer.get('placeholders')} "
                f"headings={export_layer.get('headings')} tables={export_layer.get('tables')} "
                f"chars={export_layer.get('text_chars')}"
            )
        if runtime.get('llm'):
            print(
                f"  runtime: total={runtime.get('total_seconds')}s stages={runtime.get('stage_seconds')} "
                f"llm_calls={runtime['llm'].get('calls')} tokens={runtime['llm'].get('total')}"
            )
        if runtime.get('error'):
            print(f"  ERROR: {runtime.get('error')}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())