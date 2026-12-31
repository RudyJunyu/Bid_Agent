"""B07 draft extractor: rule-first structured requirements with evidence refs."""
from __future__ import annotations

import hashlib
import os
import re
from typing import Any

from bid_agent.analysis.clause_rules import extract_clause_candidates
from bid_agent.analysis.mandatory_clauses import source_mandatory_clauses
from bid_agent.analysis.rule_extractor import PROFILE_FIELDS, extract_rule_project_profile
from bid_agent.core.package_scope import classify_clause_fields, clause_group_token
from bid_agent.parsing.document_parser import BidDocumentSection
from bid_agent.repositories import requirements as requirement_repo
from bid_agent.repositories.platform import new_id, now
from bid_agent.schemas.documents import ParsedBlock
from bid_agent.schemas.requirements import RequirementItem, SourceRef
from bid_agent.services.scoring_requirements import resolve_extraction_items
from bid_agent.services.scoring_table import scoring_items_from_blocks

EXTRACTOR_VERSION = 'b07-rule-v2'

CATEGORY_HINTS: dict[str, tuple[str, ...]] = {
    'qualification': ('资格', '资质要求', '投标人资格', '供应商资格', '特定资格', '资格审查'),
    'rejection': ('废标', '否决', '无效投标', '拒绝接收', '作无效', '投标无效'),
    'commercial': ('付款', '保证金', '履约', '商务要求', '合同履行', '质保', '交付期限', '服务期限'),
    'technical': ('技术要求', '服务要求', '技术参数', '验收', '运维', '功能要求', '性能指标', '采购需求'),
    'scoring': ('评分', '分值', '评标办法', '综合评分', '评分标准', '得分'),
}

OVERVIEW_FIELD_KEYS = {
    '项目名称': 'project_name',
    '项目编号': 'project_code',
    '采购人': 'buyer_name',
    '招标代理机构': 'agency_name',
    '项目规模和预算': 'budget_text',
    '开标时间': 'open_time',
    '投标文件提交截止时间': 'bid_deadline',
    '采购方式': 'procurement_method',
    '是否允许联合体投标': 'joint_venture',
}


def extract_requirements_from_parsed(
    *,
    project_id: str,
    document_version_id: str,
    job_id: str | None,
    parsed: dict[str, Any],
) -> list[RequirementItem]:
    sections = _coerce_sections(parsed.get('sections') or [])
    blocks = _coerce_blocks(parsed.get('blocks') or [])
    timestamp = now()
    items: list[RequirementItem] = []

    profile = extract_rule_project_profile(sections)
    # Prefer English field keys for overview; fall back to Chinese labels from rule extractor.
    overview_pairs = []
    for english_key, chinese_label in PROFILE_FIELDS.items():
        value = ''
        # rule extractor returns Chinese label keys
        value = str(profile.get(chinese_label) or '').strip()
        if value and value not in {'未提及', '未提取'}:
            overview_pairs.append((english_key, chinese_label, value))
    for chinese_label, field_key in OVERVIEW_FIELD_KEYS.items():
        value = str(profile.get(chinese_label) or '').strip()
        if value and value not in {'未提及', '未提取'}:
            if not any(pair[0] == field_key for pair in overview_pairs):
                overview_pairs.append((field_key, chinese_label, value))

    seen_overview = set()
    for field_key, title, value in overview_pairs:
        if field_key in seen_overview:
            continue
        seen_overview.add(field_key)
        refs = _locate_evidence(
            value,
            blocks,
            sections,
            evidence_hints=_overview_evidence_hints(field_key, title, value),
        )
        confidence = 0.85 if refs else 0.55
        items.append(_item(
            project_id=project_id,
            document_version_id=document_version_id,
            job_id=job_id,
            category='overview',
            field_key=field_key,
            title=title,
            raw_text=value,
            normalized_value=value,
            confidence=confidence,
            source_refs=refs,
            timestamp=timestamp,
        ))

    for section in sections:
        category = _category_for_section(section)
        if not category:
            continue
        text = (section.markdown or section.content or '').strip()
        if len(text) < 12:
            continue
        title = (section.title or category).strip()
        # Skip very large chapter dumps as a single item; prefer mid-level titles.
        if section.level <= 1 and len(text) > 2500:
            continue
        # Pure structural chapter containers ("第五章 采购需求") are not atomic
        # requirements: their concrete clauses are extracted below with field_key.
        body_only = '\n'.join(
            line for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith('#') and line.strip() != title
        )
        title_compact = re.sub(r'\s+', '', title)
        body_compact = re.sub(r'\s+', '', body_only).replace(title_compact, '') if title_compact else re.sub(r'\s+', '', body_only)
        if not body_compact:
            continue
        if (
            re.match(r'^第[0-9一二三四五六七八九十百]+章[\s\u3000]+\S', title)
            and '（' not in title and '(' not in title
            and len(title) <= 24
        ):
            continue
        quote = text if len(text) <= 800 else text[:800]
        refs = _locate_evidence(quote[:120], blocks, sections, preferred_section=section)
        if not refs:
            refs = [_section_ref(section, quote[:240])]
        items.append(_item(
            project_id=project_id,
            document_version_id=document_version_id,
            job_id=job_id,
            category=category,
            field_key=None,
            title=title[:200],
            raw_text=quote,
            normalized_value=None,
            confidence=0.7 if refs and refs[0].block_id else 0.5,
            source_refs=refs,
            timestamp=timestamp,
        ))

    # Deterministic statutory clause recall supplements section-level and LLM
    # extraction so high-frequency qualification / rejection clauses are not
    # lost when the LLM context window misses them.
    for candidate in extract_clause_candidates(blocks, sections):
        refs = [_clause_ref(candidate)]
        items.append(_item(
            project_id=project_id,
            document_version_id=document_version_id,
            job_id=job_id,
            category=candidate['category'],
            field_key=None,
            title=str(candidate.get('title') or '')[:200],
            raw_text=str(candidate.get('raw_text') or '')[:800],
            normalized_value=None,
            confidence=0.72 if candidate.get('block_id') else 0.55,
            source_refs=refs,
            timestamp=timestamp,
        ))

    # Clause-level ★／▲ extraction: each mandatory clause becomes its own
    # requirement row with stable field_key and locatable source metadata so it
    # can enter the response matrix, section mapping and compliance review.
    items.extend(_mandatory_clause_items(
        parsed=parsed,
        sections=sections,
        blocks=blocks,
        project_id=project_id,
        document_version_id=document_version_id,
        job_id=job_id,
        timestamp=timestamp,
    ))

    # Deduplicate near-identical titles within a category.
    return _dedupe(items)


_COMMERCIAL_CLAUSE_HINTS = (
    '付款', '支付', '质保', '售后', '合同', '交付', '交货', '验收', '保证金',
    '履约', '服务期', '培训', '报价', '价格', '发票', '结算',
)


def _source_markdown(
    parsed: dict[str, Any],
    sections: list[BidDocumentSection],
    blocks: list[ParsedBlock],
) -> str:
    markdown = str(parsed.get('markdown') or '')
    if markdown:
        return markdown
    if sections:
        return '\n'.join(
            str(section.markdown or section.content or '')
            for section in sections
        )
    return '\n'.join(str(block.text or '') for block in blocks)


def _mandatory_clause_category(text: str) -> str:
    return (
        'commercial'
        if any(hint in text for hint in _COMMERCIAL_CLAUSE_HINTS)
        else 'technical'
    )


def _mandatory_clause_field_key(candidate: dict[str, Any]) -> str:
    marker = str(candidate.get('marker') or '★')
    scope_info = classify_clause_fields(
        package=candidate.get('package'),
        package_candidates=candidate.get('package_candidates'),
        package_source=candidate.get('package_source'),
    )
    group = clause_group_token(scope_info)
    text = str(candidate.get('plain_text') or candidate.get('text') or '')
    digest = hashlib.sha1(
        f'{marker}|{group}|{text}'.encode('utf-8')
    ).hexdigest()[:12]
    return f'clause:{group}:{marker}:{digest}'


def _mandatory_clause_ref(
    candidate: dict[str, Any],
    blocks: list[ParsedBlock],
    sections: list[BidDocumentSection],
) -> SourceRef:
    marker = str(candidate.get('marker') or '')
    raw = str(candidate.get('raw') or candidate.get('text') or '').strip()
    quote = f'{marker}{raw}'[:2000]
    located = _locate_evidence(quote[:120], blocks, sections)
    base = located[0] if located else None
    page = candidate.get('page')
    try:
        page = int(page) if page is not None and int(page) > 0 else None
    except (TypeError, ValueError):
        page = None
    return SourceRef(
        block_id=base.block_id if base else None,
        section_index=base.section_index if base else None,
        section_path=list(base.section_path) if base else [],
        page=page or (base.page if base else None),
        quote=quote,
        line=candidate.get('line'),
        offset=candidate.get('offset'),
        marker=marker or None,
        package=candidate.get('package'),
        package_candidates=[
            str(item) for item in (candidate.get('package_candidates') or [])
        ],
        package_source=candidate.get('package_source'),
        kind=candidate.get('kind'),
    )


def _mandatory_clause_items(
    *,
    parsed: dict[str, Any],
    sections: list[BidDocumentSection],
    blocks: list[ParsedBlock],
    project_id: str,
    document_version_id: str,
    job_id: str | None,
    timestamp: str,
) -> list[RequirementItem]:
    markdown = _source_markdown(parsed, sections, blocks)
    if not markdown:
        return []
    items: list[RequirementItem] = []
    occurrences: dict[str, int] = {}
    for candidate in source_mandatory_clauses(markdown):
        marker = str(candidate.get('marker') or '')
        text = str(
            candidate.get('plain_text') or candidate.get('text') or ''
        ).strip()
        raw = str(candidate.get('raw') or text).strip()
        if not marker or len(text) < 4:
            continue
        package = candidate.get('package')
        package_candidates = [
            str(item) for item in (candidate.get('package_candidates') or [])
        ]
        base_key = _mandatory_clause_field_key(candidate)
        occurrence = occurrences.get(base_key, 0) + 1
        occurrences[base_key] = occurrence
        field_key = base_key if occurrence == 1 else f'{base_key}#{occurrence}'
        # Only a single explicit package prefixes the display title; ambiguous
        # multi-package expressions stay unprefixed so group matching cannot
        # silently assign them to the first listed package.
        prefix = f'{package} ' if package and not package_candidates else ''
        title = f'{prefix}{marker}{text}'[:200]
        if marker not in title:
            title = f'{marker}{text}'[:200]
        items.append(_item(
            project_id=project_id,
            document_version_id=document_version_id,
            job_id=job_id,
            category=_mandatory_clause_category(f'{raw} {text}'),
            field_key=field_key,
            title=title,
            raw_text=f'{marker}{raw}'[:2000],
            normalized_value=f'{marker}{text}'[:2000],
            confidence=0.88,
            source_refs=[_mandatory_clause_ref(candidate, blocks, sections)],
            timestamp=timestamp,
        ))
    return items


def _clause_ref(candidate: dict[str, Any]) -> SourceRef:
    return SourceRef(
        block_id=candidate.get('block_id'),
        section_index=candidate.get('section_index'),
        section_path=[str(part) for part in (candidate.get('section_path') or [])],
        page=candidate.get('page'),
        quote=str(candidate.get('quote') or '')[:240],
    )


def _item(**kwargs) -> RequirementItem:
    timestamp = kwargs.pop('timestamp')
    return RequirementItem(
        id=new_id('req'),
        created_at=timestamp,
        updated_at=timestamp,
        extractor_version=EXTRACTOR_VERSION,
        **kwargs,
    )


def _coerce_sections(raw: list[Any]) -> list[BidDocumentSection]:
    sections: list[BidDocumentSection] = []
    for index, item in enumerate(raw, start=1):
        if isinstance(item, BidDocumentSection):
            sections.append(item)
            continue
        if not isinstance(item, dict):
            continue
        payload = dict(item)
        payload.setdefault('index', index)
        payload.setdefault('level', 2)
        payload.setdefault('content', '')
        payload.setdefault('markdown', payload.get('content') or '')
        payload.setdefault('title', f'段落{index}')
        payload.setdefault('metadata', {})
        sections.append(BidDocumentSection.model_validate(payload))
    return sections


def _coerce_blocks(raw: list[Any]) -> list[ParsedBlock]:
    blocks: list[ParsedBlock] = []
    for item in raw:
        if isinstance(item, ParsedBlock):
            blocks.append(item)
        elif isinstance(item, dict):
            try:
                blocks.append(ParsedBlock.model_validate(item))
            except Exception:
                continue
    return blocks


def _category_for_section(section: BidDocumentSection) -> str | None:
    blob = f"{section.title}\n{section.content}"
    scores: dict[str, int] = {}
    for category, hints in CATEGORY_HINTS.items():
        score = sum(1 for hint in hints if hint in blob)
        if score:
            scores[category] = score
    if not scores:
        return None
    return max(scores, key=scores.get)


def _overview_evidence_hints(field_key: str, title: str, value: str) -> tuple[str, ...]:
    """Extra search needles for short overview values (e.g. joint_venture=否)."""
    hints: list[str] = []
    cleaned_value = re.sub(r'\s+', '', value or '')
    if field_key == 'joint_venture' or title == '是否允许联合体投标':
        hints.extend(('接受联合体投标', '联合体投标', '联合体'))
    if len(cleaned_value) < 4 and title:
        hints.append(title)
    # Prefer longer unique snippets from datetime-like values.
    if len(cleaned_value) >= 8:
        hints.append(cleaned_value[:24])
    return tuple(dict.fromkeys(h for h in hints if h))


def _locate_evidence(
    needle: str,
    blocks: list[ParsedBlock],
    sections: list[BidDocumentSection],
    preferred_section: BidDocumentSection | None = None,
    evidence_hints: tuple[str, ...] = (),
) -> list[SourceRef]:
    candidates = [needle, *evidence_hints]
    cleaned_needles = []
    for item in candidates:
        cleaned = re.sub(r'\s+', '', item or '')
        if cleaned and cleaned not in cleaned_needles:
            cleaned_needles.append(cleaned)

    if not cleaned_needles:
        if preferred_section:
            return [_section_ref(preferred_section, needle)]
        return []

    short_only = all(len(item) < 4 for item in cleaned_needles)
    if short_only:
        if preferred_section:
            return [_section_ref(preferred_section, needle)]
        return []

    for block in blocks:
        hay = re.sub(r'\s+', '', block.text or '')
        if any(
            (len(cleaned) >= 4 and cleaned[:40] in hay)
            or (len(cleaned) >= 12 and cleaned[:12] in hay)
            for cleaned in cleaned_needles
        ):
            return [SourceRef(
                block_id=block.id,
                section_index=block.section_index,
                section_path=list(block.section_path or []),
                page=block.page,
                quote=(block.text or '')[:240],
            )]

    if preferred_section:
        return [_section_ref(preferred_section, needle)]

    for section in sections:
        hay = re.sub(r'\s+', '', (section.markdown or section.content or ''))
        if any(
            (len(cleaned) >= 4 and cleaned[:40] in hay)
            or (len(cleaned) >= 12 and cleaned[:12] in hay)
            for cleaned in cleaned_needles
        ):
            return [_section_ref(section, needle)]
    return []


def _section_ref(section: BidDocumentSection, quote: str) -> SourceRef:
    metadata = section.metadata or {}
    path = metadata.get('title_path') or [section.title]
    if not isinstance(path, list):
        path = [str(path)]
    page = metadata.get('page_start') or metadata.get('page')
    try:
        page = int(page) if page is not None else None
    except (TypeError, ValueError):
        page = None
    return SourceRef(
        block_id=None,
        section_index=section.index,
        section_path=[str(part) for part in path],
        page=page if page and page > 0 else None,
        quote=(quote or section.title or '')[:240],
    )


def _dedupe(items: list[RequirementItem]) -> list[RequirementItem]:
    seen: set[tuple[str, str]] = set()
    result: list[RequirementItem] = []
    for item in items:
        token = item.field_key or re.sub(r'\s+', '', item.title)[:80]
        key = (item.category, token)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def extract_and_store(
    project_id: str,
    document_version_id: str,
    job_id: str | None,
    parsed: dict,
    user,
    *,
    use_llm: bool = False,
    llm_vendor: str | None = None,
    llm_model: str | None = None,
) -> tuple[list[dict], str]:
    items = extract_requirements_from_parsed(
        project_id=project_id,
        document_version_id=document_version_id,
        job_id=job_id,
        parsed=parsed,
    )
    extractor_version = EXTRACTOR_VERSION
    if use_llm:
        from bid_agent.services.requirement_llm_refine import (
            HYBRID_EXTRACTOR_VERSION,
            build_requirement_llm,
            llm_configured,
            refine_requirements_with_llm,
        )
        if not llm_configured():
            raise ValueError('未配置 LLM_API_KEY，无法精抽。请在 .env 填写 LLM_API_KEY 后重建 api 容器。')
        llm = build_requirement_llm(
            vendor=llm_vendor,
            model_name=llm_model,
        )
        items = refine_requirements_with_llm(
            project_id=project_id,
            document_version_id=document_version_id,
            job_id=job_id,
            parsed=parsed,
            rule_items=items,
            llm=llm,
        )
        extractor_version = HYBRID_EXTRACTOR_VERSION
    payload_items = [item.model_dump() for item in items]
    blocks = [
        block.model_dump() if hasattr(block, 'model_dump') else block
        for block in (parsed.get('blocks') or [])
    ]
    entries = scoring_items_from_blocks(blocks)
    previous_extractor = requirement_repo.latest_extractor_version(document_version_id, user)
    existing_items = (
        requirement_repo.list_for_version(
            document_version_id, user, extractor_version=previous_extractor,
        )
        if previous_extractor else []
    )
    protected_ids = (
        requirement_repo.linked_response_requirement_ids(document_version_id, user)
        if existing_items else set()
    )
    payload_items = resolve_extraction_items(
        new_items=payload_items,
        entries=entries,
        existing=existing_items,
        protected_ids=protected_ids,
    )
    saved = requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=document_version_id,
        job_id=job_id,
        items=payload_items,
        user=user,
        extractor_version=extractor_version,
    )
    return saved, extractor_version
