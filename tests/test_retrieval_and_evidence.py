"""B10 retrieval eval + B12 evidence-constrained section generation."""
import io

import pytest
from docx import Document

from bid_agent.core.identity import Principal
from bid_agent.repositories import requirements as requirement_repo
from bid_agent.services import evidence_search


def _seed(client):
    project = client.post('/v1/projects', json={'title': '检索与成章样例'}).json()
    document = Document()
    document.add_heading('资格要求', 1)
    document.add_paragraph('投标人须具备有效的质量管理体系认证证书。')
    document.add_paragraph('技术方案完整性 20分。')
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
    version = uploaded.json()['version']
    user = Principal('local', '__local__', True)
    requirement_repo.replace_drafts(
        project_id=project['id'],
        document_version_id=version['id'],
        job_id=None,
        extractor_version='test-v1',
        user=user,
        items=[
            {
                'category': 'qualification',
                'title': '质量管理体系认证',
                'raw_text': '投标人须具备有效的质量管理体系认证证书。',
                'normalized_value': '须具备有效的质量管理体系认证证书',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [{'quote': '投标人须具备有效的质量管理体系认证证书。', 'page': 1}],
            },
            {
                'category': 'scoring',
                'title': '技术方案完整性',
                'raw_text': '技术方案完整性 20分',
                'normalized_value': '20分',
                'confidence': 0.9,
                'review_status': 'confirmed',
                'source_refs': [{'quote': '技术方案完整性 20分', 'page': 1}],
            },
        ],
    )
    client.post(f'/v1/projects/{project["id"]}/stages/requirements', json={'status': 'passed'})
    outline = client.post(
        f'/v1/projects/{project["id"]}/outline/from-requirements',
        json={'document_version_id': version['id']},
    )
    assert outline.status_code == 200, outline.text
    bid = outline.json()['bid_version']
    client.post(f'/v1/bid-versions/{bid["id"]}/response-matrix/rebuild')
    return project['id'], version['id'], bid


def test_search_requires_project_access_and_returns_hits(client):
    project_id, _version_id, bid = _seed(client)
    rebuilt = client.post(f'/v1/projects/{project_id}/indexes/rebuild', json={'notes': '测试'})
    assert rebuilt.status_code == 200, rebuilt.text
    assert rebuilt.json()['chunk_count'] >= 1
    searched = client.post(
        f'/v1/projects/{project_id}/search',
        json={'query': '质量管理体系认证', 'limit': 5},
    )
    assert searched.status_code == 200, searched.text
    assert searched.json()['hits']
    assert searched.json()['hits'][0]['project_id'] == project_id

    # Eval recall using the top hit id as relevant.
    top_id = searched.json()['hits'][0]['id']
    evaluated = client.post(
        f'/v1/projects/{project_id}/retrieval-eval',
        json={'k': 5, 'cases': [{'query': '质量管理体系认证', 'relevant_ids': [top_id]}]},
    )
    assert evaluated.status_code == 200, evaluated.text
    assert evaluated.json()['recall_at_k'] == 1.0
    assert bid['id']


def test_retrieval_eval_builds_corpus_only_once(client, monkeypatch):
    project_id, _version_id, _bid = _seed(client)
    original = evidence_search._build_corpus
    calls = []

    def counted(project, user):
        calls.append(project)
        return original(project, user)

    monkeypatch.setattr(evidence_search, '_build_corpus', counted)
    evaluated = client.post(
        f'/v1/projects/{project_id}/retrieval-eval',
        json={'k': 5, 'cases': [
            {'query': '质量管理体系认证', 'relevant_ids': []},
            {'query': '技术方案完整性', 'relevant_ids': []},
        ]},
    )
    assert evaluated.status_code == 200, evaluated.text
    assert evaluated.json()['case_count'] == 2
    assert calls == [project_id]


def test_search_is_read_only_and_marks_stale_index_until_writer_rebuilds(client, monkeypatch):
    from bid_agent.repositories import indexes
    from bid_agent.services import vector_index

    project_id, version_id, _bid = _seed(client)
    user = Principal('local', '__local__', True)
    before_count = len(indexes.list_versions(project_id, user))

    first = client.post(f'/v1/projects/{project_id}/search', json={'query': '质量管理体系认证'})
    assert first.status_code == 200, first.text
    assert first.json()['index_version_id'] is None
    assert first.json()['index_stale'] is True
    assert first.json()['index_status'] == 'not_built'
    assert len(indexes.list_versions(project_id, user)) == before_count

    built = client.post(f'/v1/projects/{project_id}/indexes/rebuild', json={})
    assert built.status_code == 200, built.text
    persisted_id = built.json()['index_version']['id']
    fresh = client.post(f'/v1/projects/{project_id}/search', json={'query': '质量管理体系认证'})
    assert fresh.json()['index_version_id'] == persisted_id
    assert fresh.json()['index_stale'] is False
    assert fresh.json()['index_status'] == 'ready'

    item = requirement_repo.list_for_version(version_id, user)[0]
    requirement_repo.update_review(
        item['id'], 'confirmed', '须具备最新的质量管理体系认证证书', user,
    )
    # Read-only search (and read-only load of vectors) must not call save() or create versions.
    def forbidden_save(*args, **kwargs):
        raise AssertionError('search must not write vector index files')

    monkeypatch.setattr(vector_index, 'save', forbidden_save)
    second = client.post(f'/v1/projects/{project_id}/search', json={'query': '最新的质量管理体系认证'})
    assert second.status_code == 200, second.text
    assert second.json()['index_version_id'] is None
    assert second.json()['index_stale'] is True
    assert second.json()['index_status'] == 'stale'
    assert second.json()['hits']
    assert '最新的质量管理体系认证' in second.json()['hits'][0]['text']
    assert len(indexes.list_versions(project_id, user)) == before_count + 1

    monkeypatch.undo()
    rebuilt = client.post(f'/v1/projects/{project_id}/indexes/rebuild', json={})
    assert rebuilt.status_code == 200, rebuilt.text
    rebuilt_id = rebuilt.json()['index_version']['id']
    third = client.post(f'/v1/projects/{project_id}/search', json={'query': '最新的质量管理体系认证'})
    assert third.json()['index_version_id'] == rebuilt_id
    assert third.json()['index_stale'] is False


def test_llm_section_rejects_comment_only_output():
    from bid_agent.services import evidence_section

    class CommentOnlyLLM:
        def think(self, messages, **kwargs):
            return '<!--内部备注-->'

    with pytest.raises(ValueError, match='模型返回空内容或无效正文'):
        evidence_section.draft_section_with_llm('技术方案', {'items': [], 'assets': []}, CommentOnlyLLM())

    assert evidence_section._has_effective_content('<!--内部备注-->') is False
    assert evidence_section._has_effective_content('<!--\n内部备注\n-->') is False
    assert evidence_section._has_effective_content('<!--备注-->\n【待补充】') is False
    assert evidence_section._has_effective_content('<!--备注-->\n实际正文内容。') is True


def test_llm_section_prompt_requires_preserving_existing_facts():
    from bid_agent.services import evidence_section

    class FakeLLM:
        def __init__(self):
            self.messages = None

        def think(self, messages, **kwargs):
            self.messages = messages
            return '## 资格证明文件\n\n证书编号：CN-2026-001\n\n【待补充】盖章页页码。'

    fake = FakeLLM()
    body = evidence_section.draft_section_with_llm(
        '资格证明文件',
        {
            'items': [],
            'assets': [{
                'title': 'ISO 9001 质量管理体系认证证书',
                'category': 'qualification',
                'certificate_no': 'CN-2026-001',
                'expires_on': '2028-12-31',
            }],
        },
        fake,
    )
    system_prompt = fake.messages[0]['content']
    assert '必须原样沿用' in system_prompt
    assert '不得改写、删减或写成【待补充】' in system_prompt
    assert '只有材料里确实没有、且正文必须填写的具体信息才在该处写成【待补充】' in system_prompt
    assert '不要另列通用“待补充清单”' in system_prompt
    assert 'CN-2026-001' in fake.messages[1]['content']
    assert 'CN-2026-001' in body
    assert '【待补充】' in body


def test_compose_section_body_omits_boilerplate_placeholders_when_evidence_is_complete():
    from bid_agent.services import evidence_section

    body = evidence_section._compose_markdown(
        title='技术方案',
        evidence={
            'items': [{
                'title': '技术参数',
                'value': '满足要求',
                'quotes': [{'quote': '原文摘录', 'page': 2, 'section_path': []}],
                'response_status': 'mapped',
            }],
            'assets': [{
                'title': 'ISO9001 证书',
                'category': 'qualification',
                'certificate_no': 'CN-1',
                'expires_on': '2028-12-31',
                'evidence_quotes': [{'quote': '证书原文', 'page': 1}],
            }],
        },
    )
    assert '【待补充】' not in body
    assert '待补充清单' not in body

    # Missing quotes or asset numbers are notes, not generic placeholder spam.
    notes_only = evidence_section._compose_markdown(
        title='技术方案',
        evidence={
            'items': [{'title': '技术参数', 'value': '满足要求', 'quotes': [], 'response_status': 'mapped'}],
            'assets': [{'title': '模板素材', 'category': 'template'}],
        },
    )
    assert '【待补充】' not in notes_only
    assert '暂无来源摘录' in notes_only


def test_generate_section_from_evidence_uses_evidence_without_boilerplate_placeholders(client):
    project_id, _version_id, bid = _seed(client)
    technical = next(item for item in bid['sections'] if item['section_key'] == 'technical')
    generated = client.post(
        f'/v1/bid-sections/{technical["id"]}/generate-from-evidence',
        json={'overwrite': True, 'mark_generate_gate': True},
    )
    assert generated.status_code == 200, generated.text
    body = generated.json()['section']['body_markdown']
    assert '技术方案完整性' in body
    assert '不作推断或编造' in body
    assert '待补充清单' not in body
    assert generated.json()['evidence_summary']['pending_placeholders'] == 0


@pytest.mark.parametrize(
    'model_output',
    ['', '   \n\t ', '```markdown\n```', '## 技术方案', '# 技术方案\n### 响应说明',
     '**', '---\n***', '【待补充】', '## 技术方案\n\n【待补充】\n- 【待补充】'],
)
def test_draft_section_with_llm_rejects_empty_or_markup_only_output(model_output):
    from bid_agent.services import evidence_section

    class EmptyLLM:
        def think(self, messages, **kwargs):
            return model_output

    with pytest.raises(ValueError, match='空内容或无效正文'):
        evidence_section.draft_section_with_llm(
            '技术方案',
            {'items': [], 'assets': []},
            EmptyLLM(),
        )


def test_compose_clause_blocks_missing_proof_material_and_marks_draft():
    from bid_agent.services import evidence_section

    body = evidence_section._compose_markdown(
        title='技术响应与实施方案',
        evidence={
            'items': [{
                'id': 'req_clause_1',
                'title': '★设备具有离线借还书功能投标文件中提供软件著作权登记证书扫描件',
                'value': '★设备具有离线借还书功能，投标文件中提供软件著作权登记证书扫描件。',
                'category': 'technical',
                'response_status': 'drafted',
                'quotes': [{'quote': '★设备具有离线借还书功能，投标文件中提供软件著作权登记证书扫描件。', 'page': 3}],
                'scope': {'scope': 'single', 'packages': ['第2包'], 'package_label': '第2包'},
            }],
            'assets': [{'id': 'a_tpl', 'title': '运维服务方案模板素材', 'category': 'template'}],
        },
    )
    assert '第2包' in body
    assert '待补材料**：软件著作权登记证书' in body
    assert '草稿（待人工核对确认）' in body
    assert '已响应（人工确认）' not in body
    assert '【待补充】' not in body


def test_compose_clause_links_material_asset_without_claiming_confirmed():
    from bid_agent.services import evidence_section

    body = evidence_section._compose_markdown(
        title='资格证明文件',
        evidence={
            'items': [{
                'title': '★具备质量管理体系认证证书',
                'value': '投标人须提供有效的质量管理体系认证证书。',
                'category': 'qualification',
                'response_status': 'drafted',
                'quotes': [{'quote': '投标人须提供有效的质量管理体系认证证书。', 'page': 1}],
                'scope': {'scope': 'unknown', 'packages': [], 'pending': True},
            }],
            'assets': [{
                'id': 'a_iso',
                'title': 'ISO9001 质量管理体系认证证书',
                'category': 'qualification',
                'certificate_no': 'CN-ASSET-2026-0088',
                'expires_on': '2028-12-31',
                'latest_version': {'version': 1},
                'evidence_quotes': [{
                    'quote': '质量管理体系认证证书\n证书编号：CN-ASSET-2026-0088\n认证范围：政务云运维服务质量管理体系',
                    'page': 1,
                }],
            }],
        },
    )
    assert '包号未识别（待人工确认）' in body
    assert '可关联材料（质量管理体系认证证书（ISO9001），需人工核对是否满足条款全部条件）' in body
    assert '证书编号：CN-ASSET-2026-0088' in body
    assert '附件 v1' in body
    assert '草稿（待人工核对确认）' in body


def test_required_material_rules_avoid_false_proof_demands():
    from bid_agent.core.proof_materials import required_materials_for_text

    assert required_materials_for_text('合同金额的10%的履约保证金') == []
    assert required_materials_for_text('被吊销许可证或者执照的，其投标无效') == []
    labels = [item['label'] for item in required_materials_for_text('投标文件中提供功能截图证明')]
    assert labels == ['功能截图证明']


def test_semantic_asset_matching_crosses_legacy_category_filter():
    from bid_agent.services import enterprise_assets

    usable = [
        {
            'id': 'a_iso', 'title': 'ISO9001 质量管理体系认证证书',
            'category': 'qualification', 'usable': True, 'tags': ['ISO9001'],
        },
        {
            'id': 'a_audit', 'title': '2024年度财务审计报告',
            'category': 'financial', 'usable': True, 'tags': ['审计报告'],
        },
        {
            'id': 'a_contract', 'title': '政务云平台运维服务项目合同（2024年）',
            'category': 'performance', 'usable': True, 'tags': ['运维服务'],
        },
        {
            'id': 'a_expired', 'title': '安全生产许可证（已过期）',
            'category': 'qualification', 'usable': False, 'tags': ['安全生产'],
        },
    ]
    iso = enterprise_assets.match_assets_for_requirement(
        {'category': 'qualification', 'title': '具备质量管理体系认证', 'normalized_value': ''}, usable,
    )
    assert [item['id'] for item in iso] == ['a_iso']
    audit = enterprise_assets.match_assets_for_requirement(
        {'category': 'qualification', 'title': '提供财务审计报告', 'normalized_value': ''}, usable,
    )
    assert [item['id'] for item in audit] == ['a_audit']
    performance = enterprise_assets.match_assets_for_requirement(
        {'category': 'scoring', 'title': '业绩（第1包）', 'raw_text': '每提供一个得1分，提供合同扫描件'}, usable,
    )
    assert 'a_contract' in [item['id'] for item in performance]
    expired = enterprise_assets.match_assets_for_requirement(
        {'category': 'qualification', 'title': '安全生产许可证', 'normalized_value': ''}, usable,
    )
    assert expired == []


def test_draft_section_with_llm_accepts_substantive_output():
    from bid_agent.services import evidence_section

    class GoodLLM:
        def think(self, messages, **kwargs):
            return '## 技术方案\n\n我们提供 7×24 小时运维值班服务。'

    body = evidence_section.draft_section_with_llm(
        '技术方案', {'items': [], 'assets': []}, GoodLLM(),
    )
    assert '7×24 小时运维值班服务' in body


def test_compose_clause_response_targets_quantified_and_standard_requirements():
    from bid_agent.services import evidence_section

    body = evidence_section._compose_markdown(
        title='技术响应与实施方案',
        evidence={
            'items': [{
                'title': '★设备平均无故障时间不低于14000小时且符合GB/T5080.7-1986标准投标文件中提供第三方检测机构出具的带有CNAS标识的检测报告',
                'value': '★设备平均无故障时间不低于14000小时且符合GB/T5080.7-1986标准，投标文件中提供第三方检测机构出具的带有CNAS标识的检测报告。',
                'category': 'technical',
                'response_status': 'drafted',
                'quotes': [{'quote': '★设备平均无故障时间不低于14000小时。', 'page': 6}],
                'scope': {'scope': 'single', 'packages': ['第1包'], 'package_label': '第1包'},
                'is_clause': True,
            }],
            'assets': [],
        },
    )
    assert '14000小时' in body
    assert '技术指标与检测响应' in body
    assert 'GB/T5080.7-1986' in body
    assert 'CNAS 或 CMA' in body
    assert '响应安排' not in body
    assert '检测项目应覆盖' not in body
    assert '待补材料**：第三方检测报告（带CNAS或CMA标识）' in body
    assert '草稿（待人工核对确认）' in body


def test_scoring_scope_legacy_group_and_unscoped_section_allowed_but_clause_blocked():
    from bid_agent.core.package_scope import requirement_scope, section_scope_info
    from bid_agent.services.evidence_section import row_scope_allowed

    legacy_score = requirement_scope({
        'field_key': 'score:评分表1:f610114f34',
        'title': '运维方案',
        'category': 'scoring',
    })
    assert legacy_score['scope'] == 'unrestricted'
    scoring_row = {
        'requirement_field_key': 'score:第2包:abc',
        'requirement_category': 'scoring',
        'section_link_source': 'auto',
    }
    unscoped = section_scope_info('服务方案（5分）')
    assert row_scope_allowed(scoring_row, unscoped) is True
    clause_row = {
        'requirement_field_key': 'clause:第1包:★:abc',
        'requirement_category': 'technical',
        'section_link_source': 'auto',
    }
    assert row_scope_allowed(clause_row, unscoped) is False
    pkg2_scoring = section_scope_info('服务方案（第2包）')
    pkg1_scoring_row = {
        'requirement_field_key': 'score:第1包:abc',
        'requirement_category': 'scoring',
        'section_link_source': 'auto',
    }
    assert row_scope_allowed(pkg1_scoring_row, pkg2_scoring) is False


def test_rebuild_protects_preserved_legacy_link_on_old_explicit_empty_manual_fields(client):
    from bid_agent.repositories import responses as response_repo
    from bid_agent.repositories.platform import transaction
    from bid_agent.services import response_matrix

    project_id, _version_id, bid = _seed(client)
    user = Principal('local', '__local__', True)
    technical = next(item for item in bid['sections'] if item['section_key'] == 'technical')
    rows = response_repo.list_for_bid(bid['id'], user)
    target = next(
        row for row in rows
        if row.get('requirement_item_id')
        and row.get('requirement_category') != 'scoring'
    )
    # Simulate an older row whose link was preserved before provenance tracking
    # existed and therefore stored an explicit empty manual_fields_json array.
    with transaction(immediate=True) as conn:
        conn.execute(
            'UPDATE requirement_responses SET section_id=?, manual_fields_json=? '
            'WHERE bid_version_id=? AND requirement_item_id=?',
            (technical['id'], '[]', bid['id'], target['requirement_item_id']),
        )
    preserved = dict(target)
    preserved.update({
        'section_id': technical['id'],
        'section_link_source': 'legacy',
        'requirement_field_key': 'clause:第1包:★:legacy-demo',
        'requirement_category': 'technical',
    })
    response_repo.replace_matrix(
        project_id=project_id,
        bid_version_id=bid['id'],
        user=user,
        rows=[preserved],
    )
    after = next(
        row for row in response_repo.list_for_bid(bid['id'], user)
        if row.get('requirement_item_id') == target['requirement_item_id']
    )
    assert after['section_id'] == technical['id']
    assert 'section_id' in (after.get('manual_fields') or [])

    # A second rebuild keeps the preserved link through the manual path instead
    # of dropping it back to auto and shutting the clause out of generation.
    rebuilt = response_matrix.rebuild_matrix(bid['id'], user)
    again = next(
        row for row in rebuilt['rows']
        if row.get('requirement_item_id') == target['requirement_item_id']
    )
    assert again['section_id'] == technical['id']
    assert again['section_link_source'] in {'manual', 'legacy'}
