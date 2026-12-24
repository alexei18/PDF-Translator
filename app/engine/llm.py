"""Thin async client for OpenAI-compatible chat endpoints.

Gemini (API key), Gemini on Vertex AI (service account) and OpenAI-style
servers all speak this dialect, so one small client covers them.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import time
from dataclasses import dataclass, field

import httpx

log = logging.getLogger(__name__)

# USD per 1M tokens (input, output). Google list prices, December 2026.
PRICES = {
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3-flash-preview": (0.50, 3.00),
    "gemini-3.6-flash": (1.50, 7.50),
    "gemini-3.8-flash": (1.50, 7.50),
    "gemini-4-hydrogen": (1.50, 7.50),
    "gemini-4-neon": (3.00, 15.00),
    "gemini-4-carbon": (4.00, 20.00),
}


class LLMError(RuntimeError):
    pass


class QuotaError(LLMError):
    pass


@dataclass
class Usage:
    calls: int = 0
    input: int = 0
    output: int = 0
    cost: float = 0.0
    models: dict = field(default_factory=dict)

    def add(self, model: str, inp: int, out: int):
        p = PRICES.get(model.split("/")[-1], (0.0, 0.0))
        self.calls += 1
        self.input += inp
        self.output += out
        self.cost += (inp * p[0] + out * p[1]) / 1e6
        self.models[model] = self.models.get(model, 0) + 1


class Client:
    def __init__(self, concurrency: int | None = None):
        self.project = os.environ.get("GOOGLE_CLOUD_PROJECT")
        self.key = os.environ.get("GEMINI_API_KEY")
        self.base = os.environ.get("LLM_BASE_URL")
        self.sem = asyncio.Semaphore(concurrency or int(os.environ.get("LLM_CONCURRENCY", "6")))
        self.usage = Usage()
        self.limited: dict[str, float] = {}     # model -> when its rate limit is over
        self._token = None
        self._exp = 0.0
        self.vertex = False
        if self.base:
            self.key = os.environ.get("LLM_API_KEY", self.key)
        elif self.key:
            self.base = "https://generativelanguage.googleapis.com/v1beta/openai"
        elif self.project:
            loc = os.environ.get("GOOGLE_CLOUD_LOCATION", "global")
            host = "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"
            self.base = f"https://{host}/v1/projects/{self.project}/locations/{loc}/endpoints/openapi"
            self.vertex = True
        else:
            raise LLMError("No translation provider configured: set GEMINI_API_KEY or GOOGLE_CLOUD_PROJECT")
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=15))

    async def close(self):
        await self.http.aclose()

    async def _auth(self) -> str:
        if not self.vertex:
            return self.key or ""
        if time.time() > self._exp - 120:
            def refresh():
                import google.auth
                from google.auth.transport.requests import Request
                cred, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
                cred.refresh(Request())
                return cred
            c = await asyncio.to_thread(refresh)
            self._token = c.token
            self._exp = c.expiry.timestamp() if c.expiry else time.time() + 1800
        return self._token

    async def json(self, models: list[str], system: str, user, schema: dict, effort: str | None = "low",
                   max_tokens: int = 32000, attempts: int = 7):
        """Structured completion; walks down `models` when one is overloaded."""
        last: Exception | None = None
        at = fails = 0          # current model, failures of it in a row
        # a healthy answer is quick; a stuck request is better asked again
        patience = 20 + len(str(user)[:20000]) / 250 if effort == "minimal" else 40 + min(60, len(str(user)[:20000]) / 200)
        for n in range(attempts):
            for _ in models:        # skip models that have just reported their limit
                if self.limited.get(models[at % len(models)], 0) <= time.monotonic():
                    break
                at += 1
            else:
                await asyncio.sleep(max(0.0, min(65.0, min(self.limited[m] for m in models) - time.monotonic())) + random.random())
            model = models[at % len(models)]
            body = {
                "model": ("google/" + model) if self.vertex and "/" not in model else model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}},
                "max_tokens": max_tokens,
            }
            if effort:
                body["reasoning_effort"] = effort
            try:
                async with self.sem:
                    r = await self.http.post(f"{self.base}/chat/completions", json=body,
                                             headers={"Authorization": f"Bearer {await self._auth()}"},
                                             timeout=httpx.Timeout(patience, connect=15))
                if r.status_code == 200:
                    d = r.json()
                    u = d.get("usage") or {}
                    inp = u.get("prompt_tokens", 0)
                    self.usage.add(model, inp, max(u.get("total_tokens", 0) - inp, u.get("completion_tokens", 0)))
                    ch = d["choices"][0]
                    txt = ch["message"].get("content") or ""
                    if ch.get("finish_reason") == "length":
                        raise LLMError("truncated")
                    return json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", txt.strip()))
                text = r.text[:600]
                if r.status_code in (400, 401, 403, 404) and "quota" not in text.lower():
                    if r.status_code == 404 and len(models) > 1:
                        models = [m for m in models if m != model]
                        last = LLMError(f"{model} unavailable")
                        continue
                    raise PermissionError(f"{r.status_code}: {_message(text)}")
                last = QuotaError(_message(text)) if r.status_code == 429 else LLMError(f"{r.status_code}: {_message(text)}")
                wait = min(40, 1.5 * 2 ** n) + random.random()
                fails += 1
                if r.status_code == 429:
                    m = re.search(r"retry in ([\d.]+)s", r.text)
                    self.limited[model] = time.monotonic() + (min(65.0, float(m.group(1)) + 1) if m else wait)
                    wait = 0.1
                elif fails > 1:
                    at, fails = at + 1, 0
                log.warning("%s -> %s, retry in %.1fs", model, r.status_code, wait)
            except (httpx.HTTPError, json.JSONDecodeError, KeyError, IndexError) as e:
                last = LLMError(f"{type(e).__name__}: {e}")
                fails += 1
                if fails > 1 or isinstance(e, httpx.TimeoutException):
                    at, fails = at + 1, 0
                wait = 0.5 if fails == 0 else 1.5 * 2 ** min(n, 4)
                log.warning("%s -> %s", model, last)
            except PermissionError as e:
                raise LLMError(str(e)) from e
            if n < attempts - 1:
                await asyncio.sleep(wait)
        raise last or LLMError("no answer")


def _message(text: str) -> str:
    m = re.search(r'"message":\s*"((?:[^"\\]|\\.)*)', text)
    return (m.group(1) if m else text)[:300]
