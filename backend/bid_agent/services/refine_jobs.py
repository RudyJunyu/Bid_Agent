"""Database-backed requirement refinement jobs."""
from __future__ import annotations

import json

from bid_agent.core.identity import Principal
from bid_agent.repositories import jobs
from bid_agent.services.job_runtime import heartbeat, principal
from bid_agent.services.parse_jobs import is_transient_error, safe_error
from bid_agent.services.requirement_extract import extract_and_store

KIND = 'requirement_refine'
ACTIVE = {'queued', 'running', 'retry_wait', 'cancelling'}


def _record(job: dict | None, version_id: str) -> dict | None:
    if not job:
        return None
    result = {}
    if job['status'] == 'succeeded':
        try:
            result = jobs.get_result(job['id'], principal(job['created_by']))
        except Exception:
            result = {}
    return {
        'status': job['status'],
        'job_id': job['id'],
        'parse_job_id': job.get('options', {}).get('parse_job_id'),
        'document_version_id': version_id,
        'progress': job.get('progress', 0),
        'stage': job.get('stage', ''),
        'error': job.get('error_message') or '',
        **result,
    }


def read(version_id: str, user: Principal) -> dict | None:
    return _record(jobs.latest_version_job(version_id, user, kind=KIND), version_id)


def start(
    version_id: str,
    project_id: str,
    job_id: str,
    parsed: dict,
    user: Principal,
    *,
    llm_vendor: str | None,
    llm_model: str | None,
) -> dict:
    del parsed  # The worker reloads the immutable parse result by job ID.
    source = jobs.get_job(job_id, user)
    if source.get('kind') != 'parse' or source['status'] != 'succeeded':
        raise ValueError('精抽必须关联已成功完成的解析任务')
    if source['document_version_id'] != version_id or source['project_id'] != project_id:
        raise ValueError('解析任务与文档版本不匹配')

    options = {
        'parse_job_id': job_id,
        'llm_vendor': llm_vendor,
        'llm_model': llm_model,
    }
    current = jobs.latest_version_job(version_id, user, kind=KIND)
    if current and current['status'] in ACTIVE:
        return _record(current, version_id)
    if current and current['status'] in {'failed', 'cancelled'}:
        # Retry must rebind to the newly requested parse_job_id/model options,
        # otherwise the worker would refine the stale parse result again.
        return _record(jobs.retry_job(current['id'], user, options=options), version_id)

    # The previous job ID permits explicit reruns while concurrent clicks share one key.
    suffix = current['id'] if current else 'initial'
    job, _ = jobs.create_job(version_id, options, f'refine:{job_id}:{suffix}', user, kind=KIND)
    return _record(job, version_id)


def execute_job(job_id: str, lease_token: str) -> bool:
    owned = jobs.owned_job(job_id, lease_token)
    if not owned or owned['status'] != 'running':
        return False
    options = json.loads(owned['options_json'])
    try:
        user = principal(owned['created_by'])
        parsed = jobs.get_result(options['parse_job_id'], user)
        with heartbeat(job_id, lease_token):
            jobs.progress(job_id, lease_token, 20, 'requirement_refine')
            items, extractor_version = extract_and_store(
                owned['project_id'],
                owned['document_version_id'],
                options['parse_job_id'],
                parsed,
                user,
                use_llm=True,
                llm_vendor=options.get('llm_vendor'),
                llm_model=options.get('llm_model'),
            )
        return jobs.complete(job_id, lease_token, {
            'document_version_id': owned['document_version_id'],
            'parse_job_id': options['parse_job_id'],
            'extractor_version': extractor_version,
            'item_count': len(items),
            'use_llm': True,
        })
    except Exception as exc:  # noqa: BLE001 - persist real failure cause and retry only transient errors
        transient = is_transient_error(exc)
        jobs.fail(job_id, lease_token, 'refine_upstream_unavailable' if transient else 'refine_failed',
                  safe_error(exc), transient)
        return False
