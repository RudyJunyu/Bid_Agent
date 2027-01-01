"""Deterministic proof-material demands detected from tender requirement text.

Shared by response-matrix inference, evidence-constrained section drafting and
the offline quality evaluator so that all three use the same vocabulary for
授权书／检测报告／功能截图／各类证书等材料.

Each rule is a dict:
- ``trigger_keywords`` are searched in the requirement text;
- ``asset_keywords`` are searched in candidate asset content.
Keeping the two lists separate avoids both false demands (a clause mentioning
"合同金额" is not asking for a contract copy) and false proof (a template or an
unrelated certificate matching a generic word like "合同" or "体系认证").

A demand spec is ``combination='all_of'`` for a single certificate or
``combination='any_of'`` (with ``options``) when the clause links certificates
with 或/任一.  Distinct certificates (ISO9001 / ISO14001 / ISO45001 / ITSS /
安全生产许可证 / 经营许可证) never share one label: missing one must be
reported as missing no matter what other certificate exists.
"""
from __future__ import annotations

import re
from typing import Any

_ASCII_GAP_RE = re.compile(r'(?<=[0-9A-Za-z])\s+(?=[0-9A-Za-z])')
_GRADE_TOKEN_RE = re.compile(r'(?:[A-Ca-c]|[一二三四五六七八九十]{1,3}|\d{1,2})\s*级')
_OR_CONNECTOR_RE = re.compile(r'或者|或|任一|任一项|任一种|任选')
_AND_CONNECTOR_RE = re.compile(r'并且|同时|以及|和|及|与')
# Explicit exemption of the *provision/submission* act itself (never bare "无需盖章").
PROOF_EXEMPTION_RE = re.compile(
    r'(?:无需|无须|不需要|不需|不必|不用|免于|不再要求|不要求)\s*(?:提供|提交|出具|附送|随附|上传)'
)
_NON_DEMAND_SPLIT_RE = re.compile(
    r'([，,。；;！!？?\n]+|但(?:是)?|然而|而(?=须|应|需|可))'
)
_PROHIBITED_FALSE_PROOF_RE = re.compile(r'(?:不得|禁止|严禁)\s*(?:提供|提交|出具|使用)')


def mask_non_demand_segments(text: Any) -> str:
    """Blank out explicitly exempted or falsification-prohibition sub-clauses.

    Equal-length replacement preserves offsets and ``或``/``和`` grouping.  A
    rejection condition such as ``未提供ISO9001的投标无效`` is NOT masked: absence
    leading to invalid bid is still a proof obligation.  ``无需盖章`` is likewise
    not masked because it waives the seal, not the document.
    """
    raw = compact_ascii(text)
    parts = _NON_DEMAND_SPLIT_RE.split(raw)
    for index in range(0, len(parts), 2):
        part = parts[index]
        exempt = PROOF_EXEMPTION_RE.search(part) is not None
        false_proof = bool(_PROHIBITED_FALSE_PROOF_RE.search(part)) and (
            '虚假' in part or '伪造' in part
        )
        if exempt or false_proof:
            parts[index] = ' ' * len(part)
    return ''.join(parts)


def has_proof_exemption(text: Any) -> bool:
    return PROOF_EXEMPTION_RE.search(str(text or '')) is not None


def compact_ascii(text: Any) -> str:
    """Collapse whitespace between ASCII tokens so ``ISO 9001`` == ``ISO9001``."""
    return _ASCII_GAP_RE.sub('', str(text or ''))


def keyword_in_text(keyword: str, text: str) -> bool:
    """Case-insensitive keyword match with ASCII word boundaries.

    ``ISO9001`` matches ``ISO 9001`` and ``ISO9001:2015`` but not ``ISO90012``;
    Chinese keywords remain plain substring matches.
    """
    kw = compact_ascii(keyword).strip()
    if not kw:
        return False
    haystack = compact_ascii(text)
    if re.search(r'[0-9A-Za-z]', kw):
        pattern = rf'(?<![0-9A-Za-z]){re.escape(kw)}(?![0-9A-Za-z])'
        return re.search(pattern, haystack, flags=re.IGNORECASE) is not None
    return kw in haystack


def _rule(
    key: str,
    label: str,
    trigger_keywords: tuple[str, ...],
    asset_keywords: tuple[str, ...],
) -> dict:
    return {
        'key': key,
        'label': label,
        'trigger_keywords': tuple(trigger_keywords),
        'asset_keywords': tuple(asset_keywords),
    }


REQUIRED_MATERIAL_RULES: tuple[dict, ...] = (
    _rule(
        'legal_rep_authorization',
        '法定代表人授权书',
        ('法定代表人授权', '法人授权', '授权委托书'),
        ('法定代表人授权', '法人授权', '授权委托书'),
    ),
    _rule(
        'manufacturer_authorization',
        '原厂授权书',
        ('授权书', '授权函', '原厂授权', '厂家授权', '制造商授权'),
        ('授权书', '授权函', '原厂授权', '厂家授权', '制造商授权'),
    ),
    _rule(
        'commitment_letter',
        '承诺函',
        ('承诺函', '承诺书', '声明函', '承诺文件'),
        ('承诺函', '承诺书', '声明函'),
    ),
    _rule(
        'third_party_test_report',
        '第三方检测报告（带CNAS或CMA标识）',
        ('检测报告', '检验报告', '测试报告', '检测机构'),
        ('检测报告', '检验报告', '测试报告', 'CNAS', 'CMA'),
    ),
    _rule(
        'function_screenshot',
        '功能截图证明',
        ('功能截图', '界面截图', '系统截图', '截图证明', '提供截图'),
        ('功能截图', '界面截图', '系统截图', '截图证明', '软件截图'),
    ),
    _rule(
        'software_copyright',
        '软件著作权登记证书',
        ('软件著作权', '著作权登记', '软著'),
        ('软件著作权', '著作权登记', '软著'),
    ),
    _rule(
        'energy_or_compulsory_certificate',
        '节能认证/强制认证证书',
        ('节能认证', '节能产品', '3C认证', '强制性产品认证'),
        ('节能认证', '节能产品', '3C认证', '强制性产品认证', '节能证书'),
    ),
    _rule(
        'iso9001',
        '质量管理体系认证证书（ISO9001）',
        ('ISO9001', '质量管理体系'),
        ('ISO9001', '质量管理体系'),
    ),
    _rule(
        'iso14001',
        '环境管理体系认证证书（ISO14001）',
        ('ISO14001', '环境管理体系'),
        ('ISO14001', '环境管理体系'),
    ),
    _rule(
        'iso45001',
        '职业健康安全管理体系认证证书（ISO45001）',
        ('ISO45001', '职业健康安全管理体系'),
        ('ISO45001', '职业健康安全管理体系'),
    ),
    _rule(
        'itss',
        'ITSS 信息技术服务标准资质',
        ('ITSS', '信息技术服务标准', '信息技术服务运行维护', '运行维护服务能力'),
        ('ITSS', '信息技术服务标准', '运行维护服务能力'),
    ),
    _rule(
        'safety_production_license',
        '安全生产许可证',
        ('安全生产许可证',),
        ('安全生产许可证', '安全生产许可'),
    ),
    _rule(
        'business_operation_permit',
        '经营许可证',
        ('经营许可证', '增值电信业务经营许可'),
        ('经营许可证', '增值电信业务经营许可'),
    ),
    _rule(
        'qualification_certificate',
        '资质证书',
        ('资质证书', '资质等级'),
        ('资质证书', '资质等级'),
    ),
    _rule(
        'business_license',
        '营业执照',
        ('营业执照', '注册登记'),
        ('营业执照', '注册登记'),
    ),
    _rule(
        'financial_audit_report',
        '财务审计报告',
        ('财务审计', '审计报告', '财务报表'),
        ('财务审计', '审计报告', '财务报表'),
    ),
    _rule(
        'project_performance',
        '类似项目合同/业绩证明',
        ('类似项目', '项目业绩', '业绩', '合同扫描件', '合同复印件',
         '合同证明', '合同关键页', '采购合同', '销售合同', '验收证明', '中标通知书'),
        ('合同', '业绩', '验收', '中标通知', '采购合同', '销售合同', '案例'),
    ),
    _rule(
        'personnel_certificate',
        '人员证书/人员配备证明',
        ('项目经理', '人员配备', '职称证书', 'PMP', '人员证书', '社保', '劳动合同'),
        ('PMP', '项目经理', '职称', '人员证书', '社保', '劳动合同', '人员配备'),
    ),
    _rule(
        'project_manager_experience',
        '项目负责人经历证明',
        ('项目负责人', '项目管理经验', '项目工作经验', '同类项目管理经验'),
        ('项目负责人经历', '工作简历', '工作经历', '项目经理履历'),
    ),
    _rule(
        'bid_bond',
        '保证金凭证/保函',
        ('投标保证金', '保证金凭证', '保证金保函', '保证金回执', '缴纳凭证'),
        ('保证金', '保函', '缴纳凭证', '回执'),
    ),
)

_RULES_BY_KEY = {rule['key']: rule for rule in REQUIRED_MATERIAL_RULES}
_ISO_SYSTEM_KEYS = ('iso9001', 'iso14001', 'iso45001')


def _first_trigger_position(rule: dict, compact_text_lower: str) -> int | None:
    best: int | None = None
    for keyword in rule['trigger_keywords']:
        kw = compact_ascii(keyword).strip().lower()
        if not kw:
            continue
        if re.search(r'[0-9a-z]', kw):
            pattern = rf'(?<![0-9a-z]){re.escape(kw)}(?![0-9a-z])'
            match = re.search(pattern, compact_text_lower)
            start = match.start() if match else -1
        else:
            start = compact_text_lower.find(kw)
        if start >= 0 and (best is None or start < best):
            best = start
    return best


def _grade_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for match in _GRADE_TOKEN_RE.finditer(str(text or '')):
        token = re.sub(r'\s+', '', match.group(0))
        if token not in tokens:
            tokens.append(token)
    return tokens


def _option(rule: dict) -> dict:
    return {
        'key': rule['key'],
        'label': rule['label'],
        'asset_keywords': list(rule['asset_keywords']),
    }


def _spec_from_group(rules: list[dict], *, grades: list[str]) -> dict:
    if len(rules) == 1:
        rule = rules[0]
        return {
            'key': rule['key'],
            'label': rule['label'],
            'keywords': list(rule['trigger_keywords']),
            'asset_keywords': list(rule['asset_keywords']),
            'combination': 'all_of',
            'options': [_option(rule)],
            'required_grades': list(grades),
        }
    merged_keywords: list[str] = []
    options: list[dict] = []
    for rule in rules:
        options.append(_option(rule))
        for keyword in rule['trigger_keywords']:
            if keyword not in merged_keywords:
                merged_keywords.append(keyword)
    return {
        'key': 'any_of:' + '+'.join(rule['key'] for rule in rules),
        'label': ' 或 '.join(rule['label'] for rule in rules),
        'keywords': merged_keywords,
        'asset_keywords': sorted({
            keyword for rule in rules for keyword in rule['asset_keywords']
        }),
        'combination': 'any_of',
        'options': options,
        'required_grades': list(grades),
    }


def _strip_phrases(text: str, phrases: tuple[str, ...]) -> str:
    result = compact_ascii(text)
    for phrase in phrases:
        result = re.sub(re.escape(compact_ascii(phrase)), ' ', result)
    return result


def required_materials_for_text(text: str) -> list[dict]:
    """Return proof-material demands detected in ``text``.

    ``法定代表人授权书`` no longer also demands an ``原厂授权书``; clauses that
    link materials with 或 produce one ``any_of`` demand; all other detected
    materials are independent ``all_of`` demands.
    """
    raw = str(text or '')
    if not raw:
        return []
    compact = mask_non_demand_segments(raw)
    compact_lower = compact.lower()
    matched: list[tuple[int, dict]] = []
    for rule in REQUIRED_MATERIAL_RULES:
        pos = _first_trigger_position(rule, compact_lower)
        if pos is not None:
            matched.append((pos, rule))
    matched_keys = {rule['key'] for _, rule in matched}

    # 法定代表人授权书 is a complete phrase; its trailing "授权书" must not
    # create a second 原厂授权书 demand unless the clause really asks for one.
    if 'legal_rep_authorization' in matched_keys and 'manufacturer_authorization' in matched_keys:
        legal_rule = _RULES_BY_KEY['legal_rep_authorization']
        remainder = _strip_phrases(compact_lower, legal_rule['trigger_keywords'])
        manufacturer_rule = _RULES_BY_KEY['manufacturer_authorization']
        if _first_trigger_position(manufacturer_rule, remainder) is None:
            matched = [
                pair for pair in matched if pair[1]['key'] != 'manufacturer_authorization'
            ]
            matched_keys.discard('manufacturer_authorization')

    generic_system_group = False
    if '三体系' in compact or 'iso三体系' in compact_lower:
        position = compact.find('三体系')
        if position < 0:
            position = compact_lower.find('iso三体系')
        for key in _ISO_SYSTEM_KEYS:
            if key not in matched_keys:
                matched.append((max(position, 0), _RULES_BY_KEY[key]))
                matched_keys.add(key)
    elif '体系认证' in compact and not any(key in matched_keys for key in _ISO_SYSTEM_KEYS):
        # "提供体系认证证书" without naming a standard: any one system counts.
        position = compact.find('体系认证')
        matched.append((max(position, 0), {
            'key': '__generic_iso_system__',
            'label': '管理体系认证证书（ISO9001/ISO14001/ISO45001 任一）',
            'trigger_keywords': ('体系认证',),
            'asset_keywords': (),
        }))
        matched_keys.add('__generic_iso_system__')

    matched.sort(key=lambda pair: pair[0])
    # Merge materials joined by 或/任一 inside the same gap into one any_of
    # demand; 和/及/同时 keeps them as separate all_of demands.
    groups: list[list[dict]] = []
    last_positions: list[int] = []
    for position, rule in matched:
        if groups:
            previous_position = last_positions[-1]
            gap = compact[previous_position:position]
            if _OR_CONNECTOR_RE.search(gap) and not _AND_CONNECTOR_RE.search(gap):
                groups[-1].append(rule)
                last_positions[-1] = position
                continue
        groups.append([rule])
        last_positions.append(position)

    grades = _grade_tokens(raw)
    specs: list[dict] = []
    for group in groups:
        if len(group) == 1 and group[0]['key'] == '__generic_iso_system__':
            options = [_option(_RULES_BY_KEY[key]) for key in _ISO_SYSTEM_KEYS]
            specs.append({
                'key': 'any_of:iso9001+iso14001+iso45001',
                'label': '管理体系认证证书（ISO9001/ISO14001/ISO45001 任一）',
                'keywords': ['体系认证'],
                'asset_keywords': sorted({
                    keyword
                    for option in options
                    for keyword in option['asset_keywords']
                }),
                'combination': 'any_of',
                'options': options,
                'required_grades': list(grades),
            })
            continue
        specs.append(_spec_from_group(group, grades=grades))
    return specs


def asset_evidence_blob(asset: dict) -> str:
    """Searchable text of one usable asset row including latest version/quotes."""
    parts = [
        asset.get('title'), asset.get('subject_name'), asset.get('certificate_no'),
        asset.get('issuer'), asset.get('category'), asset.get('review_notes'),
        ' '.join(str(tag) for tag in (asset.get('tags') or [])),
    ]
    latest = asset.get('latest_version') or {}
    if latest:
        parts.append(latest.get('file_name'))
    for quote in asset.get('evidence_quotes') or []:
        parts.append(str(quote.get('quote') or ''))
    for key in ('text', 'excerpt', 'summary'):
        if asset.get(key):
            parts.append(str(asset[key]))
    return ' '.join(str(part or '') for part in parts)


def _option_matches(asset: dict, blob: str, option: dict) -> bool:
    keywords = option.get('asset_keywords') or option.get('keywords') or []
    return any(keyword_in_text(keyword, blob) for keyword in keywords)


def asset_matches_material(asset: dict, spec: dict) -> bool:
    """Whether an asset is admissible proof for a material demand.

    Handles ``all_of`` and ``any_of`` specs, templates are never proof, and a
    stated grade (一级/二级/A级…) must not be contradicted by the asset when the
    asset also declares one.  Package/model/subject applicability is checked by
    :mod:`bid_agent.core.asset_applicability` before this function is called.
    """
    if str(asset.get('category') or '') == 'template':
        # Templates are drafting references, never proof for a material demand.
        return False
    blob = asset_evidence_blob(asset)
    options = spec.get('options') or [{
        'label': spec.get('label'),
        'asset_keywords': spec.get('asset_keywords') or spec.get('keywords') or [],
    }]
    if not options:
        return False
    if str(spec.get('combination') or 'all_of') == 'any_of':
        if not any(_option_matches(asset, blob, option) for option in options):
            return False
    else:
        if not all(_option_matches(asset, blob, option) for option in options):
            return False
    required_grades = [str(grade) for grade in spec.get('required_grades') or [] if str(grade)]
    if required_grades:
        asset_grades = set(_grade_tokens(blob))
        if asset_grades and not (asset_grades & set(required_grades)):
            return False
    return True

def has_evidence_attachment(asset: dict) -> bool:
    """Whether an asset record from the repository also has an uploaded file version.

    Repository asset payloads always include ``latest_version`` (``None`` when no
    version was ever uploaded). Pure unit-level asset dicts that omit version
    metadata altogether are treated as already-file-backed by their caller.
    """
    if 'latest_version' not in asset:
        return True
    version = asset.get('latest_version')
    return isinstance(version, dict) and bool(version.get('id') or version.get('version'))


def material_coverage(assets: list[dict], spec: dict, scope: dict) -> list[dict]:
    """Return witnesses covering every package, never a partial match."""
    from bid_agent.core.asset_applicability import asset_scope_info

    uncovered = set(scope.get('packages') or [])
    witnesses = []
    for asset in assets:
        if not asset_matches_material(asset, spec):
            continue
        packages = set(asset_scope_info(asset).get('packages') or [])
        if not packages or not scope.get('packages'):
            return [asset]
        if uncovered.intersection(packages):
            witnesses.append(asset)
            uncovered.difference_update(packages)
        if not uncovered:
            return witnesses
    return []
