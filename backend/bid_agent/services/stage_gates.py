"""Stage gate policies: high-risk review must close before check passes."""
from __future__ import annotations

from bid_agent.core.identity import Principal
from bid_agent.core.waivers import WAIVER_REASON_LABELS
from bid_agent.repositories import audit, responses, reviews, stages
from bid_agent.repositories.platform import transaction


def _format_invalid_waivers(entries: list[dict]) -> str:
    parts = []
    for entry in entries[:5]:
        labels = '、'.join(
            WAIVER_REASON_LABELS.get(reason, reason)
            for reason in entry.get('reasons') or []
        )
        parts.append(f"{entry.get('title') or entry.get('id')}（{labels}）")
    more = f' 等 {len(entries)} 条' if len(entries) > 5 else ''
    return '；'.join(parts) + more


def mark_stage(
    project_id: str,
    stage: str,
    user: Principal,
    *,
    status: str = 'passed',
    notes: str = '',
    force_skip_high_risk: bool = False,
) -> dict:
    """Validate check-gate policy, persist stage state and write audit atomically."""
    notes = (notes or '').strip()
    if stage not in stages.STAGE_KEYS:
        raise ValueError(f'未知阶段：{stage}')
    with transaction(immediate=True) as conn:
        if stage == 'check' and status in {'passed', 'skipped'}:
            bid_row = conn.execute(
                'SELECT id FROM bid_versions WHERE project_id=? '
                'ORDER BY created_at DESC, id DESC LIMIT 1',
                (project_id,),
            ).fetchone()
            target_bid_id = bid_row['id'] if bid_row else None
            invalid_waivers = responses.invalid_waiver_rows_for_project(
                project_id, bid_version_id=target_bid_id, conn=conn,
            )
            if invalid_waivers:
                raise ValueError(
                    f'存在 {len(invalid_waivers)} 条无效豁免，不能通过合规审查闸门：'
                    + _format_invalid_waivers(invalid_waivers)
                )
            reviews.check_project_stars(
                project_id, user, bid_version_id=target_bid_id, conn=conn,
            )
            readiness = reviews.review_readiness(
                project_id, user, bid_version_id=target_bid_id, conn=conn,
            )
            open_high = readiness['open_high_risk']
            approved = bool(readiness['latest_run_id']) and readiness['latest_approval_status'] == 'approved'
            if open_high or not approved:
                if not force_skip_high_risk:
                    if open_high:
                        raise ValueError(
                            f'仍有 {open_high} 条高风险／严重审查发现未处理，不能通过合规审查闸门'
                        )
                    raise ValueError('最近一次审查尚未批准，不能通过合规审查闸门')
                if not (user.is_admin or notes):
                    raise ValueError('强制跳过审查批准或高风险未闭环需管理员身份或填写备注')
            elif not force_skip_high_risk and readiness.get('latest_bid_version_id'):
                from bid_agent.services.approval_content import compute_approval_content_hash
                current_hash = compute_approval_content_hash(
                    bid_version_id=readiness['latest_bid_version_id'],
                    document_version_id=None,
                    user=user,
                    conn=conn,
                )
                if not (readiness.get('content_hash') or '') or readiness['content_hash'] != current_hash:
                    raise ValueError(
                        '标书内容在审查批准后发生变化（要求清单／章节正文／响应矩阵／偏离结论），'
                        '请重新审查并批准后再通过合规审查闸门'
                    )
        item = stages.mark_stage(
            project_id, stage, user, status=status, notes=notes, conn=conn,
        )
        audit.record(
            actor=user,
            action='stage.marked',
            object_type='project_stage',
            object_id=f'{project_id}:{stage}',
            summary=f'阶段 {stage} → {status}',
            project_id=project_id,
            detail={
                'stage': stage,
                'status': status,
                'notes': notes,
                'force_skip_high_risk': force_skip_high_risk,
            },
            conn=conn,
        )
        return item
