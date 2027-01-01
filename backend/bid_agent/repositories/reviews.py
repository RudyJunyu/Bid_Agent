"""Persisted compliance review runs, findings, decisions and approvals."""
from __future__ import annotations

import json

from bid_agent.core.identity import Principal
from bid_agent.core.waivers import require_formal_response_bodies, require_star_responses
from bid_agent.repositories import audit
from bid_agent.repositories.platform import ConflictError, NotFoundError, new_id, now, transaction
from bid_agent.repositories.workspace import check_access

HIGH_RISK = {'high', 'critical'}
APPROVAL_STATUSES = {'pending', 'approved', 'rejected'}
BODY_CHANGE_NOTE = '章节正文变更后需重新审批'
TITLE_CHANGE_NOTE = '章节标题变更后需重新审批'
FINDING_CHANGE_NOTE = '发现状态变更后需重新审批'
MATRIX_CHANGE_NOTE = '响应矩阵变更后需重新审批'


def create_run(
    project_id: str,
    user: Principal,
    *,
    checker_version: str,
    summary: dict,
    findings: list[dict],
    bid_version_id: str | None = None,
    document_version_id: str | None = None,
) -> dict:
    run_id = new_id('rr')
    timestamp = now()
    with transaction(immediate=True) as conn:
        check_access(conn, project_id, user, write=True)
        conn.execute(
            '''INSERT INTO compliance_runs(
                id,project_id,bid_version_id,document_version_id,checker_version,
                status,summary_json,created_by,created_at,approval_status,approval_notes)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
            (
                run_id,
                project_id,
                bid_version_id,
                document_version_id,
                checker_version,
                'completed',
                json.dumps(summary, ensure_ascii=False),
                user.id,
                timestamp,
                'pending',
                '',
            ),
        )
        for finding in findings:
            conn.execute(
                '''INSERT INTO compliance_findings(
                    id,run_id,project_id,check_name,severity,title,detail,
                    requirement_item_id,section_key,evidence_json,decision_status,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    new_id('rf'),
                    run_id,
                    project_id,
                    finding.get('check_name') or 'unknown',
                    finding.get('severity') or 'info',
                    finding.get('title') or '检查项',
                    finding.get('detail') or '',
                    finding.get('requirement_item_id'),
                    finding.get('section_key'),
                    json.dumps(finding.get('evidence') or [], ensure_ascii=False),
                    'open',
                    timestamp,
                ),
            )
        audit.record(
            actor=user,
            action='review.run_created',
            object_type='compliance_run',
            object_id=run_id,
            summary=f'创建审查任务，发现 {len(findings)} 条',
            project_id=project_id,
            detail={'finding_count': len(findings), 'checker_version': checker_version},
            conn=conn,
        )
    return get_run(run_id, user)


def list_runs(project_id: str, user: Principal, *, limit: int = 20) -> list[dict]:
    with transaction() as conn:
        check_access(conn, project_id, user)
        rows = conn.execute(
            '''SELECT id,project_id,bid_version_id,document_version_id,checker_version,
                      status,summary_json,created_by,created_at,
                      approval_status,approved_by,approved_at,approval_notes,content_hash
               FROM compliance_runs WHERE project_id=? ORDER BY created_at DESC LIMIT ?''',
            (project_id, limit),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item['summary'] = json.loads(item.pop('summary_json') or '{}')
            item['approval_status'] = item.get('approval_status') or 'pending'
            result.append(item)
        return result


def get_run(run_id: str, user: Principal) -> dict:
    with transaction() as conn:
        row = conn.execute('SELECT * FROM compliance_runs WHERE id=?', (run_id,)).fetchone()
        if not row:
            raise NotFoundError('审查任务不存在')
        check_access(conn, row['project_id'], user)
        findings = [
            _public_finding(item)
            for item in conn.execute(
                '''SELECT * FROM compliance_findings WHERE run_id=?
                   ORDER BY CASE severity
                     WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2
                     WHEN 'low' THEN 3 ELSE 4 END, created_at''',
                (run_id,),
            ).fetchall()
        ]
        payload = dict(row)
        payload['summary'] = json.loads(payload.pop('summary_json') or '{}')
        payload['approval_status'] = payload.get('approval_status') or 'pending'
        payload['findings'] = findings
        payload['open_high_risk'] = sum(
            1 for item in findings
            if item.get('decision_status') == 'open' and item.get('severity') in HIGH_RISK
        )
        return payload


def list_findings(
    project_id: str,
    user: Principal,
    *,
    decision_status: str | None = None,
    severity: str | None = None,
) -> list[dict]:
    with transaction() as conn:
        check_access(conn, project_id, user)
        clauses = ['project_id=?']
        params: list[object] = [project_id]
        if decision_status:
            clauses.append('decision_status=?')
            params.append(decision_status)
        if severity:
            clauses.append('severity=?')
            params.append(severity)
        rows = conn.execute(
            f'''SELECT * FROM compliance_findings WHERE {' AND '.join(clauses)}
                ORDER BY CASE severity
                  WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2
                  WHEN 'low' THEN 3 ELSE 4 END, created_at DESC LIMIT 500''',
            params,
        ).fetchall()
        return [_public_finding(row) for row in rows]


def _target_bid_id_conn(conn, project_id: str, bid_version_id: str | None) -> str | None:
    if bid_version_id:
        row = conn.execute(
            'SELECT id FROM bid_versions WHERE id=? AND project_id=?',
            (bid_version_id, project_id),
        ).fetchone()
        return row['id'] if row else bid_version_id
    row = conn.execute(
        'SELECT id FROM bid_versions WHERE project_id=? ORDER BY created_at DESC, id DESC LIMIT 1',
        (project_id,),
    ).fetchone()
    return row['id'] if row else None


def _latest_run_for_scope_conn(conn, project_id: str, target_bid_id: str | None):
    columns = 'id,approval_status,bid_version_id,document_version_id,content_hash,created_at'
    row = None
    if target_bid_id:
        row = conn.execute(
            f'''SELECT {columns} FROM compliance_runs
               WHERE project_id=? AND bid_version_id=?
               ORDER BY created_at DESC, id DESC LIMIT 1''',
            (project_id, target_bid_id),
        ).fetchone()
        if row is None:
            row = conn.execute(
                f'''SELECT {columns} FROM compliance_runs
                   WHERE project_id=? AND bid_version_id IS NULL
                   ORDER BY created_at DESC, id DESC LIMIT 1''',
                (project_id,),
            ).fetchone()
    else:
        row = conn.execute(
            f'''SELECT {columns} FROM compliance_runs
               WHERE project_id=? ORDER BY created_at DESC, id DESC LIMIT 1''',
            (project_id,),
        ).fetchone()
    return row


def _open_high_count_conn(conn, project_id: str, run_id: str | None) -> int:
    if not run_id:
        return 0
    row = conn.execute(
        '''SELECT COUNT(*) AS cnt FROM compliance_findings
           WHERE project_id=? AND run_id=? AND decision_status='open'
             AND severity IN ('high','critical')''',
        (project_id, run_id),
    ).fetchone()
    return int(row['cnt'] or 0)


def count_open_high_risk(
    project_id: str,
    user: Principal,
    *,
    bid_version_id: str | None = None,
    run_id: str | None = None,
    conn=None,
) -> int:
    """Count open high findings for the current review scope.

    Defaults to the latest review run for ``bid_version_id`` (or the project's
    latest bid) rather than summing every superseded historical run forever.
    Pass ``run_id`` explicitly to scope a specific run, or set ``bid_version_id``
    to a bid to fall back to its latest run.
    """
    def _run(active_conn) -> int:
        check_access(active_conn, project_id, user)
        if run_id:
            run = active_conn.execute(
                'SELECT id FROM compliance_runs WHERE id=? AND project_id=?',
                (run_id, project_id),
            ).fetchone()
            return _open_high_count_conn(active_conn, project_id, run['id'] if run else None)
        target_bid_id = _target_bid_id_conn(active_conn, project_id, bid_version_id)
        latest = _latest_run_for_scope_conn(active_conn, project_id, target_bid_id)
        return _open_high_count_conn(active_conn, project_id, latest['id'] if latest else None)

    if conn is not None:
        return _run(conn)
    with transaction() as owned_conn:
        return _run(owned_conn)


def _check_stars(conn, bid_id, user, *, document_id=None, requirement_id=None):
    from bid_agent.repositories import requirements, responses

    version = document_id
    if bid_id:
        bid = conn.execute('SELECT document_version_id FROM bid_versions WHERE id=?', (bid_id,)).fetchone()
        if bid and bid['document_version_id']:
            version = bid['document_version_id']
    if not version:
        return
    extractor = requirements.latest_extractor_version(version, user, conn=conn)
    items = requirements.list_for_version(version, user, extractor_version=extractor, conn=conn)
    if requirement_id:
        items = [item for item in items if item['id'] == requirement_id]
    rows = responses.list_for_bid(bid_id, user, conn=conn, include_orphans=False) if bid_id else []
    require_star_responses(items, rows)
    require_formal_response_bodies(items, rows)
    from bid_agent.core.waivers import require_non_star_mandatory_materials
    require_non_star_mandatory_materials(items, rows)


def check_project_stars(
    project_id: str,
    user: Principal,
    *,
    bid_version_id: str | None = None,
    conn=None,
) -> None:
    def _run(active_conn) -> None:
        check_access(active_conn, project_id, user)
        if bid_version_id:
            bid = active_conn.execute(
                'SELECT id FROM bid_versions WHERE id=? AND project_id=?',
                (bid_version_id, project_id),
            ).fetchone()
        else:
            bid = active_conn.execute(
                'SELECT id FROM bid_versions WHERE project_id=? ORDER BY created_at DESC, id DESC LIMIT 1',
                (project_id,),
            ).fetchone()
        if bid:
            _check_stars(active_conn, bid['id'], user)

    if conn is not None:
        _run(conn)
    else:
        with transaction() as owned_conn:
            _run(owned_conn)


def decide_finding(
    finding_id: str,
    user: Principal,
    *,
    decision_status: str,
    notes: str = '',
) -> dict:
    if decision_status not in {'open', 'accepted', 'waived', 'fixed'}:
        raise ValueError('decision_status 无效')
    notes = (notes or '').strip()
    timestamp = now()
    with transaction(immediate=True) as conn:
        row = conn.execute('SELECT * FROM compliance_findings WHERE id=?', (finding_id,)).fetchone()
        if not row:
            raise NotFoundError('审查发现不存在')
        check_access(conn, row['project_id'], user, write=True)
        if decision_status != 'open' and row['requirement_item_id']:
            run = conn.execute(
                'SELECT bid_version_id, document_version_id FROM compliance_runs WHERE id=?', (row['run_id'],),
            ).fetchone()
            _check_stars(conn, run['bid_version_id'], user, document_id=run['document_version_id'],
                         requirement_id=row['requirement_item_id'])
        severity = row['severity']
        if decision_status == 'waived' and not notes:
            raise ValueError('豁免必须填写理由')
        if severity in HIGH_RISK and decision_status in {'accepted', 'waived', 'fixed'} and not notes:
            raise ValueError('高风险／严重项处理必须填写备注，便于审计追溯')
        from_status = row['decision_status']
        conn.execute(
            '''UPDATE compliance_findings
               SET decision_status=?, decision_notes=?, decided_by=?, decided_at=?
               WHERE id=?''',
            (decision_status, notes, user.id, timestamp, finding_id),
        )
        conn.execute(
            '''INSERT INTO compliance_decision_events(
                id,finding_id,project_id,run_id,from_status,to_status,notes,actor_id,created_at)
               VALUES(?,?,?,?,?,?,?,?,?)''',
            (
                new_id('rde'),
                finding_id,
                row['project_id'],
                row['run_id'],
                from_status,
                decision_status,
                notes,
                user.id,
                timestamp,
            ),
        )
        row_run = conn.execute(
            'SELECT approval_status FROM compliance_runs WHERE id=?', (row['run_id'],)
        ).fetchone()
        if row_run and (row_run['approval_status'] or 'pending') in {'approved', 'countersign'}:
            conn.execute(
                '''UPDATE compliance_runs
               SET approval_status='pending', approved_by=NULL, approved_at=NULL,
                   approval_notes=?, content_hash=''
               WHERE id=?''',
                (FINDING_CHANGE_NOTE, row['run_id']),
            )
            reopen_check_stage(
                conn,
                project_id=row['project_id'],
                actor=user,
                notes=FINDING_CHANGE_NOTE,
            )
        audit.record(
            actor=user,
            action='review.finding_decided',
            object_type='compliance_finding',
            object_id=finding_id,
            summary=f'{from_status} → {decision_status}：{row["title"]}',
            project_id=row['project_id'],
            detail={
                'from_status': from_status,
                'to_status': decision_status,
                'severity': severity,
                'notes': notes,
                'run_id': row['run_id'],
            },
            conn=conn,
        )
        updated = conn.execute('SELECT * FROM compliance_findings WHERE id=?', (finding_id,)).fetchone()
        return _public_finding(updated)


def list_decision_events(finding_id: str, user: Principal) -> list[dict]:
    with transaction() as conn:
        row = conn.execute(
            'SELECT project_id FROM compliance_findings WHERE id=?', (finding_id,)
        ).fetchone()
        if not row:
            raise NotFoundError('审查发现不存在')
        check_access(conn, row['project_id'], user)
        events = conn.execute(
            '''SELECT * FROM compliance_decision_events
               WHERE finding_id=? ORDER BY created_at ASC''',
            (finding_id,),
        ).fetchall()
        return [dict(item) for item in events]


def approve_run(
    run_id: str,
    user: Principal,
    *,
    approval_status: str = 'approved',
    notes: str = '',
    force: bool = False,
    content_hash: str | None = None,
) -> dict:
    from bid_agent.repositories import responses as responses_repo
    from bid_agent.services.approval_content import compute_approval_content_hash
    from bid_agent.services.operator_settings import approval_levels

    if approval_status not in APPROVAL_STATUSES:
        raise ValueError('approval_status 无效')
    notes = (notes or '').strip()
    timestamp = now()
    expected_hash = (content_hash or '').strip()
    with transaction(immediate=True) as conn:
        row = conn.execute('SELECT * FROM compliance_runs WHERE id=?', (run_id,)).fetchone()
        if not row:
            raise NotFoundError('审查任务不存在')
        check_access(conn, row['project_id'], user, write=True)
        open_high = conn.execute(
            '''SELECT COUNT(*) AS cnt FROM compliance_findings
               WHERE run_id=? AND decision_status='open' AND severity IN ('high','critical')''',
            (run_id,),
        ).fetchone()
        open_count = int(open_high['cnt'] or 0)
        locked_hash = ''
        if approval_status == 'approved':
            _check_stars(conn, row['bid_version_id'], user, document_id=row['document_version_id'])
            if row['bid_version_id']:
                invalid_waivers = responses_repo.invalid_waiver_rows_for_project(
                    row['project_id'], bid_version_id=row['bid_version_id'], conn=conn,
                )
                if invalid_waivers:
                    names = '；'.join(
                        str(entry.get('title') or entry.get('id'))
                        for entry in invalid_waivers[:3]
                    )
                    raise ValueError(
                        f'存在 {len(invalid_waivers)} 条无效豁免，不能批准审查任务：{names}'
                    )
            # Compute content fingerprint inside the serialized write
            # transaction so approval binds to the exact locked state.
            locked_hash = compute_approval_content_hash(
                bid_version_id=row['bid_version_id'],
                document_version_id=row['document_version_id'],
                user=user,
                conn=conn,
            )
            if expected_hash and expected_hash != locked_hash:
                raise ConflictError('审查内容在批准过程中发生变化，请重新审查后再批准')
        if approval_status == 'approved' and open_count and not force:
            raise ValueError(f'仍有 {open_count} 条高风险／严重发现未处理，不能批准')
        if approval_status == 'approved' and open_count and force and not user.is_admin:
            raise ValueError('强制批准未闭环的高风险发现仅限管理员执行')
        if approval_status == 'rejected' and not notes:
            raise ValueError('驳回审查任务必须填写备注')
        stored_status = approval_status
        levels = approval_levels()
        first_approver_id = None
        if approval_status == 'approved' and levels >= 2:
            current_status = row['approval_status'] or 'pending'
            if current_status == 'countersign':
                first_approver_id = row['approved_by']
                # Two-person rule applies equally to admins: no self-countersign.
                if first_approver_id and first_approver_id == user.id:
                    raise ValueError('会签需要另一位审批人批准（首签人不能自会签）')
                if not (row['content_hash'] or '') or row['content_hash'] != locked_hash:
                    raise ValueError('初次批准后标书或要求内容已变化，请重新完成首轮批准')
                stored_status = 'approved'
            elif current_status == 'approved' and (row['content_hash'] or '') == locked_hash and (row['content_hash'] or ''):
                stored_status = 'approved'
            else:
                stored_status = 'countersign'
        stored_hash = locked_hash if approval_status == 'approved' else ''
        conn.execute(
            '''UPDATE compliance_runs
               SET approval_status=?, approved_by=?, approved_at=?, approval_notes=?,
                   content_hash=?
               WHERE id=?''',
            (stored_status, user.id, timestamp, notes, stored_hash, run_id),
        )
        final_status = stored_status
        audit.record(
            actor=user,
            action='review.run_approved' if final_status == 'approved' else f'review.run_{final_status}',
            object_type='compliance_run',
            object_id=run_id,
            summary=f'审查任务{final_status}',
            project_id=row['project_id'],
            detail={
                'approval_status': final_status,
                'previous_approval_status': row['approval_status'] or 'pending',
                'notes': notes,
                'force': force,
                'open_high_risk': open_count,
                'content_hash': stored_hash,
                'approval_levels': levels,
                'first_approver_id': first_approver_id,
                'second_approver_id': user.id if final_status == 'approved' and first_approver_id else None,
                'first_notes': (row['approval_notes'] or '') if first_approver_id else None,
            },
            conn=conn,
        )
    return get_run(run_id, user)


def revoke_approved_runs_for_bid(
    conn,
    *,
    project_id: str,
    bid_version_id: str,
    actor: Principal,
    section_id: str | None = None,
    reason: str = BODY_CHANGE_NOTE,
    change: str = 'section',
    detail: dict | None = None,
) -> list[str]:
    """Drop approval on runs that reviewed this bid version. Caller owns the transaction."""
    rows = conn.execute(
        '''SELECT id FROM compliance_runs
           WHERE project_id=? AND bid_version_id=? AND approval_status IN ('approved','countersign')
           ORDER BY created_at''',
        (project_id, bid_version_id),
    ).fetchall()
    run_ids = [row['id'] for row in rows]
    if not run_ids:
        return []
    conn.execute(
        '''UPDATE compliance_runs
           SET approval_status='pending', approved_by=NULL, approved_at=NULL,
               approval_notes=?, content_hash=''
           WHERE project_id=? AND bid_version_id=? AND approval_status IN ('approved','countersign') ''',
        (reason, project_id, bid_version_id),
    )
    summaries = {
        'matrix': '响应矩阵变更，审查批准失效',
        'section': '章节内容变更，审查批准失效',
        'requirement_review': '要求清单审核状态或内容变更，审查批准失效',
    }
    summary = summaries.get(change, '标书内容变更，审查批准失效')
    for run_id in run_ids:
        audit_detail = {
            'bid_version_id': bid_version_id,
            'section_id': section_id,
            'reason': reason,
            'change': change,
        }
        if detail:
            audit_detail.update(detail)
        audit.record(
            actor=actor,
            action='review.approval_revoked',
            object_type='compliance_run',
            object_id=run_id,
            summary=summary,
            project_id=project_id,
            detail=audit_detail,
            conn=conn,
        )
    return run_ids


def reopen_check_stage(
    conn,
    *,
    project_id: str,
    actor: Principal,
    notes: str,
    reason_code: str = 'section_body_changed',
) -> bool:
    """Return the check gate to pending inside the caller's transaction."""
    row = conn.execute(
        'SELECT status FROM project_stages WHERE project_id=? AND stage=?',
        (project_id, 'check'),
    ).fetchone()
    if not row or row['status'] not in {'passed', 'skipped'}:
        return False
    conn.execute(
        'DELETE FROM project_stages WHERE project_id=? AND stage=?',
        (project_id, 'check'),
    )
    audit.record(
        actor=actor,
        action='stage.marked',
        object_type='project_stage',
        object_id=f'{project_id}:check',
        summary='阶段 check → pending',
        project_id=project_id,
        detail={'stage': 'check', 'status': 'pending', 'notes': notes, 'reason': reason_code},
        conn=conn,
    )
    return True


def latest_bid_approval(project_id: str, bid_version_id: str, user: Principal) -> str | None:
    record = latest_bid_approval_record(project_id, bid_version_id, user)
    return (record or {}).get('approval_status') or None


def latest_bid_approval_record(
    project_id: str,
    bid_version_id: str,
    user: Principal,
) -> dict | None:
    with transaction() as conn:
        check_access(conn, project_id, user)
        row = conn.execute(
            '''SELECT id,approval_status,approved_by,approved_at,approval_notes,content_hash,created_at
               FROM compliance_runs
               WHERE project_id=? AND bid_version_id=?
               ORDER BY created_at DESC, id DESC LIMIT 1''',
            (project_id, bid_version_id),
        ).fetchone()
    if not row:
        return None
    item = dict(row)
    item['approval_status'] = item.get('approval_status') or 'pending'
    item['content_hash'] = item.get('content_hash') or ''
    return item


def review_readiness(
    project_id: str,
    user: Principal,
    *,
    bid_version_id: str | None = None,
    conn=None,
) -> dict:
    def _run(active_conn) -> dict:
        check_access(active_conn, project_id, user)
        target_bid_id = _target_bid_id_conn(active_conn, project_id, bid_version_id)
        latest = _latest_run_for_scope_conn(active_conn, project_id, target_bid_id)
        open_high = _open_high_count_conn(
            active_conn, project_id, latest['id'] if latest else None,
        )
        latest_status = (latest['approval_status'] if latest else None) or 'pending'
        return {
            'project_id': project_id,
            'bid_version_id': target_bid_id,
            'open_high_risk': open_high,
            'latest_run_id': latest['id'] if latest else None,
            'latest_bid_version_id': latest['bid_version_id'] if latest else None,
            'latest_document_version_id': latest['document_version_id'] if latest else None,
            'latest_approval_status': latest_status,
            'content_hash': (latest['content_hash'] or '') if latest else '',
            'check_gate_ready': open_high == 0 and latest is not None and latest_status == 'approved',
        }

    if conn is not None:
        return _run(conn)
    with transaction() as owned_conn:
        return _run(owned_conn)


def _public_finding(row) -> dict:
    item = dict(row)
    item['evidence'] = json.loads(item.pop('evidence_json') or '[]')
    return item
