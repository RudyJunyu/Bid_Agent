#!/usr/bin/env python3
"""三样例验收汇总、三阶段质量溯源与一致性校验工具（仓库正式版本）。

设计原则（针对复核报告 P0-2 / P0-3 / P1-2 / P2-2）：

1. **不冒充人工复核**：无人值守脚本默认不调用 ``/review-findings/{id}/decide`` 接受风险。
   只有调用方显式传入 ``--simulate-risk-decisions`` 才允许生成模拟决策，备注固定写明
   「自动化脚本模拟操作（非人工复核）」，且 ``human_review_completed`` 与
   ``business_acceptance_passed`` 恒为 ``False``。
2. **不混用跨轮次字段**：当前结果区的每一个派生字段（``star_total``、``star_responded_valid``、
   ``star_pending_titles``、open_high、审批、闸门、导出）都绑定同一个快照身份
   （``pipeline_run_id`` / ``bid_version_id`` / ``compliance_run_id`` / ``content_hash`` / ``snapshot_id``）。
   ``build_acceptance_summary`` 在写出前强制运行 ``validate_summary_consistency``，不一致直接抛错，
   并且使用临时文件 + ``os.replace`` 原子写入。历史轮次原始流水只允许放进 ``history`` 列表留痕。
3. **三阶段质量独立**：
   - ``ai_original``：AI 原始成稿完成、尚未做任何脚本正文补写/风险决策时的质量；
   - ``script_adjusted``：脚本补正后的质量（默认不执行正文补正，``performed=False, metrics=None``）；
   - ``human_reviewed``：真实业务/技术负责人在产品中复核后的质量。无人值守运行恒为
     ``performed=False, metrics=None``；只有真实复核人在人工操作后通过
     ``--capture-human-snapshot`` 显式提供复核人姓名与书面声明才能生成 ``performed=True``。
4. **只读复算**：``--from-run-dir`` 不修改原验收目录与原数据库（SQLite ``mode=ro``），
   不调用任何 LLM，重算当前快照与结构化评分指标并生成新的规范化汇总文件。
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / 'backend') not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / 'backend'))
if str(REPO_ROOT / 'scripts') not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / 'scripts'))

SUMMARY_SCHEMA_VERSION = 'acceptance-summary/v9'
SIMULATED_DECISION_NOTE_TAG = '【自动化脚本模拟风险接受，非人工复核】'
STAGE_ACTOR_KIND = {
    'ai_original': 'ai_model',
    'script_adjusted': 'script',
    'human_reviewed': 'human_user',
}
DEFAULT_SLUGS = ('01-anyang-service', '02-anhui-goods', '03-customs-docx')


def now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat()


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.{uuid.uuid4().hex[:8]}.tmp')
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, path)


def load_quality_metrics_module():
    import eval_quality_metrics as eqm  # noqa: PLC0415

    return eqm


# ---------------------------------------------------------------------------
# 纯函数：阶段质量条目、风险决策计划、正式状态计算、汇总构建与一致性校验
# ---------------------------------------------------------------------------

def make_quality_stage(
    stage: str,
    *,
    performed: bool,
    actor_kind: str,
    metrics: dict[str, Any] | None = None,
    provenance: dict[str, Any] | None = None,
    reason: str = '',
) -> dict[str, Any]:
    """Build one stage-quality entry with strict actor/provenance invariants."""
    if stage not in STAGE_ACTOR_KIND:
        raise ValueError(f'未知质量阶段: {stage}')
    expected_actor = STAGE_ACTOR_KIND[stage]
    if actor_kind != expected_actor:
        raise ValueError(f'质量阶段 {stage} 的主体必须是 {expected_actor}，不能填 {actor_kind}（禁止冒充人工/AI）')
    provenance = dict(provenance or {})
    if performed and metrics is None:
        raise ValueError(f'质量阶段 {stage} 标记 performed=True 时必须附带 metrics')
    if not performed and metrics is not None:
        raise ValueError(f'质量阶段 {stage} 未执行（performed=False）时不得携带 metrics，防止残留旧轮次数字')
    if stage == 'human_reviewed' and performed:
        for field in ('reviewer', 'attestation', 'reviewed_at'):
            if not str(provenance.get(field) or '').strip():
                raise ValueError(f'human_reviewed 标记已执行时必须提供人工复核凭据字段 {field}')
        provenance.setdefault('recorded_by', 'human_attestation_cli')
    return {
        'stage': stage,
        'performed': bool(performed),
        'actor_kind': actor_kind,
        'metrics': metrics,
        'provenance': provenance,
        'reason': reason or ('' if performed else '本阶段未执行'),
    }


def build_unattended_quality_stages(
    *,
    ai_original_metrics: dict[str, Any] | None,
    ai_original_provenance: dict[str, Any] | None = None,
    script_adjusted_metrics: dict[str, Any] | None = None,
    script_adjusted_provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Three independent quality stages for an unattended pipeline run."""
    ai_performed = ai_original_metrics is not None
    script_performed = script_adjusted_metrics is not None
    return {
        'ai_original': make_quality_stage(
            'ai_original',
            performed=ai_performed,
            actor_kind='ai_model',
            metrics=ai_original_metrics,
            provenance=ai_original_provenance,
            reason='' if ai_performed else '未采集到 AI 原始成稿指标',
        ),
        'script_adjusted': make_quality_stage(
            'script_adjusted',
            performed=script_performed,
            actor_kind='script',
            metrics=script_adjusted_metrics,
            provenance=script_adjusted_provenance,
            reason='' if script_performed else '默认关闭脚本正文补正，未执行脚本补正阶段',
        ),
        'human_reviewed': make_quality_stage(
            'human_reviewed',
            performed=False,
            actor_kind='human_user',
            metrics=None,
            provenance={},
            reason='无人值守脚本未执行真实业务负责人人工复核；如需人工阶段数据，须由真实用户在界面操作后运行 --capture-human-snapshot 采集',
        ),
    }


def plan_risk_decisions(
    open_high_findings: list[dict[str, Any]],
    *,
    allow_simulated: bool = False,
) -> dict[str, Any]:
    """Decide which risk ``/decide`` payloads a script is permitted to submit.

    Default (``allow_simulated=False``) submits nothing.  Simulated mode is clearly
    tagged as script simulation in ``notes`` and is counted separately from real human
    decisions.
    """
    open_high = list(open_high_findings or [])
    if not allow_simulated:
        return {
            'simulation_enabled': False,
            'will_call_decide_api': False,
            'decision_payloads': [],
            'planned_simulated_count': 0,
            'left_open_count': len(open_high),
            'policy': '默认不接受任何高风险发现；残余 open_high 原样留给审批门禁阻断或交由真实人工处理',
        }
    payloads = []
    for finding in open_high:
        fid = finding.get('id')
        if not fid:
            continue
        notes = (
            f"{SIMULATED_DECISION_NOTE_TAG}check={finding.get('check_name')} "
            f"severity={finding.get('severity')} title={str(finding.get('title') or '')[:60]}。"
            '此 accepted 决策由自动化脚本按开关批量模拟生成，非业务负责人人工判断，不计入真实人工复核完成。'
        )
        payloads.append({
            'finding_id': fid,
            'decision_status': 'accepted',
            'notes': notes,
        })
    return {
        'simulation_enabled': True,
        'will_call_decide_api': bool(payloads),
        'decision_payloads': payloads,
        'planned_simulated_count': len(payloads),
        'left_open_count': 0,
        'policy': '显式开启的脚本模拟风险接受（仅用于测试审批链路面通能力），不计入人工复核验收结论',
    }


def build_formal_status(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute formal status fields from ONE list of active response rows."""
    from bid_agent.core.waivers import is_star_requirement, item_view_from_row
    from bid_agent.services.score_coverage import is_structured_scoring_item

    active_rows = [row for row in (rows or []) if not row.get('is_orphan')]
    star_items: list[dict[str, Any]] = []
    non_star_material_gap_items: list[str] = []
    scoring_material_gap_titles: list[str] = []
    pending_placeholder_titles: list[str] = []
    status_counts: Counter[str] = Counter()

    for row in active_rows:
        status = str(row.get('response_status') or 'uncovered')
        status_counts[status] += 1
        title = str(row.get('requirement_title') or row.get('title') or '')
        problem = row.get('formal_body_problem')
        if problem == 'pending_placeholder' and row.get('requirement_category') != 'scoring':
            pending_placeholder_titles.append(title)
        item_view = item_view_from_row(row)
        is_star = is_star_requirement(item_view)
        is_scoring = item_view.get('category') == 'scoring'
        if is_star:
            is_valid = status == 'responded' and not problem
            star_items.append({
                'requirement_item_id': row.get('requirement_item_id'),
                'title': title,
                'response_status': status,
                'formal_body_problem': problem,
                'is_valid': is_valid,
            })
        gaps = row.get('authoritative_material_gaps')
        if gaps is None:
            gaps = row.get('missing_materials') or []
        if is_scoring and is_structured_scoring_item(row):
            if gaps:
                scoring_material_gap_titles.append(title)
        elif not is_star and not is_scoring:
            if gaps and row.get('response_status') != 'rejected':
                non_star_material_gap_items.append(title)

    valid_count = sum(1 for item in star_items if item['is_valid'])
    pending_titles = [item['title'] for item in star_items if not item['is_valid']]
    problem_counts = Counter(
        str(item['formal_body_problem'])
        for item in star_items
        if item['response_status'] == 'responded' and item['formal_body_problem']
    )
    unmatched_proof_titles: list[str] = []
    from bid_agent.core.waivers import is_star_requirement, item_view_from_row
    for row in active_rows:
        view_cat = str(row.get('requirement_category') or row.get('category') or '')
        if is_star_requirement(item_view_from_row(row)) or view_cat == 'scoring':
            continue
        explicit_gaps = row.get('unmatched_proof_materials')
        if explicit_gaps is None:
            explicit_gaps = row.get('authoritative_material_gaps') or []
        if explicit_gaps and row.get('response_status') != 'rejected':
            unmatched_proof_titles.append(str(row.get('requirement_title') or row.get('title') or ''))

    return {
        'star_total': len(star_items),
        'star_responded_valid': valid_count,
        'star_pending_titles': pending_titles,
        'star_problem_counts_on_responded': dict(problem_counts),
        'star_items': star_items,
        'non_star_material_gap_row_count': len(non_star_material_gap_items),
        'non_star_material_gap_titles_sample': non_star_material_gap_items[:20],
        'unmatched_proof_material_gap_row_count': len(unmatched_proof_titles),
        'unmatched_proof_material_gap_titles_sample': unmatched_proof_titles[:20],
        'scoring_material_gap_row_count': len(scoring_material_gap_titles),
        'non_scoring_placeholder_problem_rows': len(pending_placeholder_titles),
        'response_status_counts': dict(status_counts),
    }


_FORMAL_CORE_KEYS = (
    'star_total',
    'star_responded_valid',
    'star_pending_titles',
    'star_problem_counts_on_responded',
    'star_items',
    'non_star_material_gap_row_count',
    'non_star_material_gap_titles_sample',
    'unmatched_proof_material_gap_row_count',
    'unmatched_proof_material_gap_titles_sample',
    'scoring_material_gap_row_count',
    'non_scoring_placeholder_problem_rows',
    'response_status_counts',
)


def _formal_core(formal_status: Any) -> dict[str, Any]:
    fs = formal_status if isinstance(formal_status, dict) else {}
    return {key: fs.get(key) for key in _FORMAL_CORE_KEYS}


def _stage_validation_errors(stage_key: str, entry: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    expected_actor = STAGE_ACTOR_KIND.get(stage_key)
    if not isinstance(entry, dict):
        return [f'{stage_key} 不是对象']
    if entry.get('actor_kind') != expected_actor:
        errors.append(f'{stage_key}.actor_kind={entry.get("actor_kind")!r}，期望 {expected_actor!r}（禁止跨主体冒充）')
    performed = entry.get('performed')
    if performed and entry.get('metrics') is None:
        errors.append(f'{stage_key}.performed=true 但 metrics 为空')
    if not performed and entry.get('metrics') is not None:
        errors.append(f'{stage_key}.performed=false 但残留了 metrics 数字')
    if stage_key == 'human_reviewed' and performed:
        prov = entry.get('provenance') or {}
        if not isinstance(prov, dict):
            return ['human_reviewed.provenance 不是对象']
        for field in ('reviewer', 'attestation', 'reviewed_at'):
            if not str(prov.get(field) or '').strip():
                errors.append(f'human_reviewed 已标记执行但缺少凭据 {field}')
    return errors


def _parse_iso_datetime(text: str) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None


def _pipeline_facts(sample: dict[str, Any]) -> dict[str, Any]:
    """Single source of truth for pipeline_zero_force_passed (used by build & validate)."""
    bid_id = sample.get('bid_version_id')
    content_hash = sample.get('content_hash')
    compliance_run_id = sample.get('compliance_run_id')
    approval = sample.get('approval') if isinstance(sample.get('approval'), dict) else {}
    check_gate = sample.get('check_gate') if isinstance(sample.get('check_gate'), dict) else {}
    formal_exports = sample.get('formal_exports') if isinstance(sample.get('formal_exports'), dict) else {}
    full_export = formal_exports.get('full') if isinstance(formal_exports.get('full'), dict) else {}
    audit = sample.get('zero_force_audit') if isinstance(sample.get('zero_force_audit'), dict) else {}
    sim = sample.get('simulation') if isinstance(sample.get('simulation'), dict) else {}
    sim_count = int(sim.get('simulated_risk_decision_count') or 0)
    script_edits = int(sim.get('script_body_edit_count') or 0)
    approval_latest = (
        sample.get('approval_latest_in_db') if isinstance(sample.get('approval_latest_in_db'), dict) else {}
    )

    approve_attempt_ok = (
        bool(approval.get('attempted'))
        and approval.get('http_status') == 200
        and approval.get('approval_status') == 'approved'
    )
    no_force_approval = not bool(approval.get('force'))
    approval_bound_to_sample = (
        (not approval.get('bid_version_id') or approval.get('bid_version_id') == bid_id)
        and (not approval.get('compliance_run_id') or approval.get('compliance_run_id') == compliance_run_id)
        and (not approval.get('content_hash') or approval.get('content_hash') == content_hash)
    )
    latest_approval_current = (
        approval_latest.get('approval_status') == 'approved'
        and bool(approval_latest.get('content_hash'))
        and approval_latest.get('content_hash') == content_hash
    )
    check_ok = (
        check_gate.get('http_status') == 200
        and not bool(check_gate.get('force_skip_high_risk'))
        and (not check_gate.get('bid_version_id') or check_gate.get('bid_version_id') == bid_id)
        and (not check_gate.get('content_hash') or check_gate.get('content_hash') == content_hash)
    )
    export_ok = (
        full_export.get('job_status') == 'succeeded'
        and str(full_export.get('export_mode') or 'formal') == 'formal'
        and not bool(full_export.get('force_skip_gate'))
        and bool(full_export.get('bid_version_id'))
        and full_export.get('bid_version_id') == bid_id
        and (not full_export.get('content_hash') or full_export.get('content_hash') == content_hash)
    )
    audit_ok = bool(audit.get('verified'))
    passed = bool(
        approve_attempt_ok
        and no_force_approval
        and approval_bound_to_sample
        and latest_approval_current
        and check_ok
        and export_ok
        and audit_ok
        and sim_count == 0
        and script_edits == 0
    )
    return {
        'passed': passed,
        'no_force_used': bool(
            no_force_approval and not check_gate.get('force_skip_high_risk') and not full_export.get('force_skip_gate')
        ),
        'api_flow_completed_normally': bool(approve_attempt_ok and check_ok and export_ok),
        'all_high_risks_genuinely_resolved': bool(
            audit_ok and sim_count == 0 and script_edits == 0 and latest_approval_current
        ),
    }


def _human_binding_errors(sample: dict, *, pipeline_ok: bool) -> list[str]:
    stage = sample['quality_stages']['human_reviewed']
    provenance = stage.get('provenance')
    metrics = stage.get('metrics')
    if not isinstance(provenance, dict) or not isinstance(metrics, dict):
        return ['human_reviewed 缺少有效的 provenance 或 metrics']
    errors = []
    for key in ('project_id', 'bid_version_id', 'compliance_run_id', 'content_hash', 'snapshot_id'):
        value = sample.get(key)
        if not isinstance(value, str) or not value.strip() or provenance.get(key) != value:
            errors.append(f'human_reviewed.{key} 缺失或与最终快照不一致')
    count = metrics.get('open_high_count')
    review = sample.get('final_review') or {}
    if type(count) is not int or count < 0 or count != review.get('open_high_count'):
        errors.append('human_reviewed.open_high_count 缺失或与最终审查不一致')

    # Internal metrics cannot contradict the final snapshot's formal_status.
    m_fs = metrics.get('formal_status')
    if not isinstance(m_fs, dict) or not all(key in m_fs for key in _FORMAL_CORE_KEYS):
        errors.append('human_reviewed.metrics.formal_status 缺失或缺少核心指标字段（不能省略指标逃避一致性核验）')
    elif _formal_core(m_fs) != _formal_core(sample.get('formal_status')):
        errors.append('human_reviewed.metrics.formal_status 核心指标与最终快照 formal_status 自相矛盾')

    # Human review must happen on or after the final snapshot was captured, at a valid ISO time.
    reviewed_raw = str(provenance.get('reviewed_at') or '').strip()
    reviewed_dt = _parse_iso_datetime(reviewed_raw)
    if reviewed_dt is None:
        errors.append(f'human_reviewed.reviewed_at 不是合法 ISO-8601 时间: {reviewed_raw!r}')
    else:
        captured_dt = _parse_iso_datetime(str(sample.get('captured_at') or ''))
        if captured_dt is not None:
            if reviewed_dt.tzinfo is None and captured_dt.tzinfo is not None:
                reviewed_dt_cmp = reviewed_dt.replace(tzinfo=timezone.utc)
            elif reviewed_dt.tzinfo is not None and captured_dt.tzinfo is None:
                reviewed_dt_cmp = reviewed_dt.astimezone(timezone.utc)
            else:
                reviewed_dt_cmp = reviewed_dt
            captured_dt_cmp = captured_dt if captured_dt.tzinfo is not None else captured_dt.replace(tzinfo=timezone.utc)
            if reviewed_dt_cmp + timedelta(seconds=5) < captured_dt_cmp:
                errors.append(
                    f'human_reviewed.reviewed_at({reviewed_raw}) 早于最终快照 captured_at({sample.get("captured_at")})，'
                    '人工复核发生在最终状态形成之前'
                )

    if pipeline_ok:
        if count != 0:
            errors.append('human_reviewed 仍有未关闭高风险，不能通过业务验收')
        if metrics.get('approval_status_in_db') != 'approved' or (
            metrics.get('approved_content_hash') != sample.get('content_hash')
        ):
            errors.append('human_reviewed 未绑定当前内容的有效审批')
        if (sample.get('formal_status') or {}).get('star_pending_titles'):
            errors.append('human_reviewed 仍有未闭环的星标要求')
    return errors


def validate_summary_consistency(summary: dict[str, Any]) -> list[str]:
    """Validate that all current-summary fields come from one coherent snapshot.

    Returns a list of human-readable error strings (empty means consistent).
    """
    errors: list[str] = []
    if not isinstance(summary, dict):
        return ['汇总根节点不是 JSON 对象']
    if summary.get('schema_version') != SUMMARY_SCHEMA_VERSION:
        errors.append(
            f'schema_version={summary.get("schema_version")!r} 不是 {SUMMARY_SCHEMA_VERSION!r}'
            '（缺少单快照绑定格式，疑似旧版混轮次汇总）'
        )
        legacy_trace = summary.get('condensed_chain_trace')
        if isinstance(legacy_trace, dict):
            for slug, entry in legacy_trace.items():
                if not isinstance(entry, dict):
                    continue
                sb = entry.get('star_before_approve') or {}
                pending_list = sb.get('star_pending_titles') or []
                problem_pending = [
                    p for p in pending_list
                    if isinstance(p, dict) and p.get('formal_body_problem')
                ]
                approve_ok = (entry.get('approve_zero_force') or {}).get('http_status') == 200
                if approve_ok and problem_pending:
                    first = problem_pending[0]
                    errors.append(
                        f'{slug} 跨轮次字段混用矛盾：star_before_approve 记录 {sb.get("star_responded_valid")}/{sb.get("star_total")}，'
                        f'且 ★项「{str(first.get("title"))[:30]}」response_status={first.get("response_status")} 却带 '
                        f'formal_body_problem={first.get("formal_body_problem")}（按非 force 硬门禁不可能批准）；'
                        f'同一汇总却写 approve_zero_force HTTP 200，两字段未绑定同一 content_hash/compliance_run_id'
                    )
                if sb and ('snapshot_id' not in sb) and ('content_hash' not in entry):
                    errors.append(
                        f'{slug} 的 star_before_approve / final_run_open_high_before_decisions / approve_zero_force / exports '
                        '未绑定统一 snapshot_id 与 content_hash，无法排除跨轮次残留'
                    )
    pipeline_run_id = str(summary.get('pipeline_run_id') or '').strip()
    if not pipeline_run_id:
        errors.append('汇总缺少 pipeline_run_id')

    samples = summary.get('samples')
    if not isinstance(samples, list) or not samples:
        errors.append('samples 必须为非空列表')
        return errors

    for idx, sample in enumerate(samples):
        prefix = f'samples[{idx}]({sample.get("slug", "?") if isinstance(sample, dict) else "?"})'
        if not isinstance(sample, dict):
            errors.append(f'{prefix} 不是对象')
            continue
        for legacy_key in ('formal_status_before_approve', 'star_before_approve'):
            if legacy_key in sample:
                errors.append(f'{prefix} 顶层存在未绑定快照身份的遗留字段 {legacy_key}（应放入 history 或不使用）')
        if sample.get('pipeline_run_id') != pipeline_run_id:
            errors.append(f'{prefix} pipeline_run_id 与汇总不一致')

        bid_version_id = sample.get('bid_version_id')
        snapshot_id = sample.get('snapshot_id')
        content_hash = sample.get('content_hash')
        compliance_run_id = sample.get('compliance_run_id')
        for field_name, value in (
            ('bid_version_id', bid_version_id),
            ('snapshot_id', snapshot_id),
            ('content_hash', content_hash),
        ):
            if not value:
                errors.append(f'{prefix} 缺少 {field_name}')

        formal_status = sample.get('formal_status') or {}
        if formal_status.get('bid_version_id') != bid_version_id:
            errors.append(f'{prefix} formal_status.bid_version_id 与 sample.bid_version_id 不一致')
        if formal_status.get('snapshot_id') != snapshot_id:
            errors.append(f'{prefix} formal_status.snapshot_id 与 sample.snapshot_id 不一致')
        if formal_status.get('content_hash') != content_hash:
            errors.append(f'{prefix} formal_status.content_hash 与 sample.content_hash 不一致（非同一快照）')
        if formal_status.get('captured_at') is not None and sample.get('captured_at') is not None:
            if formal_status.get('captured_at') != sample.get('captured_at'):
                errors.append(f'{prefix} formal_status.captured_at 与 sample.captured_at 不一致（混入其他时点快照）')

        star_items = formal_status.get('star_items')
        if not isinstance(star_items, list):
            errors.append(f'{prefix} formal_status.star_items 不是列表')
        else:
            expected_total = len(star_items)
            expected_valid = 0
            expected_pending: list[str] = []
            for item in star_items:
                actual_valid = (
                    item.get('response_status') == 'responded' and not item.get('formal_body_problem')
                )
                if item.get('is_valid') != actual_valid:
                    errors.append(
                        f'{prefix} ★项「{item.get("title")}」is_valid={item.get("is_valid")} '
                        f'与 response_status={item.get("response_status")}/formal_body_problem={item.get("formal_body_problem")} 矛盾'
                    )
                if actual_valid:
                    expected_valid += 1
                else:
                    expected_pending.append(str(item.get('title') or ''))
            if formal_status.get('star_total') != expected_total:
                errors.append(f'{prefix} star_total={formal_status.get("star_total")} != star_items 数 {expected_total}')
            if formal_status.get('star_responded_valid') != expected_valid:
                errors.append(
                    f'{prefix} star_responded_valid={formal_status.get("star_responded_valid")} != 按 star_items 重算值 {expected_valid}'
                )
            if list(formal_status.get('star_pending_titles') or []) != expected_pending:
                errors.append(f'{prefix} star_pending_titles 与 star_items 中的未闭环项不一致（存在跨轮次残留）')
        if not isinstance(formal_status.get('star_total'), int):
            pass

        final_review = sample.get('final_review') or {}
        if compliance_run_id and final_review.get('compliance_run_id') != compliance_run_id:
            errors.append(f'{prefix} final_review.compliance_run_id 与当前快照 compliance_run_id 不一致')
        if final_review.get('bid_version_id') and final_review.get('bid_version_id') != bid_version_id:
            errors.append(f'{prefix} final_review.bid_version_id 与 sample.bid_version_id 不一致')

        approval = sample.get('approval') or {}
        if approval.get('attempted') and compliance_run_id and approval.get('compliance_run_id') != compliance_run_id:
            errors.append(f'{prefix} approval.compliance_run_id 与最终审查 run 不一致（疑似沿用了上一轮审批结果）')
        if approval.get('bid_version_id') and approval.get('bid_version_id') != bid_version_id:
            errors.append(f'{prefix} approval.bid_version_id 与当前 bid_version_id 不一致')
        if approval.get('content_hash') and approval.get('content_hash') != content_hash:
            errors.append(f'{prefix} approval.content_hash 与当前 content_hash 不一致（审批属于旧正文）')
        check_gate = sample.get('check_gate') if isinstance(sample.get('check_gate'), dict) else {}
        if check_gate.get('bid_version_id') and check_gate.get('bid_version_id') != bid_version_id:
            errors.append(f'{prefix} check_gate.bid_version_id 与当前标书版本不一致')
        if check_gate.get('content_hash') and check_gate.get('content_hash') != content_hash:
            errors.append(f'{prefix} check_gate.content_hash 与当前 content_hash 不一致（check 属于旧正文）')
        if final_review.get('content_hash') and final_review.get('content_hash') != content_hash:
            errors.append(f'{prefix} final_review.content_hash 与当前 content_hash 不一致')
        if final_review.get('snapshot_id') and final_review.get('snapshot_id') != snapshot_id:
            errors.append(f'{prefix} final_review.snapshot_id 与当前 snapshot_id 不一致')

        for export_group in ('formal_exports', 'draft_exports'):
            exports = sample.get(export_group) or {}
            for tpl, exp in exports.items():
                exp_bid = exp.get('bid_version_id')
                if exp and exp_bid != bid_version_id:
                    errors.append(f'{prefix} {export_group}.{tpl}.bid_version_id 与当前标书版本不一致')
                exp_hash = exp.get('content_hash')
                if exp_hash and exp_hash != content_hash:
                    errors.append(
                        f'{prefix} {export_group}.{tpl}.content_hash 与当前 content_hash 不一致（非当前正文快照导出）'
                    )

        simulation = sample.get('simulation') or {}
        expected_pipeline_ok = _pipeline_facts(sample)['passed']
        if sample.get('pipeline_zero_force_passed') != expected_pipeline_ok:
            errors.append(
                f'{prefix} pipeline_zero_force_passed={sample.get("pipeline_zero_force_passed")} '
                f'与事实字段重算值 {expected_pipeline_ok} 不符（审批/库内最新审批哈希/check/正式导出/force 审计/模拟决策/脚本补写任一不符）'
            )
        if sample.get('pipeline_zero_force_passed') and check_gate.get('force_skip_high_risk'):
            errors.append(f'{prefix} check_gate.force_skip_high_risk=true 不得计入零 force 通过')
        if sample.get('pipeline_zero_force_passed'):
            approval_latest = sample.get('approval_latest_in_db') if isinstance(sample.get('approval_latest_in_db'), dict) else {}
            if approval_latest.get('approval_status') != 'approved' or approval_latest.get('content_hash') != content_hash:
                errors.append(f'{prefix} 库内最新审批状态或 content_hash 非当前已批准状态，不得宣称零 force 通过')

        stages = sample.get('quality_stages') or {}
        for stage_key in ('ai_original', 'script_adjusted', 'human_reviewed'):
            errors.extend(f'{prefix} {msg}' for msg in _stage_validation_errors(stage_key, stages.get(stage_key) or {}))

        expected_human_ok = bool((stages.get('human_reviewed') or {}).get('performed'))
        if expected_human_ok:
            errors.extend(f'{prefix} {msg}' for msg in _human_binding_errors(
                sample, pipeline_ok=expected_pipeline_ok,
            ))
        if sample.get('human_review_completed') != expected_human_ok:
            errors.append(f'{prefix} human_review_completed 与 quality_stages.human_reviewed.performed 不一致')
        expected_biz_ok = expected_pipeline_ok and expected_human_ok
        if sample.get('business_acceptance_passed') != expected_biz_ok:
            errors.append(
                f'{prefix} business_acceptance_passed 与 (pipeline_zero_force_passed and human_review_completed) 不一致'
            )

    summary_flags = summary.get('flags') or {}
    if 'human_review_completed' in summary_flags:
        expected_summary_human = all(bool(s.get('human_review_completed')) for s in samples)
        if summary_flags.get('human_review_completed') != expected_summary_human:
            errors.append('flags.human_review_completed 与各样本真实人工复核状态不一致')
    if 'business_acceptance_passed' in summary_flags:
        expected_summary_biz = all(bool(s.get('business_acceptance_passed')) for s in samples)
        if summary_flags.get('business_acceptance_passed') != expected_summary_biz:
            errors.append('flags.business_acceptance_passed 与各样本业务验收状态不一致')
    return errors


def build_acceptance_summary(
    *,
    pipeline_run_id: str,
    samples: list[dict[str, Any]],
    mode: str = 'full_pipeline',
    note: str = '',
    aggregate_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble a snapshot-bound summary and refuse to emit inconsistent data."""
    enriched: list[dict[str, Any]] = []
    for raw in samples:
        item = dict(raw)
        formal_status = dict(item.get('formal_status') or {})
        # Never overwrite an already-bound snapshot identity: if caller passed a stale
        # formal_status from an earlier round, keep its original binding so consistency
        # validation rejects the cross-round mix instead of relabelling stale numbers.
        formal_status.setdefault('bid_version_id', item.get('bid_version_id'))
        formal_status.setdefault('snapshot_id', item.get('snapshot_id'))
        formal_status.setdefault('content_hash', item.get('content_hash'))
        item['formal_status'] = formal_status

        simulation = item.get('simulation') or {}
        facts = _pipeline_facts(item)
        item['pipeline_zero_force_passed'] = facts['passed']
        stages = item.get('quality_stages') or {}
        item['human_review_completed'] = bool((stages.get('human_reviewed') or {}).get('performed'))
        item['business_acceptance_passed'] = bool(
            item['pipeline_zero_force_passed'] and item['human_review_completed']
        )
        if mode == 'readonly_reverification':
            item['review_distinction'] = {
                'no_force_used': None,
                'api_flow_completed_normally': None,
                'all_high_risks_genuinely_resolved': None,
                'real_human_review_completed': False,
                'note': '只读重算未新发起审批/导出；库内 open_high=0 可能源自旧脚本历史 accepted，无法据此确认高风险已真解决或未用 force',
            }
        elif not item['human_review_completed']:
            item['review_distinction'] = {
                'no_force_used': facts['no_force_used'],
                'api_flow_completed_normally': facts['api_flow_completed_normally'],
                'all_high_risks_genuinely_resolved': (
                    ((item.get('final_review') or {}).get('open_high_count') == 0)
                    and facts['all_high_risks_genuinely_resolved']
                ),
                'real_human_review_completed': False,
            }
        else:
            item['review_distinction'] = {
                'no_force_used': facts['no_force_used'],
                'api_flow_completed_normally': facts['api_flow_completed_normally'],
                'all_high_risks_genuinely_resolved': facts['all_high_risks_genuinely_resolved'],
                'real_human_review_completed': True,
            }
        enriched.append(item)

    summary: dict[str, Any] = {
        'schema_version': SUMMARY_SCHEMA_VERSION,
        'pipeline_run_id': pipeline_run_id,
        'computed_at': now_iso(),
        'mode': mode,
        'note': note or '所有当前状态字段来自同一快照；ai_original / script_adjusted / human_reviewed 独立统计。',
        'flags': {
            'pipeline_zero_force_passed': all(s['pipeline_zero_force_passed'] for s in enriched),
            'human_review_completed': all(s['human_review_completed'] for s in enriched),
            'business_acceptance_passed': all(s['business_acceptance_passed'] for s in enriched),
        },
        'samples': enriched,
    }
    if aggregate_metrics is not None:
        summary['aggregate_metrics'] = aggregate_metrics

    errors = validate_summary_consistency(summary)
    if errors:
        raise ValueError('验收汇总一致性校验失败，拒绝写出：\n- ' + '\n- '.join(errors))
    return summary


# ---------------------------------------------------------------------------
# 只读数据库快照采集（不修改业务库、不调 LLM）
# ---------------------------------------------------------------------------

def collect_readonly_snapshot(
    db_path: Path,
    *,
    project_id: str | None = None,
    bid_version_id: str | None = None,
) -> dict[str, Any]:
    from bid_agent.core.identity import Principal
    from bid_agent.repositories import responses as responses_repo
    from bid_agent.services.approval_content import compute_approval_content_hash

    local_user = Principal('local', '__local__', True)
    captured_at = now_iso()

    ro_conn = sqlite3.connect(f'file:{Path(db_path).resolve().as_posix()}?mode=ro', uri=True)
    ro_conn.execute('PRAGMA temp_store = MEMORY')
    ro_conn.row_factory = sqlite3.Row
    try:
        ro_conn.execute('BEGIN')
        if not bid_version_id:
            latest_bid = ro_conn.execute(
                'SELECT id, project_id FROM bid_versions WHERE (? IS NULL OR project_id=?) '
                'ORDER BY created_at DESC, id DESC LIMIT 1', (project_id, project_id),
            ).fetchone()
            if not latest_bid:
                raise ValueError(f'{db_path} 中不存在 bid_versions 记录')
            bid_version_id = bid_version_id or str(latest_bid['id'])
            project_id = project_id or str(latest_bid['project_id'])
        bid_row = ro_conn.execute(
            'SELECT id, project_id, document_version_id, title FROM bid_versions WHERE id=?',
            (bid_version_id,),
        ).fetchone()
        if not bid_row:
            raise ValueError(f'标书版本不存在: {bid_version_id}')
        if project_id and project_id != bid_row['project_id']:
            raise ValueError('标书版本与指定项目不一致')
        project_id = str(bid_row['project_id'])
        document_version_id = str(bid_row['document_version_id'] or '')

        rows = responses_repo.list_for_bid(
            bid_version_id, local_user, conn=ro_conn, include_orphans=False,
        )
        formal_status = build_formal_status(rows)
        formal_status['captured_at'] = captured_at
        content_hash = compute_approval_content_hash(
            bid_version_id=bid_version_id,
            document_version_id=document_version_id or None,
            user=local_user,
            conn=ro_conn,
        )

        existing_tables = {
            r[0] for r in ro_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        latest_run_dict: dict[str, Any] | None = None
        compliance_run_id: str | None = None
        open_high = 0
        open_high_by_check: dict[str, int] = Counter()
        findings = []
        finding_count = 0
        if 'compliance_runs' in existing_tables:
            latest_row = ro_conn.execute(
                'SELECT * FROM compliance_runs WHERE bid_version_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1',
                (bid_version_id,),
            ).fetchone()
            if latest_row is not None:
                latest_run_dict = dict(latest_row)
                compliance_run_id = str(latest_run_dict.get('id') or '') or None
        if compliance_run_id and 'compliance_findings' in existing_tables:
            cf_cols = {c[1] for c in ro_conn.execute('PRAGMA table_info(compliance_findings)').fetchall()}
            run_col = 'run_id' if 'run_id' in cf_cols else ('review_run_id' if 'review_run_id' in cf_cols else None)
            if run_col:
                findings = [
                    dict(r) for r in ro_conn.execute(
                        f'SELECT * FROM compliance_findings WHERE {run_col}=? ORDER BY id',
                        (compliance_run_id,),
                    ).fetchall()
                ]
                finding_count = len(findings)
                for finding in findings:
                    if finding.get('decision_status') == 'open' and finding.get('severity') in {'high', 'critical'}:
                        open_high += 1
                        open_high_by_check[str(finding.get('check_name'))] += 1

        # Human capture is a separate read. Bind to the same business state,
        # independent of read time, including decisions and approval changes.
        snapshot_state = [project_id, bid_version_id, document_version_id,
                          content_hash, latest_run_dict, findings]
        snapshot_id = hashlib.sha256(json.dumps(
            snapshot_state, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
        ).encode('utf-8')).hexdigest()
        zero_force = audit_force_violations(ro_conn, project_id)

        section_rows = [
            dict(r) for r in ro_conn.execute(
                'SELECT id, section_key, title, level, sort_order, body_markdown FROM bid_sections '
                'WHERE bid_version_id=? ORDER BY sort_order',
                (bid_version_id,),
            )
        ]
        req_rows = [
            dict(r) for r in ro_conn.execute(
                'SELECT id, category, field_key, title, raw_text, normalized_value, review_status, '
                'extractor_version, created_at FROM requirement_items WHERE project_id=?',
                (project_id,),
            )
        ]
        asset_rows: list[dict[str, Any]] = []
        asset_tables = {
            r[0] for r in ro_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if 'project_asset_links' in asset_tables:
            asset_rows = [
                dict(r) for r in ro_conn.execute(
                    'SELECT a.* FROM project_asset_links l JOIN enterprise_assets a ON a.id=l.asset_id '
                    'WHERE l.project_id=?',
                    (project_id,),
                )
            ]
        elif 'enterprise_assets' in asset_tables:
            asset_rows = [dict(r) for r in ro_conn.execute('SELECT * FROM enterprise_assets')]

        return {
            'snapshot_id': snapshot_id,
            'captured_at': captured_at,
            'project_id': project_id,
            'bid_version_id': bid_version_id,
            'document_version_id': document_version_id,
            'content_hash': content_hash,
            'formal_status': formal_status,
            'compliance_run_id': compliance_run_id,
            'final_review': {
                'compliance_run_id': compliance_run_id,
                'bid_version_id': bid_version_id,
                'content_hash': content_hash,
                'snapshot_id': snapshot_id,
                'finding_count': finding_count,
                'open_high_count': open_high,
                'open_high_by_check': dict(open_high_by_check),
            },
            'approval_latest_in_db': {
                'approval_status': ((latest_run_dict or {}).get('approval_status')),
                'content_hash': ((latest_run_dict or {}).get('content_hash')),
                'content_hash_matches_current_snapshot': bool(
                    latest_run_dict and (latest_run_dict.get('content_hash') or '') == content_hash
                ),
            },
            'zero_force_audit': {
                'verified': zero_force['force_violation_count'] == 0 and zero_force['jobs_force_true_count'] == 0,
                **zero_force,
            },
            'rows': rows,
            'section_rows': section_rows,
            'requirement_rows': req_rows,
            'asset_rows': asset_rows,
        }
    finally:
        ro_conn.close()


def audit_force_violations(conn: sqlite3.Connection, project_id: str) -> dict[str, Any]:
    """Scan audit logs and job options for any force=True evidence."""
    force_evidence: list[dict[str, Any]] = []
    jobs_force_true = 0
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if 'audit_logs' in tables:
        acols = [c[1] for c in conn.execute('PRAGMA table_info(audit_logs)').fetchall()]
        sql = 'SELECT * FROM audit_logs WHERE project_id=?' if 'project_id' in acols else 'SELECT * FROM audit_logs'
        params = (project_id,) if 'project_id' in acols else ()
        for raw in conn.execute(sql, params).fetchall():
            row_map = dict(raw) if isinstance(raw, sqlite3.Row) else raw
            detail = json.dumps(row_map, ensure_ascii=False, default=str).replace(' ', '').lower()
            for bad in ('"force":true', '"force_skip_high_risk":true', '"force_skip_gate":true'):
                if bad in detail:
                    force_evidence.append({'action': row_map.get('action'), 'snippet': detail[:180]})
                    break
    if 'jobs' in tables:
        for raw in conn.execute('SELECT options_json FROM jobs WHERE project_id=?', (project_id,)).fetchall():
            raw_val = raw[0] if not isinstance(raw, sqlite3.Row) else raw['options_json']
            compact = str(raw_val or '').replace(' ', '').lower()
            if any(bad in compact for bad in ('"force":true', '"force_skip_high_risk":true', '"force_skip_gate":true')):
                jobs_force_true += 1
    return {
        'force_violation_count': len(force_evidence),
        'jobs_force_true_count': jobs_force_true,
        'force_violations_sample': force_evidence[:10],
    }


def compute_structured_scoring_metrics(
    requirement_rows: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    section_rows: list[dict[str, Any]],
    asset_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Official scoring_rule_stats restricted to structured scoring items.

    Keeps raw legacy ``scoring_rule_stats`` untouched for test compatibility while
    exposing exact pseudo-item exclusion counts alongside.
    """
    from bid_agent.services.score_coverage import is_structured_scoring_item

    eqm = load_quality_metrics_module()
    scoring_candidates = [
        item for item in requirement_rows
        if item.get('category') == 'scoring' and item.get('review_status') not in {'rejected', 'conflict'}
    ]
    structured = [item for item in scoring_candidates if is_structured_scoring_item(item)]
    responses_by_req = {str(r.get('requirement_item_id')): r for r in rows}
    section_use: dict[str, int] = {}
    for row in responses_by_req.values():
        sid = str(row.get('section_id') or '')
        section_use[sid] = section_use.get(sid, 0) + 1
    sections_by_id = {
        str(s['id']): {**s, 'shared': section_use.get(str(s['id']), 0) > 1}
        for s in section_rows
    }
    today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    stats = eqm.scoring_rule_stats(
        structured,
        responses_by_req,
        sections_by_id,
        evidence_context={'assets': asset_rows, 'as_of': today},
    )
    return {
        'structured_scoring_rules': stats,
        'raw_scoring_candidate_count': len(scoring_candidates),
        'excluded_unstructured_scoring_candidates': len(scoring_candidates) - len(structured),
        'metric_notes': {
            'clause_body_valid_rate': '仅统计结构化评分项（score: 字段或显式分值）的自身响应区块无占位且完整比率',
            'content_material_completeness_rate': '结构化评分项自身区块完整且无登记/权威材料缺口的比率（不等同证据充分）',
        },
    }


def inspect_word_file(path: Path, *, dark: bool = False) -> dict[str, Any]:
    """Inspect a generated Word file for format issues (pipes, double numbering, TOC, placeholders)."""
    import re
    import zipfile

    from docx import Document

    from bid_agent.core import body_validity

    doc = Document(str(path))
    texts = [p.text for p in doc.paragraphs]
    cell_texts: list[str] = []
    for table in doc.tables:
        for r in table.rows:
            for cell in r.cells:
                cell_texts.append(cell.text)
    joined = '\n'.join([*texts, *cell_texts])

    pipe_paragraphs = [t for t in texts if '|' in t]
    pipe_separator_rows = [t for t in texts if re.search(r'\|\s*:?-{3,}:?\s*\|', t)]
    # Headings that still start with a raw clause number (double number next to Word auto-numbering).
    raw_numbered_headings = []
    for p in doc.paragraphs:
        sname = str(getattr(p.style, 'name', '') or '')
        if sname.startswith('Heading') and re.match(r'^\d+(?:\.\d+)*\s+', (p.text or '').strip()):
            raw_numbered_headings.append(p.text.strip())

    with zipfile.ZipFile(path) as zf:
        xml = zf.read('word/document.xml').decode('utf-8', errors='ignore')
    toc_1_cached = sum(
        1 for p in doc.paragraphs if str(getattr(p.style, 'name', '') or '').lower() in ('toc 1', '目录 1')
    )
    toc_2_cached = sum(
        1 for p in doc.paragraphs if str(getattr(p.style, 'name', '') or '').lower() in ('toc 2', '目录 2')
    )

    dark_hits: list[str] = []
    if dark:
        for token in ('云枢数科', 'PRESET-', '预设虚构测试企业'):
            if token in joined:
                dark_hits.append(token)

    return {
        'file_size_bytes': path.stat().st_size,
        'paragraph_count': len(doc.paragraphs),
        'table_count': len(doc.tables),
        'placeholder_token_count': sum(joined.count(t) for t in body_validity.PLACEHOLDER_TOKENS),
        'pipe_paragraph_count': len(pipe_paragraphs),
        'pipe_separator_row_count': len(pipe_separator_rows),
        'raw_number_prefix_heading_count': len(raw_numbered_headings),
        'raw_number_prefix_heading_samples': raw_numbered_headings[:10],
        'toc_field_present_in_xml': 'TOC' in xml,
        'toc_cached_level1_count': toc_1_cached,
        'toc_cached_level2_count': toc_2_cached,
        'html_comment_or_marker_leak': (
            '<!--' in joined or 'evidence-bind' in joined or 'evidence-asset' in joined or '[[page' in joined
        ),
        'dark_identity_leaks': dark_hits,
    }


def evaluate_official_metrics_isolated(
    sample_dir: Path,
    db_path: Path,
    *,
    project_id: str,
    bid_version_id: str,
    document_version_id: str | None,
    slug: str,
    bidder_name: str,
    golden_dir: Path,
) -> dict[str, Any]:
    """Run eqm.evaluate_sample against a temporary staging dir so sample_dir stays untouched."""
    eqm = load_quality_metrics_module()
    with tempfile.TemporaryDirectory(prefix='bid-eval-') as tmp:
        staging = Path(tmp)
        result_payload = {
            'slug': slug,
            'project_id': project_id,
            'bid_version_id': bid_version_id,
            'document_version_id': document_version_id,
        }
        write_json_atomic(staging / 'result.json', result_payload)
        for formal_docx in sample_dir.glob('export-*.docx'):
            shutil.copy2(formal_docx, staging / formal_docx.name)
        return eqm.evaluate_sample(
            staging,
            db_path,
            bidder_name=bidder_name,
            golden_dir=golden_dir,
        )


def _compact_official_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    keys = (
        'sections', 'body_chars', 'placeholders', 'placeholder_density_per_kchar',
        'zero_placeholder_sections', 'empty_or_invalid_sections', 'section_body_valid_count',
        'section_body_valid_rate', 'mandatory_clause_response', 'mandatory_clause_extraction',
        'golden_clause_extraction', 'star_check_findings', 'unevidenced_facts',
        'strict_evidence_facts', 'duplicate_paragraphs', 'dark_identity_leak_count',
        'missing_materials_count', 'exports',
    )
    return {k: metrics.get(k) for k in keys}


# ---------------------------------------------------------------------------
# 人工复核后快照采集（须真实复核人+书面声明，绝不用于无人值守自动跑）
# ---------------------------------------------------------------------------

def capture_human_snapshot(
    db_path: Path,
    *,
    project_id: str | None,
    bid_version_id: str | None,
    reviewer: str,
    attestation: str,
    bidder_name: str,
    sample_dir: Path | None = None,
    golden_dir: Path | None = None,
) -> dict[str, Any]:
    reviewer_clean = str(reviewer or '').strip()
    attestation_clean = str(attestation or '').strip()
    if not reviewer_clean or not attestation_clean:
        raise ValueError('采集 human_reviewed 阶段快照必须提供非空的 --reviewer 与 --attestation（真实人工复核声明）')
    snapshot = collect_readonly_snapshot(db_path, project_id=project_id, bid_version_id=bid_version_id)
    metrics: dict[str, Any] = {
        'formal_status': snapshot['formal_status'],
        'open_high_count': snapshot['final_review']['open_high_count'],
        'content_hash': snapshot['content_hash'],
        'compliance_run_id': snapshot['compliance_run_id'],
        'approved_content_hash': snapshot['approval_latest_in_db']['content_hash'],
        'approval_status_in_db': snapshot['approval_latest_in_db']['approval_status'],
        'sections_count': len(snapshot['section_rows']),
    }
    golden_dir = golden_dir or (REPO_ROOT / 'docs' / 'samples' / 'golden')
    if sample_dir and (sample_dir / 'result.json').exists():
        official = evaluate_official_metrics_isolated(
            sample_dir,
            db_path,
            project_id=snapshot['project_id'],
            bid_version_id=snapshot['bid_version_id'],
            document_version_id=snapshot['document_version_id'],
            slug=sample_dir.name,
            bidder_name=bidder_name,
            golden_dir=golden_dir,
        )
        metrics['official_selected'] = _compact_official_metrics(official)
    return make_quality_stage(
        'human_reviewed',
        performed=True,
        actor_kind='human_user',
        metrics=metrics,
        provenance={
            'reviewer': reviewer_clean,
            'attestation': attestation_clean,
            'reviewed_at': now_iso(),
            'project_id': snapshot['project_id'],
            'compliance_run_id': snapshot['compliance_run_id'],
            'bid_version_id': snapshot['bid_version_id'],
            'content_hash': snapshot['content_hash'],
            'snapshot_id': snapshot['snapshot_id'],
            'source_db_path': str(Path(db_path).resolve()),
        },
        reason='真实复核人在产品交互会话中操作后，通过只读快照命令采集并附书面声明',
    )


def _resolve_sample_db_path(
    sample: dict[str, Any],
    *,
    db_overrides: dict[str, Path] | None = None,
    human_stage: dict[str, Any] | None = None,
) -> Path | None:
    overrides = db_overrides or {}
    slug = str(sample.get('slug') or '')
    if slug and slug in overrides:
        return Path(overrides[slug]).resolve()
    prov = (human_stage or {}).get('provenance') if isinstance(human_stage, dict) else {}
    for candidate in (
        (prov or {}).get('source_db_path'),
        sample.get('source_db_path'),
    ):
        if candidate:
            return Path(str(candidate)).resolve()
    return None


def verify_summary_against_databases(
    summary: dict[str, Any],
    *,
    db_overrides: dict[str, Path] | None = None,
    require_all: bool = True,
) -> list[str]:
    """Validate JSON consistency AND cross-check every sample against live SQLite ``mode=ro``.

    ``collect_readonly_snapshot`` only supports SQLite. PostgreSQL summaries can still pass
    pure ``--check`` consistency validation; DB read-only verification requires SQLite files.
    """
    errors = validate_summary_consistency(summary)
    if errors:
        return errors
    for idx, sample in enumerate(summary.get('samples') or []):
        prefix = f'samples[{idx}]({sample.get("slug", "?")})'
        db_path = _resolve_sample_db_path(sample, db_overrides=db_overrides)
        if db_path is None or not db_path.exists():
            if require_all:
                errors.append(f'{prefix} 找不到可只读核验的隔离 SQLite 数据库（source_db_path 不存在；可用 --db-paths slug=路径 指定）')
            continue
        try:
            snap = collect_readonly_snapshot(
                db_path, project_id=sample.get('project_id'), bid_version_id=sample.get('bid_version_id'),
            )
        except Exception as exc:  # noqa: BLE001 - CLI verification reports any read failure as error
            errors.append(f'{prefix} 只读读取数据库失败: {exc}')
            continue
        if snap.get('content_hash') != sample.get('content_hash'):
            errors.append(f'{prefix} 当前数据库 content_hash 与汇总不一致（汇总后正文/要求已变化）')
        if snap.get('snapshot_id') != sample.get('snapshot_id'):
            errors.append(f'{prefix} 当前数据库重算 snapshot_id 与汇总不一致（汇总非当前库状态快照）')
        if snap.get('compliance_run_id') != sample.get('compliance_run_id'):
            errors.append(f'{prefix} 当前数据库最新审查 compliance_run_id 与汇总不一致')
        sample_open_high = (sample.get('final_review') or {}).get('open_high_count')
        if snap.get('final_review', {}).get('open_high_count') != sample_open_high:
            errors.append(f'{prefix} 当前数据库未关闭高风险数与汇总不一致')
        if _formal_core(snap.get('formal_status')) != _formal_core(sample.get('formal_status')):
            errors.append(f'{prefix} 当前数据库重算 formal_status 核心指标与汇总不一致')

        human_stage = (sample.get('quality_stages') or {}).get('human_reviewed') or {}
        if human_stage.get('performed'):
            hm = human_stage.get('metrics') or {}
            if hm.get('open_high_count') != snap.get('final_review', {}).get('open_high_count'):
                errors.append(f'{prefix} human_reviewed.open_high_count 与当前数据库实测不符')
            if hm.get('content_hash') and hm.get('content_hash') != snap.get('content_hash'):
                errors.append(f'{prefix} human_reviewed.metrics.content_hash 与当前数据库实测不符')
            if hm.get('compliance_run_id') and hm.get('compliance_run_id') != snap.get('compliance_run_id'):
                errors.append(f'{prefix} human_reviewed.metrics.compliance_run_id 与当前数据库实测不符')
            if _formal_core(hm.get('formal_status')) != _formal_core(snap.get('formal_status')):
                errors.append(f'{prefix} human_reviewed.metrics.formal_status 与当前数据库实测不符')
    return errors


def _parse_db_overrides(pairs: list[str] | None) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for raw in pairs or []:
        text = str(raw or '').strip()
        if not text or '=' not in text:
            raise ValueError(f'--db-paths 参数必须是 slug=数据库路径 形式，收到: {raw!r}')
        slug, _, path_str = text.partition('=')
        slug = slug.strip()
        path_str = path_str.strip()
        if not slug or not path_str:
            raise ValueError(f'--db-paths 参数不能为空: {raw!r}')
        result[slug] = Path(path_str).resolve()
    return result


def merge_human_snapshots_into_summary(
    summary: dict[str, Any],
    human_stages: list[dict[str, Any]],
    *,
    verify_db: bool = True,
    db_overrides: dict[str, Path] | None = None,
) -> dict[str, Any]:
    """Official entry point merging attested human_reviewed snapshots into an unattended summary.

    Matching is strictly 1:1 on ``(project_id, bid_version_id)``. By default each merge is
    verified against the live SQLite database (``mode=ro``) so a human snapshot captured
    before later edits/approvals/review-runs is refused as stale.
    """
    if not isinstance(summary, dict) or not isinstance(summary.get('samples'), list) or not summary['samples']:
        raise ValueError('待合并汇总缺少非空 samples 列表')
    if not human_stages:
        raise ValueError('至少需要一份 --human-snapshot 文件')

    merged_samples = copy.deepcopy(summary['samples'])
    for stage in human_stages:
        if (
            not isinstance(stage, dict)
            or stage.get('stage') != 'human_reviewed'
            or stage.get('performed') is not True
            or stage.get('actor_kind') != 'human_user'
        ):
            raise ValueError('人工快照必须是由 --capture-human-snapshot 生成的 performed=true human_reviewed 阶段对象')
        stage_errs = _stage_validation_errors('human_reviewed', stage)
        if stage_errs:
            raise ValueError('人工快照阶段凭据不合法：' + '；'.join(stage_errs))
        prov = stage['provenance']
        matches = [
            idx for idx, s in enumerate(merged_samples)
            if s.get('project_id') == prov.get('project_id') and s.get('bid_version_id') == prov.get('bid_version_id')
        ]
        if len(matches) != 1:
            raise ValueError(
                f"人工快照在项目/标书版本 (project_id={prov.get('project_id')}, bid_version_id={prov.get('bid_version_id')}) "
                f'匹配到 {len(matches)} 个样本（必须且只能匹配一个）'
            )
        target = merged_samples[matches[0]]
        prefix = f"样本 {target.get('slug', target.get('project_id'))} 的人工快照"
        if target.get('compliance_run_id') != prov.get('compliance_run_id'):
            raise ValueError(f'{prefix} compliance_run_id 与汇总样本不一致（汇总或人工快照非同一审查轮次）')
        if target.get('content_hash') != prov.get('content_hash'):
            raise ValueError(
                f'{prefix} content_hash 与汇总样本不一致（人工复核后正文/要求已修改，或汇总非当前版本）'
            )
        if target.get('snapshot_id') != prov.get('snapshot_id'):
            raise ValueError(
                f'{prefix} snapshot_id 与汇总样本不一致（人工复核与汇总采集之间状态已变化，请重新生成汇总并复核）'
            )

        db_path = _resolve_sample_db_path(target, db_overrides=db_overrides, human_stage=stage)
        if verify_db:
            if db_path is None or not db_path.exists():
                raise ValueError(f'{prefix} 未找到隔离 SQLite 数据库用于只读核验（可用 --db-paths slug=路径 指定）')
            snap_now = collect_readonly_snapshot(
                db_path, project_id=target.get('project_id'), bid_version_id=target.get('bid_version_id'),
            )
            if snap_now['snapshot_id'] != prov.get('snapshot_id') or snap_now['content_hash'] != prov.get('content_hash'):
                raise ValueError(
                    f'{prefix} 当前数据库状态已偏离人工复核时快照（正文/要求/风险决策/审批/审查已变化），拒绝合并过期快照'
                )
            hm = stage.get('metrics') or {}
            if hm.get('open_high_count') != snap_now['final_review']['open_high_count']:
                raise ValueError(f'{prefix} open_high_count 与当前数据库实测不一致，拒绝合并')
            if hm.get('content_hash') != snap_now['content_hash']:
                raise ValueError(f'{prefix} metrics.content_hash 与当前数据库实测不一致，拒绝合并')
            if _formal_core(hm.get('formal_status')) != _formal_core(snap_now['formal_status']):
                raise ValueError(f'{prefix} metrics.formal_status 与当前数据库实测不一致，拒绝合并')

        if db_path is not None:
            target['source_db_path'] = str(db_path.resolve())
        stages = copy.deepcopy(target.get('quality_stages') or {})
        stages['human_reviewed'] = copy.deepcopy(stage)
        target['quality_stages'] = stages

    note = str(summary.get('note') or '').strip()
    merged_note = (note + '；' if note else '') + (
        f"已通过 --merge-human-snapshot 并入 {len(human_stages)} 份人工复核快照"
        + ('（已逐份经 SQLite mode=ro 实时数据库核验）' if verify_db else '（未做实时数据库核验，仅 JSON 一致性校验）')
    )
    rebuilt = build_acceptance_summary(
        pipeline_run_id=str(summary.get('pipeline_run_id') or ''),
        samples=merged_samples,
        mode=str(summary.get('mode') or 'full_pipeline'),
        note=merged_note,
        aggregate_metrics=summary.get('aggregate_metrics'),
    )
    if summary.get('errors'):
        rebuilt['errors'] = copy.deepcopy(summary['errors'])
    if verify_db:
        db_errs = verify_summary_against_databases(rebuilt, db_overrides=db_overrides, require_all=True)
        if db_errs:
            raise ValueError('合并后实时数据库只读复核失败，拒绝写出：\n- ' + '\n- '.join(db_errs))
    return rebuilt


# ---------------------------------------------------------------------------
# 只读重算既有三样例运行目录
# ---------------------------------------------------------------------------

def reevaluate_existing_run_dir(
    run_dir: Path,
    *,
    slugs: list[str],
    bidder_name: str,
    db_runs_dir: Path | None = None,
    golden_dir: Path | None = None,
) -> dict[str, Any]:
    run_dir = Path(run_dir).resolve()
    db_runs_dir = Path(db_runs_dir).resolve() if db_runs_dir else (run_dir / 'db_runs')
    golden_dir = Path(golden_dir).resolve() if golden_dir else (REPO_ROOT / 'docs' / 'samples' / 'golden')
    pipeline_run_id = f"readonly-reverify-{uuid.uuid4().hex[:12]}"

    sample_entries: list[dict[str, Any]] = []
    official_metrics_list: list[dict[str, Any]] = []

    for slug in slugs:
        sample_dir = run_dir / 'samples' / slug
        result_path = sample_dir / 'result.json'
        if not result_path.exists():
            raise FileNotFoundError(f'缺少 {result_path}')
        result_json = json.loads(result_path.read_text(encoding='utf-8'))
        project_id = result_json['project_id']
        bid_version_id = result_json['bid_version_id']
        doc_version_id = result_json.get('document_version_id')

        db_candidates = [
            db_runs_dir / slug / 'storage' / 'data' / 'bid_agent.db',
            run_dir / slug / 'storage' / 'data' / 'bid_agent.db',
        ]
        db_path = next((p for p in db_candidates if p.exists()), None)
        if db_path is None:
            raise FileNotFoundError(f'未找到 {slug} 的隔离数据库: {db_candidates}')

        snap = collect_readonly_snapshot(
            db_path, project_id=project_id, bid_version_id=bid_version_id,
        )
        official = evaluate_official_metrics_isolated(
            sample_dir,
            db_path,
            project_id=project_id,
            bid_version_id=bid_version_id,
            document_version_id=doc_version_id,
            slug=slug,
            bidder_name=bidder_name,
            golden_dir=golden_dir,
        )
        official_metrics_list.append(official)
        struct_score = compute_structured_scoring_metrics(
            snap['requirement_rows'], snap['rows'], snap['section_rows'], snap['asset_rows'],
        )

        formal_exports: dict[str, Any] = {}
        draft_exports: dict[str, Any] = {}
        for docx_path in sorted(sample_dir.glob('export-*.docx')):
            tpl = docx_path.stem[len('export-'):]
            formal_exports[tpl] = {
                'export_mode': 'formal',
                'bid_version_id': bid_version_id,
                'file_present': True,
                'job_status': None,  # 只读重算不猜测历史 worker job 结果
                'docx_inspection': inspect_word_file(docx_path, dark=(tpl == 'dark_technical')),
            }
        for docx_path in sorted(sample_dir.glob('draft-*.docx')):
            tpl = docx_path.stem[len('draft-'):]
            draft_exports[tpl] = {
                'export_mode': 'draft',
                'preview_only': True,
                'bid_version_id': bid_version_id,
                'file_present': True,
                'job_status': None,
                'docx_inspection': inspect_word_file(docx_path, dark=(tpl == 'dark_technical')),
            }

        trace = result_json.get('acceptance_trace') or {}
        # Quality stage provenance for re-evaluation: these bodies were produced by an earlier
        # pipeline (historically assisted by script remediation in round-7). We report current
        # measured body quality honestly and explicitly label its provenance rather than
        # pretending it is fresh AI-original or fresh human-reviewed output.
        quality_stages = {
            'ai_original': make_quality_stage(
                'ai_original',
                performed=False,
                actor_kind='ai_model',
                metrics=None,
                provenance={},
                reason='该运行目录的历史正文曾经历旧版外部脚本补写，无法从当前快照无损分离纯 AI 原始成稿；请用 scripts/run_three_sample_acceptance.py 重新干净采集',
            ),
            'script_adjusted': make_quality_stage(
                'script_adjusted',
                performed=True,
                actor_kind='script',
                metrics=_compact_official_metrics(official),
                provenance={
                    'source': 'historical_round7_script_assisted_bodies_measured_readonly_now',
                    'snapshot_id': snap['snapshot_id'],
                    'content_hash': snap['content_hash'],
                    'note': '正文本体源自旧版脚本补正后留存的库副本，指标由本轮修复后代码只读重算，未做任何本轮补写',
                },
                reason='测量的是历史脚本补正遗留正文的当前快照质量',
            ),
            'human_reviewed': make_quality_stage(
                'human_reviewed',
                performed=False,
                actor_kind='human_user',
                metrics=None,
                provenance={},
                reason='历史外部脚本将部分风险 accepted 冒充为“人工复核”；本次只读重算确认无真实人工复核凭据',
            ),
        }

        # Historical actions recorded in prior files are preserved ONLY inside history (never used
        # to compute current formal_status / verdicts).
        history_entry = {
            'source_result_file': str(result_path),
            'prior_formal_status_before_approve': trace.get('formal_status_before_approve'),
            'prior_formal_status_after_export': trace.get('formal_status_after_export'),
            'prior_approve_zero_force': trace.get('approve_zero_force'),
            'prior_check_gate_zero_force': trace.get('check_gate_zero_force'),
            'prior_final_review_run_id': trace.get('final_review_run_id'),
            'prior_decisions_on_final_run': trace.get('decisions_on_final_run'),
            'prior_final_zero_force_completion': (trace.get('final_zero_force_completion') or {}),
        }

        sample_entries.append({
            'slug': slug,
            'pipeline_run_id': pipeline_run_id,
            'project_id': project_id,
            'bid_version_id': snap['bid_version_id'],
            'compliance_run_id': snap['compliance_run_id'],
            'content_hash': snap['content_hash'],
            'snapshot_id': snap['snapshot_id'],
            'captured_at': snap['captured_at'],
            'source_db_path': str(db_path),
            'formal_status': snap['formal_status'],
            'final_review': snap['final_review'],
            'approval_latest_in_db': snap['approval_latest_in_db'],
            # Read-only re-evaluation does not attempt new approval/check/export mutations.
            'approval': {
                'attempted': False,
                'http_status': None,
                'approval_status': snap['approval_latest_in_db']['approval_status'],
                'compliance_run_id': snap['compliance_run_id'],
                'bid_version_id': snap['bid_version_id'],
                'note': '只读重算模式不重新发起审批；历史审批 HTTP 结果见 history（未冒充当前审批通过）',
            },
            'check_gate': {'attempted': False, 'http_status': None},
            'formal_exports': formal_exports,
            'draft_exports': draft_exports,
            'zero_force_audit': snap['zero_force_audit'],
            'simulation': {
                'simulated_risk_decision_count': 0,
                'script_body_edit_count': 0,
                'note': '本次重算过程零写入；历史遗留正文中的脚本补写通过 script_adjusted 阶段 provenance 披露',
            },
            'quality_stages': quality_stages,
            'metrics': _compact_official_metrics(official),
            'structured_scoring_metrics': struct_score,
            'history': [history_entry],
        })

    eqm = load_quality_metrics_module()
    aggregate = eqm.aggregate(official_metrics_list) if official_metrics_list else None
    return build_acceptance_summary(
        pipeline_run_id=pipeline_run_id,
        samples=sample_entries,
        mode='readonly_reverification',
        note=(
            '基于既有隔离库副本（mode=ro，未改原库、未调用 LLM）重算的当前快照汇总；'
            'formal_status 由同一快照的活跃矩阵行实时重算，绝不沿用旧轮次 formal_status_before_approve；'
            '历史流水只保留在 history。因本次不做新审批，pipeline_zero_force_passed 仅按事实记为 false。'
        ),
        aggregate_metrics=aggregate,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='三样例验收单快照汇总、一致性校验与只读重算工具')
    parser.add_argument('--check', type=Path, help='校验已有 summary JSON 的一致性与快照绑定，输出错误列表')
    parser.add_argument('--from-run-dir', type=Path, help='只读重算既有运行目录（含 samples/<slug>/result.json）')
    parser.add_argument('--db-runs-dir', type=Path, default=None, help='隔离库根目录（默认 <run-dir>/db_runs）')
    parser.add_argument('--slugs', nargs='*', default=list(DEFAULT_SLUGS))
    parser.add_argument('--bidder-name', default='云枢数科（预设虚构测试企业）有限公司')
    parser.add_argument('--golden-dir', type=Path, default=None)
    parser.add_argument('--out', type=Path, default=None, help='汇总输出路径（原子写入）')

    # Human-stage snapshot capture mode (explicit human attestation required).
    parser.add_argument('--capture-human-snapshot', action='store_true', help='人工复核后采集只读快照（须配合 --db 与复核人凭据）')
    parser.add_argument('--db', type=Path, help='--capture-human-snapshot 模式的目标隔离 SQLite DB')
    parser.add_argument('--bid-version-id', default=None)
    parser.add_argument('--project-id', default=None)
    parser.add_argument('--sample-dir', type=Path, default=None, help='可选：已导出的标书目录（用于官方指标评估）')
    parser.add_argument('--reviewer', default='', help='真实复核人姓名（禁止填脚本/AI 名称冒充）')
    parser.add_argument('--attestation', default='', help='真实人工复核声明')

    # Snapshot binding / verification / official merge options.
    parser.add_argument('--verify-db', action='store_true', help='在 --check 时同时对照隔离 SQLite 数据库做只读核验（默认核验 source_db_path）')
    parser.add_argument(
        '--db-paths', action='append', default=None, metavar='SLUG=DB_PATH',
        help='指定某一样本用于只读数据库核验的隔离 SQLite 路径（可重复传入；--check --verify-db 与 --merge-human-snapshot 通用）',
    )
    parser.add_argument('--merge-human-snapshot', action='store_true', help='把一份或多份人工复核快照正式并入既有汇总并重新做一致性/数据库校验')
    parser.add_argument('--summary', type=Path, default=None, help='--merge-human-snapshot 模式的基础汇总 JSON（无人值守汇总）')
    parser.add_argument(
        '--human-snapshot', type=Path, action='append', default=None,
        help='--merge-human-snapshot 模式的人工快照 JSON（由 --capture-human-snapshot 产出，可重复传入）',
    )
    parser.add_argument(
        '--no-db-verify', action='store_true',
        help='仅用于 JSON 级测试场景：--merge-human-snapshot 时跳过实时 SQLite 只读核验（正式验收禁止省略）',
    )
    args = parser.parse_args(argv)

    if args.check:
        payload = json.loads(args.check.read_text(encoding='utf-8'))
        try:
            db_overrides = _parse_db_overrides(args.db_paths)
            if args.verify_db:
                errors = verify_summary_against_databases(payload, db_overrides=db_overrides, require_all=True)
            else:
                errors = validate_summary_consistency(payload)
        except ValueError as exc:
            errors = [str(exc)]
        print(json.dumps({
            'file': str(args.check),
            'valid': not errors,
            'db_verified': bool(args.verify_db and not errors),
            'error_count': len(errors),
            'errors': errors,
        }, ensure_ascii=False, indent=2))
        return 0 if not errors else 2

    if args.merge_human_snapshot:
        if not args.summary or not args.human_snapshot:
            parser.error('--merge-human-snapshot 必须同时提供 --summary 与至少一个 --human-snapshot')
        base_summary = json.loads(args.summary.read_text(encoding='utf-8'))
        human_stages = [json.loads(p.read_text(encoding='utf-8')) for p in args.human_snapshot]
        try:
            merged = merge_human_snapshots_into_summary(
                base_summary,
                human_stages,
                verify_db=not args.no_db_verify,
                db_overrides=_parse_db_overrides(args.db_paths),
            )
        except ValueError as exc:
            print(json.dumps({'valid': False, 'merged': False, 'error': str(exc)}, ensure_ascii=False, indent=2))
            return 2
        out = args.out or args.summary.with_name(f'{args.summary.stem}.human_merged{args.summary.suffix}')
        write_json_atomic(out, merged)
        print(json.dumps({
            'written': str(out),
            'valid': True,
            'merged': True,
            'db_verified': not args.no_db_verify,
            'flags': merged['flags'],
            'samples': [
                {
                    'slug': s.get('slug'),
                    'pipeline_zero_force_passed': s.get('pipeline_zero_force_passed'),
                    'human_review_completed': s.get('human_review_completed'),
                    'business_acceptance_passed': s.get('business_acceptance_passed'),
                }
                for s in merged['samples']
            ],
        }, ensure_ascii=False, indent=2))
        return 0

    if args.capture_human_snapshot:
        if not args.db:
            parser.error('--capture-human-snapshot 必须提供 --db')
        stage = capture_human_snapshot(
            args.db,
            project_id=args.project_id,
            bid_version_id=args.bid_version_id,
            reviewer=args.reviewer,
            attestation=args.attestation,
            bidder_name=args.bidder_name,
            sample_dir=args.sample_dir,
            golden_dir=args.golden_dir,
        )
        out = args.out or Path.cwd() / 'human_reviewed_snapshot.json'
        write_json_atomic(out, stage)
        print(json.dumps({'written': str(out), 'performed': stage['performed'], 'actor_kind': stage['actor_kind']}, ensure_ascii=False))
        return 0

    if args.from_run_dir:
        summary = reevaluate_existing_run_dir(
            args.from_run_dir,
            slugs=args.slugs,
            bidder_name=args.bidder_name,
            db_runs_dir=args.db_runs_dir,
            golden_dir=args.golden_dir,
        )
        out = args.out or (args.from_run_dir / 'reverified_consistent_summary.json')
        write_json_atomic(out, summary)
        brief = {
            'written': str(out),
            'pipeline_run_id': summary['pipeline_run_id'],
            'consistency_valid': True,
            'flags': summary['flags'],
            'per_sample': {
                s['slug']: {
                    'star_responded_valid': s['formal_status']['star_responded_valid'],
                    'star_total': s['formal_status']['star_total'],
                    'pending_count': len(s['formal_status']['star_pending_titles']),
                    'open_high': s['final_review']['open_high_count'],
                    'business_acceptance_passed': s['business_acceptance_passed'],
                    'excluded_pseudo_scoring': s['structured_scoring_metrics']['excluded_unstructured_scoring_candidates'],
                }
                for s in summary['samples']
            },
        }
        print(json.dumps(brief, ensure_ascii=False, indent=2))
        return 0

    parser.print_help()
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
