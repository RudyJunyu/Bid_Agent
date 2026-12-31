"""Authoritative enterprise material-gap computation (no SQL).

Recomputes material gaps from requirement fields and *current* linked enterprise
assets instead of trusting client-writable ``missing_materials_json``.  Both the
response matrix builder, repository row readers and formal gates use this module
so a caller cannot clear material gaps by sending ``missing_materials=[]``.
"""
from __future__ import annotations

from typing import Any

from bid_agent.core.material_gaps import is_auto_missing_material
from bid_agent.core.package_scope import requirement_scope
from bid_agent.core.proof_materials import (
    has_evidence_attachment,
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

    head_missing: list[str] = []
    if not has_matches and category == 'qualification':
        head_missing.append(f'企业资质／证明材料：{title}')
    elif not has_matches and category == 'commercial':
        text = f'{item.get("title") or ""} {item.get("raw_text") or ""}'
        if requires_performance_contract_proof(text):
            head_missing.append(f'业绩／合同证明：{title}')

    tail_missing: list[str] = []
    expired_hits: list[dict] = []
    if not has_matches and category in {'qualification', 'commercial'}:
        expired_hits = enterprise_assets.match_assets_for_requirement(
            item, [{**asset, 'usable': True} for asset in expired_assets],
        )
        for hit in expired_hits[:2]:
            tail_missing.append(f'关联资产已过期不可用：{hit.get("title")}')

    text = ' '.join(str(item.get(key) or '') for key in ('title', 'normalized_value', 'raw_text'))
    scope = requirement_scope(item)
    proof_materials = []
    for spec in required_materials_for_text(text):
        supported = bool(material_coverage(matches, spec, scope))
        proof_materials.append({'label': spec['label'], 'matched': supported})
        if not supported:
            tail_missing.append(f'待补证明材料：{spec["label"]}')

    if not has_matches and metadata_only:
        tail_missing.append(
            '关联资产仅有元数据未上传附件：'
            + '、'.join(str(a.get('title') or '') for a in metadata_only[:3])
        )
    if (
        not has_matches and not proof_materials and not expired_hits
        and not metadata_only and category in {'qualification', 'commercial'}
    ):
        tail_missing.append('未匹配到可用企业资产')

    return {
        'head_material_missing': head_missing,
        'tail_material_missing': tail_missing,
        'material_missing': list(dict.fromkeys([*head_missing, *tail_missing])),
        'proof_materials': proof_materials,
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


def authoritative_row_material_gaps(
    row: dict,
    linked_assets: list[dict],
    *,
    include_custom_notes: bool = True,
) -> list[str]:
    """Live material gaps plus human custom notes (never trusting cleared auto labels)."""
    item = item_view_from_row(row)
    usable, expired = split_linked_assets(linked_assets)
    assessment = compute_material_assessment(item, usable_assets=usable, expired_assets=expired)
    gaps = list(assessment['material_missing'])
    if include_custom_notes:
        for entry in row.get('missing_materials') or []:
            if entry and not is_auto_missing_material(entry):
                gaps.append(str(entry))
    return list(dict.fromkeys(gaps))
