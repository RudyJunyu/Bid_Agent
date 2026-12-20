"""Enterprise asset lifecycle: create, attach versions, project link, usable filter."""
from __future__ import annotations

from bid_agent.core.asset_applicability import asset_applicability
from bid_agent.core.identity import Principal
from bid_agent.core.package_scope import requirement_scope
from bid_agent.infrastructure.object_store import object_store
from bid_agent.repositories import assets, audit


def create_asset(user: Principal, **kwargs) -> dict:
    asset = assets.create_asset(user, **kwargs)
    audit.record(
        actor=user,
        action='asset.created',
        object_type='enterprise_asset',
        object_id=asset['id'],
        summary=f'创建企业资产：{asset["title"]}',
        detail={'category': asset['category'], 'status': asset['status']},
    )
    return asset


def update_asset(asset_id: str, user: Principal, **kwargs) -> dict:
    asset = assets.update_asset(asset_id, user, **kwargs)
    audit.record(
        actor=user,
        action='asset.updated',
        object_type='enterprise_asset',
        object_id=asset_id,
        summary=f'更新企业资产：{asset["title"]}',
        detail={'status': asset['status'], 'usable': asset['usable']},
    )
    return asset


def upload_version(asset_id: str, user: Principal, *, file_obj, filename: str, notes: str = '') -> dict:
    # Ensure asset exists before writing bytes.
    assets.get_asset(asset_id, user)
    stored = object_store.put(file_obj, filename or '')
    version = assets.add_version(asset_id, user, stored=stored, notes=notes)
    audit.record(
        actor=user,
        action='asset.version_added',
        object_type='enterprise_asset',
        object_id=asset_id,
        summary=f'上传资产附件 v{version["version"]}：{version["file_name"]}',
        detail={'version_id': version['id'], 'sha256': version['sha256']},
    )
    asset = assets.get_asset(asset_id, user)
    requires_review = asset.get('review_status') != 'approved'
    if requires_review:
        audit.record(
            actor=user,
            action='asset.review_required',
            object_type='enterprise_asset',
            object_id=asset_id,
            summary=f'上传资产附件 v{version["version"]} 后需重新审核：{asset["title"]}',
            detail={'version_id': version['id'], 'version': version['version']},
        )
    return {'asset': asset, 'version': version, 'requires_review': requires_review}


def link_asset(project_id: str, asset_id: str, user: Principal) -> dict:
    result = assets.link_to_project(project_id, asset_id, user)
    audit.record(
        actor=user,
        action='asset.linked',
        object_type='enterprise_asset',
        object_id=asset_id,
        summary='资产关联到项目',
        project_id=project_id,
        detail=result,
    )
    return result


def unlink_asset(project_id: str, asset_id: str, user: Principal) -> dict:
    result = assets.unlink_from_project(project_id, asset_id, user)
    audit.record(
        actor=user,
        action='asset.unlinked',
        object_type='enterprise_asset',
        object_id=asset_id,
        summary='取消资产与项目关联',
        project_id=project_id,
        detail=result,
    )
    return result


def list_usable_for_project(project_id: str, user: Principal) -> list[dict]:
    return assets.list_for_project(project_id, user, usable_only=True)


def list_asset_fields(version_id: str, user: Principal) -> dict:
    from bid_agent.repositories import asset_parsing

    return asset_parsing.list_fields(version_id, user)


def update_asset_field(field_id: str, user: Principal, *, value: str | None = None,
                       status: str | None = None) -> dict:
    from bid_agent.repositories import asset_parsing

    field = asset_parsing.update_field(field_id, user, value=value, status=status)
    asset = assets.get_asset(field['asset_id'], user)
    action = 'asset.field_confirmed' if field['status'] == 'confirmed' else 'asset.field_updated'
    summary = f'资产字段更新：{field["label"]}（{field["status"]}）'
    if field.get('master_sync_blocked_reason'):
        action = 'asset.field_annotated'
        summary = f'历史附件字段留痕：{field["label"]}（{field["status"]}）'
    audit.record(
        actor=user,
        action=action,
        object_type='enterprise_asset',
        object_id=field['asset_id'],
        summary=summary,
        detail={
            'field_id': field_id,
            'field_key': field['field_key'],
            'status': field['status'],
            'asset_version_id': field.get('asset_version_id'),
            'is_current_version': field.get('is_current_version'),
            'master_synced': field.get('master_synced'),
        },
    )
    return {'field': field, 'asset': asset}


_ASSET_SEMANTIC_RULES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (('质量管理体系', 'ISO9001', 'ISO 9001', '质量认证', '体系认证'), ('iso9001', '质量管理体系')),
    (('环境管理体系', 'ISO14001'), ('iso14001', '环境管理体系')),
    (('职业健康安全管理体系', 'ISO45001'), ('iso45001', '职业健康安全管理体系')),
    (('ITSS', '信息技术服务标准', '运维服务标准', '运维标准'), ('itss', '信息技术服务标准', '运行维护服务能力')),
    (('财务审计', '审计报告', '财务报表', '年度财务'), ('财务', '审计')),
    (('纳税', '税收', '完税'), ('纳税', '税收', '完税')),
    (('营业执照', '注册登记', '法人资格'), ('营业执照',)),
    (('安全生产许可证',), ('安全生产许可证', '安全生产许可')),
    (('经营许可证', '增值电信业务'), ('经营许可证', '增值电信业务')),
    (('节能认证', '节能产品', '节能降耗', '3C认证', '强制性产品'), ('节能', '3c', '强制性产品')),
    (('软件著作权', '著作权登记', '软著'), ('软件著作权', '著作权')),
    (('检测报告', '检验报告', '测试报告', '检测机构'), ('检测报告', '检验报告', '测试报告', '检测')),
    (('授权书', '授权函', '厂家授权', '原厂授权'), ('授权书', '授权函')),
    (('项目经理', 'pmp', '职称', '人员配备', '人员证书', '项目负责人'), ('项目经理', 'pmp', '人员', '职称')),
    (('类似项目', '项目业绩', '业绩', '合同', '案例', '验收证明', '中标通知'), ('合同', '业绩', '项目')),
    (('运维方案', '服务方案', '实施方案', '培训方案', '技术方案', '方案模板'), ('方案', '模板', '运维')),
)


def _asset_match_blob(asset: dict) -> str:
    parts = [
        asset.get('title'),
        asset.get('subject_name'),
        asset.get('certificate_no'),
        asset.get('issuer'),
        asset.get('category'),
        asset.get('review_notes'),
        ' '.join(str(tag) for tag in (asset.get('tags') or [])),
    ]
    latest = asset.get('latest_version') or {}
    if latest:
        parts.append(latest.get('file_name'))
    return ' '.join(str(part or '') for part in parts).lower()


def match_assets_for_requirement(requirement: dict, candidate_assets: list[dict]) -> list[dict]:
    """Suggest usable assets for a requirement; expired candidates are never returned.

    Matching combines direct title/subject/tag hits with semantic cue rules
    (质量管理体系→ISO9001、类似项目→合同业绩、财务审计→审计报告等).  Category
    filters are no longer applied because assets such as 财务审计报告 live in
    ``financial`` while the tender requirement is classified as
    ``qualification``; the semantic rule keeps matching conservative.
    """
    text = ' '.join(
        str(part or '')
        for part in (
            requirement.get('title'),
            requirement.get('normalized_value'),
            requirement.get('raw_text'),
        )
    )
    lowered = text.lower()
    scope_info = requirement_scope(requirement)
    matches = []
    for asset in candidate_assets:
        if not asset.get('usable'):
            continue
        applicability = asset_applicability(
            asset, requirement_text=text, scope_info=scope_info,
        )
        if not applicability['applicable']:
            # Cross-package / cross-model / different-authorizer assets are
            # never evidence for this requirement.
            continue
        score = 0
        title = asset.get('title') or ''
        subject = asset.get('subject_name') or ''
        if title and title in text:
            score += 3
        if subject and subject in text:
            score += 2
        for tag in asset.get('tags') or []:
            if tag and str(tag) in text:
                score += 1
        blob = _asset_match_blob(asset)
        for req_keywords, asset_keywords in _ASSET_SEMANTIC_RULES:
            if (
                any(keyword.lower() in lowered for keyword in req_keywords)
                and any(keyword.lower() in blob for keyword in asset_keywords)
            ):
                score += 2
                break
        if score > 0:
            matches.append({**asset, 'match_score': score})
    matches.sort(key=lambda item: (-item.get('match_score', 0), item.get('title') or ''))
    return matches[:5]


def expired_linked_assets(project_id: str, user: Principal) -> list[dict]:
    linked = assets.list_for_project(project_id, user, usable_only=False)
    return [item for item in linked if item.get('status') == 'expired' or item.get('expired')]
