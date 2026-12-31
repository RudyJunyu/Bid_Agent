"""Database-backed batch evidence-constrained section generation jobs."""
from __future__ import annotations

import json

from bid_agent.repositories import bids, jobs, responses, stages
from bid_agent.repositories.platform import ConflictError
from bid_agent.services import evidence_section
from bid_agent.services.job_runtime import heartbeat, principal
from bid_agent.services.parse_jobs import is_transient_error, safe_error
from bid_agent.core.body_validity import has_substantive_content as _substantive_body

KIND = 'section_generation'
ACTIVE = {'queued', 'running', 'retry_wait', 'cancelling'}
SCOPES = ('empty_or_mapped', 'all')
HUMAN_FINAL_STATUSES = {'responded', 'waived'}
SKIP_REASON_LABELS = {
    'has_body': '已有实质正文',
    'human_finalized': '人工已响应或豁免',
    'response_changed': '人工响应记录已变化',
    'response_unlinked': '人工响应已解除关联',
    'response_added': '新增人工响应关联',
    'has_body_changed': '任务排队期间被写入正文',
    'section_changed': '排队或生成期间章节被修改',
}


def _normalize_response_snapshots(items) -> list[dict]:
    normalized = [
        {
            'id': str(item.get('id')),
            'response_status': str(item.get('response_status') or ''),
            'updated_at': str(item.get('updated_at') or ''),
        }
        for item in (items or [])
        if isinstance(item, dict) and item.get('id')
    ]
    normalized.sort(key=lambda item: item['id'])
    return normalized


def _section_response_snapshots(
    bid_version_id: str,
    user,
    *,
    section_id: str | None = None,
) -> dict[str, list[dict]]:
    mapping: dict[str, list[dict]] = {}
    rows = responses.list_response_snapshots(
        bid_version_id, user, section_id=section_id,
    )
    for row in rows:
        linked_section_id = row.get('section_id')
        if not linked_section_id:
            continue
        mapping.setdefault(linked_section_id, []).append({
            'id': str(row['id']),
            'response_status': str(row.get('response_status') or ''),
            'updated_at': str(row.get('updated_at') or ''),
        })
    for items in mapping.values():
        items.sort(key=lambda item: item['id'])
    return mapping


def _human_finalized_response_snapshots(
    bid_version_id: str,
    user,
    *,
    all_snapshots: dict[str, list[dict]] | None = None,
) -> dict[str, list[dict]]:
    snapshots = (
        all_snapshots
        if all_snapshots is not None
        else _section_response_snapshots(bid_version_id, user)
    )
    mapping: dict[str, list[dict]] = {}
    for section_id, items in snapshots.items():
        finalized = [
            item for item in items
            if item['response_status'] in HUMAN_FINAL_STATUSES
        ]
        if finalized:
            mapping[section_id] = finalized
    return mapping


def _human_finalized_response_ids(bid_version_id: str, user) -> dict[str, list[str]]:
    return {
        section_id: [item['id'] for item in items]
        for section_id, items in _human_finalized_response_snapshots(
            bid_version_id, user,
        ).items()
    }


def _human_finalized_section_ids(bid_version_id: str, user) -> set[str]:
    return set(_human_finalized_response_ids(bid_version_id, user))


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

    all_response_snapshots = _section_response_snapshots(bid_version_id, user)
    human_finalized = _human_finalized_response_snapshots(
        bid_version_id, user, all_snapshots=all_response_snapshots,
    )
    targets: list[dict] = []
    skipped: list[dict] = []
    for section in chosen:
        title = section.get('title') or '章节'
        has_body = _substantive_body(section.get('body_markdown') or '')
        finalized_snapshots = sorted(
            human_finalized.get(section['id'], []),
            key=lambda item: item['id'],
        )
        if finalized_snapshots and not overwrite:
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
            'section_id': section['id'],
            'title': title,
            'overwrite': bool(overwrite),
            'planned_version': int(section.get('version_no') or 0),
            'human_finalized_at_plan': bool(finalized_snapshots),
            'allowed_human_finalized_ids': (
                [item['id'] for item in finalized_snapshots]
                if overwrite and finalized_snapshots else []
            ),
            'allowed_human_finalized_snapshots': (
                finalized_snapshots if overwrite and finalized_snapshots else []
            ),
            'planned_response_snapshots': list(all_response_snapshots.get(section['id'], [])),
        })
    return {'bid': bid, 'targets': targets, 'skipped': skipped}


def _skip_summary(skipped: list[dict]) -> str:
    counts: dict[str, int] = {}
    for item in skipped:
        label = SKIP_REASON_LABELS.get(item.get('reason'), item.get('reason') or '已跳过')
        counts[label] = counts.get(label, 0) + 1
    return '；'.join(f'{label} {count} 章' for label, count in counts.items())


def _request_snapshot(
    bid_version_id: str,
    *,
    section_ids: list[str] | None,
    scope: str,
    overwrite: bool,
    use_llm: bool,
    mark_generate_gate: bool,
) -> dict:
    """Stable caller-supplied parameters used to validate idempotent replays."""
    return {
        'bid_version_id': bid_version_id,
        'section_ids': list(dict.fromkeys(section_ids or [])),
        'scope': scope,
        'overwrite': bool(overwrite),
        'use_llm': bool(use_llm),
        'mark_generate_gate': bool(mark_generate_gate),
    }


def _find_replay(
    project_id: str,
    idempotency_key: str,
    request: dict,
    user,
) -> dict | None:
    existing = jobs.find_project_job(project_id, idempotency_key, user)
    if not existing:
        return None
    if existing.get('kind') != KIND:
        raise ConflictError('幂等键已用于其他类型的任务')
    options = existing.get('options') or {}
    stored = options.get('request')
    if isinstance(stored, dict):
        comparable = {
            key: stored.get(key) for key in request
        }
        comparable['section_ids'] = list(dict.fromkeys(comparable.get('section_ids') or []))
        comparable['overwrite'] = bool(comparable.get('overwrite'))
        comparable['use_llm'] = bool(comparable.get('use_llm'))
        comparable['mark_generate_gate'] = bool(comparable.get('mark_generate_gate', True))
        if comparable != request:
            raise ConflictError('幂等键已用于不同的任务参数或文档版本')
        return existing
    # Jobs queued by releases before the request snapshot existed: compare stable flags.
    legacy = {
        'bid_version_id': options.get('bid_version_id'),
        'scope': options.get('scope') or 'empty_or_mapped',
        'overwrite': bool(options.get('overwrite')),
        'use_llm': bool(options.get('use_llm')),
        'mark_generate_gate': bool(options.get('mark_generate_gate', True)),
    }
    for key, value in legacy.items():
        if request[key] != value:
            raise ConflictError('幂等键已用于不同的任务参数或文档版本')
    return existing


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
    if scope not in SCOPES:
        raise ValueError('scope 必须是 empty_or_mapped 或 all')
    bid = bids.get_bid_version(bid_version_id, user)
    project_id = bid['project_id']
    request = _request_snapshot(
        bid_version_id,
        section_ids=section_ids,
        scope=scope,
        overwrite=overwrite,
        use_llm=use_llm,
        mark_generate_gate=mark_generate_gate,
    )
    # Replays must return the original job even after it completed and the
    # freshly-planned targets would now be empty or different.
    replay = _find_replay(project_id, idempotency_key, request, user)
    if replay is not None:
        return replay
    plan = plan_targets(
        bid_version_id, user, section_ids=section_ids, scope=scope, overwrite=overwrite,
    )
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
        'request': request,
    }
    request_payload = {
        'kind': KIND,
        'version_id': document_version_id,
        'request': request,
    }
    job, _ = jobs.create_project_job(
        project_id,
        document_version_id,
        KIND,
        options,
        idempotency_key,
        user,
        request_payload=request_payload,
    )
    return job


def execute_job(job_id: str, lease_token: str) -> bool:
    owned = jobs.owned_job(job_id, lease_token)
    if not owned or owned['status'] != 'running':
        return False
    options = json.loads(owned['options_json'])
    try:
        user = principal(owned['created_by'])
    except Exception as exc:  # noqa: BLE001 - disabled owner or corrupt settings must not leave running job
        jobs.fail(job_id, lease_token, 'job_principal_unavailable', safe_error(exc), is_transient_error(exc))
        return False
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
                    section_responses_now = _section_response_snapshots(
                        options['bid_version_id'], user, section_id=section_id,
                    ).get(section_id, [])
                    finalized_now = [
                        item for item in section_responses_now
                        if item['response_status'] in HUMAN_FINAL_STATUSES
                    ]
                    overwrite_allowed = bool(
                        target.get('overwrite') and target.get('human_finalized_at_plan')
                    )
                    plan_snapshots = target.get('allowed_human_finalized_snapshots')
                    planned_response_snapshots = target.get('planned_response_snapshots')
                    plan_full_snapshots = (
                        _normalize_response_snapshots(planned_response_snapshots)
                        if isinstance(planned_response_snapshots, list) else None
                    )
                    planned_for_write = None
                    skip_reason = None
                    if target.get('overwrite') and plan_full_snapshots is not None:
                        # New jobs pin every response row linked to the section
                        # (including non-terminal rows). Any change after planning
                        # — status transition, edit, unlink, delete, or new link —
                        # invalidates the planned overwrite.
                        skip_reason = bids.response_snapshot_conflict_reason(
                            plan_full_snapshots, section_responses_now,
                        )
                        allowed_all_snapshots = (
                            tuple(plan_snapshots) if isinstance(plan_snapshots, list) else ()
                        )
                        legacy_allowed_ids: tuple[str, ...] = ()
                        planned_for_write = tuple(plan_full_snapshots)
                    elif overwrite_allowed and isinstance(plan_snapshots, list):
                        # Jobs queued by the previous release stored terminal rows only.
                        snapshot_map = {
                            str(item.get('id')): (
                                str(item.get('response_status') or ''),
                                str(item.get('updated_at') or ''),
                            )
                            for item in plan_snapshots
                            if isinstance(item, dict) and item.get('id')
                        }
                        if bool(finalized_now) and not all(
                            snapshot_map.get(item['id'])
                            == (item['response_status'], item['updated_at'])
                            for item in finalized_now
                        ):
                            skip_reason = (
                                'response_changed'
                                if any(
                                    item['id'] in snapshot_map
                                    and snapshot_map[item['id']]
                                    != (item['response_status'], item['updated_at'])
                                    for item in finalized_now
                                )
                                else 'human_finalized'
                            )
                        allowed_all_snapshots = tuple(plan_snapshots)
                        legacy_allowed_ids: tuple[str, ...] = ()
                    else:
                        # Jobs queued before snapshots existed only stored ids.
                        allowed_ids = (
                            {str(item) for item in (target.get('allowed_human_finalized_ids') or [])}
                            if overwrite_allowed else set()
                        )
                        if bool(finalized_now) and (
                            not overwrite_allowed
                            or any(item['id'] not in allowed_ids for item in finalized_now)
                        ):
                            skip_reason = 'human_finalized'
                        allowed_all_snapshots = ()
                        legacy_allowed_ids = tuple(sorted(allowed_ids))
                    if skip_reason:
                        skipped.append({
                            'section_id': section_id,
                            'title': title,
                            'reason': skip_reason,
                        })
                        continue
                    if not target.get('overwrite') and _substantive_body(
                        current.get('body_markdown') or ''
                    ):
                        skipped.append({
                            'section_id': section_id,
                            'title': title,
                            'reason': 'has_body_changed',
                        })
                        continue
                    planned_version = target.get('planned_version')
                    try:
                        saved = evidence_section.generate_from_evidence(
                            section_id,
                            user,
                            overwrite=bool(target.get('overwrite')),
                            # Gate is evaluated once after the whole batch so an
                            # early chapter cannot mark generate=passed before a
                            # later chapter fails or leaves placeholders.
                            mark_generate_gate=False,
                            use_llm=bool(options.get('use_llm')),
                            job_id=job_id,
                            protect_human_finalized=True,
                            allowed_human_finalized_ids=legacy_allowed_ids,
                            allowed_human_finalized_snapshots=allowed_all_snapshots,
                            planned_response_snapshots=planned_for_write,
                            expected_version=(
                                int(planned_version) if planned_version is not None else None
                            ),
                            lease_token=lease_token,
                        )
                    except bids.SectionLeaseLostConflict:
                        # The job was cancelled, recovered or reclaimed mid-generation:
                        # this worker no longer owns the write and must stop immediately.
                        return False
                    except bids.SectionHumanFinalizedConflict as exc:
                        skipped.append({
                            'section_id': section_id,
                            'title': title,
                            'reason': getattr(exc, 'reason', None) or 'human_finalized',
                        })
                        continue
                    except bids.SectionVersionConflict:
                        skipped.append({
                            'section_id': section_id,
                            'title': title,
                            'reason': 'section_changed',
                        })
                        continue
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

    mark_gate = bool(options.get('mark_generate_gate', True))
    gate_passed: bool | None = None
    if mark_gate:
        bid_now = bids.get_bid_version(options['bid_version_id'], user)
        sections_now = bid_now.get('sections') or []
        ready_sections = bool(sections_now) and all(
            _substantive_body(section.get('body_markdown') or '')
            and '【待补充】' not in (section.get('body_markdown') or '')
            for section in sections_now
        )
        gate_passed = bool(not failed and ready_sections)
        stages.mark_stage(
            bid_now['project_id'],
            'generate',
            user,
            status='passed' if gate_passed else 'pending',
            notes=(
                '批量章节生成完成，全部章节具备实质正文'
                if gate_passed else '部分章节生成失败或仍含【待补充】占位，请完善后再确认生成闸门'
            ),
        )
        jobs.progress(
            job_id, lease_token, 99, 'section_gate_checked',
            message=('章节生成闸门已通过' if gate_passed else '章节生成闸门未通过：存在失败章节或待补充占位'),
        )

    result = {
        'bid_version_id': options['bid_version_id'],
        'scope': options.get('scope') or 'empty_or_mapped',
        'overwrite': bool(options.get('overwrite')),
        'use_llm': bool(options.get('use_llm')),
        'mark_generate_gate': mark_gate,
        'generate_gate_passed': gate_passed,
        'partial_failure': bool(failed),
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