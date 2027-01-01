"""B07 draft API: extract and review structured requirements with evidence."""
from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from bid_agent.core.identity import Principal
from bid_agent.core.security import current_user
from bid_agent.repositories import jobs, requirements as requirement_repo
from bid_agent.repositories.platform import NotFoundError, reraise_domain_exception
from bid_agent.repositories.workspace import get_version
from bid_agent.schemas.requirements import (
    RequirementRejectionDecisionBody,
    RequirementRejectionRequestBody,
    RequirementReviewBody,
)
from bid_agent.services.requirement_extract import EXTRACTOR_VERSION, extract_and_store
from bid_agent.services.requirement_llm_refine import llm_configured

router = APIRouter(prefix='/v1', tags=['requirements'])


class ExtractBody(BaseModel):
    job_id: str | None = Field(default=None, description='本版本已成功完成的解析任务 ID；缺省时取最近一次成功解析')
    use_llm: bool = Field(default=False, description='规则抽取后是否用 LLM 精抽补全／纠正（统一后台执行）')
    llm_vendor: str | None = Field(default=None, description='模型供应商；缺省按服务端 LLM_BASE_URL 自动推断')
    llm_model: str | None = Field(
        default=None,
        description='前端展示名或供应商模型 ID；缺省按服务端 LLM_MODEL_ID／默认配置解析',
    )
    background: bool = Field(
        default=True,
        description='兼容保留字段：use_llm=True 始终经后台任务执行，不存在同步 LLM 精抽分支',
    )


@router.post('/document-versions/{version_id}/requirements/extract')
def extract_requirements(
    version_id: str,
    response: Response,
    body: ExtractBody | None = None,
    user: Principal = Depends(current_user),
):
    version = get_version(version_id, user, write=True)
    project_id = version['project_id']
    payload = body or ExtractBody()
    job_id = payload.job_id or _latest_succeeded_job(project_id, version_id, user)
    _ensure_owned_parse_job(job_id, version_id, project_id, user)
    if payload.use_llm:
        from bid_agent.services import refine_jobs
        record = refine_jobs.start(
            version_id, project_id, job_id, {}, user,
            llm_vendor=payload.llm_vendor, llm_model=payload.llm_model,
        )
        response.status_code = 202
        return {**record, 'use_llm': True}
    try:
        parsed = jobs.get_result(job_id, user)
        items, extractor_version = extract_and_store(
            project_id,
            version_id,
            job_id,
            parsed,
            user,
            use_llm=False,
            llm_vendor=payload.llm_vendor,
            llm_model=payload.llm_model,
        )
    except ValueError as exc:
        reraise_domain_exception(exc)
        raise HTTPException(400, str(exc)) from exc
    counts = dict(Counter(item['category'] for item in items))
    return {
        'document_version_id': version_id,
        'job_id': job_id,
        'extractor_version': extractor_version,
        'use_llm': False,
        'llm_configured': llm_configured(),
        'counts': counts,
        'items': items,
    }


@router.get('/document-versions/{version_id}/requirements/extract-status')
def extract_status(version_id: str, user: Principal = Depends(current_user)):
    get_version(version_id, user)
    from bid_agent.services import refine_jobs
    record = refine_jobs.read(version_id, user)
    if not record:
        raise HTTPException(404, '没有进行中的精抽任务')
    return record


@router.get('/document-versions/{version_id}/requirements')
def list_requirements(
    version_id: str,
    category: str | None = Query(default=None),
    extractor_version: str | None = Query(
        default=None,
        description='缺省取该版本最近一次抽取器；传 all 返回全部；也可指定 b07-rule-v2／b07-hybrid-v1',
    ),
    user: Principal = Depends(current_user),
):
    get_version(version_id, user)
    if extractor_version == 'all':
        selected = None
    elif extractor_version in (None, '', 'current'):
        selected = requirement_repo.latest_extractor_version(version_id, user) or EXTRACTOR_VERSION
    else:
        selected = extractor_version
    items = requirement_repo.list_for_version(
        version_id, user, category=category, extractor_version=selected,
    )
    return {
        'document_version_id': version_id,
        'extractor_version': selected or 'all',
        'llm_configured': llm_configured(),
        'counts': dict(Counter(item['category'] for item in items)),
        'items': items,
    }


@router.post('/requirements/{item_id}/review')
def review_requirement(item_id: str, body: RequirementReviewBody, user: Principal = Depends(current_user)):
    try:
        return requirement_repo.update_review(
            item_id, body.review_status, body.normalized_value, user, review_note=body.review_note,
        )
    except ValueError as exc:
        reraise_domain_exception(exc)
        raise HTTPException(400, str(exc)) from exc


@router.post('/requirements/{item_id}/rejection-requests')
def request_requirement_rejection(
    item_id: str,
    body: RequirementRejectionRequestBody,
    user: Principal = Depends(current_user),
):
    try:
        result = requirement_repo.request_rejection(item_id, body.reason, user)
    except ValueError as exc:
        reraise_domain_exception(exc)
        raise HTTPException(400, str(exc)) from exc
    return result


@router.post('/requirement-rejection-requests/{request_id}/decide')
def decide_requirement_rejection(
    request_id: str,
    body: RequirementRejectionDecisionBody,
    user: Principal = Depends(current_user),
):
    try:
        return requirement_repo.decide_rejection_request(
            request_id, body.decision, body.note, user,
        )
    except ValueError as exc:
        reraise_domain_exception(exc)
        raise HTTPException(400, str(exc)) from exc


@router.get('/document-versions/{version_id}/requirement-rejection-requests')
def list_requirement_rejection_requests(
    version_id: str,
    status: str | None = Query(default=None),
    user: Principal = Depends(current_user),
):
    try:
        items = requirement_repo.list_rejection_requests_for_version(
            version_id, user, status=status,
        )
    except ValueError as exc:
        reraise_domain_exception(exc)
        raise HTTPException(400, str(exc)) from exc
    return {'document_version_id': version_id, 'items': items, 'count': len(items)}


def _ensure_owned_parse_job(job_id: str, version_id: str, project_id: str, user) -> None:
    job = jobs.get_job(job_id, user)
    if (
        job.get('kind') != 'parse'
        or job.get('document_version_id') != version_id
        or job.get('project_id') != project_id
    ):
        raise HTTPException(400, 'job_id 不属于当前文档版本的解析任务')
    if job.get('status') != 'succeeded':
        raise HTTPException(409, f'解析任务尚未成功完成（当前状态：{job.get("status")}）')


def _latest_succeeded_job(project_id: str, version_id: str, user) -> str:
    del project_id
    job = jobs.latest_version_job(version_id, user, kind='parse', status='succeeded')
    if job:
        return job['id']
    raise NotFoundError('该版本尚没有成功的解析任务，请先完成解析')
