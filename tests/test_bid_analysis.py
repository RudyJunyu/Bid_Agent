"""Bid analysis views: scoring structure, qualification/rejection risks, material gaps."""
import io

from docx import Document

from bid_agent.core.identity import Principal
from bid_agent.repositories import requirements as requirement_repo


def _seed_project(client):
    project = client.post('/v1/projects', json={'title': '投标分析样例项目'}).json()
    document = Document()
    document.add_heading('招标公告', 1)
    document.add_paragraph('项目名称：政务信息化运维项目。')
    stream = io.BytesIO()
    document.save(stream)
    uploaded = client.post(
        f'/v1/projects/{project["id"]}/documents',
        files={
            'file': (
                'tender.docx',
                stream.getvalue(),
                'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            ),
        },
        data={'kind': 'tender'},
    )
    assert uploaded.status_code == 201, uploaded.text
    version_id = uploaded.json()['version']['id']
    user = Principal('local', '__local__', True)
    requirement_repo.replace_drafts(
        project_id=project['id'],
        document_version_id=version_id,
        job_id=None,
        extractor_version='test-v1',
        user=user,
        items=[
            {
                'category': 'scoring',
                'title': '技术方案完整性',
                'raw_text': '技术方案完整性：实施方案完整、可操作性强得20分；内容一般得10分。',
                'normalized_value': '20分',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [],
            },
            {
                'category': 'scoring',
                'title': '类似项目业绩',
                'raw_text': '投标人提供2023年以来类似项目业绩合同，每提供1个得2分，最高得10分。',
                'normalized_value': '10分',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [],
            },
            {
                'category': 'scoring',
                'title': '项目团队能力',
                'raw_text': '项目经理具有PMP证书并提供社保证明的得5分，未提供不得分。',
                'normalized_value': '5分',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [],
            },
            {
                'category': 'qualification',
                'title': '营业执照',
                'raw_text': '投标人须提供有效的营业执照副本复印件并加盖公章。',
                'normalized_value': '提供有效营业执照',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [],
            },
            {
                'category': 'qualification',
                'title': '安全生产许可证',
                'raw_text': '投标人须具备有效的安全生产许可证。',
                'normalized_value': '提供有效安全生产许可证',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [],
            },
            {
                'category': 'rejection',
                'title': '报价超过最高限价',
                'raw_text': '投标报价超过最高限价的，作废标处理。',
                'normalized_value': '报价不得超过最高限价',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [],
            },
            {
                'category': 'technical',
                'title': '★故障响应时间',
                'raw_text': '★故障响应时间不超过2小时。',
                'normalized_value': '★故障响应时间不超过2小时',
                'confidence': 0.8,
                'review_status': 'confirmed',
                'source_refs': [],
            },
        ],
    )
    client.post(f'/v1/projects/{project["id"]}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project["id"]}/outline/from-requirements',
        json={'document_version_id': version_id},
    ).json()
    bid_id = outline['bid_version']['id']
    matrix = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert matrix.status_code == 200, matrix.text
    return project['id'], bid_id


def _seed_asset(client, project_id, *, category, title, tags, expires_on='2030-12-31', with_file=True):
    created = client.post('/v1/enterprise-assets', json={
        'category': category,
        'title': title,
        'status': 'active',
        'expires_on': expires_on,
        'tags': tags,
    })
    assert created.status_code == 201, created.text
    asset = created.json()
    if with_file:
        document = Document()
        document.add_heading(title, level=1)
        document.add_paragraph(f"预设测试附件材料：{'、'.join(tags)}（仅用于离线测试的虚构材料）。")
        stream = io.BytesIO()
        document.save(stream)
        uploaded = client.post(
            f'/v1/enterprise-assets/{asset["id"]}/versions',
            files={
                'file': (
                    'preset-proof.docx',
                    stream.getvalue(),
                    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                ),
            },
        )
        assert uploaded.status_code == 201, uploaded.text
    linked = client.post(f'/v1/projects/{project_id}/assets/{asset["id"]}/link')
    assert linked.status_code in (200, 201), linked.text
    return asset


def test_scoring_analysis_structures_tiers_proofs_and_sections(client):
    project_id, bid_id = _seed_project(client)
    _seed_asset(
        client, project_id,
        category='performance', title='政务云平台运维服务项目合同（2024年）',
        tags=['业绩', '合同', '类似项目'],
    )
    _seed_asset(
        client, project_id,
        category='personnel', title='PMP 项目经理证书（张三）',
        tags=['PMP', '项目经理', '社保'],
    )
    payload = client.get(f'/v1/bid-versions/{bid_id}/scoring-analysis').json()
    summary = payload['summary']
    assert summary['total_items'] == 3
    assert summary['total_score'] == 35.0
    assert summary['items_with_score'] == 3
    by_title = {row['title']: row for row in payload['items']}

    technical = by_title['技术方案完整性']
    assert technical['max_score'] == 20.0
    assert len(technical['tiers']) >= 2
    assert {tier['score'] for tier in technical['tiers']} >= {20.0, 10.0}
    assert technical['proof_requirements']
    assert technical['section_id']
    assert technical['section_has_body'] is False
    assert technical['gap_status'] == 'section_empty'

    performance = by_title['类似项目业绩']
    assert performance['max_score'] == 10.0
    assert len(performance['tiers']) >= 2
    assert any('合同' in item for item in performance['proof_requirements'])
    assert performance['asset_matches'], performance
    assert performance['gap_status'] == 'section_empty'

    team = by_title['项目团队能力']
    assert team['asset_matches']
    assert any('PMP' in (match.get('title') or '') for match in team['asset_matches'])
    assert team['gap_status'] == 'section_empty'


def test_risk_checklist_matches_assets_and_flags_expired_and_pending(client):
    project_id, bid_id = _seed_project(client)
    _seed_asset(
        client, project_id,
        category='qualification', title='营业执照（副本）',
        tags=['营业执照', '法人'],
    )
    _seed_asset(
        client, project_id,
        category='qualification', title='安全生产许可证（已过期）',
        tags=['安全生产许可证'], expires_on='2024-01-01',
    )
    payload = client.get(f'/v1/bid-versions/{bid_id}/risk-checklist').json()
    summary = payload['summary']
    assert summary['total'] == 3
    assert summary['by_category'] == {'qualification': 2, 'rejection': 1}
    by_title = {row['title']: row for row in payload['items']}

    license_row = by_title['营业执照']
    assert license_row['status'] == 'matched'
    assert license_row['matched_assets']
    assert any('营业执照' in item for item in license_row['required_materials'])

    safety = by_title['安全生产许可证']
    assert safety['status'] == 'expired_material'
    assert safety['expired_assets']
    assert '有效期' not in safety['action'] or '过期' in safety['action']

    price = by_title['报价超过最高限价']
    assert price['category'] == 'rejection'
    assert price['status'] == 'pending'
    assert any('最高限价' in item for item in price['required_materials'])


def test_material_gaps_combines_risk_scoring_and_asset_gaps(client):
    project_id, bid_id = _seed_project(client)
    _seed_asset(
        client, project_id,
        category='qualification', title='营业执照（副本）',
        tags=['营业执照', '法人'],
    )
    _seed_asset(
        client, project_id,
        category='qualification', title='安全生产许可证（已过期）',
        tags=['安全生产许可证'], expires_on='2024-01-01',
    )
    payload = client.get(f'/v1/bid-versions/{bid_id}/material-gaps').json()
    summary = payload['summary']
    assert summary['total'] >= 5
    assert summary['by_priority'].get('high', 0) >= 3
    assert summary['asset_gap_count'] == 1

    categories = {gap['category'] for gap in payload['gaps']}
    assert {'qualification', 'rejection', 'scoring'}.issubset(categories)
    priorities = [gap['priority'] for gap in payload['gaps']]
    assert priorities == sorted(priorities, key=lambda value: {'high': 0, 'medium': 1, 'low': 2}[value])

    # A missing-material decision on a technical requirement surfaces as a high gap when mandatory.
    matrix = client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()
    tech_row = next(row for row in matrix['rows'] if row['requirement_category'] == 'technical')
    patched = client.patch(
        f'/v1/requirement-responses/{tech_row["id"]}',
        json={'response_status': 'missing_material', 'missing_materials': ['故障响应承诺函']},
    )
    assert patched.status_code == 200, patched.text
    refreshed = client.get(f'/v1/bid-versions/{bid_id}/material-gaps').json()
    technical_gaps = [gap for gap in refreshed['gaps'] if gap['title'] == '★故障响应时间']
    assert technical_gaps
    assert technical_gaps[0]['status'] == 'missing_material'
    assert '故障响应承诺函' in technical_gaps[0]['missing_materials']


def test_analysis_views_require_project_access(client):
    project_id, bid_id = _seed_project(client)
    # Unknown bid version is a 404 rather than a 500.
    missing = client.get('/v1/bid-versions/bv_missing/scoring-analysis')
    assert missing.status_code == 404
    ok = client.get(f'/v1/bid-versions/{bid_id}/scoring-analysis')
    assert ok.status_code == 200