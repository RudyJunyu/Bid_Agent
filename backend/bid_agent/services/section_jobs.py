"""Database-backed batch evidence-constrained section generation jobs."""
from __future__ import annotations

import json

from bid_agent.repositories import bids, jobs, responses
from bid_agent.repositories.platform import ConflictError
from bid_agent.services import evidence_section
from bid_agent.services.job_runtime import heartbeat, principal
from bid_agent.services.parse_jobs import safe_error
from bid_agent.services.response_matrix import _substantive_body

KIND = 'section_generation'
ACTIVE = {'queued', 'running', 'retry_wait', 'cancelling'}
SCOPES = ('empty_or_mapped', 'all')
HUMAN_FINAL_STATUSES = {'responded', 'waived'}
SKIP_REASON_LABELS = {
    'has_body': '已有实质正文',
    'human_finalized': '人工已响应或豁免',
    'has_body_changed': '任务排队期间被写入正文',
}


def _human_finalized_section_ids(bid_version_id: str, user) -> set[str]:
    rows = responses.list_for_bid(bid_version_id, user)
    return {
        row['section_id']
        for row in rows
        if row.get('section_id') and row.get('response_status') in HUMAN_FINAL_STATUSES
    }


def plan_targets(
    bid_version_id: str,
    user,
    *,
    section_ids: list[str] | None = None,
    scope: str = 'empty_or_mapped',
    overwrite: bool = False,
) -> dict:
    """Resolve which sections a batch job may touch before the job is queued."""
    if scope not in SCOPES:
        raise ValueError('scope 必须是 empty_or_mapped 或 all')
    bid = bids.get_bid_version(bid_version_id, user)
    sections = bid.get('sections') or []
    if section_ids:
        allowed = {section['id']: section for section in sections}
        wanted = list(dict.fromkeys(section_ids))
        missing = [section_id for section_id in wanted if section_id not in allowed]
        if missing:
            raise ValueError(f'章节不属于当前标书版本：{", ".join(missing[:3])}')
        chosen = [allowed[section_id] for section_id in wanted]
    else:
        chosen = sections

    human_finalized = _human_finalized_section_ids(bid_version_id, user)
    targets: list[dict] = []
    skipped: list[dict] = []
    for section in chosen:
        title = section.get('title') or '章节'
        has_body = _substantive_body(section.get('body_markdown') or '')
        if section['id'] in human_finalized and not overwrite:
            skipped.append({
                'section_id': section['id'], 'title': title, 'reason': 'human_finalized',
            })
            continue
        if has_body and (scope == 'empty_or_mapped' or not overwrite):
            skipped.append({
                'section_id': section['id'], 'title': title, 'reason': 'has_body',
            })
            continue
        targets.append({
            'section_id': section['id'], 'title': title, 'overwrite': bool(overwrite),
        })
    return {'bid': bid, 'targets': targets, 'skipped': skipped}


def _skip_summary(skipped: list[dict]) -> str:
    counts: dict[str, int] = {}
    for item in skipped:
        label = SKIP_REASON_LABELS.get(item.get('reason'), item.get('reason') or '已跳过')
        counts[label] = counts.get(label, 0) + 1
    return '；'.join(f'{label} {count} 章' for label, count in counts.items())


def start(
    bid_version_id: str,
    user,
    *,
    section_ids: list[str] | None = None,
    scope: str = 'empty_or_mapped',
    overwrite: bool = False,
    use_llm: bool = False,
    mark_generate_gate: bool = True,
    idempotency_key: str,
) -> dict:
    plan = plan_targets(
        bid_version_id, user, section_ids=section_ids, scope=scope, overwrite=overwrite,
    )
    bid = plan['bid']
    if not plan['targets']:
        detail = _skip_summary(plan['skipped'])
        if detail:
            raise ValueError(f'没有可生成的章节（{detail}）；如需覆盖请显式选择覆盖已有正文')
        raise ValueError('该标书版本没有章节，无法创建生成任务')
    if use_llm:
        from bid_agent.services.requirement_llm_refine import llm_configured
        if not llm_configured():
            raise ValueError('未配置 LLM_API_KEY，无法用模型成章')
    document_version_id = bid.get('document_version_id')
    if not document_version_id:
        raise ValueError('标书版本未关联招标文档版本，无法创建章节生成任务')

    project_id = bid['project_id']
    for active in jobs.active_jobs(project_id, KIND):
        same_bid = (active.get('options') or {}).get('bid_version_id') == bid_version_id
        if same_bid and active.get('idempotency_key') != idempotency_key:
            raise ConflictError('该标书版本已有进行中的章节生成任务，请等待完成或先取消')

    options = {
        'bid_version_id': bid_version_id,
        'scope': scope,
        'overwrite': bool(overwrite),
        'use_llm': bool(use_llm),
        'mark_generate_gate': bool(mark_generate_gate),
        'targets': plan['targets'],
        'skipped': plan['skipped'],
        'planned_count': len(plan['targets']),
    }
    job, _ = jobs.create_project_job(
        project_id, document_version_id, KIND, options, idempotency_key, user,
    )
    return job


def execute_job(job_id: str, lease_token: str) -> bool:
    owned = jobs.owned_job(job_id, lease_token)
    if not owned or owned['status'] != 'running':
        return False
    options = json.loads(owned['options_json'])
    user = principal(owned['created_by'])
    targets = options.get('targets') or []
    skipped = list(options.get('skipped') or [])
    generated: list[dict] = []
    failed: list[dict] = []
    try:
        with heartbeat(job_id, lease_token):
            for index, target in enumerate(targets, start=1):
                current_owned = jobs.owned_job(job_id, lease_token)
                if not current_owned or current_owned['status'] != 'running':
                    return False
                section_id = target['section_id']
                title = target.get('title') or '章节'
                total_targets = max(len(targets), 1)
                jobs.progress(
                    job_id, lease_token, min(99, int((index - 1) * 100 / total_targets)),
                    'section_generating',
                    message=f'正在生成第 {index}/{len(targets)} 章：{title}',
                )
                try:
                    current = bids.get_section(section_id, user)
                    if current['bid_version_id'] != options['bid_version_id']:
                        raise ValueError('章节不属于当前标书版本')
                    if not target.get('overwrite') and _substantive_body(
                        current.get('body_markdown') or ''
                    ):
                        skipped.append({
                            'section_id': section_id,
                            'title': title,
                            'reason': 'has_body_changed',
                        })
                        continue
                    saved = evidence_section.generate_from_evidence(
                        section_id,
                        user,
                        overwrite=bool(target.get('overwrite')),
                        mark_generate_gate=bool(options.get('mark_generate_gate', True)),
                        use_llm=bool(options.get('use_llm')),
                        job_id=job_id,
                    )
                    generated.append({
                        'section_id': section_id,
                        'title': saved['section'].get('title') or title,
                        'section_version_id': saved.get('section_version_id'),
                        'version': saved.get('version'),
                        'pending_placeholders': (saved.get('evidence_summary') or {}).get(
                            'pending_placeholders', 0
                        ),
                    })
                except Exception as exc:  # noqa: BLE001 — one chapter must not abort the batch
                    failed.append({
                        'section_id': section_id,
                        'title': title,
                        'error': safe_error(exc),
                    })
                jobs.progress(
                    job_id, lease_token, min(99, int(index * 100 / total_targets)),
                    'section_generating',
                    message=(
                        f'已处理第 {index}/{len(targets)} 章：生成 {len(generated)}，'
                        f'跳过 {len(skipped)}，失败 {len(failed)}'
                    ),
                )
    except Exception as exc:  # noqa: BLE001 — job-level infrastructure failure
        jobs.fail(job_id, lease_token, 'section_generation_failed', safe_error(exc), False)
        return False

    result = {
        'bid_version_id': options['bid_version_id'],
        'scope': options.get('scope') or 'empty_or_mapped',
        'overwrite': bool(options.get('overwrite')),
        'use_llm': bool(options.get('use_llm')),
        'mark_generate_gate': bool(options.get('mark_generate_gate', True)),
        'generated': generated,
        'skipped': skipped,
        'failed': failed,
        'summary': {
            'planned': len(targets),
            'total': len(generated) + len(skipped) + len(failed),
            'generated': len(generated),
            'skipped': len(skipped),
            'failed': len(failed),
        },
    }
    return jobs.complete(job_id, lease_token, result)