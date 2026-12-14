import asyncio

from bid_agent.parsing.document_parser import BidDocumentSection
from bid_agent.services import analysis_engine


SECTIONS = [BidDocumentSection(
    index=1, title='商务要求', content='合同签订后 30 日内完成交付。', markdown='合同签订后 30 日内完成交付。', level=1,
)]


class FakeLLM:
    async def athink(self, _messages, stream=False):
        assert stream is False
        return '合同签订后 30 日内完成交付。'


def _common_patches(monkeypatch):
    monkeypatch.setattr(analysis_engine, '_build_global_context_async', lambda *_args: _global())
    monkeypatch.setattr(analysis_engine, '_run_qualification_prefilter_async', lambda **_kwargs: _hits())


async def _global():
    return '{}', '项目名称：统一引擎项目'


async def _hits():
    return []


def test_sync_and_stream_share_orchestration_and_persistence(monkeypatch):
    _common_patches(monkeypatch)
    monkeypatch.setattr(analysis_engine, 'structured_output_enabled', lambda: False)
    saved = {}

    def save(**kwargs):
        saved.update(kwargs)
        return {'project_id': kwargs['project_id'], 'document_id': kwargs['document_version_id']}

    monkeypatch.setattr(analysis_engine, 'save_analysis_result', save)
    result = asyncio.run(analysis_engine.analyze_sections(
        sections=SECTIONS,
        llm_client=FakeLLM(),
        stream_output=False,
        project_id='proj_demo',
        document_version_id='dv_demo',
        source_job_id='job_demo',
    ))
    assert result['project_overview'] == '项目名称：统一引擎项目'
    assert result['database_save']['project_id'] == 'proj_demo'
    assert saved['source_job_id'] == 'job_demo'
    assert result['business_content']


def test_structured_failure_degrades_only_the_failed_module(monkeypatch):
    _common_patches(monkeypatch)
    monkeypatch.setattr(analysis_engine, 'structured_output_enabled', lambda: True)
    monkeypatch.setattr(analysis_engine, 'save_analysis_result', lambda **_kwargs: {'project_id': 'p'})

    async def structured(_llm, field, _messages, _schema):
        if field == 'business_content':
            raise RuntimeError('invalid json')
        return f'{field} markdown', {'field': field}

    monkeypatch.setattr(analysis_engine, '_run_structured_job_async', structured)
    result = asyncio.run(analysis_engine.analyze_sections(
        sections=SECTIONS, llm_client=FakeLLM(), stream_output=False, persist=False,
    ))
    assert 'business_content' not in result['structured_extraction']
    assert result['structured_extraction']['technical_scoring_requirements']['field'] == 'technical_scoring_requirements'
    assert result['business_content']
    assert not result['database_save_error']


def test_image_task_is_cancelled_when_analysis_fails(monkeypatch):
    _common_patches(monkeypatch)
    monkeypatch.setattr(analysis_engine, 'structured_output_enabled', lambda: True)
    monkeypatch.setattr(
        analysis_engine,
        '_build_structured_analysis_jobs',
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('stop')),
    )
    state = {'cancelled': False}

    async def images(**_kwargs):
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            state['cancelled'] = True
            raise

    monkeypatch.setattr(analysis_engine, 'analyze_document_images', images)

    async def collect():
        return [
            event
            async for event in analysis_engine.stream_analysis(
                sections=SECTIONS,
                llm_client=FakeLLM(),
                image_document='tender.docx',
                persist=False,
            )
        ]

    events = asyncio.run(collect())
    assert state['cancelled'] is True
    assert '"type": "error"' in events[-1]
