"""Structured material-obligation classification independent of matrix flags.

Distinguishes three business situations instead of treating every non-empty
``missing_materials`` list (or client-writable ``is_mandatory`` flag) as a hard
blocker:

- ``explicit_proof``: an affirmative proof demand (specific document/certificate
  rule triggered in an unmasked, non-exempt clause with a provision/possession
  obligation or in a qualification/rejection item).  Formal hard gates act on
  the *unmatched explicit specs* computed by ``material_readiness``.
- ``asset_hint``: only generic asset-matching reminders (e.g. ``未匹配到可用企业
  资产`` or broad head hints).  Useful review prompts, never hard export gates.
- ``exempt`` / ``scoring``: explicit proof-waiver text with no remaining demand,
  or scoring items governed by score-coverage risk acceptance.

Pure module in ``core`` (no repository/service imports).
"""
from __future__ import annotations

import re
from typing import Any

from bid_agent.core.proof_materials import (
    has_proof_exemption,
    mask_non_demand_segments,
    required_materials_for_text,
)

OBLIGATION_EXPLICIT = 'explicit_proof'
OBLIGATION_ASSET_HINT = 'asset_hint'
OBLIGATION_EXEMPT = 'exempt'
OBLIGATION_SCORING = 'scoring'

OBLIGATION_VERB_RE = re.compile(
    r'须提供|必须提供|应当提供|应提供|需提供|须提交|必须提交|应提交|需提交|'
    r'提供|提交|出具|随附|附上|附具|上传|具备|具有|持有|拥有'
)
_NEGATED_PROVISION_RE = re.compile(
    r'(?:不得|禁止|严禁|不予|不)\s*(?:提供|提交|出具|上传|随附)'
)


def item_text(item: dict[str, Any]) -> str:
    return ' '.join(
        str(item.get(key) or '')
        for key in ('title', 'normalized_value', 'raw_text')
        if item.get(key)
    )


def _dedupe_specs(specs: list[dict]) -> list[dict]:
    seen: set[str] = set()
    result: list[dict] = []
    for spec in specs or []:
        label = str(spec.get('label') or '').strip()
        if not label or label in seen:
            continue
        seen.add(label)
        result.append(spec)
    return result


def explicit_proof_specs(item: dict[str, Any]) -> list[dict]:
    """Return affirmative proof-demand specs for ``item`` (deduped by label)."""
    if str(item.get('category') or '') == 'scoring':
        return []
    text = item_text(item)
    if not text.strip():
        return []
    specs = required_materials_for_text(text)
    if not specs:
        return []
    specs = _dedupe_specs(specs)
    category = str(item.get('category') or '')
    if category in {'qualification', 'rejection'}:
        return specs
    masked = _NEGATED_PROVISION_RE.sub(
        lambda m: ' ' * len(m.group(0)), mask_non_demand_segments(text),
    )
    markers = {
        str(ref.get('marker'))
        for ref in (item.get('source_refs') or [])
        if isinstance(ref, dict) and ref.get('marker')
    }
    if OBLIGATION_VERB_RE.search(masked) or markers.intersection({'★', '▲'}):
        return specs
    return []


def has_explicit_proof_obligation(item: dict[str, Any]) -> bool:
    return bool(explicit_proof_specs(item))


def material_obligation_kind(item: dict[str, Any]) -> str:
    category = str(item.get('category') or '')
    if category == 'scoring':
        return OBLIGATION_SCORING
    if explicit_proof_specs(item):
        return OBLIGATION_EXPLICIT
    if has_proof_exemption(item_text(item)):
        return OBLIGATION_EXEMPT
    return OBLIGATION_ASSET_HINT


def is_hint_only_gap_label(value: Any) -> bool:
    """Generic asset reminders never enter the explicit-proof hard gate."""
    text = str(value or '').strip()
    return (
        text.startswith('未匹配到可用企业资产')
        or text.startswith('企业资质／证明材料：')
        or text.startswith('业绩／合同证明：')
        or text.startswith('关联资产已过期不可用：')
        or text.startswith('关联资产仅有元数据未上传附件：')
    )
