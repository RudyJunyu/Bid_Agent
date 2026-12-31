"""Synchronous DOCX／optional PDF export behind the check stage gate."""
from __future__ import annotations

import io
import re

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
    export_mode: str = 'formal',
    template_id: str = 'full',
    force_skip_gate: bool = False,
    notes: str = '',
    snapshot: dict | None = None,
) -> dict:
    """Validate gates when queuing and again when the worker executes.

    ``export_mode='formal'`` (default) enforces formal response, material and
    zero-placeholder hard gates (not bypassable by ``force_skip_gate`` or risk
    acceptance) plus stage-gate/approval/content-hash binding.
    ``export_mode='draft'`` produces a clearly-labelled preview export without
    those gates so incomplete bids can be inspected without faking closure.

    A caller that has already collected ``snapshot`` (the worker does) gets
    validation against that same immutable snapshot; otherwise a fresh
    transaction-bound snapshot is collected here.
    """
    from bid_agent.core.body_validity import has_unresolved_placeholder
    from bid_agent.infrastructure.export_templates import filter_sections

    if export_mode not in {'formal', 'draft'}:
        raise ValueError('export_mode 必须是 formal（正式导出）或 draft（草稿预览）')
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
    if export_mode == 'draft':
        return bid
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
    from bid_agent.core.waivers import require_non_star_mandatory_materials

    require_star_responses(snapshot.get('requirements') or [], snapshot.get('responses') or [])
    require_formal_response_bodies(
        snapshot.get('requirements') or [], snapshot.get('responses') or [],
    )
    require_non_star_mandatory_materials(
        snapshot.get('requirements') or [], snapshot.get('responses') or [],
    )
    template = get_template(template_id)
    selected_sections = filter_sections(bid.get('sections') or [], template)
    placeholder_titles = [
        str(section.get('title') or section.get('section_key') or '未命名章节')
        for section in selected_sections
        if has_unresolved_placeholder(section.get('body_markdown') or '')
        or not str(section.get('body_markdown') or '').strip()
    ]
    if placeholder_titles:
        raise ValueError(
            f'正式导出检测到 {len(placeholder_titles)} 个导出范围内章节正文为空或含未消除占位符（【待补充】等），'
            '已阻断正式导出；请先消除占位符并重新审查批准，或改用草稿预览导出（export_mode=draft）：'
            + '；'.join(placeholder_titles[:5])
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


_GENERIC_IDENTITY_LABELS = {
    '项目经理', '技术负责人', '质量负责人', '安全负责人', '法定代表人', '法人代表', '负责人',
    '联系人', '委托代理人', '授权代表', '被授权人', '联系电话', '手机号码', '电话', '手机',
    '联系地址', '注册地址', '通讯地址', '公司地址', '办公地址', '地址', '姓名', '人员姓名',
    '单位名称', '公司名称', '持证主体', '持证单位', '身份证', '身份证号', '职务', '职称',
    '集团', '有限公司', '有限责任公司', '股份有限公司', '公司', '单位', '无', '不适用', '详见附件',
}

_PERSON_KINDS = {'person_name', 'legal_representative', 'contact_person'}
_PHONE_KINDS = {'contact_phone', 'phone', 'mobile'}
_ADDRESS_KINDS = {'address', 'registered_address'}
_CERT_KINDS = {'certificate_no', 'credit_code', 'id_number', 'id_card'}
_COMPANY_KINDS = {'company_name', 'holder', 'short_name'}


def _meaningful_extra_identity(kind: str, text: str) -> str | None:
    cleaned = str(text or '').strip().strip('"\'“”').strip('，。,;；:： ')
    if kind in _PERSON_KINDS:
        cleaned = re.sub(r'[（(].*?[)）]', '', cleaned).strip()
    compact_label = cleaned.replace(' ', '')
    if not cleaned or compact_label in _GENERIC_IDENTITY_LABELS:
        return None
    if kind in _PERSON_KINDS:
        if not (2 <= len(cleaned) <= 20):
            return None
        if any(token in cleaned for token in ('公司', '有限', '单位', '部门')) or any(ch.isdigit() for ch in cleaned):
            return None
    elif kind in _PHONE_KINDS:
        digits = sum(ch.isdigit() for ch in cleaned)
        if digits < 5 or len(cleaned) > 40:
            return None
    elif kind in _ADDRESS_KINDS:
        if not (6 <= len(cleaned) <= 120) or cleaned.endswith('地址'):
            return None
    elif kind in _CERT_KINDS:
        if not (4 <= len(cleaned) <= 60):
            return None
        if cleaned.isdigit() and len(cleaned) < 6:
            return None
    elif kind in _COMPANY_KINDS:
        min_len = 4
        if not (min_len <= len(cleaned) <= 80):
            return None
    elif len(cleaned) < 4:
        return None
    return cleaned


def build_dark_identity_terms(
    bidder_name: str,
    project_assets: list[dict],
    org_assets: list[dict],
    extra_rows: list[dict] | tuple = (),
) -> list[str]:
    """Build the dark-bid forbidden-identity term list (pure, shared by export and offline eval)."""
    terms: list[str] = []

    def add(value) -> None:
        text = str(value or '').strip()
        if len(text) >= 2 and text not in terms:
            terms.append(text)

    add(bidder_name)
    for asset in [*(project_assets or []), *(org_assets or [])]:
        add(asset.get('subject_name'))
        add(asset.get('certificate_no'))
    for row in extra_rows or ():
        value = _meaningful_extra_identity(str(row.get('kind') or ''), row.get('value'))
        if not value:
            continue
        add(value)
        if row.get('kind') in (_PHONE_KINDS | _CERT_KINDS):
            compact = ''.join(ch for ch in value if ch.isalnum())
            if compact != value and len(compact) >= 6:
                add(compact)
    return terms


def _collect_dark_identity_terms(project_id: str, user: Principal, bidder_name: str) -> list[str]:
    """Gather bidder and asset identity terms hidden by dark-bid templates.

    Includes disabled/expired project assets and the whole organization library:
    historical chapters may still mention assets no longer usable or linked.
    """
    try:
        project_assets = asset_repo.list_for_project(project_id, user, usable_only=False)
        org_assets = asset_repo.list_identity_fields(user)
        extra_rows = asset_repo.list_dark_identity_extra(user)
    except Exception as exc:  # noqa: BLE001 — fail closed for anonymous export
        raise ValueError(
            '暗标身份词收集失败，无法确认全部投标人及组织资产身份信息，已阻断暗标导出'
        ) from exc
    return build_dark_identity_terms(bidder_name, project_assets, org_assets, extra_rows)


def export_docx(
    project_id: str,
    user: Principal,
    *,
    bid_version_id: str,
    export_mode: str = 'formal',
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
        export_mode=export_mode,
        template_id=template_id,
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
        export_mode=export_mode,
    )
    structure = inspect_docx_structure(content, forbidden_terms=dark_identity_terms)
    if export_mode == 'formal' and structure.get('placeholder_count', 0) > 0:
        raise ValueError(
            f'正式导出渲染结果仍含 {structure["placeholder_count"]} 处【待补充】占位符，已阻断导出；'
            '请改用草稿预览导出（export_mode=draft）预览未完成内容'
        )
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
        'export_mode': export_mode,
        'draft_preview': export_mode == 'draft',
        'structure': structure,
        'pdf_requested': convert_pdf,
        'pdf_converter_available': libreoffice_available(),
    }
    pdf_status = {'ok': False, 'reason': '未请求 PDF 转换'}
    if convert_pdf:
        # Convert before persisting artifacts: a requested PDF failure fails the whole
        # export with no half-created artifact rows, and DOCX checklist stores pdf_status.
        pdf_status = convert_docx_to_pdf(content)
        checklist['pdf_status'] = {
            'ok': bool(pdf_status.get('ok')),
            'reason': pdf_status.get('reason'),
        }
        if not pdf_status.get('ok'):
            reason = str(pdf_status.get('reason') or '转换器未返回 PDF')[:300]
            raise ValueError(
                f'PDF 转换失败，已阻断导出（未生成任何导出记录）：{reason}；'
                '如只需 Word 文件，请取消勾选 PDF 转换后重试'
            )

    effective_force_skip = bool(force_skip_gate and export_mode == 'formal')
    file_stem = f'{bid_version_id}-{template["id"]}' + ('-draft' if export_mode == 'draft' else '')
    stored = object_store.put(io.BytesIO(content), f'{file_stem}.docx')
    artifact = exports.create_artifact(
        project_id,
        user,
        bid_version_id=bid_version_id,
        file_name=stored['file_name'],
        object_key=stored['object_key'],
        sha256=stored['sha256'],
        size_bytes=stored['size_bytes'],
        kind='docx',
        force_skip_gate=effective_force_skip,
        notes=notes,
        template_id=template['id'],
        template_version=template['template_version'],
        checklist=checklist,
    )

    pdf_artifact = None
    if convert_pdf and pdf_status.get('ok'):
        pdf_stored = object_store.put(
            io.BytesIO(pdf_status['pdf_bytes']),
            f'{file_stem}.pdf',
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
            force_skip_gate=effective_force_skip,
            notes=notes,
            template_id=template['id'],
            template_version=template['template_version'],
            checklist={**checklist, 'source_artifact_id': artifact['id']},
            parent_artifact_id=artifact['id'],
        )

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
