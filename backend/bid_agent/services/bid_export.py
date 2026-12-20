"""Synchronous DOCX／optional PDF export behind the check stage gate."""
from __future__ import annotations

import io

from bid_agent.core.identity import Principal
from bid_agent.core.waivers import (
    WAIVER_REASON_LABELS,
    collect_invalid_waivers,
    require_formal_response_bodies,
    require_star_responses,
)
from bid_agent.infrastructure.docx_export import build_bid_docx, inspect_docx_structure
from bid_agent.infrastructure.export_templates import TEMPLATE_VERSION, get_template, list_templates
from bid_agent.infrastructure.object_store import object_store
from bid_agent.infrastructure.pdf_convert import convert_docx_to_pdf, libreoffice_available
from bid_agent.repositories import assets as asset_repo
from bid_agent.repositories import bids, exports, reviews, stages
from bid_agent.services import approval_content, response_matrix
from bid_agent.services.approval_content import compute_approval_content_hash


def available_templates() -> dict:
    return {
        'template_version': TEMPLATE_VERSION,
        'templates': list_templates(),
        'pdf_converter_available': libreoffice_available(),
    }


def validate_export(
    project_id: str,
    user: Principal,
    *,
    bid_version_id: str,
    force_skip_gate: bool = False,
    notes: str = '',
    snapshot: dict | None = None,
) -> dict:
    """Validate gates when queuing and again when the worker executes.

    A caller that has already collected ``snapshot`` (the worker does) gets
    validation against that same immutable snapshot; otherwise a fresh
    transaction-bound snapshot is collected here.
    """
    stages.ensure_project_exists(project_id, user)
    if snapshot is None:
        snapshot = approval_content.build_export_snapshot(
            bid_version_id=bid_version_id,
            document_version_id=None,
            user=user,
        )
    bid = snapshot.get('bid')
    if not bid:
        raise ValueError('标书版本不存在')
    if bid['project_id'] != project_id:
        raise ValueError('标书版本不属于当前项目')
    invalid_waivers = collect_invalid_waivers(snapshot.get('responses') or [])
    if invalid_waivers:
        detail = '；'.join(
            f"{entry.get('title') or entry.get('id')}（"
            + '、'.join(
                WAIVER_REASON_LABELS.get(reason, reason)
                for reason in entry.get('reasons') or []
            )
            + '）'
            for entry in invalid_waivers[:5]
        )
        raise ValueError(
            f'响应矩阵存在 {len(invalid_waivers)} 条无效豁免，已阻断正式导出：{detail}'
        )
    require_star_responses(snapshot.get('requirements') or [], snapshot.get('responses') or [])
    require_formal_response_bodies(
        snapshot.get('requirements') or [], snapshot.get('responses') or [],
    )
    if force_skip_gate:
        if not (user.is_admin or notes.strip()):
            raise ValueError('强制跳过检查闸门需要管理员身份或填写备注')
    else:
        stages.require_passed(project_id, 'check', user)
        approval = reviews.latest_bid_approval_record(project_id, bid_version_id, user)
        if not approval or approval.get('approval_status') != 'approved':
            raise ValueError('该标书版本尚未完成审查批准，请先对本版本执行审查、批准并通过合规审查后再导出')
        approved_hash = (approval.get('content_hash') or '').strip()
        if not approved_hash:
            raise ValueError('该标书版本的审查批准未绑定内容摘要，请重新提交审查并批准后再导出')
        current_hash = compute_approval_content_hash(
            bid_version_id=bid_version_id,
            document_version_id=bid.get('document_version_id'),
            user=user,
            snapshot=snapshot,
        )
        if current_hash != approved_hash:
            raise ValueError(
                '标书内容在审查批准后发生变化（要求清单／评分标准／章节正文／响应矩阵／偏离结论），请重新审查并批准后再导出'
            )
    return bid


def _collect_dark_identity_terms(project_id: str, user: Principal, bidder_name: str) -> list[str]:
    """Gather bidder and asset identity terms hidden by dark-bid templates.

    Includes disabled/expired project assets and the whole organization library:
    historical chapters may still mention assets no longer usable or linked.
    """
    terms: list[str] = []

    def add(value) -> None:
        text = str(value or '').strip()
        if len(text) >= 2 and text not in terms:
            terms.append(text)

    add(bidder_name)
    try:
        project_assets = asset_repo.list_for_project(project_id, user, usable_only=False)
        org_assets = asset_repo.list_identity_fields(user)
    except Exception as exc:  # noqa: BLE001 — fail closed for anonymous export
        raise ValueError(
            '暗标身份词收集失败，无法确认全部投标人及组织资产身份信息，已阻断暗标导出'
        ) from exc
    for asset in [*project_assets, *org_assets]:
        add(asset.get('subject_name'))
        add(asset.get('certificate_no'))
    return terms


def export_docx(
    project_id: str,
    user: Principal,
    *,
    bid_version_id: str,
    force_skip_gate: bool = False,
    notes: str = '',
    bidder_name: str = '',
    template_id: str = 'full',
    convert_pdf: bool = False,
) -> dict:
    stages.ensure_project_exists(project_id, user)
    snapshot = approval_content.build_export_snapshot(
        bid_version_id=bid_version_id,
        document_version_id=None,
        user=user,
    )
    bid = validate_export(
        project_id,
        user,
        bid_version_id=bid_version_id,
        force_skip_gate=force_skip_gate,
        notes=notes,
        snapshot=snapshot,
    )

    template = get_template(template_id)
    matrix = response_matrix.matrix_payload(
        bid_version_id,
        user,
        rows=snapshot.get('responses') or [],
    )
    missing = matrix.get('missing_materials') or []
    matrix_rows = matrix.get('rows') or []
    dark_identity_terms = []
    if template.get('dark_bid'):
        dark_identity_terms = _collect_dark_identity_terms(project_id, user, bidder_name)

    content = build_bid_docx(
        project_name=bid.get('title') or '投标文件',
        outline_tree=bid.get('outline_tree'),
        sections=bid.get('sections') or [],
        cover={'title': bid.get('title') or '投标文件', 'bidder_name': bidder_name},
        missing_materials=missing,
        matrix_rows=matrix_rows,
        template_id=template['id'],
        identity_terms=dark_identity_terms,
    )
    structure = inspect_docx_structure(content, forbidden_terms=dark_identity_terms)
    if template.get('dark_bid') and structure.get('identity_leak_count', 0) > 0:
        raise ValueError(
            f'暗标导出检测到投标人身份信息泄漏（{structure["identity_leak_count"]} 处），已阻断导出'
        )
    checklist = {
        'template_id': template['id'],
        'template_version': template['template_version'],
        'missing_count': len(missing),
        'matrix_rows': len(matrix_rows),
        'section_count': len(bid.get('sections') or []),
        'structure': structure,
        'pdf_requested': convert_pdf,
        'pdf_converter_available': libreoffice_available(),
    }
    stored = object_store.put(io.BytesIO(content), f'{bid_version_id}-{template["id"]}.docx')
    artifact = exports.create_artifact(
        project_id,
        user,
        bid_version_id=bid_version_id,
        file_name=stored['file_name'],
        object_key=stored['object_key'],
        sha256=stored['sha256'],
        size_bytes=stored['size_bytes'],
        kind='docx',
        force_skip_gate=force_skip_gate,
        notes=notes,
        template_id=template['id'],
        template_version=template['template_version'],
        checklist=checklist,
    )

    pdf_artifact = None
    pdf_status = {'ok': False, 'reason': '未请求 PDF 转换'}
    if convert_pdf:
        pdf_status = convert_docx_to_pdf(content)
        if pdf_status.get('ok'):
            pdf_stored = object_store.put(
                io.BytesIO(pdf_status['pdf_bytes']),
                f'{bid_version_id}-{template["id"]}.pdf',
            )
            pdf_artifact = exports.create_artifact(
                project_id,
                user,
                bid_version_id=bid_version_id,
                file_name=pdf_stored['file_name'],
                object_key=pdf_stored['object_key'],
                sha256=pdf_stored['sha256'],
                size_bytes=pdf_stored['size_bytes'],
                kind='pdf',
                force_skip_gate=force_skip_gate,
                notes=notes,
                template_id=template['id'],
                template_version=template['template_version'],
                checklist={**checklist, 'source_artifact_id': artifact['id']},
                parent_artifact_id=artifact['id'],
            )
        checklist['pdf_status'] = {
            'ok': bool(pdf_status.get('ok')),
            'reason': pdf_status.get('reason'),
        }

    return {
        'artifact': artifact,
        'pdf_artifact': pdf_artifact,
        'checklist': checklist,
        'template': {
            'id': template['id'],
            'label': template['label'],
            'version': template['template_version'],
        },
        'pdf_status': pdf_status if convert_pdf else None,
    }
