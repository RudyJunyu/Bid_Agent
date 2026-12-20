"""Automatic regression protection for annotated clause extraction samples."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
REGRESSION_FIXTURE = ROOT / 'tests' / 'fixtures' / 'clause_extraction_regression.json'


def _load_script(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _regression_cases():
    fixture = json.loads(REGRESSION_FIXTURE.read_text(encoding='utf-8'))
    return fixture['cases']


CASES = _regression_cases()


@pytest.mark.parametrize('case', CASES, ids=[case['id'] for case in CASES])
def test_clause_extraction_regression_case(case):
    module = _load_script(
        ROOT / 'scripts' / 'eval_quality_metrics.py', 'eval_quality_metrics',
    )
    audit = _load_script(
        ROOT / 'scripts' / 'audit_heldout_clause_cases.py',
        'audit_heldout_clause_cases',
    )
    result = audit.audit_case(module, case)
    mismatches = [
        pair for pair in result['pairs'] if not pair['joint_match']
    ]
    assert result['missing_count'] == 0, (
        case['id'], 'missing', result['missing'],
    )
    assert result['extra_count'] == 0, (
        case['id'], 'extras', result['extras'],
    )
    assert not mismatches, (case['id'], 'mismatch', mismatches)
    assert result['passed'], (case['id'], result)


def test_audit_script_default_exit_code_blocks_mismatch(tmp_path):
    fixture_path = tmp_path / 'bad_fixture.json'
    fixture_path.write_text(json.dumps({
        'dataset': 'deliberate-mismatch',
        'cases': [{
            'id': 'BAD',
            'category': 'synthetic',
            'intent': 'negative',
            'markdown': '★必须提供授权书。',
            'expected': [{
                'text': '这不是实际抽取文本',
                'marker': '★',
                'package': None,
                'package_candidates': [],
            }],
        }],
    }, ensure_ascii=False), encoding='utf-8')
    script = ROOT / 'scripts' / 'audit_heldout_clause_cases.py'
    failed = subprocess.run(
        [sys.executable, str(script), '--fixture', str(fixture_path), '--quiet'],
        capture_output=True, text=True, encoding='utf-8',
    )
    assert failed.returncode == 1, failed.stdout + failed.stderr
    allowed = subprocess.run(
        [
            sys.executable, str(script), '--fixture', str(fixture_path),
            '--quiet', '--allow-mismatch',
        ],
        capture_output=True, text=True, encoding='utf-8',
    )
    assert allowed.returncode == 0, allowed.stdout + allowed.stderr