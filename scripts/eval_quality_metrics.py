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
import datetime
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
from bid_agent.core.asset_applicability import asset_applicability  # noqa: E402
from bid_agent.core.package_scope import (  # noqa: E402
    classify_clause_fields,
    requirement_scope,
)
from bid_agent.core.proof_materials import (  # noqa: E402
    material_coverage,
    required_materials_for_text,
)
from bid_agent.core.waivers import (  # noqa: E402
    is_non_waivable_clause as _is_non_waivable_clause,
    validate_waiver,
)
from bid_agent.infrastructure.docx_export import inspect_docx_structure  # noqa: E402
from bid_agent.infrastructure.docx_markdown import (  # noqa: E402
    _kept_markup_slices,
    clean_internal_markup_with_map,
)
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
FORMAL_RESPONSE_STATUSES = {'responded'}
VALID_WAIVER_STATUSES = {'waived'}

# Strict evidence validation: a numeric/credential claim may only be backed by
# the source type that is actually allowed to prove it.  The original loose
# ``unevidenced_facts`` check is kept as a diagnostic; this stricter view stops
# tender requirements from "proving" the bidder's own capability claims.
FACT_TYPE_TENDER = 'tender_requirement'
FACT_TYPE_QUALIFICATION = 'enterprise_qualification'
FACT_TYPE_PERSONNEL = 'personnel_performance'
FACT_TYPE_TECHNICAL = 'technical_parameter'
FACT_TYPE_SERVICE = 'service_commitment'
FACT_TYPE_UNCLASSIFIED = 'unclassified'
STRICT_EVIDENCE_SOURCES: dict[str, tuple[str, ...]] = {
    FACT_TYPE_TENDER: ('tender_original',),
    FACT_TYPE_QUALIFICATION: ('enterprise_qualification',),
    FACT_TYPE_PERSONNEL: ('personnel_performance',),
    FACT_TYPE_TECHNICAL: ('technical_material',),
    FACT_TYPE_SERVICE: ('confirmed_response',),
    FACT_TYPE_UNCLASSIFIED: (
        'tender_original',
        'enterprise_qualification',
        'personnel_performance',
        'technical_material',
        'confirmed_response',
    ),
}
_CLAIM_SUBJECT_RE = re.compile(r'我公司|我方|本公司|我司|投标人承诺')
_FACT_TYPE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (FACT_TYPE_PERSONNEL, (
        '人员', '项目经理', '项目负责人', '技术负责人', '团队', '工程师',
        '职称', '学历', '从业', '项目经验', '工作经验', '类似项目',
        '业绩', '历史合同', '合同', '案例', '实施经验',
    )),
    (FACT_TYPE_QUALIFICATION, (
        '资质', '证书', '认证', '许可证', '营业执照', '体系', 'ISO',
        'ITSS', '财务', '审计', '纳税', '社保', '信用', '注册资本',
        '成立', '员工', '资产总额', '营业收入', '净资产',
    )),
    (FACT_TYPE_TENDER, (
        '交付', '工期', '交货', '服务期限', '质保期', '投标有效期',
        '预算', '最高限价', '项目名称', '项目编号', '采购编号',
        '招标编号', '截止', '日历天', '合同签订', '合同金额', '合同总金额', '合同总价',
        '验收', '付款', '保证金', '采购人', '招标人',
    )),
    (FACT_TYPE_TECHNICAL, (
        '技术参数', '参数', '性能', '分辨率', '尺寸', '功率', '频率',
        '接口', '处理器', '内存', '存储', '兼容', '设备', '型号',
        '检测', '报告', '标准', '协议', '算法', '功能', '容量', '精度',
        '数据库', '操作系统', '硬件', '软件',
    )),
    (FACT_TYPE_SERVICE, (
        '服务承诺', '响应时间', '响应时限', '到场', '驻场', '运维',
        '售后服务', '售后', '培训', '故障', '修复', '巡检', '值班',
        '热线', '服务响应',
    )),
)
from bid_agent.analysis.mandatory_clauses import (  # noqa: E402
    _compact_clause,
    _normalize_package_token,
    _strip_html_tags,
    source_mandatory_clauses,
)



def source_mandatory_clause_snippets(markdown: str) -> list[str]:
    """Return normalized ★／▲ clause snippets (compatibility helper)."""
    return [item['text'] for item in source_mandatory_clauses(markdown)]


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


def _clause_match_score(snippet: str, candidate: str) -> float:
    """Score a source→extracted clause text match; 0 means no match."""
    snippet = _compact_clause(snippet)
    candidate = _compact_clause(candidate)
    if not snippet or not candidate:
        return 0.0
    if snippet == candidate:
        return 2.0
    if snippet in candidate:
        return len(snippet) / len(candidate)
    # Allow minor source-side tail differences (pagination/caption), but require
    # the extracted text to cover most of the source clause; mere count or a
    # shared subject prefix must not count as a match.
    if len(candidate) >= max(6, int(len(snippet) * 0.75)) and candidate in snippet:
        return 0.9 * len(candidate) / len(snippet)
    return 0.0


def _clause_text_matches(snippet: str, candidate: str) -> bool:
    """Whether a source clause is actually present in an extracted item text."""
    return _clause_match_score(snippet, candidate) > 0




def _normalize_golden_text(text: str) -> str:
    return _compact_clause(_strip_html_tags(text))


def _package_key(value: Any) -> str | None:
    """Canonical package key for golden/candidate comparisons (``包2``→``第2包``)."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return _normalize_package_token(text) or text


def _golden_match_relation(golden_text: str, candidate_text: str) -> tuple[str, float] | None:
    """Classify candidate↔golden relation after HTML/whitespace normalization.

    ``exact`` means the candidate reproduces the whole annotated clause and
    nothing else; ``covered`` means the golden text is a proper substring of a
    longer candidate (tail polluted); ``truncated`` means the candidate is a
    substantial prefix/substring that lost text at the end.
    """
    if not golden_text or not candidate_text:
        return None
    if golden_text == candidate_text:
        return ('exact', 1.0)
    if golden_text in candidate_text:
        return ('covered', len(golden_text) / len(candidate_text))
    if (
        candidate_text in golden_text
        and len(candidate_text) >= 6
        and len(candidate_text) * 5 >= len(golden_text) * 3
    ):
        return ('truncated', len(candidate_text) / len(golden_text))
    return None


def golden_clause_stats(
    markdown: str,
    golden: dict[str, Any],
    candidates: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Score heuristic clause extraction against an annotated golden dataset.

    - ``matched_count`` / ``recall``: golden clauses found by a candidate
      (exact, tail-polluted, or truncated with ≥60% coverage).
    - ``exact_match_count`` / ``completeness_rate``: golden clauses reproduced
      exactly after stripping HTML tags and punctuation/whitespace.
    - ``precision``: exact candidates divided by all candidates; a polluted
      candidate reduces precision even though it still counts toward recall.
    - ``source_offset_matched_count`` / ``source_offset_match_rate``: matched
      golden clauses whose candidate offset equals the annotated
      ``source_offset`` (catches same-text matches at the wrong source spot).
    - ``package_recognition_rate``: matched golden clauses that declare a
      package and whose candidate extracted a non-empty package.
    - ``package_attribution_accuracy``: matched golden clauses whose candidate
      package equals the golden package (``包2`` and ``第2包`` normalize alike).
    - ``marker_consistency_rate``: matched golden clauses whose candidate
      ★／▲ marker equals the golden marker.
    - ``joint_exact_match_rate``: golden clauses reproduced with exact text,
      matching marker and matching package divided by all golden clauses.
    """
    if not isinstance(golden, dict) or not golden.get('clauses'):
        return None
    if candidates is None:
        candidates = source_mandatory_clauses(markdown)
    clauses = list(golden.get('clauses') or [])
    golden_norm = [
        _normalize_golden_text(str(item.get('text') or '')) for item in clauses
    ]
    candidate_norm = [
        _normalize_golden_text(str(
            candidate.get('plain_text') or candidate.get('text') or ''
        ))
        for candidate in candidates
    ]
    pairs: list[tuple[int, int, int, float, str, int]] = []
    for gi, gtext in enumerate(golden_norm):
        golden_offset = clauses[gi].get('source_offset')
        for ci, ctext in enumerate(candidate_norm):
            relation = _golden_match_relation(gtext, ctext)
            if relation is None:
                continue
            kind, score = relation
            priority = 2 if kind == 'exact' else 1
            candidate_offset = candidates[ci].get('offset')
            offset_aligned = int(
                golden_offset is not None
                and candidate_offset == golden_offset
            )
            pairs.append((
                priority, gi, ci, score, kind, offset_aligned,
            ))
    pairs.sort(key=lambda entry: (
        -entry[0], -entry[3], -entry[5], entry[1], entry[2],
    ))
    matched_golden: dict[int, tuple[int, str]] = {}
    matched_candidate: dict[int, int] = {}
    for _, gi, ci, _, kind, _ in pairs:
        if gi in matched_golden or ci in matched_candidate:
            continue
        matched_golden[gi] = (ci, kind)
        matched_candidate[ci] = gi
    exact_count = sum(1 for _, kind in matched_golden.values() if kind == 'exact')
    golden_total = len(clauses)
    candidate_total = len(candidates)
    matched_count = len(matched_golden)
    source_offset_checked = 0
    source_offset_matched = 0
    package_checked = 0
    package_recognized = 0
    package_matched = 0
    marker_checked = 0
    marker_matched = 0
    joint_exact_count = 0
    matched_items: list[dict[str, Any]] = []
    for gi, (ci, kind) in sorted(matched_golden.items()):
        golden_offset = clauses[gi].get('source_offset')
        candidate_offset = candidates[ci].get('offset')
        offset_checked = golden_offset is not None
        offset_matched = bool(
            offset_checked and candidate_offset == golden_offset
        )
        if offset_checked:
            source_offset_checked += 1
            if offset_matched:
                source_offset_matched += 1
        golden_marker = str(clauses[gi].get('marker') or '').strip()
        candidate_marker = str(candidates[ci].get('marker') or '').strip()
        marker_ok = golden_marker == candidate_marker
        if golden_marker:
            marker_checked += 1
            if marker_ok:
                marker_matched += 1
        golden_package = _package_key(clauses[gi].get('package'))
        candidate_package = _package_key(candidates[ci].get('package'))
        package_ok = golden_package == candidate_package
        if golden_package is not None:
            package_checked += 1
            if candidate_package is not None:
                package_recognized += 1
            if package_ok:
                package_matched += 1
        joint_exact = kind == 'exact' and marker_ok and package_ok
        if joint_exact:
            joint_exact_count += 1
        matched_items.append({
            'clause_id': clauses[gi].get('id'),
            'clause_no': clauses[gi].get('clause_no'),
            'package': clauses[gi].get('package'),
            'golden_package': golden_package,
            'candidate_package': candidates[ci].get('package'),
            'candidate_package_candidates': candidates[ci].get(
                'package_candidates'
            ),
            'package_matched': package_ok,
            'golden_marker': golden_marker,
            'candidate_marker': candidate_marker,
            'marker_matched': marker_ok,
            'joint_exact_match': joint_exact,
            'page': clauses[gi].get('page'),
            'golden_line': clauses[gi].get('source_line'),
            'golden_source_offset': golden_offset,
            'relation': kind,
            'candidate_line': candidates[ci].get('line'),
            'candidate_offset': candidate_offset,
            'candidate_kind': candidates[ci].get('kind'),
            'source_offset_matched': (
                offset_matched if offset_checked else None
            ),
        })
    return {
        'dataset': golden.get('dataset') or 'clause-golden-v1',
        'golden_clause_count': golden_total,
        'candidate_count': candidate_total,
        'matched_count': matched_count,
        'exact_match_count': exact_count,
        'false_positive_count': candidate_total - matched_count,
        'false_negative_count': golden_total - matched_count,
        'precision': (
            round(exact_count / candidate_total, 4) if candidate_total else None
        ),
        'recall': round(matched_count / golden_total, 4) if golden_total else None,
        'completeness_rate': (
            round(exact_count / golden_total, 4) if golden_total else None
        ),
        'source_offset_checked_count': source_offset_checked,
        'source_offset_matched_count': source_offset_matched,
        'source_offset_match_rate': (
            round(source_offset_matched / source_offset_checked, 4)
            if source_offset_checked else None
        ),
        'package_checked_count': package_checked,
        'package_recognized_count': package_recognized,
        'package_recognition_rate': (
            round(package_recognized / package_checked, 4)
            if package_checked else None
        ),
        'package_matched_count': package_matched,
        'package_attribution_accuracy': (
            round(package_matched / package_checked, 4)
            if package_checked else None
        ),
        'marker_checked_count': marker_checked,
        'marker_matched_count': marker_matched,
        'marker_consistency_rate': (
            round(marker_matched / marker_checked, 4)
            if marker_checked else None
        ),
        'joint_exact_match_count': joint_exact_count,
        'joint_exact_match_rate': (
            round(joint_exact_count / golden_total, 4)
            if golden_total else None
        ),
        'matched_items': matched_items,
        'unmatched_clauses': [
            {
                'clause_id': clauses[gi].get('id'),
                'clause_no': clauses[gi].get('clause_no'),
                'package': clauses[gi].get('package'),
                'marker': clauses[gi].get('marker'),
                'source_line': clauses[gi].get('source_line'),
                'source_offset': clauses[gi].get('source_offset'),
                'text': clauses[gi].get('text'),
            }
            for gi in range(golden_total) if gi not in matched_golden
        ],
        'false_positive_candidates': [
            {
                'line': candidates[ci].get('line'),
                'offset': candidates[ci].get('offset'),
                'kind': candidates[ci].get('kind'),
                'page': candidates[ci].get('page'),
                'marker': candidates[ci].get('marker'),
                'package': candidates[ci].get('package'),
                'package_candidates': candidates[ci].get('package_candidates'),
                'text': candidates[ci].get('text'),
                'raw': candidates[ci].get('raw'),
            }
            for ci in range(candidate_total) if ci not in matched_candidate
        ],
    }


def load_golden_clauses(
    slug: str,
    golden_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Find the golden clause JSON whose ``baseline_slug`` matches ``slug``."""
    directory = golden_dir or (ROOT / 'docs' / 'samples' / 'golden')
    if not directory.is_dir():
        return None
    for path in sorted(directory.glob('*.clauses.json')):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get('baseline_slug') == slug:
            return data
    return None


def _normalize_clause_sources(
    source_snippets: list[Any],
) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    for entry in source_snippets:
        if isinstance(entry, dict):
            text = _compact_clause(str(entry.get('text') or entry.get('snippet') or ''))
            line = entry.get('line')
            offset = entry.get('offset')
        else:
            text = _compact_clause(str(entry or ''))
            line = None
            offset = None
        if text:
            sources.append({'text': text, 'line': line, 'offset': offset})
    return sources


def clause_extraction_stats(
    requirements: list[dict],
    source_snippets: list[Any],
) -> dict[str, Any]:
    """Compare concrete ★／▲ requirement items with source clauses.

    ``matched_clause_count`` and ``itemized_coverage_rate`` use a one-to-one
    bipartite mapping: a single extracted item can account for at most one
    source clause and vice versa, so substring reuse cannot fabricate 100%
    coverage. ``text_hit_count`` remains a separate looser text-presence signal.
    Source line/offset metadata is preserved so every mapping is auditable.
    """
    active = [
        item for item in requirements
        if item.get('review_status') not in {'rejected', 'conflict'}
    ]
    extracted_items = [item for item in active if checks._is_mandatory_marker_item(item)]
    extracted_texts = [_requirement_clause_text(item) for item in extracted_items]
    corpus = '\x00'.join(_requirement_clause_text(item) for item in active)
    sources = _normalize_clause_sources(source_snippets)
    source_total = len(sources)

    adjacency: list[list[int]] = []
    for candidate in extracted_texts:
        scored = []
        for source_index, source in enumerate(sources):
            score = _clause_match_score(source['text'], candidate)
            if score > 0:
                scored.append((score, len(source['text']), source_index))
        if scored:
            # Only the strongest source match(es) may claim this extracted
            # item. A shorter clause that is merely a prefix/substring of a
            # longer matched clause must not be covered by the same result.
            best_score = max(score for score, _, _ in scored)
            scored = [entry for entry in scored if entry[0] == best_score]
        scored.sort(reverse=True)
        adjacency.append([source_index for _, _, source_index in scored])

    matched_source: dict[int, int] = {}
    matched_item: dict[int, int] = {}

    def assign(item_index: int, visited: set[int]) -> bool:
        for source_index in adjacency[item_index]:
            if source_index in visited:
                continue
            visited.add(source_index)
            other = matched_source.get(source_index)
            if other is None or assign(other, visited):
                matched_source[source_index] = item_index
                matched_item[item_index] = source_index
                return True
        return False

    for item_index in range(len(extracted_items)):
        assign(item_index, set())

    text_hit_flags = []
    for source in sources:
        probe = source['text']
        needle = probe[:16] if len(probe) >= 16 else probe
        text_hit_flags.append(bool(needle) and needle in corpus)
    matched_count = len(matched_source)
    text_hits = sum(text_hit_flags)
    return {
        'source_clause_total': source_total,
        'extracted_clause_items': len(extracted_items),
        'matched_clause_count': matched_count,
        'itemized_coverage_rate': (
            round(matched_count / source_total, 4) if source_total else None
        ),
        'text_hit_count': text_hits,
        'text_coverage_rate': round(text_hits / source_total, 4) if source_total else None,
        'source_clauses': [
            {
                'index': source_index,
                'line': source['line'],
                'offset': source['offset'],
                'text': source['text'],
                'text_hit': text_hit_flags[source_index],
                'matched_item_id': (
                    extracted_items[matched_source[source_index]].get('id')
                    if source_index in matched_source else None
                ),
            }
            for source_index, source in enumerate(sources)
        ],
        'extracted_items': [
            {
                'id': item.get('id'),
                'title': item.get('title'),
                'matched_to_source': item_index in matched_item,
                'matched_source_index': matched_item.get(item_index),
                'matched_source_line': (
                    sources[matched_item[item_index]]['line']
                    if item_index in matched_item else None
                ),
            }
            for item_index, item in enumerate(extracted_items)
        ],
    }


# ---------------------------------------------------------------------------
# Evidence-aware clause evaluation helpers (P1-2 / P1-3 / P1-4 / P2)
# ---------------------------------------------------------------------------

def _today_utc8() -> datetime.date:
    return (
        datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=8)
    ).date()


def _parse_iso_date(value: Any) -> datetime.date | None:
    text = str(value or '').strip()
    if not text:
        return None
    match = re.match(r'(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})', text)
    if not match:
        return None
    try:
        return datetime.date(
            int(match.group(1)), int(match.group(2)), int(match.group(3)),
        )
    except ValueError:
        return None


def _reference_date(as_of: Any = None) -> datetime.date:
    if isinstance(as_of, datetime.datetime):
        return as_of.date()
    if isinstance(as_of, datetime.date):
        return as_of
    parsed = _parse_iso_date(as_of)
    return parsed or _today_utc8()


def required_proof_materials(text: Any) -> list[str]:
    """Recognisable proof materials a clause demands.

    Delegates to the shared business rule in ``bid_agent.core.proof_materials``
    so offline evaluation, response matrix and section generation agree on
    material identity (ISO9001 ≠ ISO14001 ≠ ISO45001, 授权书 ≠ 承诺函 ...),
    combination rules (all_of / any_of) and grade constraints.
    """
    return [spec['label'] for spec in required_materials_for_text(str(text or ''))]


def _asset_evidence_text(asset: dict[str, Any]) -> str:
    return '\n'.join(
        str(asset.get(key) or '')
        for key in (
            'title', 'category', 'certificate_no', 'subject_name', 'issuer',
            'expires_on', 'issued_on', 'tags_json', 'metadata_json',
            'review_notes', 'text', 'parsed_text',
        )
    )


def _asset_usable_for_evidence(asset: dict[str, Any], today: datetime.date) -> bool:
    """Independent validity check: status + review + enabled + expiry date."""
    status = str(asset.get('status') or 'active').strip().lower()
    if status and status not in {'active', 'valid'}:
        return False
    review = str(asset.get('review_status') or 'approved').strip().lower()
    if review and review not in {'approved', 'confirmed', 'active'}:
        return False
    enabled = asset.get('enabled')
    if enabled is not None and str(enabled).strip().lower() in {'0', 'false', 'no'}:
        return False
    validity = str(asset.get('validity_status') or '').strip().lower()
    if validity in {'expired', 'invalid', 'rejected'}:
        return False
    expires_on = asset.get('expires_on')
    if expires_on:
        expiry = _parse_iso_date(expires_on)
        if expiry is None or expiry < today:
            return False
    return True


def _missing_material_items(row: dict[str, Any]) -> list[str]:
    value = row.get('missing_materials_json')
    if isinstance(value, list):
        items = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = [value]
        items = parsed if isinstance(parsed, list) else [str(parsed)]
    else:
        items = []
    return [str(item) for item in items if str(item).strip()]


def _response_missing_materials(row: dict[str, Any]) -> bool:
    return bool(_missing_material_items(row))


def _row_manual_fields(row: dict[str, Any]) -> set[str]:
    value = row.get('manual_fields_json')
    if isinstance(value, list):
        return {str(item) for item in value if str(item).strip()}
    try:
        parsed = json.loads(value or '[]')
    except (TypeError, ValueError):
        return set()
    if not isinstance(parsed, list):
        return set()
    return {str(item) for item in parsed if str(item).strip()}


def _item_marker(item: dict[str, Any]) -> str:
    refs = item.get('source_refs')
    if isinstance(refs, list):
        for ref in refs:
            if isinstance(ref, dict) and ref.get('marker'):
                return str(ref['marker'])
    title = str(item.get('title') or '')
    for marker in ('★', '▲'):
        if marker in title:
            return marker
    return ''


def _item_location(item: dict[str, Any]) -> tuple[int | None, int | None]:
    refs = item.get('source_refs')
    if not isinstance(refs, list):
        return (None, None)
    offset = line = None
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        if offset is None and ref.get('offset') is not None:
            try:
                offset = int(ref['offset'])
            except (TypeError, ValueError):
                offset = None
        if line is None and ref.get('line') is not None:
            try:
                line = int(ref['line'])
            except (TypeError, ValueError):
                line = None
    return (offset, line)


def _scope_value(info: dict[str, Any]) -> tuple[str, frozenset[str]]:
    scope = str(info.get('scope') or 'unknown')
    packages = frozenset(
        str(token) for token in (info.get('packages') or []) if token
    )
    if scope in {'single', 'multi'} and not packages:
        scope = 'unknown'
    return scope, packages


def _package_compatible(
    src_scope: tuple[str, frozenset[str]],
    req_scope: tuple[str, frozenset[str]],
) -> bool:
    req_name, req_packages = req_scope
    src_name, src_packages = src_scope
    if req_name in {'unknown', 'unrestricted'} or not req_packages:
        return True
    if src_name == 'unknown' or not src_packages:
        return True
    if src_name == 'general' or req_name == 'general':
        return src_name == req_name
    return req_packages == src_packages


# Waiver validation and non-waivable clause detection are shared business rules
# in ``bid_agent.core.waivers`` (imported above as ``validate_waiver`` /
# ``_is_non_waivable_clause``) so matrix edits, compliance checks, stage gates,
# export and this offline evaluator enforce identical semantics.


_EVIDENCE_BIND_RE = re.compile(r'<!--\s*evidence-bind\s+([^>]*?)-->')
_EVIDENCE_ASSET_RE = re.compile(r'<!--\s*evidence-asset\s+([^>]*?)-->')
_ATTR_PAIR_RE = re.compile(r'(\w+)=([^\s>]+)')
_NEGATIVE_EVIDENCE_RE = re.compile(
    r'未提供|未提交|未上传|未附|未取得|未获得|未检索到|未找到|未匹配|无有效|暂无|缺失|缺少|'
    r'待补|待提供|待上传|待补充|请勿|不得使用|不可使用|不能使用|不适用|不具备|没有|不含|'
    r'无法提供|未能提供|未盖章|未生效|无效|过期'
)
_CLAUSE_RESPONSE_METADATA_RE = re.compile(
    r'^(?:[-*]\s*)?(?:\*\*)?'
    r'(?:适用范围|要求依据|原文摘录|响应状态|响应性质|证明材料要求|可关联材料|'
    r'附件证据|待补材料|支撑材料|评分响应|响应要点)(?:\*\*)?\s*[：:]?'
)
_CLAUSE_LINKABLE_METADATA_RE = re.compile(
    r'^(?:[-*]\s*)?(?:\*\*)?(?:可关联材料|支撑材料|待补材料|附件证据)'
)
_CLAUSE_NUMERIC_RE = re.compile(
    r'\d+(?:\.\d+)?\s*(?:个工作日|工作日|日历天|个月|小时|分钟|秒|天|年|%|％|万元|元|'
    r'GHz|MHz|kHz|mm|cm|km|kg|GB|MB|TB|Kbps|Mbps|Gbps|ms|台|套|人|次|路|分|bit)'
)
_CLAUSE_CODE_RE = re.compile(
    r'(?:GB|HJ|JB|YY|GA|JGJ|CJJ|ISO|IEC|IEEE|ITSS)(?:/T)?\s*\d+(?:\.\d+)*(?:[-—－]\d{4})?',
    re.IGNORECASE,
)
_CLAUSE_FILLER_RE = re.compile(
    r'^(?:必须|须|应当|应|需|需要|要求|提供|提交|出具|附|具备|具有|支持|满足|保证|确保|'
    r'投标人|供应商|中标人|采购人|本项目|项目|的|等|并|且|在|对|与|和|及|按|按照|符合|达到|'
    r'以上|以下|不少于|不低于|不超过|不高于|应为|须为|加盖公章的)+'
)
_CLAUSE_GENERIC_TERMS = {
    '要求', '条款', '内容', '方案', '服务', '系统', '功能', '项目', '技术', '商务',
}
# Sentences emitted by ``evidence_section._specific_response_points`` that only
# restate the requirement and describe generic drafting steps.  They are useful
# writing prompts but must not be counted as substantive clause answers.
_TEMPLATE_RESPONSE_PATTERNS = tuple(re.compile(pattern) for pattern in (
    r'按功能点准备系统实际操作截图或演示材料',
    r'清晰显示功能入口、操作路径与结果',
    r'由对应模块负责人复核',
    r'提供与所投产品名称、版本一致的知识产权证书',
    r'核对登记号、权利人及有效状态后附扫描件',
    r'纳入实施/运维服务方案',
    r'明确服务流程、责任岗位、交付物与验收记录',
    r'涉及时限或人员数量的，以招标要求及经确认的服务承诺为准',
    r'投标报价不超过招标文件规定的最高限价/预算控制价',
    r'按报价清单完整填报',
    r'报价口径与费用构成以招标文件及经确认的报价文件为准',
    r'按招标文件要求提供国家确定的认证机构出具的',
    r'处于有效期内的[^。；;]*认证证书(?:或[^。；;]*认证证书)?',
    r'证书所列产品型号须与所投产品一致',
    r'按招标文件规定格式和投标平台流程编制、签章并上传',
    r'确保签署位置、份数、附件及偏离说明完整一致',
    r'按招标文件要求通过指定渠道查询信用记录',
    r'如存在被列入失信名单或限制投标情形',
    r'按招标文件规定的格式、份数和签章要求提交资格审查材料',
    r'逐项核对证明材料的主体名称、有效期及适用范围',
    r'金额、形式与期限提交保证金或保函并留存凭证',
    r'具体金额、账户及退还条件以招标文件约定为准',
    r'在实施计划中设置关键节点与延期风险控制措施',
    r'起算日及顺延条件以招标文件及合同约定为准',
    r'取值以招标文件要求及经确认的报价文件、服务承诺或有效证明材料为准',
    r'逐项给出可核实响应值',
    r'逐项对照[^。；;]*的标准要求',
    r'对照得分条件逐项说明响应措施、实施安排和可核实依据',
    r'按得分条件组织正文与证明材料，未取得依据前不虚构得分事实',
    r'响应值以有效检测报告、认证证书或产品资料中的可核实数据为准',
    r'未取得依据前不填写未经检测的数值',
    r'围绕“?[^””。；;]{1,80}”?逐项说明实现方式、责任分工与可核实的交付成果',
    r'确保与招标要求逐条对应',
    r'按本条列明(?:量化约定)?[^。；;]*及招标文件规定的',
    r'严格执行本条期限要求',
    r'按招标文件规定的(?:金额|流程|要求|格式)',
))
_TEMPLATE_LEAD_LABEL_RE = re.compile(r'^[^：:]{1,32}[：:]')
_TEMPLATE_QUOTED_RE = re.compile(r'[“”"「」『』][^“”"「」『』]{2,200}[“”"「」『』]')
_TEMPLATE_PAREN_RE = re.compile(r'[（(][^（()）]{1,80}[)）]')
_TEMPLATE_GENERIC_ONLY_RE = re.compile(
    r'^(?:我方|我公司|本投标人|承诺|完全|实质|满足|响应|无偏离|偏离|如下|详见|具体|按照|按|依据|'
    r'根据|针对|围绕|将|对|在|并|相关|对应|要求|内容|工作|服务|方案|措施|安排|说明|如实|完整|一致|'
    r'有效|人工|确认|复核|准备|提供|提交|确保|逐项|给出|以|及|和|或|的|为|由|与|中|内|后|前|进行|'
    r'实施|执行|编制|组织|留存|核对|核对后)+$'
)


def _marker_attrs(raw: str) -> dict[str, str]:
    return {
        key: value.strip('"\'')
        for key, value in _ATTR_PAIR_RE.findall(raw or '')
    }


def _strip_markdown_noise(text: str) -> str:
    cleaned = re.sub(r'<!--.*?-->', ' ', str(text or ''), flags=re.S)
    cleaned = re.sub(r'[#*`>|_~\-]+', ' ', cleaned)
    return re.sub(r'\s+', '', cleaned)


def _clause_core_text(text: str) -> str:
    cleaned = re.sub(r'[★▲\s]+', '', str(text or ''))
    return re.sub(r'[^\w\u4e00-\u9fff]+', '', cleaned)


def _extract_clause_block(
    body: str, item: dict[str, Any],
) -> tuple[str, bool, bool]:
    """Return ``(block, found, via_marker)`` for one clause inside a body.

    Explicit ``evidence-bind`` markers win.  Legacy bodies without markers are
    split by ``###`` headings and only the block whose heading matches this
    clause is used; a body without any clause heading is a single-clause
    chapter and treated as one block.  Other clauses' blocks are never shared.
    """
    if not body:
        return '', False, False
    requirement_id = str(item.get('id') or '')
    binds = list(_EVIDENCE_BIND_RE.finditer(body))
    if binds:
        matches = [m for m in binds if requirement_id and
                   _marker_attrs(m.group(1)).get('requirement_id') == requirement_id]
        if len(matches) != 1:
            return '', False, False
        tail = body[matches[0].end():]
        next_bind = _EVIDENCE_BIND_RE.search(tail)
        if next_bind:
            tail = tail[:next_bind.start()]
        return re.split(r'(?m)^#{1,3}\s+', tail, 1)[0], True, True

    headings = list(re.finditer(r'(?m)^#{1,3}[ \t]+(.+)$', body))
    if not headings:
        return body, True, False
    title = re.sub(r'^[★▲\s]+', '', str(item.get('title') or ''))
    needles = {_clause_core_text(str(item.get('normalized_value') or '')),
               _clause_core_text(title), _clause_core_text(evidence_section._short_text(title, 48))}
    needles.discard('')
    blocks = []
    for index, heading in enumerate(headings):
        label = re.sub(r'^\d+[.、．]\s+', '', heading.group(1))
        if _clause_core_text(label) in needles:
            end = headings[index+1].start() if index+1 < len(headings) else len(body)
            blocks.append(body[heading.end():end])
    if len(blocks) == 1:
        return blocks[0], True, False
    return '', False, False


def _positive_reference_lines(text: str) -> list[str]:
    lines: list[str] = []
    for chunk in re.split(r'[\n。；;]+', str(text or '')):
        line = chunk.strip()
        if not line:
            continue
        if _NEGATIVE_EVIDENCE_RE.search(line):
            continue
        lines.append(line)
    return lines


def _clause_link_text(block: str, item: dict[str, Any]) -> str:
    """Lines of a clause block that may reference evidence, minus negative or
    pure requirement-restatement lines."""
    kept: list[str] = []
    restatements = [
        _strip_markdown_noise(str(item.get(key) or ''))
        for key in ('title', 'normalized_value', 'raw_text')
    ]
    restatements = [text for text in restatements if len(text) >= 6]
    for raw_line in block.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith('#') or stripped.startswith('<!--'):
            continue
        if _NEGATIVE_EVIDENCE_RE.search(stripped):
            continue
        metadata = _CLAUSE_RESPONSE_METADATA_RE.match(stripped)
        if metadata and not _CLAUSE_LINKABLE_METADATA_RE.match(stripped):
            continue
        compact = _strip_markdown_noise(stripped)
        if not compact:
            continue
        if any(compact == restatement or compact in restatement for restatement in restatements):
            continue
        kept.append(stripped)
    return '\n'.join(kept)


def _clause_response_text(block: str, item: dict[str, Any]) -> str:
    """Response-only content of a clause block (metadata/restatement removed)."""
    kept: list[str] = []
    restatements = [
        _strip_markdown_noise(str(item.get(key) or ''))
        for key in ('title', 'normalized_value', 'raw_text')
    ]
    restatements = [text for text in restatements if len(text) >= 6]
    for raw_line in block.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith('#') or stripped.startswith('<!--'):
            continue
        if _CLAUSE_RESPONSE_METADATA_RE.match(stripped):
            continue
        compact = _strip_markdown_noise(stripped)
        if not compact:
            continue
        if any(compact == restatement or compact in restatement for restatement in restatements):
            continue
        kept.append(stripped)
    return '\n'.join(kept)


def _response_template_only(response_text: str, item: dict[str, Any]) -> bool:
    """Whether every response line is a known boilerplate/restatement template."""
    lines = [line.strip() for line in str(response_text or '').splitlines() if line.strip()]
    if not lines:
        return False
    restatements = [
        _strip_markdown_noise(str(item.get(key) or ''))
        for key in ('title', 'normalized_value', 'raw_text')
    ]
    restatements = [text for text in restatements if len(text) >= 6]
    meaningful = False
    for line in lines:
        cleaned = re.sub(r'^[-*]\s*', '', line)
        label = _TEMPLATE_LEAD_LABEL_RE.match(cleaned)
        if label:
            cleaned = cleaned[label.end():]
        cleaned = _TEMPLATE_PAREN_RE.sub('', cleaned)
        cleaned = _TEMPLATE_QUOTED_RE.sub('', cleaned)
        for pattern in _TEMPLATE_RESPONSE_PATTERNS:
            cleaned = pattern.sub('', cleaned)
        # 标点不算实质内容，避免“针对，，并。”因标点凑够长度逃过模板识别。
        cleaned = re.sub(r'[，。；;：:、！!？?（）()“”"\'《》【】\[\]\s]+', '', cleaned)
        compact = _strip_markdown_noise(cleaned)
        for restatement in restatements:
            compact = compact.replace(restatement, '')
        if len(compact) >= 2 and not _TEMPLATE_GENERIC_ONLY_RE.match(compact):
            meaningful = True
            break
    return not meaningful


_CONDITION_FILLER_RE = re.compile(
    r'(?:不超过|不高于|不大于|至多|最多|不低于|不小于|不少于|至少|大于|高于|超过|小于|低于|少于|'
    r'以内|以下|以上|须|必须|应当|需要|要求|达到|承诺|保证|确保|提供|'
    r'我方|我公司|本公司|投标人|供应商|中标人|本项目|项目|并且|同时|以及|和|与|及|且|并|对|按|按照|符合|'
    r'时间|期限|周期|时长|能力|速率|指标|实际)+'
)
_OFFER_NEGATION_RE = re.compile(
    r'无法|不能|未能|未提供|未承诺|不满足|不符合|达不到|不具备|没有|拒绝|不含|不包含|'
    r'不可|不提供|不承诺|不支持|未达到|未满足'
)
_RESTATEMENT_CLAUSE_RE = re.compile(
    r'招标(?:文件|人|要求|规定)|采购人(?:要求|规定)|评分标准(?:要求)?|用户需求'
)
_COMMITMENT_CLAUSE_RE = re.compile(
    r'我方|我公司|本公司|投标人|承诺|实际|确保|保证|满足|完全响应|达到|提供'
)


def _split_condition_segments(text: str) -> list[str]:
    return [
        segment.strip()
        for segment in re.split(
            r'[\n。；;]+|(?<!\d)[，,]|[，,](?!\d{3}(?:\D|$))|并且|同时|以及|且',
            str(text or ''),
        )
        if segment.strip()
    ]


def _quantity_tuple(text: str, match: re.Match, *, ignore_score_points: bool = False):
    from decimal import Decimal

    prefix = text[:match.start()].rstrip()
    suffix = text[match.end():].lstrip()
    number = re.match(r'\d+(?:\.\d+)?', match.group())[0]
    unit = match.group()[len(number):].strip()
    if ignore_score_points and unit == '分':
        return None
    direction = '='
    for pattern, op in (
        (r'不超过|不高于|不大于|至多|最多|≤|<=', '<='),
        (r'不低于|不小于|不少于|至少|≥|>=', '>='),
        (r'大于|高于|超过|>', '>'), (r'小于|低于|少于|<', '<'),
    ):
        if re.search(f'(?:{pattern})$', prefix):
            direction = op
            break
    else:
        if suffix.startswith(('内', '以内', '以下')):
            direction = '<='
        elif suffix.startswith('以上'):
            direction = '>='
    base, multiplier = {
        '小时': ('秒', 3600), '分钟': ('秒', 60), '万元': ('元', 10000),
        '年': ('个月', 12), '个工作日': ('工作日', 1),
    }.get(unit, (unit, 1))
    return base, Decimal(number) * multiplier, direction


def _quantities(text: str, *, ignore_score_points: bool = False) -> list[tuple]:
    cleaned = re.sub(r'(?<=\d)[,，](?=\d{3}(?:\D|$))', '', str(text or '').replace('％', '%'))
    values = []
    for match in _CLAUSE_NUMERIC_RE.finditer(cleaned):
        value = _quantity_tuple(cleaned, match, ignore_score_points=ignore_score_points)
        if value is not None:
            values.append(value)
    return values


def _subject_terms(segment: str, match: re.Match) -> frozenset[str]:
    leftover = (segment[:match.start()] + ' ' + segment[match.end():]).replace('★', ' ')
    terms: set[str] = set()
    for part in _CONDITION_FILLER_RE.split(leftover):
        part = re.sub(r'^[0-9.%]+|[^0-9A-Za-z\u4e00-\u9fff]+', '', part)
        if len(part) < 2 or part in _CLAUSE_GENERIC_TERMS:
            continue
        terms.add(part)
        if len(part) >= 3:
            for index in range(len(part) - 1):
                gram = part[index:index + 2]
                if gram not in _CLAUSE_GENERIC_TERMS:
                    terms.add(gram)
    return frozenset(terms)


def _quantity_conditions(text: str, *, ignore_score_points: bool = False) -> list[dict[str, Any]]:
    """Numeric conditions paired with the metric subject they constrain."""
    cleaned = re.sub(r'(?<=\d)[,，](?=\d{3}(?:\D|$))', '', str(text or '').replace('％', '%'))
    conditions: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for segment in _split_condition_segments(cleaned):
        for match in _CLAUSE_NUMERIC_RE.finditer(segment):
            value = _quantity_tuple(segment, match, ignore_score_points=ignore_score_points)
            if value is None:
                continue
            subjects = _subject_terms(segment, match)
            key = (*value, tuple(sorted(subjects)))
            if key in seen:
                continue
            seen.add(key)
            conditions.append({'value': value, 'subjects': subjects})
    return conditions


def _meets_quantity(required: tuple, offered: tuple) -> bool:
    unit, limit, op = required
    other, value, bound = offered
    if unit != other:
        return False
    if op == '=':
        return bound == '=' and value == limit
    if bound != '=' and bound[0] != op[0]:
        return False
    if value == limit:
        return '=' in op or op == bound
    return value < limit if op.startswith('<') else value > limit


def _clause_substance(
    clause_text: str, response_text: str, *, category: str | None = None,
) -> bool:
    """Whether the clause's own response addresses its concrete conditions.

    Numeric conditions (``2小时``/``5年``/``99.9%``) are matched one by one with
    the metric subject they constrain (``响应≤2小时`` cannot be satisfied by a
    ``1小时`` value that belongs to ``修复``).  Restatements of the tender text,
    negated statements and exception clauses never count as an offered value.
    Standard codes or distinctive subject terms are checked otherwise.  A
    restatement-only or boilerplate block fails this check.  For scoring rules,
    point weights (``10分``/``3分``) are excluded from numeric conditions.
    """
    response_compact = _strip_markdown_noise(response_text)
    if len(response_compact) < 8:
        return False
    def codes(text: str) -> set[str]:
        return {
            re.sub(r'\s+', '', code).upper().replace('—', '-').replace('－', '-')
            for code in _CLAUSE_CODE_RE.findall(text)
        }

    standards = codes(clause_text)
    if standards and not standards.issubset(codes(response_text)):
        return False
    conditions = _quantity_conditions(
        clause_text, ignore_score_points=(category == 'scoring'),
    )
    if conditions:
        offered_clauses: list[tuple[str, list[tuple]]] = []
        for segment in _split_condition_segments(response_text):
            if _OFFER_NEGATION_RE.search(segment):
                continue
            if _RESTATEMENT_CLAUSE_RE.search(segment) and not _COMMITMENT_CLAUSE_RE.search(segment):
                continue
            quantities = _quantities(segment)
            if quantities:
                offered_clauses.append((segment, quantities))
        if not offered_clauses:
            return False
        for condition in conditions:
            subjects = condition['subjects']
            candidates = [
                (segment, quantities) for segment, quantities in offered_clauses
                if subjects and any(term in segment for term in subjects)
            ]
            if not candidates and len(conditions) == 1:
                # Single-condition legacy replies often state just “90分钟”.
                candidates = offered_clauses
            if not candidates:
                return False
            offered = [value for _segment, quantities in candidates for value in quantities]
            if not any(_meets_quantity(condition['value'], value) for value in offered):
                return False
        return True
    if standards:
        return True
    terms: list[str] = []
    raw = re.sub(r'[★▲\s]+', ' ', str(clause_text or ''))
    raw = re.sub(r'[，。；;：:、（）()“”"\'\-—/【】\[\]|]+', ' ', raw)
    for token in raw.split():
        cleaned = token
        previous = None
        while cleaned and previous != cleaned:
            previous = cleaned
            cleaned = _CLAUSE_FILLER_RE.sub('', cleaned)
        if len(cleaned) < 2 or cleaned in _CLAUSE_GENERIC_TERMS or cleaned in terms:
            continue
        terms.append(cleaned)
    terms.sort(key=len, reverse=True)
    for term in terms[:3]:
        if term in response_compact:
            return True
        probe = term[:8]
        if len(probe) >= 4 and probe in response_compact:
            return True
    return False


def _parse_iso_timestamp(value: Any) -> datetime.datetime | None:
    text = str(value or '').strip()
    if not text:
        return None
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def _legacy_link_predates_asset_version(
    asset: dict[str, Any],
    section: dict[str, Any] | None,
    row: dict[str, Any],
    *,
    source: str = 'body',
) -> bool:
    """A summary or body reference must postdate the latest asset version it cites.

    Summary references are checked against the response row's own timestamp and
    body references against the section timestamp; a later edit to the chapter
    can no longer make an older summary reference look current (and vice versa).
    Explicit current-version ``evidence-asset`` markers bypass this check.
    """
    latest = asset.get('latest_version')
    created = _parse_iso_timestamp(
        latest.get('created_at') if isinstance(latest, dict) else None
    )
    if created is None:
        return False
    if source == 'summary':
        reference = _parse_iso_timestamp(row.get('updated_at'))
    else:
        reference = _parse_iso_timestamp((section or {}).get('updated_at'))
    if reference is None:
        return False
    return created > reference


def evaluate_clause_evidence(
    item: dict[str, Any],
    row: dict[str, Any],
    section: dict[str, Any] | None,
    *,
    text_missing: bool = False,
    evidence_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Split section body / clause response / substance / evidence checks.

    ``missing_materials`` being empty never proves sufficiency.  Evidence must
    be bound to this clause: explicit ``evidence-asset`` markers (with current
    asset version), a positive response summary listing, or a reference inside
    this clause's own block.  Notes and negative statements never count as
    proof; assets from another package, model or authorizer are rejected by
    the shared applicability guard; proof materials are matched by the shared
    material vocabulary (ISO9001 ≠ ISO14001, 授权书 ≠ 承诺函 ...).
    """
    status = str(row.get('response_status') or 'uncovered')
    body = str((section or {}).get('body_markdown') or '')
    section_body_valid = bool(
        section
        and evidence_section._has_effective_content(body)
        and '【待补充】' not in body
    )
    clause_text = ' '.join([
        str(item.get('title') or ''),
        str(item.get('normalized_value') or ''),
        str(item.get('raw_text') or ''),
        *[
            str(ref.get('quote') or '')
            for ref in (item.get('source_refs') or [])
            if isinstance(ref, dict)
        ],
    ])
    block, block_found, block_via_marker = _extract_clause_block(body, item)
    if (section or {}).get('shared') and not block_via_marker and not re.search(r'(?m)^#{1,3}\s+', body):
        block, block_found = '', False
    clean_block = re.sub(r'<!--.*?-->', ' ', block, flags=re.S)
    clause_body_valid = bool(
        block_found
        and clean_block.strip()
        and evidence_section._has_effective_content(block)
        and '【待补充】' not in block
    )
    response_text = _clause_response_text(block, item) if block_found else ''
    clause_response_present = bool(
        clause_body_valid and len(_strip_markdown_noise(response_text)) >= 8
    )
    clause_template_only = bool(
        clause_response_present and _response_template_only(response_text, item)
    )
    clause_substantive = bool(
        clause_response_present
        and not clause_template_only
        and _clause_substance(clause_text, response_text, category=item.get('category'))
    )
    is_formal = status in FORMAL_RESPONSE_STATUSES
    clause_responded = is_formal and not text_missing

    specs = required_materials_for_text(clause_text)
    required = [spec['label'] for spec in specs]
    result: dict[str, Any] = {
        'section_body_valid': section_body_valid,
        'body_valid': section_body_valid,
        'clause_block_found': block_found,
        'clause_block_via_marker': block_via_marker,
        'clause_body_valid': clause_body_valid,
        'clause_response_present': clause_response_present,
        'clause_template_only': clause_template_only,
        'clause_substantive': clause_substantive,
        'clause_responded': clause_responded,
        'evidence_linked': False,
        'evidence_valid': False,
        'evidence_sufficient': False,
        'manual_review': False,
        'evidence_status': 'not_responded',
        'evidence_reason': '',
        'required_materials': required,
        'linked_asset_ids': [],
        'inapplicable_asset_ids': [],
        'stale_asset_ids': [],
    }
    if not clause_responded:
        result['evidence_reason'] = 'not_responded'
        return result
    if not clause_body_valid:
        result['evidence_status'] = 'insufficient'
        result['evidence_reason'] = 'body_invalid_or_placeholder'
        return result

    context = evidence_context or {}
    assets = list(context.get('assets') or [])
    context_available = isinstance(evidence_context, dict)
    today = _reference_date(context.get('as_of'))
    summary = str(row.get('response_summary') or '')
    scope_info = requirement_scope(item)
    item_id = str(item.get('id') or '')

    linked: list[dict[str, Any]] = []
    linked_ids: set[str] = set()
    inapplicable_ids: set[str] = set()
    stale_ids: set[str] = set()
    stale_objs: dict[str, dict[str, Any]] = {}
    unverified_marker_ids: set[str] = set()

    def _asset_key(asset: dict[str, Any]) -> str:
        return str(asset.get('id') or asset.get('title') or '')

    def _link_asset(
        asset: dict[str, Any], *, from_marker: bool = False, source: str = 'body',
    ) -> None:
        key = _asset_key(asset)
        if key in linked_ids or key in stale_ids:
            return
        if not from_marker and _legacy_link_predates_asset_version(
            asset, section, row, source=source,
        ):
            # Do not fail immediately: another source with its own (newer)
            # timestamp may legitimately bind the current asset version.
            stale_objs[key] = asset
            return
        verdict = asset_applicability(
            asset, requirement_text=clause_text, scope_info=scope_info,
        )
        if not verdict.get('applicable', True):
            inapplicable_ids.add(key)
            return
        stale_objs.pop(key, None)
        linked_ids.add(key)
        linked.append(asset)

    # 1) Explicit evidence-asset markers written by evidence_section.  Any asset
    #    that has versions must bind an explicit, currently latest version;
    #    versionless markers are routed to manual review instead of skipping
    #    the staleness check.
    marker_found_for_clause = False
    for match in _EVIDENCE_ASSET_RE.finditer(block):
        attrs = _marker_attrs(match.group(1))
        marker_req = attrs.get('requirement_id')
        if not item_id or marker_req != item_id:
            continue
        marker_found_for_clause = True
        asset_id = attrs.get('asset_id') or ''
        asset = next(
            (candidate for candidate in assets if str(candidate.get('id') or '') == asset_id),
            None,
        )
        if asset is None:
            continue
        marker_version = attrs.get('asset_version_id') or ''
        latest = asset.get('latest_version')
        latest_id = str(latest.get('id') or '') if isinstance(latest, dict) else ''
        has_versions = bool(
            isinstance(latest, dict) and (latest.get('id') or latest.get('version'))
        )
        if has_versions and not marker_version:
            unverified_marker_ids.add(_asset_key(asset))
            continue
        if marker_version:
            if not latest_id or marker_version != latest_id:
                key = _asset_key(asset)
                stale_ids.add(key)
                stale_objs.pop(key, None)
                linked_ids.discard(key)
                linked[:] = [entry for entry in linked if _asset_key(entry) != key]
                continue
        _link_asset(asset, from_marker=True)

    # 2) Positive response summary listing (notes never count as proof).  Its
    #    timestamp is the response row's updated_at, not the chapter's.
    positive_summary = '\n'.join(_positive_reference_lines(summary))
    for asset in assets:
        title = str(asset.get('title') or '').strip()
        certificate_no = str(asset.get('certificate_no') or '').strip()
        if (
            (len(title) >= 4 and title in positive_summary)
            or (len(certificate_no) >= 4 and certificate_no in positive_summary)
        ):
            _link_asset(asset, source='summary')
    if positive_summary.startswith('可用资产：'):
        names = [
            part.strip()
            for part in re.split(r'[、,，;；\n]+', positive_summary[len('可用资产：'):])
            if part.strip()
        ]
        for asset in assets:
            title = str(asset.get('title') or '').strip()
            if title and any(
                name == title or (len(name) >= 4 and name in title) for name in names
            ):
                _link_asset(asset, source='summary')

    # 3) Legacy clause-block references limited to this clause's own block.
    #    Their timestamp is the section's updated_at.
    attachment_lines: list[str] = []
    if block:
        link_text = _clause_link_text(block, item)
        for asset in assets:
            if _asset_key(asset) in stale_ids:
                continue
            title = str(asset.get('title') or '').strip()
            certificate_no = str(asset.get('certificate_no') or '').strip()
            if (
                (len(title) >= 4 and title in link_text)
                or (len(certificate_no) >= 4 and certificate_no in link_text)
            ):
                _link_asset(asset, source='body')
        for line in block.splitlines():
            if '附件证据' not in line:
                continue
            attachment_lines.append(line)
            if _NEGATIVE_EVIDENCE_RE.search(line):
                continue
            quote = line.split('：', 1)[-1].strip()
            quote = re.sub(r'^[（(]\s*p?\.?\s*\d+\s*[）)]\s*', '', quote)
            if len(quote) < 6:
                continue
            for asset in assets:
                if _asset_key(asset) in stale_ids:
                    continue
                if quote[:24] in _asset_evidence_text(asset):
                    _link_asset(asset, source='body')
                    break

    stale_ids.update(stale_objs.keys() - linked_ids)
    has_listed_asset_summary = bool(
        positive_summary.startswith('可用资产：')
        and positive_summary[len('可用资产：'):].strip()
    )
    evidence_linked = bool(linked) or bool(
        not context_available
        and (attachment_lines or has_listed_asset_summary or marker_found_for_clause)
    )
    result['evidence_linked'] = evidence_linked
    result['linked_asset_ids'] = [_asset_key(asset) for asset in linked]
    result['inapplicable_asset_ids'] = sorted(inapplicable_ids)
    result['stale_asset_ids'] = sorted(stale_ids)
    result['unverified_asset_ids'] = sorted(unverified_marker_ids)
    if stale_ids:
        result.update(evidence_status='insufficient', evidence_reason='stale_asset_version')
        return result
    if unverified_marker_ids:
        # A marker without an explicit version cannot prove which attachment
        # version it cites; never treat evidence as sufficient without review.
        result.update(
            evidence_status='pending_manual_review',
            evidence_reason='marker_missing_asset_version',
            manual_review=True,
        )
        return result
    if not evidence_linked:
        if inapplicable_ids:
            result['evidence_status'] = 'insufficient'
            result['evidence_reason'] = 'evidence_scope_mismatch'
        elif required:
            result['evidence_status'] = 'insufficient'
            result['evidence_reason'] = 'evidence_not_linked'
        else:
            result['evidence_status'] = 'pending_manual_review'
            result['evidence_reason'] = 'no_proof_material_detected'
            result['manual_review'] = True
        return result

    if not context_available:
        result['evidence_status'] = 'pending_manual_review'
        result['evidence_reason'] = 'evidence_context_missing'
        result['manual_review'] = True
        return result

    valid_assets = [
        asset for asset in linked if _asset_usable_for_evidence(asset, today)
    ]
    invalid_assets = [
        asset for asset in linked if not _asset_usable_for_evidence(asset, today)
    ]
    if attachment_lines and not linked:
        result['evidence_status'] = 'pending_manual_review'
        result['evidence_reason'] = 'quote_without_current_asset_version'
        result['manual_review'] = True
        return result
    if invalid_assets and not valid_assets:
        result['evidence_status'] = 'insufficient'
        result['evidence_reason'] = 'evidence_invalid_or_expired'
        return result
    if invalid_assets:
        result['evidence_status'] = 'insufficient'
        result['evidence_reason'] = 'partial_evidence_invalid'
        return result
    result['evidence_valid'] = True
    if not required:
        result['evidence_status'] = 'pending_manual_review'
        result['evidence_reason'] = 'no_proof_material_detected'
        result['manual_review'] = True
        return result
    missing_materials = [
        spec['label'] for spec in specs
        if not material_coverage(valid_assets, spec, scope_info)
    ]
    if missing_materials:
        result['evidence_status'] = 'insufficient'
        result['evidence_reason'] = (
            'required_material_not_matched:' + ','.join(missing_materials)
        )
        return result
    if not clause_response_present:
        result.update(evidence_status='insufficient', evidence_reason='missing_clause_response')
        return result
    result['evidence_sufficient'] = True
    result['evidence_status'] = 'sufficient'
    result['evidence_reason'] = ''
    return result


def _source_clauses_for_matching(
    source_clauses: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index, clause in enumerate(source_clauses or []):
        text = _compact_clause(
            str(clause.get('plain_text') or clause.get('text') or '')
        )
        scope = classify_clause_fields(
            package=clause.get('package'),
            package_candidates=clause.get('package_candidates'),
            package_source=clause.get('package_source'),
        )
        result.append({
            'index': index,
            'text': text,
            'marker': str(clause.get('marker') or ''),
            'scope': _scope_value(scope),
            'offset': clause.get('offset'),
            'line': clause.get('line'),
        })
    return result


def mandatory_clause_stats(
    requirements: list[dict],
    responses_by_req: dict[str, dict[str, Any]],
    star_missing_ids: set[str] | None = None,
    source_clause_total: int | None = None,
    sections_by_id: dict[str, dict[str, Any]] | None = None,
    source_clauses: list[dict[str, Any]] | None = None,
    evidence_context: dict[str, Any] | None = None,
    document_version_id: str | None = None,
    extractor_version: str | None = None,
) -> dict[str, Any]:
    """Source-clause-centric clause stats with one-to-one traceable mapping.

    Every rate uses the source-clause set as denominator and only canonical
    matched clauses as numerator: duplicate requirement rows, orphan records,
    wrong-package records, conflict/rejected rows and stale-version leftovers
    are reported separately and never inflate coverage.  Percentages are never
    clamped — structural one-to-one mapping keeps them honest.

    Response quality is split into: body valid, clause actually responded,
    evidence linked, evidence valid, evidence sufficient and manual review.
    """
    star_missing_ids = star_missing_ids or set()
    all_items = [dict(item) for item in requirements]
    conflicts = [
        item for item in all_items
        if str(item.get('review_status') or '') == 'conflict'
    ]
    rejected = [
        item for item in all_items
        if str(item.get('review_status') or '') == 'rejected'
    ]
    stale_version: list[dict[str, Any]] = []
    stale_extractor: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for item in all_items:
        status = str(item.get('review_status') or 'draft')
        if status in {'conflict', 'rejected'}:
            continue
        if (
            document_version_id
            and item.get('document_version_id')
            and str(item.get('document_version_id')) != str(document_version_id)
        ):
            stale_version.append(item)
            continue
        if (
            extractor_version
            and item.get('extractor_version')
            and str(item.get('extractor_version')) != str(extractor_version)
        ):
            stale_extractor.append(item)
            continue
        if not checks._is_mandatory_marker_item(item):
            continue
        candidates.append(item)

    unmatched_records: list[dict[str, Any]] = []
    unmatched_sources: list[dict[str, Any]] = []
    slots: list[dict[str, Any] | None] = []

    if source_clauses is not None:
        sources = _source_clauses_for_matching(source_clauses)
        total = len(sources)
        item_info: list[dict[str, Any]] = []
        for item_index, item in enumerate(candidates):
            offset, line = _item_location(item)
            item_info.append({
                'index': item_index,
                'item': item,
                'text': _requirement_clause_text(item),
                'marker': _item_marker(item),
                'scope': _scope_value(requirement_scope(item)),
                'offset': offset,
                'line': line,
            })
        adjacency: list[list[int]] = []
        priorities_by_item: list[dict[int, tuple]] = []
        for info in item_info:
            priorities: dict[int, tuple] = {}
            edges: list[int] = []
            for src in sources:
                if (
                    info['marker'] and src['marker']
                    and info['marker'] != src['marker']
                ):
                    continue
                if not _package_compatible(src['scope'], info['scope']):
                    continue
                score = _clause_match_score(src['text'], info['text'])
                if score <= 0:
                    continue
                offset_match = (
                    info['offset'] is not None
                    and src['offset'] is not None
                    and int(info['offset']) == int(src['offset'])
                )
                line_match = (
                    info['line'] is not None
                    and src['line'] is not None
                    and int(info['line']) == int(src['line'])
                )
                priorities[src['index']] = (
                    1 if offset_match else 0,
                    1 if line_match else 0,
                    score,
                )
                edges.append(src['index'])
            edges.sort(key=lambda idx: priorities[idx], reverse=True)
            adjacency.append(edges)
            priorities_by_item.append(priorities)

        matched_source: dict[int, int] = {}
        matched_item: dict[int, int] = {}

        def _assign(item_index: int, visited: set[int]) -> bool:
            for source_index in adjacency[item_index]:
                if source_index in visited:
                    continue
                visited.add(source_index)
                other = matched_source.get(source_index)
                if other is None or _assign(other, visited):
                    matched_source[source_index] = item_index
                    matched_item[item_index] = source_index
                    return True
            return False

        order = sorted(
            range(len(item_info)),
            key=lambda i: (
                priorities_by_item[i][adjacency[i][0]] if adjacency[i] else (0, 0, 0.0),
                -i,
            ),
            reverse=True,
        )
        for item_index in order:
            if adjacency[item_index]:
                _assign(item_index, set())

        for info in item_info:
            if info['index'] in matched_item:
                continue
            text_matches = [
                src for src in sources
                if (
                    (not info['marker'] or not src['marker'] or src['marker'] == info['marker'])
                    and _clause_match_score(src['text'], info['text']) > 0
                )
            ]
            if not text_matches:
                classification = 'orphan'
                reason = 'no_matching_source_clause'
            elif any(
                _package_compatible(src['scope'], info['scope'])
                for src in text_matches
            ):
                classification = 'duplicate'
                reason = 'source_clause_already_matched'
            else:
                classification = 'wrong_package'
                reason = 'package_scope_mismatch'
            unmatched_records.append({
                'requirement_id': info['item'].get('id'),
                'title': info['item'].get('title'),
                'classification': classification,
                'reason': reason,
            })
        for src in sources:
            if src['index'] in matched_source:
                slots.append(item_info[matched_source[src['index']]]['item'])
            else:
                slots.append(None)
                unmatched_sources.append({
                    'source_clause_index': src['index'],
                    'line': src['line'],
                    'offset': src['offset'],
                    'marker': src['marker'],
                    'text': src['text'][:200],
                    'reason': 'missing_requirement',
                })
    else:
        seen_identity: dict[tuple, int] = {}
        canonical: list[dict[str, Any]] = []
        for item in candidates:
            key = (
                _item_marker(item),
                _requirement_clause_text(item),
                _scope_value(requirement_scope(item)),
            )
            if key in seen_identity:
                unmatched_records.append({
                    'requirement_id': item.get('id'),
                    'title': item.get('title'),
                    'classification': 'duplicate',
                    'reason': 'identical_clause_identity',
                })
                continue
            seen_identity[key] = len(canonical)
            canonical.append(item)
        total = source_clause_total if source_clause_total is not None else len(canonical)
        for index in range(total):
            if index < len(canonical):
                slots.append(canonical[index])
            else:
                slots.append(None)
                unmatched_sources.append({
                    'source_clause_index': index,
                    'reason': 'missing_requirement',
                })
        for extra in canonical[total:]:
            unmatched_records.append({
                'requirement_id': extra.get('id'),
                'title': extra.get('title'),
                'classification': 'orphan',
                'reason': 'more_unique_clauses_than_source_total',
            })

    items: list[dict[str, Any]] = []
    status_counts: dict[str, int] = {}
    matrix_covered = 0
    loose_covered = 0
    formal_responded = 0
    waived = 0
    valid_waiver_count = 0
    invalid_waiver_count = 0
    invalid_waiver_reasons: dict[str, int] = {}
    body_valid_count = 0
    clause_body_valid_count = 0
    clause_response_count = 0
    clause_template_only_count = 0
    clause_substantive_count = 0
    clause_responded_count = 0
    evidence_linked_count = 0
    evidence_valid_count = 0
    evidence_sufficient_count = 0
    manual_review_count = 0
    insufficient_evidence_count = 0

    for slot_index, item in enumerate(slots):
        if item is None:
            continue
        item_id = str(item.get('id') or '')
        has_matrix_row = item_id in responses_by_req
        row = responses_by_req.get(item_id) or {}
        status = str(row.get('response_status') or 'uncovered')
        status_counts[status] = status_counts.get(status, 0) + 1
        text_missing = item_id in star_missing_ids
        responded = status in EFFECTIVE_RESPONSE_STATUSES and not text_missing
        if has_matrix_row:
            matrix_covered += 1
        if responded:
            loose_covered += 1
        is_formal = status == 'responded'
        if is_formal:
            formal_responded += 1
        is_waived = status in VALID_WAIVER_STATUSES
        waiver_valid = False
        waiver_reasons: list[str] = []
        if is_waived:
            waived += 1
            waiver_valid, waiver_reasons = validate_waiver(item, row)
            if waiver_valid:
                valid_waiver_count += 1
            else:
                invalid_waiver_count += 1
                for reason in waiver_reasons:
                    invalid_waiver_reasons[reason] = (
                        invalid_waiver_reasons.get(reason, 0) + 1
                    )
        if sections_by_id is not None:
            section = sections_by_id.get(str(row.get('section_id') or '')) or None
            evidence = evaluate_clause_evidence(
                item,
                row,
                section,
                text_missing=text_missing,
                evidence_context=evidence_context,
            )
        else:
            evidence = {
                'body_valid': None,
                'section_body_valid': None,
                'clause_block_found': None,
                'clause_block_via_marker': None,
                'clause_body_valid': None,
                'clause_response_present': None,
                'clause_template_only': None,
                'clause_substantive': None,
                'clause_responded': is_formal and not text_missing,
                'evidence_linked': None,
                'evidence_valid': None,
                'evidence_sufficient': None,
                'manual_review': None,
                'evidence_status': 'not_evaluated',
                'evidence_reason': '',
                'required_materials': [],
                'linked_asset_ids': [],
                'inapplicable_asset_ids': [],
                'stale_asset_ids': [],
            }
        if evidence['body_valid']:
            body_valid_count += 1
        if evidence.get('clause_body_valid'):
            clause_body_valid_count += 1
        if evidence.get('clause_response_present'):
            clause_response_count += 1
        if evidence.get('clause_template_only'):
            clause_template_only_count += 1
        if evidence.get('clause_substantive'):
            clause_substantive_count += 1
        if evidence['clause_responded']:
            clause_responded_count += 1
        if evidence['evidence_linked']:
            evidence_linked_count += 1
        if evidence['evidence_valid']:
            evidence_valid_count += 1
        if evidence['evidence_sufficient']:
            evidence_sufficient_count += 1
        if evidence['manual_review']:
            manual_review_count += 1
        if evidence['evidence_status'] == 'insufficient':
            insufficient_evidence_count += 1
        items.append({
            'id': item_id,
            'title': item.get('title') or '',
            'source_clause_index': slot_index,
            'response_status': status,
            'has_matrix_row': has_matrix_row,
            'text_check_missing': text_missing,
            'responded': responded,
            'formal_responded': is_formal,
            'waived': is_waived,
            'valid_waiver': waiver_valid,
            'waiver_invalid_reasons': waiver_reasons,
            'body_valid': evidence['body_valid'],
            'section_body_valid': evidence.get('section_body_valid'),
            'clause_block_found': evidence.get('clause_block_found'),
            'clause_block_via_marker': evidence.get('clause_block_via_marker'),
            'clause_body_valid': evidence.get('clause_body_valid'),
            'clause_response_present': evidence.get('clause_response_present'),
            'clause_template_only': evidence.get('clause_template_only'),
            'clause_substantive': evidence.get('clause_substantive'),
            'clause_responded': evidence['clause_responded'],
            'evidence_linked': evidence['evidence_linked'],
            'evidence_valid': evidence['evidence_valid'],
            'evidence_sufficient': evidence['evidence_sufficient'],
            'manual_review': evidence['manual_review'],
            'evidence_status': evidence['evidence_status'],
            'evidence_reason': evidence['evidence_reason'],
            'required_materials': evidence['required_materials'],
            'linked_asset_ids': evidence['linked_asset_ids'],
            'inapplicable_asset_ids': evidence.get('inapplicable_asset_ids') or [],
            'stale_asset_ids': evidence.get('stale_asset_ids') or [],
            'content_evidence_complete': evidence['evidence_sufficient'],
        })

    active_total = len(candidates)
    matched_count = len(items)
    duplicate_count = sum(
        1 for record in unmatched_records
        if record['classification'] == 'duplicate'
    )
    wrong_package_count = sum(
        1 for record in unmatched_records
        if record['classification'] == 'wrong_package'
    )
    orphan_count = sum(
        1 for record in unmatched_records
        if record['classification'] == 'orphan'
    )
    missing_source_count = sum(1 for slot in slots if slot is None)

    if total:
        rate = round(loose_covered / total, 4)
        formal_rate = round(formal_responded / total, 4)
        waived_rate = round(valid_waiver_count / total, 4)
        evidence_sufficient_rate = (
            round(evidence_sufficient_count / total, 4)
            if sections_by_id is not None else None
        )
        clause_body_valid_rate = (
            round(clause_body_valid_count / total, 4)
            if sections_by_id is not None else None
        )
        clause_response_rate = (
            round(clause_response_count / total, 4)
            if sections_by_id is not None else None
        )
        clause_template_only_rate = (
            round(clause_template_only_count / total, 4)
            if sections_by_id is not None else None
        )
        clause_substantive_rate = (
            round(clause_substantive_count / total, 4)
            if sections_by_id is not None else None
        )
        stored_rate = round(matched_count / total, 4)
        matrix_rate = round(matrix_covered / total, 4)
        state = 'evaluated'
        display = f'{loose_covered}/{total}（{rate:.0%}）'
        formal_display = f'{formal_responded}/{total}（{formal_rate:.0%}）'
        waived_display = f'{valid_waiver_count}/{total}（{waived_rate:.0%}）'
        evidence_display = (
            f'{evidence_sufficient_count}/{total}（{evidence_sufficient_rate:.0%}）'
            if evidence_sufficient_rate is not None else '无法评估'
        )
        clause_body_valid_display = (
            f'{clause_body_valid_count}/{total}（{clause_body_valid_rate:.0%}）'
            if clause_body_valid_rate is not None else '无法评估'
        )
        clause_response_display = (
            f'{clause_response_count}/{total}（{clause_response_rate:.0%}）'
            if clause_response_rate is not None else '无法评估'
        )
        clause_template_only_display = (
            f'{clause_template_only_count}/{total}（{clause_template_only_rate:.0%}）'
            if clause_template_only_rate is not None else '无法评估'
        )
        clause_substantive_display = (
            f'{clause_substantive_count}/{total}（{clause_substantive_rate:.0%}）'
            if clause_substantive_rate is not None else '无法评估'
        )
    else:
        rate = None
        formal_rate = None
        waived_rate = None
        evidence_sufficient_rate = None
        clause_body_valid_rate = None
        clause_response_rate = None
        clause_template_only_rate = None
        clause_substantive_rate = None
        stored_rate = None
        matrix_rate = None
        state = 'not_detected'
        display = '未检出／无法评估'
        formal_display = '未检出／无法评估'
        waived_display = '未检出／无法评估'
        evidence_display = '无法评估'
        clause_body_valid_display = '无法评估'
        clause_response_display = '无法评估'
        clause_template_only_display = '无法评估'
        clause_substantive_display = '无法评估'

    return {
        'total': total,
        'source_clause_total': total,
        'active_requirement_count': active_total,
        'unique_requirement_count': active_total - duplicate_count,
        'requirement_stored_count': matched_count,
        'requirement_storage_rate': stored_rate,
        'matrix_covered_count': matrix_covered,
        'matrix_coverage_rate': matrix_rate,
        'responded': loose_covered,
        'loose_response_covered': loose_covered,
        'loose_response_coverage_rate': rate,
        'missing': total - loose_covered,
        'rate': rate,
        'formal_responded': formal_responded,
        'formal_response_rate': formal_rate,
        'waived': waived,
        'valid_waiver_count': valid_waiver_count,
        'invalid_waiver_count': invalid_waiver_count,
        'invalid_waiver_reasons': invalid_waiver_reasons,
        'valid_waiver_rate': waived_rate,
        'body_valid_count': body_valid_count,
        'clause_body_valid_count': (
            clause_body_valid_count if sections_by_id is not None else None
        ),
        'clause_body_valid_rate': clause_body_valid_rate,
        'clause_response_count': (
            clause_response_count if sections_by_id is not None else None
        ),
        'clause_response_rate': clause_response_rate,
        'clause_template_only_count': (
            clause_template_only_count if sections_by_id is not None else None
        ),
        'clause_template_only_rate': clause_template_only_rate,
        'clause_substantive_count': (
            clause_substantive_count if sections_by_id is not None else None
        ),
        'clause_substantive_rate': clause_substantive_rate,
        'clause_responded_count': clause_responded_count,
        'evidence_linked_count': evidence_linked_count,
        'evidence_valid_count': evidence_valid_count,
        'evidence_sufficient_count': evidence_sufficient_count,
        'evidence_sufficient_rate': evidence_sufficient_rate,
        'manual_review_count': manual_review_count,
        'insufficient_evidence_count': insufficient_evidence_count,
        'content_evidence_complete': (
            evidence_sufficient_count if sections_by_id is not None else None
        ),
        'content_evidence_rate': evidence_sufficient_rate,
        'duplicate_requirement_count': duplicate_count,
        'wrong_package_requirement_count': wrong_package_count,
        'orphan_requirement_count': orphan_count,
        'conflict_requirement_count': len(conflicts),
        'rejected_requirement_count': len(rejected),
        'stale_version_requirement_count': len(stale_version),
        'stale_extractor_requirement_count': len(stale_extractor),
        'missing_source_clause_count': missing_source_count,
        'unmatched_requirement_records': unmatched_records,
        'unmatched_source_clauses': unmatched_sources,
        'response_status_counts': status_counts,
        'status': state,
        'display': display,
        'loose_display': display,
        'formal_display': formal_display,
        'waived_display': waived_display,
        'content_evidence_display': evidence_display,
        'clause_body_valid_display': clause_body_valid_display,
        'clause_response_display': clause_response_display,
        'clause_template_only_display': clause_template_only_display,
        'clause_substantive_display': clause_substantive_display,
        'items': items,
    }


def _scoring_materials_available(item: dict, context: dict | None) -> bool:
    if context is None:
        return True  # Legacy caller has no inventory, only the matrix record.
    text = ' '.join(str(item.get(k) or '') for k in ('title', 'normalized_value', 'raw_text'))
    scope = requirement_scope(item)
    today = _reference_date(context.get('as_of'))
    candidates = [
        asset for asset in context.get('assets', [])
        if _asset_usable_for_evidence(asset, today)
        and asset_applicability(asset, requirement_text=text, scope_info=scope)['applicable']
    ]
    return all(material_coverage(candidates, spec, scope) for spec in required_materials_for_text(text))


def scoring_rule_stats(
    requirements: list[dict],
    responses_by_req: dict[str, dict[str, Any]],
    sections_by_id: dict[str, dict[str, Any]] | None = None,
    evidence_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Scoring criteria tracked separately from concrete mandatory clauses.

    Draft coverage, formal response, waiver validation, body/material
    completeness and the five evidence dimensions are reported separately.
    ``content_material_complete`` still means body text exists with no
    placeholder and no registered missing material; it is NOT evidence
    sufficiency (see ``evidence_sufficient_count`` / ``manual_review_count``).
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
    valid_waiver_count = 0
    invalid_waiver_count = 0
    content_material_complete = 0
    body_valid_count = 0
    clause_body_valid_count = 0
    clause_response_count = 0
    clause_template_only_count = 0
    clause_substantive_count = 0
    evidence_linked_count = 0
    evidence_valid_count = 0
    evidence_sufficient_count = 0
    manual_review_count = 0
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
            waiver_valid, _ = validate_waiver(item, row)
            if waiver_valid:
                valid_waiver_count += 1
            else:
                invalid_waiver_count += 1
        if sections_by_id is not None:
            section = sections_by_id.get(str(row.get('section_id') or '')) or {}
            evidence = evaluate_clause_evidence(
                item, row, section or None, evidence_context=evidence_context,
            )
            if (
                section
                and status in EFFECTIVE_RESPONSE_STATUSES
                and evidence.get('clause_response_present')
                and not _response_missing_materials(row)
                and _scoring_materials_available(item, evidence_context)
            ):
                content_material_complete += 1
            if evidence['body_valid']:
                body_valid_count += 1
            if evidence.get('clause_body_valid'):
                clause_body_valid_count += 1
            if evidence.get('clause_response_present'):
                clause_response_count += 1
            if evidence.get('clause_template_only'):
                clause_template_only_count += 1
            if evidence.get('clause_substantive'):
                clause_substantive_count += 1
            if evidence['evidence_linked']:
                evidence_linked_count += 1
            if evidence['evidence_valid']:
                evidence_valid_count += 1
            if evidence['evidence_sufficient']:
                evidence_sufficient_count += 1
            if evidence['manual_review']:
                manual_review_count += 1
    total = len(rules)
    draft_rate = round(draft_covered / total, 4) if total else None
    formal_rate = round(formal_responded / total, 4) if total else None
    waived_rate = round(waived / total, 4) if total else None
    completeness_rate = (
        round(content_material_complete / total, 4)
        if total and sections_by_id is not None else None
    )
    evidence_rate = (
        round(evidence_sufficient_count / total, 4)
        if total and sections_by_id is not None else None
    )
    clause_body_valid_rate = (
        round(clause_body_valid_count / total, 4)
        if total and sections_by_id is not None else None
    )
    clause_response_rate = (
        round(clause_response_count / total, 4)
        if total and sections_by_id is not None else None
    )
    clause_template_only_rate = (
        round(clause_template_only_count / total, 4)
        if total and sections_by_id is not None else None
    )
    clause_substantive_rate = (
        round(clause_substantive_count / total, 4)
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
        'valid_waiver_count': valid_waiver_count,
        'invalid_waiver_count': invalid_waiver_count,
        'waived_rate': waived_rate,
        'content_material_complete': (
            content_material_complete if sections_by_id is not None else None
        ),
        'content_material_completeness_rate': completeness_rate,
        'body_valid_count': body_valid_count,
        'clause_body_valid_count': (
            clause_body_valid_count if sections_by_id is not None else None
        ),
        'clause_body_valid_rate': clause_body_valid_rate,
        'clause_response_count': (
            clause_response_count if sections_by_id is not None else None
        ),
        'clause_response_rate': clause_response_rate,
        'clause_template_only_count': (
            clause_template_only_count if sections_by_id is not None else None
        ),
        'clause_template_only_rate': clause_template_only_rate,
        'clause_substantive_count': (
            clause_substantive_count if sections_by_id is not None else None
        ),
        'clause_substantive_rate': clause_substantive_rate,
        'evidence_linked_count': evidence_linked_count,
        'evidence_valid_count': evidence_valid_count,
        'evidence_sufficient_count': (
            evidence_sufficient_count if sections_by_id is not None else None
        ),
        'evidence_sufficient_rate': evidence_rate,
        'manual_review_count': manual_review_count,
        'response_status_counts': status_counts,
        'note': (
            '评分规则单独统计，不计入强制条款响应率；草稿覆盖包含 drafted/responded/waived，'
            '正式响应仅统计 responded；content_material_complete 仅表示该评分条款自身块'
            '存在独立响应内容（非仅复述要求）、无【待补充】且未登记缺失材料，不等同证据充分；'
            '条款独立响应与实质响应另见 clause_response_* / clause_substantive_*；证据充分需'
            '关联有效企业材料覆盖评分依据，无法自动判断的计入手动核实'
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


_FACT_SENTENCE_SPLIT_RE = re.compile(r'[\n。；;！？!?]+')


def classify_fact_type(sentence: str) -> str:
    """Classify a sentence carrying a numeric/credential fact.

    Explicit first-person commitments (``我公司``/``我方``) are capability or
    service claims, never tender facts; among claims, personnel/performance,
    qualification, technical and service keywords decide the evidence source.
    """
    text = str(sentence or '')
    claim = bool(_CLAIM_SUBJECT_RE.search(text))
    ordered = _FACT_TYPE_KEYWORDS
    if not claim:
        # Tender delivery/qualification wording wins over generic words such
        # as "标准" or "服务" when the sentence is not a bidder claim.
        priority = {
            FACT_TYPE_PERSONNEL: 2,
            FACT_TYPE_QUALIFICATION: 2,
            FACT_TYPE_TENDER: 4,
            FACT_TYPE_TECHNICAL: 1,
            FACT_TYPE_SERVICE: 1,
        }
        candidates: list[tuple[int, int, str]] = []
        for index, (fact_type, keywords) in enumerate(ordered):
            if any(keyword in text for keyword in keywords):
                candidates.append((priority.get(fact_type, 0), -index, fact_type))
        if candidates:
            candidates.sort(reverse=True)
            return candidates[0][2]
        return FACT_TYPE_UNCLASSIFIED
    for fact_type in (
        FACT_TYPE_PERSONNEL,
        FACT_TYPE_QUALIFICATION,
        FACT_TYPE_TECHNICAL,
        FACT_TYPE_SERVICE,
        FACT_TYPE_TENDER,
    ):
        keywords = dict(_FACT_TYPE_KEYWORDS)[fact_type]
        if any(keyword in text for keyword in keywords):
            return fact_type
    return FACT_TYPE_SERVICE


def classify_fact_type_detail(sentence: str) -> tuple[str, bool]:
    """Return ``(fact_type, confident)``; uncertain classifications go manual."""
    text = str(sentence or '')
    claim = bool(_CLAIM_SUBJECT_RE.search(text))
    ordered = _FACT_TYPE_KEYWORDS
    if not claim:
        priority = {
            FACT_TYPE_PERSONNEL: 2,
            FACT_TYPE_QUALIFICATION: 2,
            FACT_TYPE_TENDER: 4,
            FACT_TYPE_TECHNICAL: 1,
            FACT_TYPE_SERVICE: 1,
        }
        candidates: list[tuple[int, int, str]] = []
        for index, (fact_type, keywords) in enumerate(ordered):
            if any(keyword in text for keyword in keywords):
                candidates.append((priority.get(fact_type, 0), -index, fact_type))
        if not candidates:
            return (FACT_TYPE_UNCLASSIFIED, False)
        candidates.sort(reverse=True)
        if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
            return (candidates[0][2], False)
        return (candidates[0][2], True)
    matched_keywords: list[str] = []
    for fact_type in (
        FACT_TYPE_PERSONNEL,
        FACT_TYPE_QUALIFICATION,
        FACT_TYPE_TECHNICAL,
        FACT_TYPE_SERVICE,
        FACT_TYPE_TENDER,
    ):
        keywords = dict(_FACT_TYPE_KEYWORDS)[fact_type]
        if any(keyword in text for keyword in keywords):
            matched_keywords.append(fact_type)
    if not matched_keywords:
        return (FACT_TYPE_SERVICE, False)
    if len(matched_keywords) == 1:
        return (matched_keywords[0], True)
    # Multiple claim keyword families only stay auto-classified when the top
    # family is distinct; overlapping personnel/qualification wording is sent
    # to manual review instead of being silently forced into one bucket.
    top = matched_keywords[0]
    if top == FACT_TYPE_PERSONNEL and FACT_TYPE_QUALIFICATION in matched_keywords:
        if any(
            keyword in text
            for keyword in ('业绩', '合同', '项目经验', '工作经验', '类似项目', '案例', '实施经验')
        ):
            return (FACT_TYPE_PERSONNEL, True)
        return (top, False)
    if top == FACT_TYPE_TECHNICAL and FACT_TYPE_QUALIFICATION in matched_keywords:
        return (top, True)
    return (top, False)


_CERT_TOKEN_RE = re.compile(r'^[A-Z]{2,}[-A-Z0-9]{4,}$')
_DATE_YEAR_TOKEN_RE = re.compile(r'^(?:19|20)\d{2}年$')
_TOKEN_PATTERN_CACHE: dict[str, re.Pattern[str]] = {}


def _token_boundary_pattern(token: str) -> re.Pattern[str]:
    pattern = _TOKEN_PATTERN_CACHE.get(token)
    if pattern is not None:
        return pattern
    escaped = re.escape(token)
    if _CERT_TOKEN_RE.match(token):
        pattern = re.compile(rf'(?<![0-9A-Za-z.]){escaped}(?![-0-9A-Za-z])')
    elif _DATE_YEAR_TOKEN_RE.match(token):
        pattern = re.compile(rf'(?<![0-9A-Za-z.]){escaped}')
    else:
        pattern = re.compile(rf'(?<![0-9A-Za-z.]){escaped}(?!\.[0-9])(?![0-9A-Za-z])')
    _TOKEN_PATTERN_CACHE[token] = pattern
    return pattern


def _normalize_fact_token(token: str) -> str:
    return re.sub(r'\s+', '', token or '').replace('％', '%')


def _token_in_evidence(token: str, compact_text: str) -> bool:
    """Boundary-aware match: ``5年`` must not match inside ``15年``."""
    if not token or not compact_text:
        return False
    return _token_boundary_pattern(token).search(compact_text) is not None


def strict_evidence_fact_stats(
    bodies: list[str],
    evidence_sources: dict[str, str],
    inactive_sources: dict[str, str] | str | None = None,
) -> dict[str, Any]:
    """Validate each numeric/credential claim against allowed source buckets.

    Boundary matching prevents ``5年`` from being proven by ``15年`` or a
    certificate number by a longer superstring.  Misses are classified into
    ``true_missing_evidence`` / ``evidence_not_linked`` /
    ``classification_error`` / ``text_match_failed`` / ``manual_review`` so
    the result is a triage list, not an automatic "fabricated fact" verdict.
    """
    compact_sources = {
        key: _normalize_fact_token(re.sub(r'\s+', '', value or ''))
        for key, value in evidence_sources.items()
    }
    if isinstance(inactive_sources, str):
        inactive_map = {'inactive': re.sub(r'\s+', '', inactive_sources)}
    elif isinstance(inactive_sources, dict):
        inactive_map = {
            key: re.sub(r'\s+', '', value or '')
            for key, value in inactive_sources.items()
            if value
        }
    else:
        inactive_map = {}
    enterprise_buckets = (
        'enterprise_qualification',
        'personnel_performance',
        'technical_material',
        'confirmed_response',
    )
    by_type: dict[str, dict[str, Any]] = {
        fact_type: {'total': 0, 'unevidenced': 0}
        for fact_type in STRICT_EVIDENCE_SOURCES
    }
    by_reason: dict[str, int] = {
        'true_missing_evidence': 0,
        'evidence_not_linked': 0,
        'classification_error': 0,
        'text_match_failed': 0,
        'manual_review': 0,
    }
    total = 0
    unevidenced_count = 0
    samples: list[str] = []
    unevidenced_items: list[dict[str, str]] = []
    for body in bodies:
        for sentence in _FACT_SENTENCE_SPLIT_RE.split(body or ''):
            sentence = sentence.strip()
            if not sentence:
                continue
            tokens = [
                _normalize_fact_token(match.group(0))
                for match in NUMBER_FACT_RE.finditer(sentence)
            ]
            if not tokens:
                continue
            fact_type, confident = classify_fact_type_detail(sentence)
            allowed = STRICT_EVIDENCE_SOURCES.get(
                fact_type, STRICT_EVIDENCE_SOURCES[FACT_TYPE_UNCLASSIFIED],
            )
            bucket = by_type.setdefault(fact_type, {'total': 0, 'unevidenced': 0})
            for token in tokens:
                total += 1
                bucket['total'] += 1
                if any(
                    _token_in_evidence(token, compact_sources.get(source, ''))
                    for source in allowed
                ):
                    continue
                unevidenced_count += 1
                bucket['unevidenced'] += 1
                if any(
                    _token_in_evidence(token, text)
                    for text in inactive_map.values()
                ):
                    reason = 'evidence_not_linked'
                elif not confident:
                    reason = 'manual_review'
                elif any(
                    other != 'tender_original'
                    and other not in allowed
                    and _token_in_evidence(token, compact_sources.get(other, ''))
                    for other in enterprise_buckets
                ):
                    reason = 'classification_error'
                elif not any(compact_sources.get(source, '') for source in allowed):
                    reason = 'true_missing_evidence'
                else:
                    reason = 'text_match_failed'
                by_reason[reason] = by_reason.get(reason, 0) + 1
                sample = f'{fact_type}:{token}'
                if sample not in samples:
                    samples.append(sample)
                unevidenced_items.append({
                    'fact_type': fact_type,
                    'token': token,
                    'sentence': sentence[:240],
                    'reason': reason,
                })
    return {
        'total_fact_tokens': total,
        'unevidenced': unevidenced_count,
        'samples': sorted(samples)[:20],
        'unevidenced_items': unevidenced_items[:80],
        'by_fact_type': by_type,
        'by_reason': by_reason,
        'note': (
            '严格证据口径：按句子事实类型限定可接受来源（招标原文／有效且未过期的当前版本企业资质资产／'
            '人员业绩资产／产品检测资料／经人工确认的 responded 响应）；数字与证书编号使用边界匹配；'
            '未命中按真实缺证／证据未关联／分类错误／文本匹配失败／待人工核实细分，'
            '仅作风险排查清单，不等于人工逐条核实或虚构事实认定'
        ),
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


def _table_columns(conn: sqlite3.Connection, name: str) -> set[str]:
    if not _table_exists(conn, name):
        return set()
    return {
        str(row['name'])
        for row in conn.execute(f'PRAGMA table_info({name})')
    }


def evaluate_sample(
    sample_dir: Path,
    db_path: Path,
    *,
    bidder_name: str | None = None,
    identity_terms: list[str] | None = None,
    golden_dir: Path | None = None,
) -> dict[str, Any]:
    result = json.loads((sample_dir / 'result.json').read_text(encoding='utf-8'))
    project_id = result['project_id']
    bid_version_id = result['bid_version_id']
    current_doc_version = result.get('document_version_id')
    today = _today_utc8()
    conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    try:
        section_columns = _table_columns(conn, 'bid_sections')
        section_updated_at_sql = (
            'updated_at' if 'updated_at' in section_columns else 'NULL AS updated_at'
        )
        section_rows = [
            dict(row) for row in conn.execute(
                'SELECT id, section_key, title, body_markdown, '
                f'{section_updated_at_sql} '
                'FROM bid_sections WHERE bid_version_id=? ORDER BY sort_order',
                (bid_version_id,),
            )
        ]
        requirement_rows = [
            dict(row) for row in conn.execute(
                'SELECT id, project_id, document_version_id, category, field_key, '
                'title, raw_text, normalized_value, review_status, source_refs_json, '
                'extractor_version, created_at, updated_at '
                'FROM requirement_items WHERE project_id=?',
                (project_id,),
            )
        ]
        asset_columns = _table_columns(conn, 'enterprise_assets')
        base_asset_columns = (
            'a.id, a.category, a.status, a.validity_status, a.subject_name, '
            'a.certificate_no, a.title, a.issuer, a.issued_on, a.expires_on, '
            'a.review_notes, a.tags_json, a.metadata_json'
        )
        optional_asset_columns = ''
        if 'review_status' in asset_columns:
            optional_asset_columns += ', a.review_status'
        if 'enabled' in asset_columns:
            optional_asset_columns += ', a.enabled'
        if _table_exists(conn, 'project_asset_links'):
            asset_rows = [
                dict(row) for row in conn.execute(
                    f'SELECT {base_asset_columns}{optional_asset_columns} '
                    'FROM project_asset_links l '
                    'JOIN enterprise_assets a ON a.id=l.asset_id '
                    'WHERE l.project_id=?',
                    (project_id,),
                )
            ]
        else:
            asset_rows = [
                dict(row) for row in conn.execute(
                    f'SELECT {base_asset_columns}{optional_asset_columns} '
                    'FROM enterprise_assets a',
                )
            ]
        linked_asset_ids = {str(asset.get('id')) for asset in asset_rows}
        latest_version_by_asset: dict[str, dict[str, Any]] = {}
        stale_version_by_asset: dict[str, list[dict[str, Any]]] = {}
        if _table_exists(conn, 'enterprise_asset_versions'):
            version_columns = _table_columns(conn, 'enterprise_asset_versions')
            version_created_at_sql = (
                'created_at' if 'created_at' in version_columns
                else 'NULL AS created_at'
            )
            for row in conn.execute(
                'SELECT id, asset_id, version, file_name, '
                f'{version_created_at_sql} '
                'FROM enterprise_asset_versions ORDER BY asset_id, version DESC',
            ):
                entry = dict(row)
                asset_id = str(entry['asset_id'])
                if asset_id not in latest_version_by_asset:
                    latest_version_by_asset[asset_id] = entry
                else:
                    stale_version_by_asset.setdefault(asset_id, []).append(entry)
        parses_by_version: dict[str, str] = {}
        parse_by_asset: dict[str, str] = {}
        if _table_exists(conn, 'enterprise_asset_parses'):
            for row in conn.execute(
                'SELECT asset_version_id, result_json FROM enterprise_asset_parses',
            ):
                parses_by_version[str(row['asset_version_id'])] = str(
                    row['result_json'] or ''
                )
        latest_parse_text_by_asset: dict[str, str] = {}
        stale_version_parse_texts: list[str] = []
        for asset_id, version in latest_version_by_asset.items():
            if asset_id in linked_asset_ids:
                latest_parse_text_by_asset[asset_id] = parses_by_version.get(
                    str(version['id']), ''
                )
            for stale in stale_version_by_asset.get(asset_id, []):
                text = parses_by_version.get(str(stale['id']), '')
                if text:
                    stale_version_parse_texts.append(text)
        for asset in asset_rows:
            asset_id = str(asset.get('id'))
            asset['text'] = latest_parse_text_by_asset.get(asset_id, '')
            latest_version = latest_version_by_asset.get(asset_id)
            if latest_version is not None:
                asset['latest_version'] = latest_version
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
                'missing_materials_json, response_summary, notes, '
                'manual_fields_json, deviation_status, deviation_description, '
                'deviation_confirmed_by, deviation_confirmed_at, '
                'updated_by, updated_at FROM requirement_responses '
                'WHERE bid_version_id=?',
                (bid_version_id,),
            ):
                responses_by_req[str(row['requirement_item_id'])] = dict(row)
        source_markdown = _parsed_source_markdown(conn, current_doc_version)
    finally:
        conn.close()

    # Internal binding IDs must not inflate length or enter fact/duplication scans.
    bodies = [
        re.sub(r'<!--\s*evidence-(?:bind|asset)\b.*?-->', '', row.get('body_markdown') or '', flags=re.S)
        for row in section_rows
    ]
    total_chars = sum(len(body) for body in bodies)
    placeholder_total = sum(body.count('【待补充】') for body in bodies)
    zero_placeholder_sections = sum(1 for body in bodies if '【待补充】' not in body)
    empty_sections = sum(
        1 for body in bodies if not evidence_section._has_effective_content(body)
    )
    section_body_valid_sections = sum(
        1
        for body in bodies
        if evidence_section._has_effective_content(body) and '【待补充】' not in body
    )
    section_body_valid_rate = (
        round(section_body_valid_sections / len(bodies), 4) if bodies else None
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
    # Current document version + latest extractor version define active rows;
    # historical leftovers are still passed to mandatory stats so they are
    # reported as stale instead of silently counted or dropped.
    doc_version_rows = [
        row for row in requirements
        if not current_doc_version
        or not row.get('document_version_id')
        or str(row.get('document_version_id')) == str(current_doc_version)
    ]
    clause_doc_rows = [
        row for row in doc_version_rows
        if str(row.get('field_key') or '').startswith('clause:')
        and row.get('extractor_version')
    ]
    current_extractor_version = None
    if clause_doc_rows:
        current_extractor_version = max(
            clause_doc_rows,
            key=lambda row: (
                str(row.get('updated_at') or row.get('created_at') or ''),
                str(row.get('extractor_version') or ''),
            ),
        ).get('extractor_version')
    current_requirements = [
        row for row in doc_version_rows
        if not current_extractor_version
        or not row.get('extractor_version')
        or str(row.get('extractor_version')) == str(current_extractor_version)
    ]

    ctx = CheckContext(
        project_id=project_id,
        requirements=current_requirements,
        bid_sections=section_rows,
    )
    mandatory_findings = checks.mandatory_star_check(ctx)
    star_missing_ids = {
        str(finding.requirement_item_id)
        for finding in mandatory_findings
        if getattr(finding, 'requirement_item_id', None)
    }
    source_clauses = source_mandatory_clauses(source_markdown)
    section_use = {}
    for response in responses_by_req.values():
        key = response.get('section_id')
        section_use[key] = section_use.get(key, 0) + 1
    sections_by_id = {
        str(row['id']): {**row, 'shared': section_use.get(row['id'], 0) > 1}
        for row in section_rows
    }
    evidence_context = {'assets': asset_rows, 'as_of': today.isoformat()}
    mandatory_response = mandatory_clause_stats(
        requirements,
        responses_by_req,
        star_missing_ids,
        source_clause_total=len(source_clauses),
        sections_by_id=sections_by_id,
        source_clauses=source_clauses,
        evidence_context=evidence_context,
        document_version_id=current_doc_version,
        extractor_version=current_extractor_version,
    )
    clause_extraction = clause_extraction_stats(
        current_requirements, source_clauses,
    )
    slug = result.get('slug') or sample_dir.name
    golden_doc = load_golden_clauses(slug, golden_dir)
    golden_clauses = (
        golden_clause_stats(source_markdown, golden_doc, source_clauses)
        if golden_doc is not None else None
    )
    scoring_rules = scoring_rule_stats(
        current_requirements,
        responses_by_req,
        sections_by_id,
        evidence_context=evidence_context,
    )

    corpus_parts = []
    for item in current_requirements:
        corpus_parts.extend([
            item.get('title') or '',
            item.get('raw_text') or '',
            item.get('normalized_value') or '',
        ])
        for ref in item.get('source_refs') or []:
            if isinstance(ref, dict):
                for key in ('quote', 'text', 'content'):
                    if ref.get(key):
                        corpus_parts.append(str(ref[key]))
    tender_parts = list(corpus_parts)
    for asset in asset_rows:
        corpus_parts.extend(
            str(asset.get(key) or '')
            for key in (
                'subject_name', 'certificate_no', 'title', 'issuer',
                'issued_on', 'expires_on', 'review_notes', 'tags_json',
                'metadata_json', 'text',
            )
        )

    def _asset_text(asset: dict[str, Any]) -> str:
        return '\n'.join(
            str(asset.get(key) or '')
            for key in (
                'subject_name', 'certificate_no', 'title', 'issuer',
                'issued_on', 'expires_on', 'review_notes', 'tags_json',
                'metadata_json', 'text',
            )
        )

    def _asset_is_active(asset: dict[str, Any]) -> bool:
        return _asset_usable_for_evidence(asset, today)

    qualification_categories = {
        'qualification', 'certification', 'certificate', 'financial',
        'credit', 'license',
    }
    performance_categories = {'personnel', 'performance', 'contract', 'project'}
    technical_categories = {
        'technical', 'product', 'inspection', 'test_report', 'detection',
        'report', 'datasheet', 'specification',
    }
    enterprise_qualification_parts: list[str] = []
    personnel_performance_parts: list[str] = []
    technical_material_parts: list[str] = []
    inactive_parts: dict[str, list[str]] = {
        'expired_or_inactive_asset': [],
        'stale_asset_version': list(stale_version_parse_texts),
        'unconfirmed_draft_or_waived_response': [],
    }
    for asset in asset_rows:
        category = str(asset.get('category') or '').strip().lower()
        text = _asset_text(asset)
        if not _asset_is_active(asset):
            inactive_parts['expired_or_inactive_asset'].append(text)
            continue
        if category in qualification_categories:
            enterprise_qualification_parts.append(text)
        if category in performance_categories:
            personnel_performance_parts.append(text)
        if category in technical_categories:
            technical_material_parts.append(text)
    confirmed_response_parts: list[str] = []
    for row in responses_by_req.values():
        status = str(row.get('response_status') or '')
        summary_text = '\n'.join([
            str(row.get('response_summary') or ''),
            str(row.get('notes') or ''),
        ])
        if status == 'responded':
            confirmed_response_parts.extend(_positive_reference_lines(str(row.get('response_summary') or '')))
        else:
            manual_fields = _row_manual_fields(row)
            if summary_text.strip() and (
                status == 'waived' or manual_fields
            ):
                # Drafted notes edited by a human / waiver records are NOT
                # confirmed commitments; keep them only as a triage hint.
                inactive_parts['unconfirmed_draft_or_waived_response'].append(
                    summary_text
                )
    strict_sources = {
        'tender_original': '\n'.join([source_markdown, *tender_parts]),
        'enterprise_qualification': '\n'.join(enterprise_qualification_parts),
        'personnel_performance': '\n'.join(personnel_performance_parts),
        'technical_material': '\n'.join(technical_material_parts),
        'confirmed_response': '\n'.join(confirmed_response_parts),
    }
    strict_facts = strict_evidence_fact_stats(
        bodies,
        strict_sources,
        inactive_sources={
            key: '\n'.join(values)
            for key, values in inactive_parts.items()
            if values
        },
    )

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
        'slug': slug,
        'project_id': project_id,
        'sections': len(section_rows),
        'body_chars': total_chars,
        'placeholders': placeholder_total,
        'placeholder_density_per_kchar': (
            round(placeholder_total / total_chars * 1000, 2) if total_chars else 0.0
        ),
        'zero_placeholder_sections': zero_placeholder_sections,
        'empty_or_invalid_sections': empty_sections,
        'section_body_valid_count': section_body_valid_sections,
        'section_body_valid_rate': section_body_valid_rate,
        'missing_labeled_fact_rate': labeled_fact_stats(bodies),
        'mandatory_clause_response': mandatory_response,
        'mandatory_clause_extraction': clause_extraction,
        'golden_clause_extraction': golden_clauses,
        'scoring_rules': scoring_rules,
        'star_check_findings': len(mandatory_findings),
        'unevidenced_facts': unevidenced_fact_stats(bodies, '\n'.join(corpus_parts)),
        'strict_evidence_facts': strict_facts,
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
    mandatory_stored = sum(
        item['mandatory_clause_response'].get('requirement_stored_count', 0)
        for item in samples
    )
    mandatory_matrix_covered = sum(
        item['mandatory_clause_response'].get('matrix_covered_count', 0)
        for item in samples
    )
    mandatory_formal = sum(
        item['mandatory_clause_response'].get('formal_responded', 0)
        for item in samples
    )
    mandatory_waived = sum(
        item['mandatory_clause_response'].get('valid_waiver_count', 0)
        for item in samples
    )
    mandatory_invalid_waiver = sum(
        item['mandatory_clause_response'].get('invalid_waiver_count', 0)
        for item in samples
    )
    mandatory_duplicates = sum(
        item['mandatory_clause_response'].get('duplicate_requirement_count', 0)
        for item in samples
    )
    mandatory_wrong_package = sum(
        item['mandatory_clause_response'].get('wrong_package_requirement_count', 0)
        for item in samples
    )
    mandatory_orphan = sum(
        item['mandatory_clause_response'].get('orphan_requirement_count', 0)
        for item in samples
    )
    mandatory_conflict = sum(
        item['mandatory_clause_response'].get('conflict_requirement_count', 0)
        for item in samples
    )
    mandatory_stale_version = sum(
        item['mandatory_clause_response'].get('stale_version_requirement_count', 0)
        for item in samples
    )
    mandatory_stale_extractor = sum(
        item['mandatory_clause_response'].get('stale_extractor_requirement_count', 0)
        for item in samples
    )
    mandatory_missing_source = sum(
        item['mandatory_clause_response'].get('missing_source_clause_count', 0)
        for item in samples
    )
    mandatory_body_valid = sum(
        item['mandatory_clause_response'].get('body_valid_count', 0)
        for item in samples
    )
    mandatory_clause_responded = sum(
        item['mandatory_clause_response'].get('clause_responded_count', 0)
        for item in samples
    )
    mandatory_clause_body_valid_values = [
        item['mandatory_clause_response'].get('clause_body_valid_count')
        for item in samples
    ]
    mandatory_clause_body_valid = (
        sum(value for value in mandatory_clause_body_valid_values if value is not None)
        if all(value is not None for value in mandatory_clause_body_valid_values)
        else None
    )
    mandatory_clause_response_values = [
        item['mandatory_clause_response'].get('clause_response_count')
        for item in samples
    ]
    mandatory_clause_response_total = (
        sum(value for value in mandatory_clause_response_values if value is not None)
        if all(value is not None for value in mandatory_clause_response_values)
        else None
    )
    mandatory_clause_template_only_values = [
        item['mandatory_clause_response'].get('clause_template_only_count')
        for item in samples
    ]
    mandatory_clause_template_only = (
        sum(value for value in mandatory_clause_template_only_values if value is not None)
        if all(value is not None for value in mandatory_clause_template_only_values)
        else None
    )
    mandatory_clause_substantive_values = [
        item['mandatory_clause_response'].get('clause_substantive_count')
        for item in samples
    ]
    mandatory_clause_substantive = (
        sum(value for value in mandatory_clause_substantive_values if value is not None)
        if all(value is not None for value in mandatory_clause_substantive_values)
        else None
    )
    mandatory_evidence_linked = sum(
        item['mandatory_clause_response'].get('evidence_linked_count', 0)
        for item in samples
    )
    mandatory_evidence_valid = sum(
        item['mandatory_clause_response'].get('evidence_valid_count', 0)
        for item in samples
    )
    mandatory_evidence_sufficient = sum(
        item['mandatory_clause_response'].get('evidence_sufficient_count', 0)
        for item in samples
    )
    mandatory_manual_review = sum(
        item['mandatory_clause_response'].get('manual_review_count', 0)
        for item in samples
    )
    mandatory_content_values = [
        item['mandatory_clause_response'].get('content_evidence_complete')
        for item in samples
    ]
    mandatory_content_total = (
        sum(value for value in mandatory_content_values if value is not None)
        if all(value is not None for value in mandatory_content_values)
        else None
    )
    strict_fact_total = sum(
        item.get('strict_evidence_facts', {}).get('total_fact_tokens', 0)
        for item in samples
    )
    strict_fact_unevidenced = sum(
        item.get('strict_evidence_facts', {}).get('unevidenced', 0)
        for item in samples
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
    scoring_completeness_values = [
        item['scoring_rules'].get('content_material_complete') for item in samples
    ]
    scoring_content_material_total = (
        sum(value for value in scoring_completeness_values if value is not None)
        if all(value is not None for value in scoring_completeness_values)
        else None
    )
    scoring_evidence_values = [
        item['scoring_rules'].get('evidence_sufficient_count') for item in samples
    ]
    scoring_evidence_total = (
        sum(value for value in scoring_evidence_values if value is not None)
        if all(value is not None for value in scoring_evidence_values)
        else None
    )
    scoring_body_valid = sum(
        item['scoring_rules'].get('body_valid_count', 0) for item in samples
    )
    scoring_clause_body_valid_values = [
        item['scoring_rules'].get('clause_body_valid_count') for item in samples
    ]
    scoring_clause_body_valid = (
        sum(value for value in scoring_clause_body_valid_values if value is not None)
        if all(value is not None for value in scoring_clause_body_valid_values)
        else None
    )
    scoring_clause_response_values = [
        item['scoring_rules'].get('clause_response_count') for item in samples
    ]
    scoring_clause_response = (
        sum(value for value in scoring_clause_response_values if value is not None)
        if all(value is not None for value in scoring_clause_response_values)
        else None
    )
    scoring_clause_template_only_values = [
        item['scoring_rules'].get('clause_template_only_count') for item in samples
    ]
    scoring_clause_template_only = (
        sum(value for value in scoring_clause_template_only_values if value is not None)
        if all(value is not None for value in scoring_clause_template_only_values)
        else None
    )
    scoring_clause_substantive_values = [
        item['scoring_rules'].get('clause_substantive_count') for item in samples
    ]
    scoring_clause_substantive = (
        sum(value for value in scoring_clause_substantive_values if value is not None)
        if all(value is not None for value in scoring_clause_substantive_values)
        else None
    )
    scoring_evidence_linked = sum(
        item['scoring_rules'].get('evidence_linked_count', 0) for item in samples
    )
    scoring_evidence_valid = sum(
        item['scoring_rules'].get('evidence_valid_count', 0) for item in samples
    )
    scoring_manual_review = sum(
        item['scoring_rules'].get('manual_review_count', 0) for item in samples
    )
    scoring_invalid_waiver = sum(
        item['scoring_rules'].get('invalid_waiver_count', 0) for item in samples
    )
    strict_by_reason: dict[str, int] = {
        'true_missing_evidence': 0,
        'evidence_not_linked': 0,
        'classification_error': 0,
        'text_match_failed': 0,
        'manual_review': 0,
    }
    for item in samples:
        for key, value in (
            item.get('strict_evidence_facts', {}).get('by_reason') or {}
        ).items():
            strict_by_reason[key] = strict_by_reason.get(key, 0) + int(value or 0)
    if mandatory_total:
        mandatory_rate = round((mandatory_total - mandatory_missing) / mandatory_total, 4)
        mandatory_display = f'{mandatory_total - mandatory_missing}/{mandatory_total}（{mandatory_rate:.0%}）'
        mandatory_status = 'evaluated'
        mandatory_formal_rate = round(mandatory_formal / mandatory_total, 4)
        mandatory_waived_rate = round(mandatory_waived / mandatory_total, 4)
        mandatory_content_rate = (
            round(mandatory_content_total / mandatory_total, 4)
            if mandatory_content_total is not None else None
        )
    else:
        mandatory_rate = None
        mandatory_display = '未检出／无法评估'
        mandatory_status = 'not_detected'
        mandatory_formal_rate = None
        mandatory_waived_rate = None
        mandatory_content_rate = None
    golden_samples = [
        item['golden_clause_extraction'] for item in samples
        if item.get('golden_clause_extraction')
    ]
    golden_summary = None
    if golden_samples:
        golden_total = sum(g['golden_clause_count'] for g in golden_samples)
        golden_candidates = sum(g['candidate_count'] for g in golden_samples)
        golden_matched = sum(g['matched_count'] for g in golden_samples)
        golden_exact = sum(g['exact_match_count'] for g in golden_samples)
        golden_offset_checked = sum(
            g.get('source_offset_checked_count', 0) for g in golden_samples
        )
        golden_offset_matched = sum(
            g.get('source_offset_matched_count', 0) for g in golden_samples
        )
        golden_package_checked = sum(
            g.get('package_checked_count', 0) for g in golden_samples
        )
        golden_package_recognized = sum(
            g.get('package_recognized_count', 0) for g in golden_samples
        )
        golden_package_matched = sum(
            g.get('package_matched_count', 0) for g in golden_samples
        )
        golden_marker_checked = sum(
            g.get('marker_checked_count', 0) for g in golden_samples
        )
        golden_marker_matched = sum(
            g.get('marker_matched_count', 0) for g in golden_samples
        )
        golden_joint_exact = sum(
            g.get('joint_exact_match_count', 0) for g in golden_samples
        )
        golden_summary = {
            'samples': len(golden_samples),
            'golden_clause_count': golden_total,
            'candidate_count': golden_candidates,
            'matched_count': golden_matched,
            'exact_match_count': golden_exact,
            'false_positive_count': golden_candidates - golden_matched,
            'false_negative_count': golden_total - golden_matched,
            'precision': (
                round(golden_exact / golden_candidates, 4)
                if golden_candidates else None
            ),
            'recall': (
                round(golden_matched / golden_total, 4) if golden_total else None
            ),
            'completeness_rate': (
                round(golden_exact / golden_total, 4) if golden_total else None
            ),
            'source_offset_checked_count': golden_offset_checked,
            'source_offset_matched_count': golden_offset_matched,
            'source_offset_match_rate': (
                round(golden_offset_matched / golden_offset_checked, 4)
                if golden_offset_checked else None
            ),
            'package_checked_count': golden_package_checked,
            'package_recognized_count': golden_package_recognized,
            'package_recognition_rate': (
                round(golden_package_recognized / golden_package_checked, 4)
                if golden_package_checked else None
            ),
            'package_matched_count': golden_package_matched,
            'package_attribution_accuracy': (
                round(golden_package_matched / golden_package_checked, 4)
                if golden_package_checked else None
            ),
            'marker_checked_count': golden_marker_checked,
            'marker_matched_count': golden_marker_matched,
            'marker_consistency_rate': (
                round(golden_marker_matched / golden_marker_checked, 4)
                if golden_marker_checked else None
            ),
            'joint_exact_match_count': golden_joint_exact,
            'joint_exact_match_rate': (
                round(golden_joint_exact / golden_total, 4)
                if golden_total else None
            ),
        }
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
            'source_clause_total': mandatory_total,
            'requirement_stored_count': mandatory_stored,
            'requirement_storage_rate': (
                round(mandatory_stored / mandatory_total, 4) if mandatory_total else None
            ),
            'matrix_covered_count': mandatory_matrix_covered,
            'matrix_coverage_rate': (
                round(mandatory_matrix_covered / mandatory_total, 4)
                if mandatory_total else None
            ),
            'responded': mandatory_responded,
            'loose_response_covered': mandatory_responded,
            'loose_response_coverage_rate': mandatory_rate,
            'missing': mandatory_missing,
            'rate': mandatory_rate,
            'status': mandatory_status,
            'display': mandatory_display,
            'formal_responded': mandatory_formal,
            'formal_response_rate': mandatory_formal_rate,
            'waived': mandatory_waived,
            'valid_waiver_count': mandatory_waived,
            'invalid_waiver_count': mandatory_invalid_waiver,
            'valid_waiver_rate': mandatory_waived_rate,
            'body_valid_count': mandatory_body_valid,
            'clause_body_valid_count': mandatory_clause_body_valid,
            'clause_body_valid_rate': (
                round(mandatory_clause_body_valid / mandatory_total, 4)
                if mandatory_total and mandatory_clause_body_valid is not None else None
            ),
            'clause_response_count': mandatory_clause_response_total,
            'clause_response_rate': (
                round(mandatory_clause_response_total / mandatory_total, 4)
                if mandatory_total and mandatory_clause_response_total is not None else None
            ),
            'clause_template_only_count': mandatory_clause_template_only,
            'clause_template_only_rate': (
                round(mandatory_clause_template_only / mandatory_total, 4)
                if mandatory_total and mandatory_clause_template_only is not None else None
            ),
            'clause_substantive_count': mandatory_clause_substantive,
            'clause_substantive_rate': (
                round(mandatory_clause_substantive / mandatory_total, 4)
                if mandatory_total and mandatory_clause_substantive is not None else None
            ),
            'clause_responded_count': mandatory_clause_responded,
            'evidence_linked_count': mandatory_evidence_linked,
            'evidence_valid_count': mandatory_evidence_valid,
            'evidence_sufficient_count': mandatory_evidence_sufficient,
            'evidence_sufficient_rate': mandatory_content_rate,
            'manual_review_count': mandatory_manual_review,
            'content_evidence_complete': mandatory_content_total,
            'content_evidence_rate': mandatory_content_rate,
            'duplicate_requirement_count': mandatory_duplicates,
            'wrong_package_requirement_count': mandatory_wrong_package,
            'orphan_requirement_count': mandatory_orphan,
            'conflict_requirement_count': mandatory_conflict,
            'stale_version_requirement_count': mandatory_stale_version,
            'stale_extractor_requirement_count': mandatory_stale_extractor,
            'missing_source_clause_count': mandatory_missing_source,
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
        'golden_clause_extraction': golden_summary,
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
            'invalid_waiver_count': scoring_invalid_waiver,
            'waived_rate': (
                round(scoring_waived / scoring_total, 4) if scoring_total else None
            ),
            'content_material_complete': scoring_content_material_total,
            'content_material_completeness_rate': (
                round(scoring_content_material_total / scoring_total, 4)
                if scoring_total and scoring_content_material_total is not None else None
            ),
            'body_valid_count': scoring_body_valid,
            'clause_body_valid_count': scoring_clause_body_valid,
            'clause_body_valid_rate': (
                round(scoring_clause_body_valid / scoring_total, 4)
                if scoring_total and scoring_clause_body_valid is not None else None
            ),
            'clause_response_count': scoring_clause_response,
            'clause_response_rate': (
                round(scoring_clause_response / scoring_total, 4)
                if scoring_total and scoring_clause_response is not None else None
            ),
            'clause_template_only_count': scoring_clause_template_only,
            'clause_template_only_rate': (
                round(scoring_clause_template_only / scoring_total, 4)
                if scoring_total and scoring_clause_template_only is not None else None
            ),
            'clause_substantive_count': scoring_clause_substantive,
            'clause_substantive_rate': (
                round(scoring_clause_substantive / scoring_total, 4)
                if scoring_total and scoring_clause_substantive is not None else None
            ),
            'evidence_linked_count': scoring_evidence_linked,
            'evidence_valid_count': scoring_evidence_valid,
            'evidence_sufficient_count': scoring_evidence_total,
            'evidence_sufficient_rate': (
                round(scoring_evidence_total / scoring_total, 4)
                if scoring_total and scoring_evidence_total is not None else None
            ),
            'manual_review_count': scoring_manual_review,
        },
        'unevidenced_facts': sum(
            item['unevidenced_facts']['unevidenced'] for item in samples
        ),
        'strict_evidence_facts': {
            'total_fact_tokens': strict_fact_total,
            'unevidenced': strict_fact_unevidenced,
            'unevidenced_rate': (
                round(strict_fact_unevidenced / strict_fact_total, 4)
                if strict_fact_total else None
            ),
            'by_reason': strict_by_reason,
        },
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
    parser.add_argument(
        '--golden-dir', default='',
        help='可选：条款黄金标注目录（默认 docs/samples/golden）',
    )
    args = parser.parse_args(argv)
    golden_dir = Path(args.golden_dir).expanduser().resolve() if args.golden_dir else None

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
        samples.append(
            evaluate_sample(
                sample_dir, db_path, bidder_name=args.bidder_name,
                golden_dir=golden_dir,
            ),
        )
    if not samples:
        print(f'no samples under {samples_dir}', file=sys.stderr)
        return 2
    payload = {'run_dir': str(run_dir), 'samples': samples, 'aggregate': aggregate(samples)}
    for item in samples:
        mandatory = item['mandatory_clause_response']
        extraction = item['mandatory_clause_extraction']
        rules = item['scoring_rules']
        completeness_display = (
            f"{rules['content_material_complete']}/{rules['total']}"
            if rules.get('content_material_complete') is not None else '无法评估'
        )
        golden = item.get('golden_clause_extraction')
        if golden:
            golden_display = (
                f"{golden['exact_match_count']}exact/{golden['matched_count']}match/"
                f"{golden['golden_clause_count']}total "
                f"(P={golden['precision']}, R={golden['recall']}, "
                f"C={golden['completeness_rate']}, "
                f"offset={golden.get('source_offset_matched_count', 0)}/"
                f"{golden.get('source_offset_checked_count', 0)}, "
                f"pkg={golden.get('package_matched_count', 0)}/"
                f"{golden.get('package_checked_count', 0)} "
                f"rec={golden.get('package_recognized_count', 0)}/"
                f"{golden.get('package_checked_count', 0)}, "
                f"marker={golden.get('marker_matched_count', 0)}/"
                f"{golden.get('marker_checked_count', 0)}, "
                f"joint={golden.get('joint_exact_match_count', 0)}/"
                f"{golden['golden_clause_count']})"
            )
        else:
            golden_display = 'n/a'
        print(
            f"{item['slug']}: placeholders={item['placeholders']} "
            f"density={item['placeholder_density_per_kchar']}/k "
            f"empty={item['empty_or_invalid_sections']} "
            f"fact_missing={item['missing_labeled_fact_rate']['missing']}/"
            f"{item['missing_labeled_fact_rate']['total']} "
            f"mandatory_clause={mandatory['display']} "
            f"clause_stored={mandatory.get('requirement_stored_count', 0)}/"
            f"{mandatory.get('total', 0)} "
            f"matrix={mandatory.get('matrix_covered_count', 0)}/"
            f"{mandatory.get('total', 0)} "
            f"loose={mandatory.get('loose_response_covered', 0)}/"
            f"{mandatory.get('total', 0)} "
            f"formal={mandatory.get('formal_responded', 0)}/"
            f"{mandatory.get('total', 0)} "
            f"waived={mandatory.get('valid_waiver_count', 0)}/"
            f"{mandatory.get('total', 0)} "
            f"body_valid={mandatory.get('body_valid_count')} "
            f"section_body_valid_rate={item.get('section_body_valid_rate')} "
            f"clause_body_valid={mandatory.get('clause_body_valid_count')} "
            f"clause_response={mandatory.get('clause_response_count')} "
            f"clause_substantive={mandatory.get('clause_substantive_count')} "
            f"clause_responded={mandatory.get('clause_responded_count')} "
            f"evidence_linked={mandatory.get('evidence_linked_count')} "
            f"evidence_valid={mandatory.get('evidence_valid_count')} "
            f"content_evidence={mandatory.get('evidence_sufficient_count')}"
            f"/{mandatory.get('total', 0)} "
            f"manual_review={mandatory.get('manual_review_count')} "
            f"dup={mandatory.get('duplicate_requirement_count', 0)} "
            f"wrong_pkg={mandatory.get('wrong_package_requirement_count', 0)} "
            f"orphan={mandatory.get('orphan_requirement_count', 0)} "
            f"stale={mandatory.get('stale_version_requirement_count', 0)}/"
            f"{mandatory.get('stale_extractor_requirement_count', 0)} "
            f"clause_extract={extraction['extracted_clause_items']}/"
            f"{extraction['source_clause_total']} "
            f"(matched={extraction.get('matched_clause_count', 0)}, "
            f"text_hit={extraction['text_hit_count']}) "
            f"golden={golden_display} "
            f"scoring_rules draft={rules['draft_covered']}/{rules['total']} "
            f"formal={rules['formal_responded']}/{rules['total']} "
            f"waived={rules['waived']}/{rules['total']} "
            f"content_material={completeness_display} "
            f"clause_response={rules.get('clause_response_count')}/{rules['total']} "
            f"clause_substantive={rules.get('clause_substantive_count')}/{rules['total']} "
            f"unevidenced={item['unevidenced_facts']['unevidenced']} "
            f"strict_unevidenced={item['strict_evidence_facts']['unevidenced']}/"
            f"{item['strict_evidence_facts']['total_fact_tokens']} "
            f"strict_reasons={item['strict_evidence_facts'].get('by_reason')} "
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