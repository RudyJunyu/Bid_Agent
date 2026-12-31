"""Bid outline versions and section drafts."""
from __future__ import annotations

import json
import time

from bid_agent.core.identity import Principal
from bid_agent.repositories import reviews
from bid_agent.repositories.platform import (
    ConflictError,
    NotFoundError,
    new_id,
    now,
    transaction,
)
from bid_agent.repositories.workspace import check_access

CHANGE_SOURCES = (
    'manual',
    'rule_generate',
    'llm_generate',
    'restore',
    'seed_placeholder',
    'migration_backfill',
)
HUMAN_FINALIZED_RESPONSE_STATUSES = ('responded', 'waived')


class SectionVersionConflict(ConflictError):
    """The section changed after the caller captured its history version."""


class SectionHumanFinalizedConflict(ConflictError):
    """The section is linked to a requirement already marked responded or waived."""

    def __init__(self, message: str, *, reason: str = 'human_finalized'):
        super().__init__(message)
        self.reason = reason


class SectionLeaseLostConflict(ConflictError):
    """The writing job was cancelled, its lease expired, or it was reclaimed."""


def create_bid_version(
    project_id: str,
    user: Principal,
    *,
    title: str,
    outline_markdown: str,
    outline_tree: dict | list,
    score_coverage: dict,
    document_version_id: str | None = None,
    sections: list[dict] | None = None,
) -> dict:
    bid_id = new_id('bid')
    timestamp = now()
    with transaction(immediate=True) as conn:
        check_access(conn, project_id, user, write=True)
        if document_version_id:
            row = conn.execute(
                '''SELECT dv.id FROM document_versions dv
                   JOIN documents d ON d.id=dv.document_id
                   WHERE dv.id=? AND d.project_id=?''',
                (document_version_id, project_id),
            ).fetchone()
            if not row:
                raise NotFoundError('文档版本不存在或不属于当前项目')
        conn.execute(
            '''INSERT INTO bid_versions(
                id,project_id,document_version_id,title,outline_markdown,
                outline_json,score_coverage_json,created_by,created_at)
               VALUES(?,?,?,?,?,?,?,?,?)''',
            (
                bid_id,
                project_id,
                document_version_id,
                title,
                outline_markdown,
                json.dumps(outline_tree, ensure_ascii=False),
                json.dumps(score_coverage, ensure_ascii=False),
                user.id,
                timestamp,
            ),
        )
        for index, section in enumerate(sections or []):
            conn.execute(
                '''INSERT INTO bid_sections(
                    id,bid_version_id,section_key,title,level,sort_order,
                    body_markdown,updated_at,updated_by)
                   VALUES(?,?,?,?,?,?,?,?,?)''',
                (
                    new_id('sec'),
                    bid_id,
                    section.get('section_key') or f's{index + 1}',
                    section.get('title') or f'章节 {index + 1}',
                    int(section.get('level') or 1),
                    int(section.get('sort_order', index)),
                    section.get('body_markdown') or '',
                    timestamp if (section.get('body_markdown') or '').strip() else None,
                    user.id if (section.get('body_markdown') or '').strip() else None,
                ),
            )
    return get_bid_version(bid_id, user)


def list_bid_versions(project_id: str, user: Principal) -> list[dict]:
    with transaction() as conn:
        check_access(conn, project_id, user)
        rows = conn.execute(
            '''SELECT bv.id,bv.project_id,bv.document_version_id,bv.title,bv.created_by,bv.created_at,
                      bv.score_coverage_json,COUNT(bs.id) AS total,
                      SUM(CASE WHEN TRIM(COALESCE(bs.body_markdown,''))!='' THEN 1 ELSE 0 END) AS filled
               FROM bid_versions bv
               LEFT JOIN bid_sections bs ON bs.bid_version_id=bv.id
               WHERE bv.project_id=? GROUP BY bv.id ORDER BY bv.created_at DESC''',
            (project_id,),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            coverage = json.loads(item.pop('score_coverage_json') or '{}')
            item['score_coverage'] = {
                'coverage_rate': coverage.get('coverage_rate'),
                'covered': coverage.get('covered'),
                'total': coverage.get('total'),
            }
            total = int(item.pop('total') or 0)
            filled = int(item.pop('filled') or 0)
            item['content_stats'] = {
                'total': total,
                'filled': filled,
                'empty': total - filled,
            }
            result.append(item)
        return result


def list_recent_sections(project_id: str, user: Principal, *, version_limit: int = 5) -> list[dict]:
    """Load sections for recent bid versions with two queries instead of per-version reads."""
    with transaction() as conn:
        check_access(conn, project_id, user)
        versions = conn.execute(
            'SELECT id FROM bid_versions WHERE project_id=? ORDER BY created_at DESC LIMIT ?',
            (project_id, version_limit),
        ).fetchall()
        if not versions:
            return []
        ids = [row['id'] for row in versions]
        marks = ','.join('?' for _ in ids)
        rows = conn.execute(
            f'''SELECT id,bid_version_id,section_key,title,level,sort_order,body_markdown,
                       updated_at,updated_by FROM bid_sections
                WHERE bid_version_id IN ({marks}) ORDER BY bid_version_id,sort_order,title''',
            ids,
        ).fetchall()
        return [dict(row) for row in rows]


def _get_bid_version_conn(conn, bid_version_id: str, user: Principal) -> dict:
    row = conn.execute(
        'SELECT * FROM bid_versions WHERE id=?', (bid_version_id,)
    ).fetchone()
    if not row:
        raise NotFoundError('标书版本不存在')
    check_access(conn, row['project_id'], user)
    sections = [
        dict(item)
        for item in conn.execute(
            '''SELECT bs.id,bs.section_key,bs.title,bs.level,bs.sort_order,bs.body_markdown,
                      bs.updated_at,bs.updated_by,
                      (SELECT COALESCE(MAX(v.version),0) FROM bid_section_versions v
                        WHERE v.section_id=bs.id) AS version_no
               FROM bid_sections bs
               WHERE bs.bid_version_id=? ORDER BY bs.sort_order,bs.title''',
            (bid_version_id,),
        ).fetchall()
    ]
    payload = dict(row)
    payload['outline_tree'] = json.loads(payload.pop('outline_json') or '{}')
    payload['score_coverage'] = json.loads(payload.pop('score_coverage_json') or '{}')
    payload['sections'] = sections
    payload['content_stats'] = _content_stats(sections)
    return payload


def get_bid_version(bid_version_id: str, user: Principal, *, conn=None) -> dict:
    if conn is not None:
        return _get_bid_version_conn(conn, bid_version_id, user)
    with transaction() as conn:
        return _get_bid_version_conn(conn, bid_version_id, user)


def get_section(section_id: str, user: Principal) -> dict:
    with transaction() as conn:
        return _load_section(conn, section_id, user, write=False)


def get_section_state(section_id: str, user: Principal) -> tuple[dict, int]:
    """Return the section row and its history version from one statement/snapshot.

    Reading the body and the version in separate statements leaves a race window:
    a manual save between the two reads would make the captured version already
    reflect the new body, allowing a later generated write to overwrite it.
    """
    with transaction() as conn:
        row = conn.execute(
            '''SELECT s.id,s.bid_version_id,s.section_key,s.title,s.level,s.sort_order,
                      s.body_markdown,s.updated_at,s.updated_by,b.project_id,b.title AS bid_title,
                      (SELECT COALESCE(MAX(v.version),0) FROM bid_section_versions v
                        WHERE v.section_id=s.id) AS version_no
               FROM bid_sections s
               JOIN bid_versions b ON b.id=s.bid_version_id
               WHERE s.id=?''',
            (section_id,),
        ).fetchone()
        if not row:
            raise NotFoundError('章节不存在')
        check_access(conn, row['project_id'], user, write=False)
        section = dict(row)
        version = int(section.pop('version_no') or 0)
        return section, version


def update_section(
    section_id: str,
    user: Principal,
    *,
    body_markdown: str,
    title: str | None = None,
    change_source: str = 'manual',
    job_id: str | None = None,
    restored_from_version_id: str | None = None,
    expected_version: int | None = None,
    protect_human_finalized: bool = False,
    allowed_human_finalized_ids: tuple[str, ...] = (),
    allowed_human_finalized_snapshots: tuple[dict, ...] = (),
    planned_response_snapshots: tuple[dict, ...] | None = None,
    lease_token: str | None = None,
) -> tuple[dict, dict]:
    if change_source not in CHANGE_SOURCES:
        raise ValueError(f'非法章节变更来源：{change_source}')
    if lease_token is not None and not job_id:
        raise ValueError('校验任务租约需要提供 job_id')
    timestamp = now()
    binding = {
        'approvals_revoked': 0,
        'check_reopened': False,
        'section_version_id': None,
        'version': None,
    }
    with transaction(immediate=True) as conn:
        section = _load_section(conn, section_id, user, write=True)
        if lease_token is not None:
            _require_active_lease(conn, job_id, lease_token)
        if expected_version is not None and _section_version_number(conn, section_id) != int(expected_version):
            raise SectionVersionConflict('章节在生成期间已被修改，已放弃自动写入')
        if protect_human_finalized:
            conflict_reason = _section_human_finalized_conflict_reason(
                conn,
                section_id,
                allowed_ids=allowed_human_finalized_ids,
                allowed_snapshots=allowed_human_finalized_snapshots,
                planned_response_snapshots=planned_response_snapshots,
            )
            if conflict_reason:
                raise SectionHumanFinalizedConflict(
                    '章节关联的人工响应或豁免状态已变化，已放弃自动写入',
                    reason=conflict_reason,
                )
        new_title = title if title is not None else section['title']
        if not str(new_title or '').strip():
            raise ValueError('章节标题不能为空')
        new_body = body_markdown or ''
        new_title = str(new_title).strip()
        body_changed = new_body != (section.get('body_markdown') or '')
        title_changed = new_title != (section.get('title') or '')
        if body_changed or title_changed:
            conn.execute(
                '''UPDATE bid_sections
                   SET body_markdown=?, title=?, updated_at=?, updated_by=?
                   WHERE id=?''',
                (new_body, new_title, timestamp, user.id, section_id),
            )
            version = int(conn.execute(
                'SELECT COALESCE(MAX(version),0)+1 FROM bid_section_versions WHERE section_id=?',
                (section_id,),
            ).fetchone()[0])
            version_id = new_id('ssv')
            conn.execute(
                '''INSERT INTO bid_section_versions(
                    id,section_id,bid_version_id,version,title,body_markdown,change_source,
                    job_id,restored_from_version_id,created_by,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    version_id,
                    section_id,
                    section['bid_version_id'],
                    version,
                    new_title,
                    new_body,
                    change_source,
                    job_id,
                    restored_from_version_id,
                    user.id,
                    timestamp,
                ),
            )
            binding['section_version_id'] = version_id
            binding['version'] = version
            reason = reviews.BODY_CHANGE_NOTE if body_changed else reviews.TITLE_CHANGE_NOTE
            revoked = reviews.revoke_approved_runs_for_bid(
                conn,
                project_id=section['project_id'],
                bid_version_id=section['bid_version_id'],
                actor=user,
                section_id=section_id,
                reason=reason,
            )
            binding['approvals_revoked'] = len(revoked)
            # Reopen the check gate even when there was no approved run left to
            # revoke (e.g. a skipped gate or previously pending review): editing
            # section text invalidates a green check light either way.
            binding['check_reopened'] = reviews.reopen_check_stage(
                conn,
                project_id=section['project_id'],
                actor=user,
                notes=reason,
            )
    return get_section(section_id, user), binding


def list_section_versions(section_id: str, user: Principal) -> list[dict]:
    with transaction() as conn:
        _load_section(conn, section_id, user, write=False)
        rows = conn.execute(
            '''SELECT v.id,v.section_id,v.bid_version_id,v.version,v.title,
                      SUBSTR(v.body_markdown,1,240) AS preview,
                      LENGTH(v.body_markdown) AS body_chars,
                      v.change_source,v.job_id,v.restored_from_version_id,
                      v.created_by,v.created_at,
                      CASE WHEN v.title=s.title AND v.body_markdown=s.body_markdown
                           THEN 1 ELSE 0 END AS is_current
               FROM bid_section_versions v
               JOIN bid_sections s ON s.id=v.section_id
               WHERE v.section_id=? ORDER BY v.version DESC''',
            (section_id,),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item['is_current'] = bool(item['is_current'])
            item['preview'] = ' '.join(str(item.get('preview') or '').split())[:160]
            result.append(item)
        return result


def get_section_version(version_id: str, user: Principal) -> dict:
    with transaction() as conn:
        row = conn.execute(
            '''SELECT v.id,v.section_id,v.bid_version_id,v.version,v.title,v.body_markdown,
                      v.change_source,v.job_id,v.restored_from_version_id,
                      v.created_by,v.created_at,
                      b.project_id,s.title AS current_title,
                      s.body_markdown AS current_body_markdown
               FROM bid_section_versions v
               JOIN bid_sections s ON s.id=v.section_id
               JOIN bid_versions b ON b.id=s.bid_version_id
               WHERE v.id=?''',
            (version_id,),
        ).fetchone()
        if not row:
            raise NotFoundError('章节版本不存在')
        check_access(conn, row['project_id'], user)
        item = dict(row)
        item['is_current'] = (
            item.pop('current_title') == item['title']
            and item.pop('current_body_markdown') == item['body_markdown']
        )
        item.pop('project_id', None)
        return item


def latest_section_version_number(section_id: str, user: Principal) -> int:
    with transaction() as conn:
        _load_section(conn, section_id, user, write=False)
        row = conn.execute(
            'SELECT COALESCE(MAX(version),0) FROM bid_section_versions WHERE section_id=?',
            (section_id,),
        ).fetchone()
        return int(row[0])


def _load_section(
    conn,
    section_id: str,
    user: Principal,
    *,
    write: bool,
) -> dict:
    row = conn.execute(
        '''SELECT s.id,s.bid_version_id,s.section_key,s.title,s.level,s.sort_order,
                  s.body_markdown,s.updated_at,s.updated_by,b.project_id,b.title AS bid_title
           FROM bid_sections s
           JOIN bid_versions b ON b.id=s.bid_version_id
           WHERE s.id=?''',
        (section_id,),
    ).fetchone()
    if not row:
        raise NotFoundError('章节不存在')
    check_access(conn, row['project_id'], user, write=write)
    return dict(row)


def _require_active_lease(conn, job_id: str, lease_token: str) -> None:
    """Fence a generated write: the job must still be running under this exact lease."""
    row = conn.execute(
        'SELECT status,lease_token,lease_expires_at FROM jobs WHERE id=?',
        (job_id,),
    ).fetchone()
    if (
        not row
        or row['status'] != 'running'
        or row['lease_token'] != lease_token
        or row['lease_expires_at'] is None
        or float(row['lease_expires_at']) <= time.time()
    ):
        raise SectionLeaseLostConflict('任务已取消、租约已过期或已被重新认领，已放弃自动写入')


def _section_version_number(conn, section_id: str) -> int:
    row = conn.execute(
        'SELECT COALESCE(MAX(version),0) FROM bid_section_versions WHERE section_id=?',
        (section_id,),
    ).fetchone()
    return int(row[0] or 0)


def _response_snapshot_map(items) -> dict[str, tuple[str, str]]:
    mapping: dict[str, tuple[str, str]] = {}
    for item in items or ():
        if isinstance(item, dict) and item.get('id'):
            mapping[str(item['id'])] = (
                str(item.get('response_status') or ''),
                str(item.get('updated_at') or ''),
            )
    return mapping


def response_snapshot_conflict_reason(planned, current) -> str | None:
    """Explain why a planned complete response snapshot no longer matches."""
    planned_map = _response_snapshot_map(planned)
    current_map = _response_snapshot_map(current)
    if any(
        row_id in current_map and current_map[row_id] != revision
        for row_id, revision in planned_map.items()
    ):
        return 'response_changed'
    if any(row_id not in current_map for row_id in planned_map):
        return 'response_unlinked'
    new_rows = [revision for row_id, revision in current_map.items() if row_id not in planned_map]
    if any(status in HUMAN_FINALIZED_RESPONSE_STATUSES for status, _ in new_rows):
        return 'human_finalized'
    if new_rows:
        return 'response_added'
    return None


def _section_human_finalized_conflict_reason(
    conn,
    section_id: str,
    *,
    allowed_ids: tuple[str, ...] = (),
    allowed_snapshots: tuple[dict, ...] = (),
    planned_response_snapshots: tuple[dict, ...] | None = None,
) -> str | None:
    if planned_response_snapshots is not None:
        rows = conn.execute(
            '''SELECT id,response_status,updated_at FROM requirement_responses
               WHERE section_id=?''',
            (section_id,),
        ).fetchall()
        current = [
            {
                'id': str(row['id']),
                'response_status': str(row['response_status'] or ''),
                'updated_at': str(row['updated_at'] or ''),
            }
            for row in rows
        ]
        planned = [
            {
                'id': str(item.get('id')),
                'response_status': str(item.get('response_status') or ''),
                'updated_at': str(item.get('updated_at') or ''),
            }
            for item in planned_response_snapshots
            if isinstance(item, dict) and item.get('id')
        ]
        return response_snapshot_conflict_reason(planned, current)
    marks = ','.join('?' for _ in HUMAN_FINALIZED_RESPONSE_STATUSES)
    rows = conn.execute(
        f'''SELECT id,response_status,updated_at FROM requirement_responses
            WHERE section_id=? AND response_status IN ({marks})''',
        (section_id, *HUMAN_FINALIZED_RESPONSE_STATUSES),
    ).fetchall()
    if not rows:
        return None
    allowed_id_set = {str(item) for item in (allowed_ids or ()) if item}
    snapshot_map = {
        str(item.get('id')): (
            str(item.get('response_status') or ''),
            str(item.get('updated_at') or ''),
        )
        for item in (allowed_snapshots or ())
        if isinstance(item, dict) and item.get('id')
    }
    for row in rows:
        row_id = str(row['id'])
        revision = (
            str(row['response_status'] or ''),
            str(row['updated_at'] or ''),
        )
        if row_id in snapshot_map:
            if snapshot_map[row_id] == revision:
                continue
            return 'response_changed'
        if row_id in allowed_id_set:
            continue
        return 'human_finalized'
    return None


def _content_stats(sections: list[dict]) -> dict:
    total = len(sections)
    filled = sum(1 for item in sections if str(item.get('body_markdown') or '').strip())
    return {'total': total, 'filled': filled, 'empty': total - filled}
