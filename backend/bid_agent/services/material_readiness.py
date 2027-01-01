"""Authoritative enterprise material-gap computation (no SQL).

Recomputes material gaps from requirement fields and *current* linked enterprise
assets instead of trusting client-writable ``missing_materials_json``.  Both the
response matrix builder, repository row readers and formal gates use this module
so a caller cannot clear material gaps by sending ``missing_materials=[]``.

Structured ``unmatched_proof_materials`` separates affirmative proof demands
from generic asset-matching hints so hard gates never rely on free-text labels
or client-writable ``is_mandatory``.
"""
from __future__ import annotations

from typing import Any

from bid_agent.core.material_gaps import is_auto_missing_material
from bid_agent.core.material_obligations import (
    explicit_proof_specs,
    material_obligation_kind,
)
from bid_agent.core.package_scope import requirement_scope
from bid_agent.core.proof_materials import (
    has_evidence_attachment,
    has_proof_exemption,
    material_coverage,
    required_materials_for_text,
)
from bid_agent.core.waivers import item_view_from_row
from bid_agent.services import enterprise_assets

_PERFORMANCE_PROOF_TOKENS = (
    '业绩', '类似项目', '同类项目', '中标通知书', '成交通知书', '验收证明', '验收报告',
    '合同复印件', '合同扫描件', '合同副本', '合同原件', '采购合同', '供货合同',
    '合同及发票', '合同和发票', '项目合同', '服务合同', '合同关键页',
)


def requires_performance_contract_proof(text: str) -> bool:
    """Only explicit performance/contract-proof demands trigger this missing item."""
    return any(token in str(text or '') for token in _PERFORMANCE_PROOF_TOKENS)


def compute_material_assessment(
    item: dict,
    *,
    usable_assets: list[dict],
    expired_assets: list[dict],
) -> dict[str, Any]:
    """Return ordered material-only gaps plus proof coverage and asset summary."""
    matches_all = enterprise_assets.match_assets_for_requirement(item, usable_assets)
    matches = [asset for asset in matches_all if has_evidence_attachment(asset)]
    metadata_only = [asset for asset in matches_all if not has_evidence_attachment(asset)]
    has_matches = bool(matches)
    category = item.get('category')
    title = item.get('title') or item.get('field_key') or '要求'
    text = ' '.join(str(item.get(key) or '') for key in ('title', 'normalized_value', 'raw_text'))

    proof_specs_full: list[dict] = []
    seen_proof_labels: set[str] = set()
    scope = requirement_scope(item)
    for spec in required_materials_for_text(text):
        label = str(spec.get('label') or '')
        if label in seen_proof_labels:
            continue
        seen_proof_labels.add(label)
        supported = bool(material_coverage(matches, spec, scope))
        proof_specs_full.append({'label': label, 'matched': supported})

    # Pure proof-exemption items must not emit fake qualification/asset hint gaps either.
    # Mixed clauses that still carry other unmasked proof specs are not pure exemptions.
    pure_exempt = bool(has_proof_exemption(text) and not proof_specs_full and not explicit_proof_specs(item))

    head_missing: list[str] = []
    if not pure_exempt and not has_matches and category == 'qualification':
        head_missing.append(f'企业资质／证明材料：{title}')
    elif not pure_exempt and not has_matches and category == 'commercial':
        if requires_performance_contract_proof(text):
            head_missing.append(f'业绩／合同证明：{title}')

    tail_missing: list[str] = []
    expired_hits: list[dict] = []
    if not pure_exempt and not has_matches and category in {'qualification', 'commercial'}:
        expired_hits = enterprise_assets.match_assets_for_requirement(
            item, [{**asset, 'usable': True} for asset in expired_assets],
        )
        for hit in expired_hits[:2]:
            tail_missing.append(f'关联资产已过期不可用：{hit.get("title")}')

    for entry in proof_specs_full:
        if not entry['matched']:
            tail_missing.append(f"待补证明材料：{entry['label']}")

    if not has_matches and metadata_only and not pure_exempt:
        tail_missing.append(
            '关联资产仅有元数据未上传附件：'
            + '、'.join(str(a.get('title') or '') for a in metadata_only[:3])
        )
    if (
        not has_matches and not proof_specs_full and not expired_hits
        and not metadata_only and category in {'qualification', 'commercial'}
        and not pure_exempt
    ):
        tail_missing.append('未匹配到可用企业资产')

    return {
        'head_material_missing': head_missing,
        'tail_material_missing': tail_missing,
        'material_missing': list(dict.fromkeys([*head_missing, *tail_missing])),
        'proof_materials': proof_specs_full,
        'has_matches': has_matches,
        'expired_hits': expired_hits,
        'response_summary': (
            f'可用资产：{", ".join(asset.get("title") or "" for asset in matches[:3])}'
            if matches else ''
        ),
    }


def split_linked_assets(linked_assets: list[dict]) -> tuple[list[dict], list[dict]]:
    usable = [asset for asset in linked_assets if asset.get('usable')]
    expired = [
        asset for asset in linked_assets
        if not asset.get('usable') and (
            asset.get('expired')
            or asset.get('status') == 'expired'
            or asset.get('validity_status') == 'expired'
        )
    ]
    return usable, expired


def assess_row_materials(
    row: dict,
    linked_assets: list[dict],
    *,
    include_custom_notes: bool = True,
) -> dict[str, Any]:
    """Structured row material assessment used by readers and hard gates."""
    item = item_view_from_row(row)
    usable, expired = split_linked_assets(linked_assets)
    assessment = compute_material_assessment(item, usable_assets=usable, expired_assets=expired)
    explicit_labels = {spec['label'] for spec in explicit_proof_specs(item)}
    unmatched_proof = [
        entry['label']
        for entry in assessment['proof_materials']
        if entry['label'] in explicit_labels and not entry['matched']
    ]
    gaps = list(assessment['material_missing'])
    if include_custom_notes:
        for entry in row.get('missing_materials') or []:
            if entry and not is_auto_missing_material(entry):
                gaps.append(str(entry))
    return {
        'gaps': list(dict.fromkeys(gaps)),
        'unmatched_proof_materials': unmatched_proof,
        'material_obligation_kind': material_obligation_kind(item),
    }


def authoritative_row_material_gaps(
    row: dict,
    linked_assets: list[dict],
    *,
    include_custom_notes: bool = True,
) -> list[str]:
    """Live material gaps plus human custom notes (never trusting cleared auto labels)."""
    return assess_row_materials(
        row, linked_assets, include_custom_notes=include_custom_notes,
    )['gaps']
