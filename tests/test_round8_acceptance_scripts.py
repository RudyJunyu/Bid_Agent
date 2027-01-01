"""Unit contracts for repository acceptance scripts (no LLM, no .work, no DB).

Covers reviewer P0-2 / P0-3 / P1-2 / P2-2 script-normalization requirements:
- scripts never fabricate human review (actor_kind invariants + attestation required);
- default risk-decision plan submits nothing, simulated mode is explicitly tagged;
- cross-round summary mixing (stale ``star_before_approve`` / ``19/20`` / mismatched
  ``compliance_run_id`` / mismatched ``bid_version_id``) is refused before writing;
- pipeline technical green != real human review != business acceptance passed.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load(name: str):
    spec_name = f'scripts.{name}'
    if spec_name in sys.modules:
        return sys.modules[spec_name]
    spec = importlib.util.spec_from_file_location(spec_name, ROOT / 'scripts' / f'{name}.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec_name] = module
    spec.loader.exec_module(module)
    return module


ar = _load('acceptance_report')
runner = _load('run_three_sample_acceptance')


# ---------------------------------------------------------------------------
# Helpers building snapshot-consistent test sample entries
# ---------------------------------------------------------------------------

def _star_rows(all_valid: bool = False) -> list[dict]:
    rows = [
        {
            'requirement_item_id': 'r_star_1',
            'requirement_title': '★故障响应时间不超过2小时',
            'requirement_category': 'technical',
            'response_status': 'responded',
            'formal_body_problem': None,
            'is_orphan': False,
        },
        {
            'requirement_item_id': 'r_star_2',
            'requirement_title': '★预算金额不超过预算',
            'requirement_category': 'commercial',
            'response_status': 'responded',
            'formal_body_problem': None if all_valid else 'non_substantive_clause',
            'is_orphan': False,
        },
    ]
    return rows


def _make_sample(
    slug: str = '01-anyang-service',
    pipeline_run_id: str = 'pipe-test-001',
    *,
    all_valid: bool = False,
    pipeline_green: bool = False,
    simulated_count: int = 0,
    script_edits: int = 0,
) -> dict:
    bid_id = f'bid_{slug}'
    run_id = f'rr_{slug}'
    formal = ar.build_formal_status(_star_rows(all_valid=all_valid or pipeline_green))
    snapshot_id = f'snap_{slug}'
    content_hash = f'hash_{slug}'
    approval = {
        'attempted': True,
        'http_status': 200 if pipeline_green else 400,
        'approval_status': 'approved' if pipeline_green else None,
        'force': False,
        'compliance_run_id': run_id,
        'bid_version_id': bid_id,
        'content_hash': content_hash,
    }
    check_gate = {
        'attempted': True,
        'http_status': 200 if pipeline_green else 400,
        'force_skip_high_risk': False,
        'bid_version_id': bid_id,
        'content_hash': content_hash,
    }
    formal_exports = {
        'full': {
            'bid_version_id': bid_id,
            'export_mode': 'formal',
            'force_skip_gate': False,
            'create_http_status': 202 if pipeline_green else 400,
            'job_status': 'succeeded' if pipeline_green else None,
            'content_hash': content_hash,
        },
    }
    approval_latest_in_db = {
        'approval_status': 'approved' if pipeline_green else 'pending',
        'content_hash': content_hash if pipeline_green else 'hash_before_edit',
    }
    return {
        'slug': slug,
        'pipeline_run_id': pipeline_run_id,
        'project_id': f'proj_{slug}',
        'bid_version_id': bid_id,
        'compliance_run_id': run_id,
        'content_hash': content_hash,
        'snapshot_id': snapshot_id,
        'captured_at': '2027-01-01T12:00:00+08:00',
        'formal_status': formal,
        'final_review': {
            'compliance_run_id': run_id,
            'bid_version_id': bid_id,
            'content_hash': content_hash,
            'snapshot_id': snapshot_id,
            'open_high_count': 0 if pipeline_green else 1,
        },
        'approval': approval,
        'approval_latest_in_db': approval_latest_in_db,
        'check_gate': check_gate,
        'formal_exports': formal_exports,
        'draft_exports': {},
        'zero_force_audit': {'verified': True},
        'simulation': {
            'simulated_risk_decision_count': simulated_count,
            'script_body_edit_count': script_edits,
        },
        'quality_stages': ar.build_unattended_quality_stages(
            ai_original_metrics={'placeholder_count': 0},
            ai_original_provenance={'frozen_snapshot': True},
        ),
    }


# ---------------------------------------------------------------------------
# Stage actor invariants & simulated decisions
# ---------------------------------------------------------------------------

def test_quality_stage_rejects_actor_impersonation_and_missing_attestation():
    with pytest.raises(ValueError, match='主体必须'):
        ar.make_quality_stage('human_reviewed', performed=True, actor_kind='script', metrics={'x': 1})
    with pytest.raises(ValueError, match='主体必须'):
        ar.make_quality_stage('script_adjusted', performed=True, actor_kind='human_user', metrics={'x': 1})
    with pytest.raises(ValueError, match='主体必须'):
        ar.make_quality_stage('ai_original', performed=True, actor_kind='human_user', metrics={'x': 1})

    # Human stage marked performed requires explicit reviewer + attestation + reviewed_at.
    with pytest.raises(ValueError, match='凭据'):
        ar.make_quality_stage('human_reviewed', performed=True, actor_kind='human_user', metrics={'x': 1})

    # Performed=False must never carry stale metrics numbers.
    with pytest.raises(ValueError, match='不得携带 metrics'):
        ar.make_quality_stage('human_reviewed', performed=False, actor_kind='human_user', metrics={'stale': 1})
    with pytest.raises(ValueError, match='不得携带 metrics'):
        ar.make_quality_stage('script_adjusted', performed=False, actor_kind='script', metrics={'stale': 1})

    valid_human = ar.make_quality_stage(
        'human_reviewed',
        performed=True,
        actor_kind='human_user',
        metrics={'star_responded_valid': 2},
        provenance={'reviewer': '张工', 'attestation': '已在系统逐条复核并确认材料', 'reviewed_at': '2027-01-01T10:00:00+08:00'},
    )
    assert valid_human['performed'] is True and valid_human['actor_kind'] == 'human_user'


def test_unattended_quality_stages_leave_human_unperformed():
    stages = ar.build_unattended_quality_stages(ai_original_metrics={'p': 0.1})
    assert stages['ai_original']['performed'] is True and stages['ai_original']['actor_kind'] == 'ai_model'
    assert stages['script_adjusted']['performed'] is False and stages['script_adjusted']['metrics'] is None
    assert stages['human_reviewed']['performed'] is False and stages['human_reviewed']['metrics'] is None


def test_plan_risk_decisions_default_submits_nothing_and_simulated_is_tagged():
    open_high = [
        {'id': 'f1', 'severity': 'high', 'check_name': 'required_materials', 'title': '缺材料'},
        {'id': 'f2', 'severity': 'high', 'check_name': 'response_matrix', 'title': '未响应'},
    ]
    plan = ar.plan_risk_decisions(open_high)
    assert plan['decision_payloads'] == []
    assert plan['will_call_decide_api'] is False
    assert plan['planned_simulated_count'] == 0
    assert plan['left_open_count'] == 2

    sim = ar.plan_risk_decisions(open_high, allow_simulated=True)
    assert sim['will_call_decide_api'] is True
    assert sim['planned_simulated_count'] == 2
    for payload in sim['decision_payloads']:
        assert payload['decision_status'] == 'accepted'
        assert ar.SIMULATED_DECISION_NOTE_TAG in payload['notes']
        assert '业务负责人书面复核' not in payload['notes']
        assert '业务负责人已书面复核' not in payload['notes']
        assert '非人工复核' in payload['notes']


# ---------------------------------------------------------------------------
# Pipeline green != human review != business acceptance passed
# ---------------------------------------------------------------------------

def test_pipeline_green_without_human_review_never_claims_business_acceptance():
    sample = _make_sample(all_valid=True, pipeline_green=True)
    summary = ar.build_acceptance_summary(
        pipeline_run_id='pipe-test-001', samples=[sample],
    )
    s = summary['samples'][0]
    assert s['pipeline_zero_force_passed'] is True
    assert s['human_review_completed'] is False
    assert s['business_acceptance_passed'] is False
    assert s['review_distinction'] == {
        'no_force_used': True,
        'api_flow_completed_normally': True,
        'all_high_risks_genuinely_resolved': True,
        'real_human_review_completed': False,
    }
    assert summary['flags']['pipeline_zero_force_passed'] is True
    assert summary['flags']['human_review_completed'] is False
    assert summary['flags']['business_acceptance_passed'] is False
    assert ar.validate_summary_consistency(summary) == []


@pytest.mark.parametrize('kind', ['simulated', 'script_edits'])
def test_simulated_decisions_or_script_edits_prevent_clean_pipeline_flag(kind: str):
    sample = _make_sample(
        all_valid=True,
        pipeline_green=True,
        simulated_count=1 if kind == 'simulated' else 0,
        script_edits=2 if kind == 'script_edits' else 0,
    )
    summary = ar.build_acceptance_summary(pipeline_run_id='pipe-test-001', samples=[sample])
    assert summary['samples'][0]['pipeline_zero_force_passed'] is False
    assert summary['samples'][0]['business_acceptance_passed'] is False
    # Even with simulated decisions, human review is never marked completed.
    assert summary['samples'][0]['human_review_completed'] is False


# ---------------------------------------------------------------------------
# Cross-round summary consistency validator (P0-3 regression)
# ---------------------------------------------------------------------------

def test_validator_catches_stale_star_counts_and_problem_contradictions():
    sample = _make_sample(all_valid=False)
    summary = ar.build_acceptance_summary(pipeline_run_id='pipe-test-001', samples=[sample])
    assert ar.validate_summary_consistency(summary) == []

    # Reproduce reviewer's 03 stale star_before_approve style inside current formal_status:
    # budget item has non_substantive_clause (unresolved) yet summary claims all stars valid.
    tampered = copy.deepcopy(summary)
    fs = tampered['samples'][0]['formal_status']
    fs['star_responded_valid'] = fs['star_total']
    fs['star_pending_titles'] = []
    # Keep pipeline_zero_force_passed False so specific formal_status inconsistency is isolated.
    errors = ar.validate_summary_consistency(tampered)
    assert any('star_responded_valid' in e for e in errors), errors
    assert any('star_pending_titles' in e for e in errors), errors

    # Star item simultaneously marked responded+problem but is_valid=True is rejected.
    tampered2 = copy.deepcopy(summary)
    tampered2['samples'][0]['formal_status']['star_items'][1]['is_valid'] = True
    errors2 = ar.validate_summary_consistency(tampered2)
    assert any('矛盾' in e for e in errors2), errors2


def test_build_summary_refuses_stale_formal_status_snapshot_binding():
    sample = _make_sample(all_valid=True, pipeline_green=True)
    # Caller accidentally passes formal_status from a previous round's snapshot_id/content_hash.
    sample['formal_status']['snapshot_id'] = 'snap_OLD_ROUND'
    sample['formal_status']['content_hash'] = 'hash_OLD_ROUND'
    with pytest.raises(ValueError, match='一致性校验失败'):
        ar.build_acceptance_summary(pipeline_run_id='pipe-test-001', samples=[sample])


def test_build_summary_refuses_mixed_compliance_run_bid_version_and_legacy_top_fields():
    # approval.compliance_run_id from an older run.
    s1 = _make_sample()
    s1['approval']['compliance_run_id'] = 'rr_FROM_OTHER_ROUND'
    with pytest.raises(ValueError, match='approval.compliance_run_id'):
        ar.build_acceptance_summary(pipeline_run_id='pipe-test-001', samples=[s1])

    # Export artifact from a different bid_version_id.
    s2 = _make_sample()
    s2['formal_exports']['full']['bid_version_id'] = 'bid_OLD'
    with pytest.raises(ValueError, match='formal_exports.full.bid_version_id'):
        ar.build_acceptance_summary(pipeline_run_id='pipe-test-001', samples=[s2])

    # Legacy unbound top-level star_before_approve field forbidden at current snapshot level.
    s3 = _make_sample()
    s3['star_before_approve'] = {'star_responded_valid': 19, 'star_total': 20}
    with pytest.raises(ValueError, match='遗留字段'):
        ar.build_acceptance_summary(pipeline_run_id='pipe-test-001', samples=[s3])

    # Different pipeline_run_id on one sample.
    s4 = _make_sample(pipeline_run_id='pipe-test-OLD')
    with pytest.raises(ValueError, match='pipeline_run_id'):
        ar.build_acceptance_summary(pipeline_run_id='pipe-test-001', samples=[s4])


def test_human_review_flags_cannot_be_faked():
    sample = _make_sample(all_valid=True, pipeline_green=True)
    summary = ar.build_acceptance_summary(pipeline_run_id='pipe-test-001', samples=[sample])
    forged = copy.deepcopy(summary)
    forged['samples'][0]['human_review_completed'] = True
    forged['samples'][0]['business_acceptance_passed'] = True
    forged['flags']['human_review_completed'] = True
    forged['flags']['business_acceptance_passed'] = True
    errors = ar.validate_summary_consistency(forged)
    assert any('human_review_completed' in e for e in errors), errors

    # Even with forged stage metrics, missing provenance attestation fails.
    forged2 = copy.deepcopy(forged)
    forged2['samples'][0]['quality_stages']['human_reviewed'] = {
        'performed': True,
        'actor_kind': 'human_user',
        'metrics': {'fake': 1},
        'provenance': {'reviewer': '自动化脚本'},
        'reason': '',
    }
    errors2 = ar.validate_summary_consistency(forged2)
    assert any('attestation' in e for e in errors2), errors2


def test_legacy_reviewer_summary_is_rejected_with_exact_contradiction():
    legacy = {
        'computed_at': '2027-01-01T00:00:00+08:00',
        'condensed_chain_trace': {
            '03-customs-docx': {
                'star_before_approve': {
                    'star_responded_valid': 19,
                    'star_total': 20,
                    'star_pending_titles': [
                        {
                            'title': '★本项目预算金额合计总金额人民币9,600,000.00元',
                            'response_status': 'responded',
                            'formal_body_problem': 'non_substantive_clause',
                        },
                    ],
                },
                'approve_zero_force': {'http_status': 200},
            },
        },
    }
    errors = ar.validate_summary_consistency(legacy)
    assert any('19/20' in e and 'non_substantive_clause' in e for e in errors), errors
    assert any('跨轮次' in e for e in errors), errors


def test_write_json_atomic_and_check_cli(tmp_path: Path):
    target = tmp_path / 'sub' / 'summary.json'
    payload = {'a': 1, '中文': '正常'}
    ar.write_json_atomic(target, payload)
    assert json.loads(target.read_text(encoding='utf-8')) == payload
    # Overwrite atomically (no leftover .tmp files in directory).
    payload2 = {'a': 2}
    ar.write_json_atomic(target, payload2)
    assert json.loads(target.read_text(encoding='utf-8')) == payload2
    assert [p.name for p in target.parent.iterdir()] == ['summary.json']

    # CLI --check returns exit code 0 on valid summary and 2 on invalid legacy summary.
    sample = _make_sample(all_valid=True, pipeline_green=True)
    good = ar.build_acceptance_summary(pipeline_run_id='pipe-test-001', samples=[sample])
    good_path = tmp_path / 'good.json'
    ar.write_json_atomic(good_path, good)
    assert ar.main(['--check', str(good_path)]) == 0

    bad_path = tmp_path / 'bad.json'
    ar.write_json_atomic(bad_path, {'condensed_chain_trace': {}})
    assert ar.main(['--check', str(bad_path)]) == 2


def test_runner_defaults_and_sample_files():
    args = runner.build_parser().parse_args([])
    assert args.use_llm is False, '默认必须离线（不静默消耗付费 LLM）'
    assert args.allow_script_body_edits is False, '默认不得脚本补写正文'
    assert args.simulate_risk_decisions is False, '默认不得模拟接受风险'
    assert args.worker_slug is None

    for slug, spec in runner.SAMPLES.items():
        fpath = ROOT / 'docs' / 'samples' / spec['source_file']
        assert fpath.exists(), f'{slug} 样例文件不存在: {fpath}'


def _reviewed_sample():
    sample = _make_sample(pipeline_green=True)
    identity = {k: sample[k] for k in (
        'project_id', 'bid_version_id', 'snapshot_id', 'content_hash', 'compliance_run_id',
    )}
    sample['quality_stages']['human_reviewed'] = ar.make_quality_stage(
        'human_reviewed', performed=True, actor_kind='human_user',
        metrics={'open_high_count': 0, 'approval_status_in_db': 'approved',
                 'approved_content_hash': sample['content_hash'],
                 'content_hash': sample['content_hash'],
                 'compliance_run_id': sample['compliance_run_id'],
                 'formal_status': copy.deepcopy(sample['formal_status'])},
        provenance={**identity, 'reviewer': 'test', 'attestation': 'fixture',
                    'reviewed_at': sample['captured_at']},
    )
    return sample


@pytest.mark.parametrize('field', [
    'project_id', 'bid_version_id', 'snapshot_id', 'content_hash', 'compliance_run_id',
    'open_high_count', 'mixed', 'both_high', 'approved_content_hash', 'approval_status_in_db',
])
def test_human_review_must_match_final_snapshot(field):
    sample = _reviewed_sample()
    summary = ar.build_acceptance_summary(pipeline_run_id='pipe-test-001', samples=[sample])
    assert summary['flags']['business_acceptance_passed']
    human = sample['quality_stages']['human_reviewed']
    if field in ('open_high_count', 'mixed'):
        human['metrics']['open_high_count'] = 10
    if field == 'both_high':
        human['metrics']['open_high_count'] = sample['final_review']['open_high_count'] = 10
    elif field in ('approved_content_hash', 'approval_status_in_db'):
        human['metrics'][field] = 'invalid'
    elif field == 'mixed':
        human['provenance'].update(bid_version_id='other', snapshot_id='other', content_hash='other')
    elif field != 'open_high_count':
        human['provenance'][field] = 'other'
    with pytest.raises(ValueError, match='human_reviewed'):
        ar.build_acceptance_summary(pipeline_run_id='pipe-test-001', samples=[sample])
    summary['samples'][0]['quality_stages']['human_reviewed'] = human
    assert ar.validate_summary_consistency(summary)
