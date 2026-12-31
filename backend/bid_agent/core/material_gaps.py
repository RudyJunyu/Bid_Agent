"""Material-gap labels shared by matrix persistence, review checks and hard gates.

Material gaps (proof documents / evidence files / expired assets) are distinct
from section-mapping reminders (``待映射响应章节`` / ``章节正文待补充``).
Keeping the labels in ``core`` lets ``repositories``, ``services`` and ``core``
compute and validate the same material-gap set without import cycles.
"""
from __future__ import annotations

MATERIAL_GAP_PREFIXES = (
    '企业资质／证明材料：',
    '业绩／合同证明：',
    '待补证明材料：',
    '关联资产已过期不可用：',
    '关联资产仅有元数据未上传附件：',
)
EXACT_MATERIAL_GAPS = ('未匹配到可用企业资产',)
SECTION_MISSING_TOKENS = ('待映射响应章节', '章节正文待补充')
_AUTO_EXACT_LABELS = frozenset({*EXACT_MATERIAL_GAPS, *SECTION_MISSING_TOKENS})


def is_material_gap_entry(value: object) -> bool:
    text = str(value or '').strip()
    if not text or text in SECTION_MISSING_TOKENS:
        return False
    if any(text.startswith(label) for label in EXACT_MATERIAL_GAPS):
        return True
    return any(text.startswith(prefix) for prefix in MATERIAL_GAP_PREFIXES)


def is_auto_missing_material(value: object) -> bool:
    text = str(value or '').strip()
    return text in _AUTO_EXACT_LABELS or is_material_gap_entry(text)
