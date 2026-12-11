from __future__ import annotations

import json

import httpx
import pytest
from pydantic import BaseModel

from stockintel.llm.base import LLMError
from stockintel.llm.gateway import (
    LLMGateway,
    LLMOutputError,
    LLMUnavailable,
    inline_refs,
    parse_json_text,
    schema_for,
)
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate
from stockintel.llm.schemas import GenericFacts

CONFIG = {
    "default_backend": "ollama",
    "backends": {
        "ollama": {"kind": "ollama", "base_url": "http://llm.test:11434", "timeout_seconds": 10},
        "oai": {"kind": "openai_compatible", "base_url": "http://llm.test:8080/v1", "timeout_seconds": 10},
    },
    "tasks": {
        "extract": {"backend": "ollama", "model": "qwen3:4b", "temperature": 0.0, "num_ctx": 8192, "max_output_tokens": 1024},
        "plain": {"backend": "ollama", "model": "llama3.2:3b", "num_ctx": 4096, "max_output_tokens": 256},
        "oai_extract": {"backend": "oai", "model": "local-model", "num_ctx": 8192, "max_output_tokens": 512},
    },
    "embedding": {"backend": "ollama", "model": "bge-m3", "dimension": 4},
    "limits": {"llm_concurrency": 1, "max_section_tokens": 4000},
}


class Answer(BaseModel):
    name: str
    count: int


GOOD = {"facts": [{"key": "auditor", "value": "PwC", "evidence": {"quote": "audited by PwC", "page": 1}}]}


def ollama_reply(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={"model": "qwen3:4b", "message": {"role": "assistant", "content": content}, "done": True,
              "prompt_eval_count": 50, "eval_count": 20},
    )


def gateway(handler) -> tuple[LLMGateway, list[dict]]:
    calls: list[dict] = []

    def wrapped(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        calls.append({"path": req.url.path, "body": body})
        return handler(req, body)

    return LLMGateway(CONFIG, transport=httpx.MockTransport(wrapped)), calls


def test_ollama_structured_payload_and_think_false():
    gw, calls = gateway(lambda req, body: ollama_reply(json.dumps(GOOD)))
    out = gw.structured("extract", [{"role": "user", "content": "text"}], GenericFacts)
    assert out.facts[0].evidence.page == 1
    body = calls[0]["body"]
    assert calls[0]["path"] == "/api/chat"
    assert body["think"] is False  # qwen3 is a reasoning model
    assert body["format"]["type"] == "object" and "$defs" not in json.dumps(body["format"])
    assert body["options"] == {"temperature": 0.0, "num_ctx": 8192, "num_predict": 1024}
    assert body["stream"] is False
    assert "JSON schema" in body["messages"][0]["content"]  # schema also in the system message


def test_non_reasoning_model_gets_no_think_field():
    gw, calls = gateway(lambda req, body: ollama_reply("hello"))
    res = gw.complete("plain", [{"role": "user", "content": "hi"}])
    assert res.text == "hello" and res.prompt_tokens == 50
    assert "think" not in calls[0]["body"]


def test_think_field_rejected_is_retried_without_it():
    def handler(req, body):
        if "think" in body:
            return httpx.Response(400, json={"error": "model does not support thinking"})
        return ollama_reply('{"name": "x", "count": 1}')

    gw, calls = gateway(handler)
    assert gw.structured("extract", [{"role": "user", "content": "q"}], Answer).count == 1
    assert len(calls) == 2


def test_repair_retry_on_invalid_json():
    replies = iter(["<think>hmm</think> not json", '```json\n{"name": "ok", "count": 2}\n```'])
    gw, calls = gateway(lambda req, body: ollama_reply(next(replies)))
    res = gw.complete("extract", [{"role": "user", "content": "q"}], schema=Answer)
    assert res.data == {"name": "ok", "count": 2}
    assert res.raw["attempts"] == 2
    assert calls[1]["body"]["messages"][-1]["role"] == "user"
    assert "not valid" in calls[1]["body"]["messages"][-1]["content"]


def test_second_invalid_answer_raises():
    gw, _ = gateway(lambda req, body: ollama_reply('{"name": "x"}'))  # count missing
    with pytest.raises(LLMOutputError, match="count"):
        gw.structured("extract", [{"role": "user", "content": "q"}], Answer)


def test_connection_refused_is_unavailable():
    def handler(req, body):
        raise httpx.ConnectError("refused", request=req)

    gw, _ = gateway(handler)
    with pytest.raises(LLMUnavailable):
        gw.complete("plain", [{"role": "user", "content": "q"}])
    assert gw.is_available("plain") is False


def test_model_not_found_message():
    gw, _ = gateway(lambda req, body: httpx.Response(404, json={"error": "model 'qwen3:4b' not found"}))
    with pytest.raises(LLMError, match="ollama pull"):
        gw.complete("extract", [{"role": "user", "content": "q"}])


def test_prompt_too_long_is_refused():
    gw, calls = gateway(lambda req, body: ollama_reply("x"))
    with pytest.raises(LLMError, match="too long"):
        gw.complete("plain", [{"role": "user", "content": "word " * 20000}])
    assert calls == []


def test_openai_compatible_backend():
    def handler(req, body):
        assert req.url.path == "/v1/chat/completions"
        assert body["response_format"]["type"] == "json_schema"
        assert body["response_format"]["json_schema"]["name"] == "Answer"
        return httpx.Response(200, json={"model": "local-model", "choices": [
            {"message": {"content": '{"name": "a", "count": 3}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}})

    gw, _ = gateway(handler)
    res = gw.complete("oai_extract", [{"role": "user", "content": "q"}], schema=Answer)
    assert res.data["count"] == 3 and res.output_tokens == 5


def test_embed_and_dimension_check():
    gw, calls = gateway(lambda req, body: httpx.Response(200, json={"embeddings": [[0.1, 0.2, 0.3, 0.4]] * len(body["input"])}))
    vecs = gw.embed(["a", "b", "c"], batch_size=2)
    assert len(vecs) == 3 and calls[0]["path"] == "/api/embed" and len(calls) == 2
    bad, _ = gateway(lambda req, body: httpx.Response(200, json={"embeddings": [[0.1, 0.2]]}))
    with pytest.raises(LLMError, match="dimensions"):
        bad.embed(["a"])


def test_list_models_and_model_for():
    gw, _ = gateway(lambda req, body: httpx.Response(200, json={"models": [{"name": "qwen3:4b"}]}))
    assert gw.backend("ollama").list_models() == ["qwen3:4b"]
    assert gw.model_for("extract") == "qwen3:4b"
    with pytest.raises(LLMError, match="Unknown LLM task"):
        gw.model_for("nope")


def test_parse_json_and_inline_refs():
    assert parse_json_text("<think>x</think>\nResult: {\"a\": 1} thanks") == {"a": 1}
    with pytest.raises(ValueError):
        parse_json_text("no json here")
    flat = inline_refs(GenericFacts.model_json_schema())
    assert "$ref" not in json.dumps(flat)
    assert schema_for(GenericFacts)["properties"]["facts"]["items"]["properties"]["evidence"]["required"] == ["quote", "page"]


def test_prompt_version_is_stable_and_changes_with_text():
    a = PromptTemplate(name="t1", system="S " + EVIDENCE_RULES, user="{{ text }}")
    b = PromptTemplate(name="t1", system="S " + EVIDENCE_RULES, user="{{ text }}")
    c = PromptTemplate(name="t1", system="S2", user="{{ text }}")
    assert a.version == b.version != c.version
    assert len(a.version) <= 32 and a.version.startswith("t1-")
    msgs = a.render(text="hello")
    assert msgs[1] == {"role": "user", "content": "hello"}
    from jinja2 import UndefinedError

    with pytest.raises(UndefinedError):
        a.render()  # StrictUndefined


def test_schema_for_marks_top_level_fields_required():
    from pydantic import BaseModel, Field

    class Out(BaseModel):
        agency: str | None = None
        items: list[int] = Field(default_factory=list)

    assert schema_for(Out)["required"] == ["agency", "items"]


def test_openai_backend_retries_rate_limit(monkeypatch):
    import httpx

    from stockintel.llm import gateway as gw

    monkeypatch.setattr(gw.time, "sleep", lambda s: None)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(429, headers={"retry-after": "1"}, json={"error": {"message": "rate limit"}})
        return httpx.Response(200, json={"model": "m", "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]})

    be = gw.make_backend("cloud", {"kind": "openai_compatible", "base_url": "http://x/v1", "max_retries": 3},
                         transport=httpx.MockTransport(handler))
    resp = be._request("POST", "/chat/completions", json_body={})
    assert resp.status_code == 200 and len(calls) == 3


def test_api_key_from_env_prefers_environment(monkeypatch):
    from stockintel.llm import gateway as gw

    monkeypatch.setenv("SI_TEST_KEY", "from-env")
    assert gw.api_key_from_env("SI_TEST_KEY") == "from-env"
    assert gw.api_key_from_env(None) is None


def test_task_options_reach_ollama():
    import json

    import httpx

    from stockintel.llm.gateway import LLMGateway

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"model": "m", "message": {"content": "hi"}, "done": True})

    cfg = {"default_backend": "ollama", "backends": {"ollama": {"kind": "ollama", "base_url": "http://x"}},
           "tasks": {"extract": {"model": "m", "num_ctx": 8192, "max_output_tokens": 256, "options": {"num_gpu": 99}}}}
    LLMGateway(cfg, transport=httpx.MockTransport(handler)).complete("extract", [{"role": "user", "content": "hi"}])
    assert seen["options"]["num_gpu"] == 99 and seen["options"]["num_ctx"] == 8192
