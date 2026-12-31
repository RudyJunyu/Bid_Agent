import pytest

from bid_agent.infrastructure.json_repair import JsonRepairError, repair_json


def test_repair_json_from_fenced_and_think_tags():
    raw = '<think>reasoning</think>\n```json\n{"ok": true, "n": 1}\n```'
    assert repair_json(raw) == {'ok': True, 'n': 1}


def test_repair_json_balanced_object_in_prose():
    raw = '结果如下：{"items":[{"title":"保证金","severity":"high"}]} 结束'
    data = repair_json(raw)
    assert data['items'][0]['title'] == '保证金'


def test_repair_json_raises_without_llm_fallback():
    try:
        repair_json('not json at all', repair_chat_fn=None, max_llm_attempts=0)
        assert False, 'expected JsonRepairError'
    except JsonRepairError:
        pass


def test_repair_json_ignores_unbalanced_brackets_inside_strings():
    raw = '前缀说明 {"content": "模板 { 未闭合 }} [ 待填", "items": [{"a": 1}]} 后缀'
    data = repair_json(raw)
    assert data['content'] == '模板 { 未闭合 }} [ 待填'
    assert data['items'] == [{'a': 1}]


def test_repair_json_handles_escaped_quotes_inside_strings():
    raw = r'前缀 {"text": "她说 \"{你好}\" 然后", "n": 2} 后缀'
    data = repair_json(raw)
    assert data == {'text': '她说 "{你好}" 然后', 'n': 2}


def test_repair_json_closes_truncated_json_without_calling_llm():
    def forbidden_llm(_prompt: str) -> str:
        raise AssertionError('deterministic repair must run before LLM fallback')

    outside = '{"items": [{"title": "A"}, {"title": "B"}'
    data = repair_json(outside, repair_chat_fn=forbidden_llm)
    assert data['items'][0]['title'] == 'A'
    assert data['items'][1]['title'] == 'B'

    inside = '{"items": [{"title": "完整"}, {"title": "未闭合标题'
    data2 = repair_json(inside, repair_chat_fn=forbidden_llm)
    assert data2 == {'items': [{'title': '完整'}, {'title': '未闭合标题'}]}


def test_repair_json_trailing_comma_strip_preserves_string_content():
    raw = '说明 {"a": 1, "b": [2, 3,], "keep": "x,}"}'
    data = repair_json(raw, max_llm_attempts=0)
    assert data == {'a': 1, 'b': [2, 3], 'keep': 'x,}'}


def test_repair_json_llm_fallback_and_failure_reason():
    with pytest.raises(JsonRepairError, match='LLM repair did not yield valid JSON'):
        repair_json('%%% not json %%%', repair_chat_fn=lambda _p: 'still bad', max_llm_attempts=2)
    assert repair_json('%%% not json %%%', repair_chat_fn=lambda _p: '{"fixed": true}') == {'fixed': True}
