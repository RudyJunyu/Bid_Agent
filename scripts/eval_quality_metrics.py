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
from bid_agent.infrastructure.docx_markdown import clean_internal_markup  # noqa: E402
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


def _compact_clause(text: str) -> str:
    return _CLAUSE_NOISE_RE.sub('', text or '')


def _clause_after_text(text: str, start: int) -> str:
    """Read the clause following a marker, joining PDF-wrapped continuation lines."""
    end = text.find('\n', start)
    if end == -1:
        end = len(text)
    body = text[start + 1:min(end, start + 120)]
    while len(body) < 90:
        stripped = body.rstrip()
        if not stripped or stripped[-1] in '。；;！？!?，,、：:）)':
            break
        next_start = end + 1
        if next_start >= len(text):
            break
        next_end = text.find('\n', next_start)
        if next_end == -1:
            next_end = len(text)
        next_line = text[next_start:next_end]
        if re.match(r'^\s*[★▲|｜]', next_line):
            break
        body += next_line
        end = next_end
    return body


def source_mandatory_clause_snippets(markdown: str) -> list[str]:
    """Heuristically collect ★／▲ clause snippets from tender source Markdown.

    This is an audit heuristic, not a legal parser. Quoted references
    (``“★”号条款``), marker legends (``符号说明`` / ``★ 评分项``) and scoring
    prose (``标注★的…得3分``) are skipped; wrapped PDF lines are joined before
    comparing. Deduplication uses the full normalized clause, never a short
    shared prefix, so distinct clauses starting with the same subject survive.
    """
    text = clean_internal_markup(markdown or '')
    snippets: list[str] = []
    seen: set[str] = set()
    for match in _SOURCE_MARKER_RE.finditer(text):
        start = match.start()
        line_start = text.rfind('\n', 0, start) + 1
        before = re.sub(r'\s+', ' ', text[max(line_start, start - 24):start])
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
        key = re.sub(r'^\d+(?:\.\d+)*[、.．)）]?\s*', '', body)
        key = re.sub(r'^[（(]\s*\d+\s*[)）]\s*', '', key)
        key = _compact_clause(key)[:120]
        if len(key) < 4 or key in seen:
            continue
        seen.add(key)
        snippets.append(key)
    return snippets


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


def _clause_text_matches(snippet: str, candidate: str) -> bool:
    """Whether a source clause is actually present in an extracted item text."""
    snippet = _compact_clause(snippet)
    candidate = _compact_clause(candidate)
    if not snippet or not candidate:
        return False
    if snippet in candidate:
        return True
    # Allow minor source-side tail differences (pagination/caption), but require
    # the extracted text to cover most of the source clause; mere count or a
    # shared subject prefix must not count as a match.
    if len(candidate) >= max(6, int(len(snippet) * 0.75)) and candidate in snippet:
        return True
    return False


def clause_extraction_stats(requirements: list[dict], source_snippets: list[str]) -> dict[str, Any]:
    """Compare concrete ★／▲ requirement items with source clauses.

    ``itemized_coverage_rate`` counts source clauses matched to extracted
    mandatory clause items by normalized text, not merely the ratio of counts.
    """
    active = [
        item for item in requirements
        if item.get('review_status') not in {'rejected', 'conflict'}
    ]
    extracted_items = [item for item in active if checks._is_mandatory_marker_item(item)]
    extracted_texts = [_requirement_clause_text(item) for item in extracted_items]
    corpus = '\x00'.join(_requirement_clause_text(item) for item in active)
    source_snippets = [_compact_clause(snippet) for snippet in source_snippets if snippet]
    source_total = len(source_snippets)
    matched_count = sum(
        1 for snippet in source_snippets
        if any(_clause_text_matches(snippet, text) for text in extracted_texts)
    )
    text_hits = sum(
        1 for snippet in source_snippets
        if (snippet[:16] if len(snippet) >= 16 else snippet) in corpus
    )
    return {
        'source_clause_total': source_total,
        'extracted_clause_items': len(extracted_items),
        'matched_clause_count': matched_count,
        'itemized_coverage_rate': (
            round(matched_count / source_total, 4) if source_total else None
        ),
        'text_hit_count': text_hits,
        'text_coverage_rate': round(text_hits / source_total, 4) if source_total else None,
        'extracted_items': [
            {
                'id': item.get('id'),
                'title': item.get('title'),
                'matched_to_source': any(
                    _clause_text_matches(snippet, text)
                    for snippet in source_snippets
                ),
            }
            for item, text in zip(extracted_items, extracted_texts)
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
    (``responded``), waiver and evidence sufficiency are reported separately;
    a ``drafted`` row is never presented as a formal response.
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
    evidence_sufficient = 0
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
                and evidence_section._has_effective_content(body)
                and '【待补充】' not in body
                and not _response_missing_materials(row)
            ):
                evidence_sufficient += 1
    total = len(rules)
    draft_rate = round(draft_covered / total, 4) if total else None
    formal_rate = round(formal_responded / total, 4) if total else None
    waived_rate = round(waived / total, 4) if total else None
    evidence_rate = (
        round(evidence_sufficient / total, 4)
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
        'evidence_sufficient': (
            evidence_sufficient if sections_by_id is not None else None
        ),
        'evidence_sufficiency_rate': evidence_rate,
        'response_status_counts': status_counts,
        'note': (
            '评分规则单独统计，不计入强制条款响应率；草稿覆盖包含 drafted/responded/waived，'
            '正式响应仅统计 responded，证据充分要求关联章节有实质正文、无【待补充】且无缺失材料'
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
    clause_extraction = clause_extraction_stats(
        requirements, source_mandatory_clause_snippets(source_markdown),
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
        'slug': result.get('slug') or sample_dir.name,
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
    scoring_evidence_values = [
        item['scoring_rules'].get('evidence_sufficient') for item in samples
    ]
    scoring_evidence_total = (
        sum(value for value in scoring_evidence_values if value is not None)
        if all(value is not None for value in scoring_evidence_values)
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
            'evidence_sufficient': scoring_evidence_total,
            'evidence_sufficiency_rate': (
                round(scoring_evidence_total / scoring_total, 4)
                if scoring_total and scoring_evidence_total is not None else None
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
    args = parser.parse_args(argv)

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
        samples.append(evaluate_sample(sample_dir, db_path, bidder_name=args.bidder_name))
    if not samples:
        print(f'no samples under {samples_dir}', file=sys.stderr)
        return 2
    payload = {'run_dir': str(run_dir), 'samples': samples, 'aggregate': aggregate(samples)}
    for item in samples:
        mandatory = item['mandatory_clause_response']
        extraction = item['mandatory_clause_extraction']
        rules = item['scoring_rules']
        evidence_display = (
            f"{rules['evidence_sufficient']}/{rules['total']}"
            if rules.get('evidence_sufficient') is not None else '无法评估'
        )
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
            f"scoring_rules draft={rules['draft_covered']}/{rules['total']} "
            f"formal={rules['formal_responded']}/{rules['total']} "
            f"waived={rules['waived']}/{rules['total']} "
            f"evidence={evidence_display} "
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