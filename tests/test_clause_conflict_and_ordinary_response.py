"""Regressions for GPT review follow-up: quantity conflicts and non-star clauses."""
from __future__ import annotations

import io
from uuid import uuid4

from docx import Document

from bid_agent.core.body_validity import formal_body_problem
from bid_agent.core.clause_substance import clause_substance
from bid_agent.core.identity import Principal
from bid_agent.repositories import requirements as requirement_repo

USER = Principal('local', '__local__', True)


def test_star_contradictory_quantities_do_not_get_masked_by_compliant_promise():
    title = '★故障响应时间不超过2小时'
    contradictory = [
        '我方承诺故障响应时间不超过2小时。实际故障响应时间为8小时。',
        '我方承诺故障响应时间不超过2小时，实际为8小时。',
        '我方承诺故障响应时间不超过2小时。实测响应时间为4小时。',
    ]
    for body in contradictory:
        assert clause_substance(title, body, category='technical') is False
        assert formal_body_problem(
            body,
            requirement_id='r1',
            requirement_title=title,
            requirement_text=title,
            category='technical',
        ) == 'non_substantive_clause'

    # Compliant concise promises, including 7x24 duty windows and multi-metric text, still pass.
    valid = [
        '我方承诺故障响应时间不超过1小时。',
        '我方郑重承诺：本项目故障响应时间不超过2小时，安排7×24小时值班人员随时处置。',
        '我方提供7×24小时值守，故障响应时间不超过2小时，配备24小时待命备件组。',
    ]
    for body in valid:
        assert formal_body_problem(
            body,
            requirement_id='r1',
            requirement_title=title,
            requirement_text=title,
            category='technical',
        ) is None, body


def test_multi_metric_condition_still_checks_each_metric_independently():
    title = '响应不超过2小时，修复不超过6小时'
    assert formal_body_problem(
        '我方承诺响应1小时，修复4小时。',
        requirement_id='r', requirement_title=title, requirement_text=title,
        category='technical',
    ) is None
    # Contradiction on the second metric only.
    assert formal_body_problem(
        '我方承诺响应1小时，修复4小时。实际修复耗时12小时。',
        requirement_id='r', requirement_title=title, requirement_text=title,
        category='technical',
    ) is not None


def test_ordinary_non_star_clause_rejects_boilerplate_wrong_value_and_unrelated_text():
    title = '故障响应时间不超过2小时'
    bad_bodies = [
        '我方完全响应招标文件的全部要求。',
        '我方承诺故障响应时间不超过8小时。',
        '我方提供绿色环保包装并负责回收。',
        '我方承诺故障响应时间不超过1小时。实际故障响应时间为8小时。',
        '满足招标文件要求。',
    ]
    for body in bad_bodies:
        assert formal_body_problem(
            body,
            requirement_id='r1',
            requirement_title=title,
            requirement_text=title,
            category='technical',
        ) == 'non_substantive_clause', body

    good_bodies = [
        '我方承诺故障响应时间不超过1小时。',
        '我方承诺故障响应时间为90分钟，安排7×24小时值班人员随时处置。',
    ]
    for body in good_bodies:
        assert formal_body_problem(
            body,
            requirement_id='r1',
            requirement_title=title,
            requirement_text=title,
            category='technical',
        ) is None, body

    # Qualitative non-star clause: topical concrete text passes, unrelated/boilerplate fails.
    qual_title = '投标人须提供完善的售后服务与故障维修机制'
    assert formal_body_problem(
        '我方建立7×24小时售后热线与备件库，承诺一般故障4小时内排除并留存维修记录。',
        requirement_id='r2', requirement_title=qual_title, requirement_text=qual_title,
        category='technical',
    ) is None
    assert formal_body_problem(
        '我方提供绿色环保包装并负责回收。',
        requirement_id='r2', requirement_title=qual_title, requirement_text=qual_title,
        category='technical',
    ) == 'non_substantive_clause'
    # Scoring category is governed by score coverage, not clause_required body rules.
    assert formal_body_problem(
        '我方承诺质保3年。',
        requirement_id='s1', requirement_title='25分：质保期不少于3年',
        requirement_text='25分：质保期不少于3年', category='scoring', clause_required=False,
    ) is None


def _seed_plain_project(client):
    project = client.post('/v1/projects', json={'title': f'普通条款端到端-{uuid4().hex[:6]}'}).json()
    doc = Document()
    doc.add_heading('采购需求', 1)
    doc.add_paragraph('故障响应时间不超过2小时。')
    stream = io.BytesIO()
    doc.save(stream)
    uploaded = client.post(
        f'/v1/projects/{project["id"]}/documents',
        files={'file': ('tender.docx', stream.getvalue(), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
        data={'kind': 'tender'},
    ).json()
    version_id = uploaded['version']['id']
    requirement_repo.replace_drafts(
        project_id=project['id'],
        document_version_id=version_id,
        job_id=None,
        extractor_version='test-plain-contract-v1',
        user=USER,
        items=[{
            'category': 'technical',
            'title': '故障响应时间不超过2小时',
            'raw_text': '故障响应时间不超过2小时。',
            'normalized_value': '故障响应时间不超过2小时',
            'confidence': 0.95,
            'review_status': 'confirmed',
            'source_refs': [{'quote': '故障响应时间不超过2小时。', 'page': 1}],
        }],
    )
    client.post(f'/v1/projects/{project["id"]}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project["id"]}/outline/from-requirements',
        json={'document_version_id': version_id},
    ).json()
    bid_id = outline['bid_version']['id']
    client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    rows = client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()['rows']
    row = next(r for r in rows if r['requirement_title'] == '故障响应时间不超过2小时')
    sections = client.get(f'/v1/bid-versions/{bid_id}').json()['sections']
    section = next(s for s in sections if s['section_key'] == 'technical')
    return project['id'], bid_id, row, section


def test_http_ordinary_clause_bad_bodies_blocked_at_write_and_after_body_edit(client):
    project_id, bid_id, row, section = _seed_plain_project(client)
    for bad_body in (
        '我方完全响应招标文件的全部要求。',
        '我方承诺故障响应时间不超过8小时。',
        '我方提供绿色环保包装并负责回收。',
    ):
        saved = client.patch(
            f'/v1/bid-sections/{section["id"]}',
            json={'body_markdown': bad_body},
        )
        assert saved.status_code == 200, saved.text
        rejected = client.patch(
            f'/v1/requirement-responses/{row["id"]}',
            json={'section_id': section['id'], 'response_status': 'responded', 'missing_materials': []},
        )
        assert rejected.status_code == 400, (bad_body, rejected.text)
        assert '正式响应校验未通过' in rejected.json()['detail']

    # Mark responded legitimately first, then simulate post-response body edit introducing contradiction.
    good_saved = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': '我方承诺故障响应时间不超过1.5小时，安排专人7×24小时值班。'},
    )
    assert good_saved.status_code == 200
    confirmed = client.patch(
        f'/v1/requirement-responses/{row["id"]}',
        json={'section_id': section['id'], 'response_status': 'responded', 'missing_materials': []},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()['row']['formal_body_problem'] is None

    edited = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': '我方承诺故障响应时间不超过2小时。实际故障响应时间为8小时。'},
    )
    assert edited.status_code == 200
    matrix = client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()['rows']
    updated_row = next(r for r in matrix if r['id'] == row['id'])
    assert updated_row['response_status'] == 'responded'
    assert updated_row['formal_body_problem'] == 'non_substantive_clause'

    # Full downstream chain must reject without force: review -> approve -> check gate -> export.
    review = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'use_llm': False},
    )
    assert review.status_code == 201, review.text
    run_id = review.json()['id']
    target_high = [
        f for f in review.json()['findings']
        if f['requirement_item_id'] == row['requirement_item_id']
        and f['severity'] in {'high', 'critical'}
        and f['decision_status'] == 'open'
    ]
    assert len(target_high) >= 1, review.json()['findings']

    approved = client.post(
        f'/v1/review-runs/{run_id}/approve',
        json={'approval_status': 'approved', 'force': False, 'notes': '尝试零force批准'},
    )
    assert approved.status_code == 400, approved.text

    gate = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed', 'force_skip_high_risk': False},
    )
    assert gate.status_code == 400, gate.text

    export = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    )
    assert export.status_code in (400, 409), export.text

    # Restoring concrete compliant body + fresh review + zero-force approval/check/export all succeed.
    restored = client.patch(
        f'/v1/bid-sections/{section["id"]}',
        json={'body_markdown': '我方承诺故障响应时间不超过1.5小时，实际响应时间为1小时，安排专人7×24小时值班。'},
    )
    assert restored.status_code == 200
    for other in client.get(f'/v1/bid-versions/{bid_id}').json()['sections']:
        if not (other.get('body_markdown') or '').strip():
            filled = client.patch(
                f'/v1/bid-sections/{other["id"]}',
                json={'body_markdown': f'{other["title"]}：本章已按招标文件要求编制完整说明，内容完整。'},
            )
            assert filled.status_code == 200, filled.text
    review2 = client.post(
        f'/v1/projects/{project_id}/review-runs',
        json={'bid_version_id': bid_id, 'use_llm': False},
    )
    assert review2.status_code == 201, review2.text
    run2 = review2.json()
    remaining_high = [
        f for f in run2['findings']
        if f['severity'] in {'high', 'critical'} and f['decision_status'] == 'open'
    ]
    assert remaining_high == [], remaining_high
    approve2 = client.post(
        f'/v1/review-runs/{run2["id"]}/approve',
        json={'approval_status': 'approved', 'force': False},
    )
    assert approve2.status_code == 200, approve2.text
    gate2 = client.post(
        f'/v1/projects/{project_id}/stages/check',
        json={'status': 'passed'},
    )
    assert gate2.status_code == 200, gate2.text
    assert gate2.json()['status'] == 'passed' and gate2.json()['passed'] is True
    export2 = client.post(
        f'/v1/projects/{project_id}/export-jobs',
        json={'bid_version_id': bid_id},
    )
    assert export2.status_code == 202, export2.text