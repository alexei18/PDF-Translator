import asyncio
import json
import time

import httpx
import pytest

from app.engine import llm


def client(monkeypatch, answer):
    monkeypatch.setenv("LLM_BASE_URL", "http://model")
    monkeypatch.setenv("LLM_API_KEY", "test")
    c = llm.Client()
    c.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: answer(json.loads(r.content)["model"])))
    return c


def ok(text='{"a": 1}'):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 1, "total_tokens": 2}})


def ask(c, models=("one", "two")):
    return asyncio.run(c.json(list(models), "s", "u", {}))


def test_a_limited_model_is_replaced_at_once(monkeypatch):
    seen = []

    def answer(m):
        seen.append(m)
        return httpx.Response(429, json={"error": {"message": "Please retry in 50s."}}) if m == "one" else ok()
    t = time.monotonic()
    c = client(monkeypatch, answer)
    assert ask(c) == {"a": 1}
    assert ask(c) == {"a": 1}
    assert time.monotonic() - t < 3
    assert seen == ["one", "two", "two"], "and it is left alone until its limit is over"


def test_timeout_moves_on(monkeypatch):
    def answer(m):
        if m == "one":
            raise httpx.ReadTimeout("slow")
        return ok()
    assert ask(client(monkeypatch, answer)) == {"a": 1}


def test_bad_key_is_not_retried(monkeypatch):
    seen = []

    def answer(m):
        seen.append(m)
        return httpx.Response(401, json={"error": {"message": "API key not valid"}})
    with pytest.raises(llm.LLMError):
        ask(client(monkeypatch, answer))
    assert len(seen) == 1
