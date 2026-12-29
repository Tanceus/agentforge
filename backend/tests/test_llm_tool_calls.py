"""Some models attach extra data to a tool call and refuse the next request if it does not come back."""

import json

import httpx

from app.config import get_settings
from app.integrations.llm import OpenAICompatibleLLM
from app.services.executor import _append_tool_messages

CALL = {
    "id": "call_abc",
    "type": "function",
    "function": {"name": "text_transform", "arguments": '{"operation": "trim", "text": " x "}'},
    "extra_content": {"google": {"thought_signature": "c2lnbmF0dXJl"}},
}


def _decide(monkeypatch, *calls):
    monkeypatch.setattr(get_settings(), "llm_api_key", "test-key")
    body = {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": list(calls)}}]}
    client = httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=body)))
    return OpenAICompatibleLLM(client).complete([], ["text_transform"], 1, {}, "any-model")


def test_the_model_gets_its_own_tool_call_back_unchanged(monkeypatch):
    messages = []
    _append_tool_messages(messages, _decide(monkeypatch, CALL), {"result": "x"})
    assert messages[0]["tool_calls"] == [CALL]
    assert messages[1] == {"role": "tool", "tool_call_id": "call_abc", "content": json.dumps({"result": "x"})}


def test_a_tool_call_without_an_id_still_matches_its_answer(monkeypatch):
    messages = []
    _append_tool_messages(messages, _decide(monkeypatch, {**CALL, "id": ""}), {})
    assert messages[0]["tool_calls"][0]["id"] == messages[1]["tool_call_id"] != ""
