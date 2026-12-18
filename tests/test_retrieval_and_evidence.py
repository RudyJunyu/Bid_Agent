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


def test_search_refreshes_index_version_when_corpus_changes(client):
    project_id, version_id, _bid = _seed(client)
    first = client.post(f'/v1/projects/{project_id}/search', json={'query': '质量管理体系认证'})
    assert first.status_code == 200, first.text
    old_index_id = first.json()['index_version_id']
    item = requirement_repo.list_for_version(version_id, Principal('local', '__local__', True))[0]
    requirement_repo.update_review(
        item['id'], 'confirmed', '须具备最新的质量管理体系认证证书', Principal('local', '__local__', True),
    )
    second = client.post(f'/v1/projects/{project_id}/search', json={'query': '最新的质量管理体系认证'})
    assert second.status_code == 200, second.text
    assert second.json()['index_version_id'] != old_index_id
    assert second.json()['hits']
    assert '最新的质量管理体系认证' in second.json()['hits'][0]['text']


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


def test_draft_section_with_llm_accepts_substantive_output():
    from bid_agent.services import evidence_section

    class GoodLLM:
        def think(self, messages, **kwargs):
            return '## 技术方案\n\n我们提供 7×24 小时运维值班服务。'

    body = evidence_section.draft_section_with_llm(
        '技术方案', {'items': [], 'assets': []}, GoodLLM(),
    )
    assert '7×24 小时运维值班服务' in body
