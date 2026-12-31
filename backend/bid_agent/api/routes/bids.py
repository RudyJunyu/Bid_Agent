"""Bid outline versions, section edits, and DOCX export."""
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from bid_agent.core.identity import Principal
from bid_agent.core.security import current_user
from bid_agent.infrastructure.object_store import object_store
from bid_agent.repositories import bids, exports
from bid_agent.repositories.platform import (
    ConflictError, ForbiddenError, NotFoundError, reraise_domain_exception,
)
from bid_agent.services import bid_export, bid_outline, bid_sections, evidence_section, section_jobs

router = APIRouter(prefix='/v1', tags=['bids'])


class OutlineBody(BaseModel):
    document_version_id: str | None = None
    save: bool = True


class SectionBody(BaseModel):
    body_markdown: str = Field(default='', max_length=200_000)
    title: str | None = Field(default=None, max_length=500)
    mark_generate_gate: bool = False


class SeedBody(BaseModel):
    overwrite: bool = False


class GenerateEvidenceBody(BaseModel):
    overwrite: bool = False
    mark_generate_gate: bool = True
    use_llm: bool = False


class SectionGenerationBody(BaseModel):
    section_ids: list[str] = Field(default_factory=list, max_length=200)
    scope: Literal['empty_or_mapped', 'all'] = 'empty_or_mapped'
    overwrite: bool = False
    use_llm: bool = False
    mark_generate_gate: bool = True


class ExportBody(BaseModel):
    bid_version_id: str
    document_version_id: str | None = None
    request_id: str | None = Field(default=None, max_length=128)
    export_mode: Literal['formal', 'draft'] = 'formal'
    force_skip_gate: bool = False
    notes: str = Field(default='', max_length=2000)
    bidder_name: str = Field(default='', max_length=200)
    template_id: str = Field(default='full', max_length=64)
    convert_pdf: bool = False


@router.post('/projects/{project_id}/outline/from-requirements')
def outline_from_requirements(
    project_id: str,
    body: OutlineBody | None = None,
    user: Principal = Depends(current_user),
):
    payload = body or OutlineBody()
    try:
        return bid_outline.outline_from_requirements(
            project_id,
            user,
            document_version_id=payload.document_version_id,
            save=payload.save,
            require_gate=True,
        )
    except ValueError as exc:
        reraise_domain_exception(exc)
        raise HTTPException(400, str(exc)) from exc


@router.get('/projects/{project_id}/bid-versions')
def list_versions(project_id: str, user: Principal = Depends(current_user)):
    return {'project_id': project_id, 'bid_versions': bids.list_bid_versions(project_id, user)}


@router.get('/bid-versions/{bid_version_id}')
def get_version(bid_version_id: str, user: Principal = Depends(current_user)):
    return bids.get_bid_version(bid_version_id, user)


@router.get('/bid-versions/{bid_version_id}/score-coverage')
def score_coverage(bid_version_id: str, user: Principal = Depends(current_user)):
    return bid_outline.score_coverage_for_bid(bid_version_id, user)


@router.get('/bid-sections/{section_id}')
def get_section(section_id: str, user: Principal = Depends(current_user)):
    return bids.get_section(section_id, user)


@router.patch('/bid-sections/{section_id}')
def patch_section(
    section_id: str,
    body: SectionBody,
    user: Principal = Depends(current_user),
):
    try:
        return bid_sections.save_section(
            section_id,
            user,
            body_markdown=body.body_markdown,
            title=body.title,
            mark_generate_gate=body.mark_generate_gate,
        )
    except ValueError as exc:
        reraise_domain_exception(exc)
        raise HTTPException(400, str(exc)) from exc


@router.post('/bid-sections/{section_id}/seed-placeholder')
def seed_section(
    section_id: str,
    body: SeedBody | None = None,
    user: Principal = Depends(current_user),
):
    payload = body or SeedBody()
    try:
        return bid_sections.seed_placeholder(
            section_id, user, overwrite=payload.overwrite,
        )
    except ValueError as exc:
        reraise_domain_exception(exc)
        raise HTTPException(400, str(exc)) from exc


@router.post('/bid-sections/{section_id}/generate-from-evidence')
def generate_section_from_evidence(
    section_id: str,
    body: GenerateEvidenceBody | None = None,
    user: Principal = Depends(current_user),
):
    payload = body or GenerateEvidenceBody()
    try:
        return evidence_section.generate_from_evidence(
            section_id,
            user,
            overwrite=payload.overwrite,
            mark_generate_gate=payload.mark_generate_gate,
            use_llm=payload.use_llm,
        )
    except ConflictError:
        raise
    except ValueError as exc:
        reraise_domain_exception(exc)
        raise HTTPException(400, str(exc)) from exc


@router.get('/bid-sections/{section_id}/versions')
def list_section_versions(section_id: str, user: Principal = Depends(current_user)):
    return {'section_id': section_id, 'versions': bids.list_section_versions(section_id, user)}


@router.get('/bid-section-versions/{version_id}')
def get_section_version(version_id: str, user: Principal = Depends(current_user)):
    return bids.get_section_version(version_id, user)


@router.post('/bid-sections/{section_id}/restore-version/{version_id}')
def restore_section_version(
    section_id: str,
    version_id: str,
    user: Principal = Depends(current_user),
):
    try:
        return bid_sections.restore_version(section_id, version_id, user)
    except (NotFoundError, ConflictError, ForbiddenError):
        raise
    except ValueError as exc:
        reraise_domain_exception(exc)
        raise HTTPException(400, str(exc)) from exc


@router.post('/bid-versions/{bid_version_id}/section-generation-jobs', status_code=202)
def create_section_generation_job(
    bid_version_id: str,
    body: SectionGenerationBody | None = None,
    idempotency_key: str = Header(min_length=1, max_length=128, alias='Idempotency-Key'),
    user: Principal = Depends(current_user),
):
    payload = body or SectionGenerationBody()
    try:
        job = section_jobs.start(
            bid_version_id,
            user,
            section_ids=payload.section_ids,
            scope=payload.scope,
            overwrite=payload.overwrite,
            use_llm=payload.use_llm,
            mark_generate_gate=payload.mark_generate_gate,
            idempotency_key=idempotency_key,
        )
        return {'job': job}
    except (NotFoundError, ConflictError, ForbiddenError):
        raise
    except ValueError as exc:
        reraise_domain_exception(exc)
        raise HTTPException(400, str(exc)) from exc


@router.get('/export-templates')
def export_templates(user: Principal = Depends(current_user)):
    return bid_export.available_templates()


@router.post('/export-templates', status_code=201)
def upload_export_template(
    file: UploadFile = File(...),
    label: str = Form(default='', max_length=80),
    dark_bid: bool = Form(default=False),
    user: Principal = Depends(current_user),
):
    if not user.is_admin:
        raise HTTPException(403, '仅管理员可上传全局导出模板')
    from bid_agent.infrastructure.object_store import FileTooLarge, object_store
    from bid_agent.repositories.platform import new_id
    from bid_agent.services.custom_templates import register
    try:
        stored = object_store.put(file.file, file.filename or 'template.docx')
    except FileTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    template_id = new_id('tpl')
    template = register(
        template_id=template_id,
        label=label or Path(file.filename or '自定义模板').stem,
        object_key=stored['object_key'],
        file_name=stored['file_name'],
        dark_bid=dark_bid,
    )
    return {'template': template}


@router.post('/projects/{project_id}/export-jobs', status_code=202)
def create_export(project_id: str, body: ExportBody, user: Principal = Depends(current_user)):
    from bid_agent.services import export_jobs
    try:
        return {'job': export_jobs.start(project_id, body, user)}
    except ValueError as exc:
        reraise_domain_exception(exc)
        raise HTTPException(400, str(exc)) from exc


@router.get('/projects/{project_id}/exports')
def list_exports(project_id: str, user: Principal = Depends(current_user)):
    return {'project_id': project_id, 'exports': exports.list_artifacts(project_id, user)}


@router.get('/exports/{artifact_id}/download')
def download_export(artifact_id: str, user: Principal = Depends(current_user)):
    artifact = exports.get_artifact(artifact_id, user)
    path = object_store.path(artifact['object_key'])
    media = {
        'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        'pdf': 'application/pdf',
    }.get(artifact.get('kind') or 'docx', 'application/octet-stream')
    return FileResponse(
        path,
        filename=artifact['file_name'],
        media_type=media,
    )
