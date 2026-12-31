"""Persist and seed editable bid section bodies within a bid version."""
from __future__ import annotations

from bid_agent.core.identity import Principal
from bid_agent.core.body_validity import has_substantive_content
from bid_agent.repositories import audit, bids, stages
from bid_agent.repositories.platform import NotFoundError


def save_section(
    section_id: str,
    user: Principal,
    *,
    body_markdown: str,
    title: str | None = None,
    mark_generate_gate: bool = False,
    change_source: str = 'manual',
    job_id: str | None = None,
    restored_from_version_id: str | None = None,
    expected_version: int | None = None,
    protect_human_finalized: bool = False,
    allowed_human_finalized_ids: tuple[str, ...] = (),
    allowed_human_finalized_snapshots: tuple[dict, ...] = (),
    planned_response_snapshots: tuple[dict, ...] | None = None,
    lease_token: str | None = None,
) -> dict:
    section, binding = bids.update_section(
        section_id,
        user,
        body_markdown=body_markdown,
        title=title,
        change_source=change_source,
        job_id=job_id,
        restored_from_version_id=restored_from_version_id,
        expected_version=expected_version,
        protect_human_finalized=protect_human_finalized,
        allowed_human_finalized_ids=allowed_human_finalized_ids,
        allowed_human_finalized_snapshots=allowed_human_finalized_snapshots,
        planned_response_snapshots=planned_response_snapshots,
        lease_token=lease_token,
    )
    if mark_generate_gate:
        body_text = str(body_markdown or '')
        # Saving any non-empty string (even a placeholder skeleton) must not
        # turn the generation stage green. Only substantive text without
        # unresolved 【待补充】 placeholders qualifies.
        gate_ready = has_substantive_content(body_text) and '【待补充】' not in body_text
        stages.mark_stage(
            section['project_id'],
            'generate',
            user,
            status='passed' if gate_ready else 'pending',
            notes=(
                '章节正文已保存并通过完整性校验'
                if gate_ready else '章节仍含【待补充】占位或实质内容不足，生成闸门保持未通过'
            ),
        )
    bid = bids.get_bid_version(section['bid_version_id'], user)
    return {
        'section': section,
        'bid_version_id': section['bid_version_id'],
        'content_stats': bid.get('content_stats') or {},
        'approvals_revoked': binding['approvals_revoked'],
        'check_reopened': binding['check_reopened'],
        'section_version_id': binding['section_version_id'],
        'version': binding['version'],
    }


def restore_version(section_id: str, version_id: str, user: Principal) -> dict:
    version = bids.get_section_version(version_id, user)
    if version['section_id'] != section_id:
        raise NotFoundError('章节版本不属于当前章节')
    saved = save_section(
        section_id,
        user,
        body_markdown=version['body_markdown'],
        title=version['title'],
        mark_generate_gate=False,
        change_source='restore',
        restored_from_version_id=version_id,
    )
    saved['restored_from_version_id'] = version_id
    saved['restored'] = saved.get('section_version_id') is not None
    audit.record(
        actor=user,
        action='section.version_restored',
        object_type='bid_section',
        object_id=section_id,
        summary=f'恢复章节到历史版本 v{version["version"]}',
        project_id=saved['section']['project_id'],
        detail={
            'section_id': section_id,
            'restored_from_version_id': version_id,
            'restored_from_version': version['version'],
            'new_version': saved.get('version'),
            'changed': saved['restored'],
        },
    )
    return saved


def seed_placeholder(section_id: str, user: Principal, *, overwrite: bool = False) -> dict:
    current = bids.get_section(section_id, user)
    existing = str(current.get('body_markdown') or '').strip()
    if existing and not overwrite:
        raise ValueError('章节已有正文；如需覆盖请传 overwrite=true')
    title = current.get('title') or '本章'
    body = (
        f'## {title}\n\n'
        '【待补充】请在此填写本章响应要点、证据引用与企业材料对应说明。\n'
        '缺少企业侧事实时保留【待补充】，不要编造证书编号、金额或人员姓名。\n'
    )
    return save_section(
        section_id,
        user,
        body_markdown=body,
        mark_generate_gate=False,
        change_source='seed_placeholder',
    )
