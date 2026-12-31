"""Database-backed DOCX/PDF export jobs."""
import json

from bid_agent.repositories import jobs
from bid_agent.services import bid_export
from bid_agent.services.job_runtime import heartbeat, principal
from bid_agent.services.parse_jobs import is_transient_error, safe_error

KIND = 'export'


def start(project_id: str, body, user) -> dict:
    from bid_agent.repositories import bids
    from bid_agent.repositories.platform import ConflictError, new_id
    from bid_agent.repositories.workspace import get_version

    bid = bids.get_bid_version(body.bid_version_id, user)
    if bid['project_id'] != project_id:
        raise ConflictError('标书版本不属于当前项目')
    version_id = body.document_version_id or bid.get('document_version_id')
    if not version_id:
        raise ValueError('标书版本缺少关联的文档版本')
    version = get_version(version_id, user, write=True)
    if version['project_id'] != project_id:
        raise ConflictError('文档版本不属于当前项目')
    export_mode = getattr(body, 'export_mode', 'formal') or 'formal'
    bid_export.validate_export(
        project_id,
        user,
        bid_version_id=body.bid_version_id,
        export_mode=export_mode,
        template_id=body.template_id,
        force_skip_gate=body.force_skip_gate,
        notes=body.notes,
    )
    options = {
        'bid_version_id': body.bid_version_id,
        'template_id': body.template_id,
        'export_mode': export_mode,
        'force_skip_gate': body.force_skip_gate if export_mode == 'formal' else False,
        'notes': body.notes,
        'bidder_name': body.bidder_name,
        'convert_pdf': body.convert_pdf,
    }
    request_id = getattr(body, 'request_id', '') or new_id('export-request')
    job, _ = jobs.create_job(
        version_id,
        options,
        request_id,
        user,
        kind=KIND,
    )
    return job


def execute_job(job_id: str, lease_token: str) -> bool:
    owned = jobs.owned_job(job_id, lease_token)
    if not owned or owned['status'] != 'running':
        return False
    options = json.loads(owned['options_json'])
    try:
        user = principal(owned['created_by'])
        with heartbeat(job_id, lease_token):
            jobs.progress(job_id, lease_token, 15, 'export_docx')
            result = bid_export.export_docx(
                owned['project_id'],
                user,
                bid_version_id=options['bid_version_id'],
                template_id=options['template_id'],
                export_mode=options.get('export_mode', 'formal'),
                force_skip_gate=options['force_skip_gate'],
                notes=options['notes'],
                bidder_name=options['bidder_name'],
                convert_pdf=options['convert_pdf'],
            )
        return jobs.complete(job_id, lease_token, result)
    except Exception as exc:  # noqa: BLE001 - surface real gate/business reason instead of supervisor worker_lost
        transient = is_transient_error(exc)
        code = 'export_upstream_unavailable' if transient else 'export_failed'
        jobs.fail(job_id, lease_token, code, safe_error(exc), transient)
        return False
