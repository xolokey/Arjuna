"""Provider-agnostic LLM client returning validated Pydantic objects.

Reliability rules (the orchestrator must never stall on the LLM):
  * every call has a hard timeout,
  * output is parsed as JSON and validated against a Pydantic schema,
    with one corrective retry on invalid output,
  * a circuit breaker skips the LLM for a cool-down after repeated failures,
  * any failure raises LLMUnavailable so callers fall back to rule-based logic.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Optional, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ..config import Settings

log = logging.getLogger("llm")
T = TypeVar("T", bound=BaseModel)


class LLMUnavailable(Exception):
    pass


class _Transport(Protocol):
    name: str
    model: str

    async def complete(self, system: str, prompt: str) -> str: ...


class GeminiTransport:
    name = "gemini"

    def __init__(self, api_key: str, model: str, timeout: float):
        self.model = model
        self._key = api_key
        self._http = httpx.AsyncClient(timeout=timeout)

    async def complete(self, system: str, prompt: str) -> str:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
        }
        r = await self._http.post(url, json=body, headers={"x-goog-api-key": self._key})
        if r.status_code != 200:
            raise LLMUnavailable(f"gemini HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        try:
            return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        except (KeyError, IndexError) as e:
            raise LLMUnavailable(f"gemini: unexpected response shape ({e})") from e


class OpenAICompatTransport:
    """Groq, OpenRouter, Cerebras, Together, local Ollama (`http://localhost:11434/v1`), ..."""
    name = "openai_compat"

    def __init__(self, base_url: str, api_key: Optional[str], model: str, timeout: float):
        self.model = model
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.AsyncClient(timeout=timeout)

    async def complete(self, system: str, prompt: str) -> str:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
        }
        r = await self._http.post(self._url, json=body, headers=self._headers)
        if r.status_code != 200:
            raise LLMUnavailable(f"openai_compat HTTP {r.status_code}: {r.text[:200]}")
        try:
            return r.json()["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as e:
            raise LLMUnavailable(f"openai_compat: unexpected response shape ({e})") from e


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def _parse(text: str, schema: type[T]) -> T:
    cleaned = _FENCE.sub("", text.strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in response")
    return schema.model_validate(json.loads(cleaned[start:end + 1]))


class LLMClient:
    def __init__(self, transport: Optional[_Transport], settings: Settings):
        self.transport = transport
        self.s = settings
        self.calls = 0
        self.failures = 0
        self.consecutive_failures = 0
        self.open_until = 0.0
        self.last_error: Optional[str] = None

    @property
    def enabled(self) -> bool:
        return self.transport is not None

    def status(self) -> dict:
        return {
            "provider": self.transport.name if self.transport else "none",
            "model": self.transport.model if self.transport else None,
            "calls": self.calls, "failures": self.failures,
            "circuit_open": time.monotonic() < self.open_until,
            "last_error": self.last_error,
        }

    async def json(self, system: str, prompt: str, schema: type[T]) -> T:
        if self.transport is None:
            raise LLMUnavailable("no LLM provider configured")
        if time.monotonic() < self.open_until:
            raise LLMUnavailable("circuit open after repeated failures")
        schema_txt = json.dumps(schema.model_json_schema())
        full = (f"{prompt}\n\nRespond with ONLY a JSON object that validates against this JSON Schema:\n"
                f"{schema_txt}")
        attempt_prompt = full
        last: Exception | None = None
        for attempt in range(self.s.llm_max_retries + 1):
            self.calls += 1
            try:
                text = await self.transport.complete(system, attempt_prompt)
                result = _parse(text, schema)
                self.consecutive_failures = 0
                return result
            except (ValidationError, ValueError, json.JSONDecodeError) as e:
                last = e
                attempt_prompt = (f"{full}\n\nYour previous answer was invalid: {str(e)[:300]}. "
                                  f"Return corrected JSON only.")
            except (httpx.HTTPError, LLMUnavailable) as e:
                last = e
                break   # transport errors (429, 5xx, timeout): fall back immediately
        self._fail(last)
        raise LLMUnavailable(str(last))

    def _fail(self, err: Exception | None) -> None:
        self.failures += 1
        self.consecutive_failures += 1
        self.last_error = f"{type(err).__name__}: {str(err)[:200]}"
        log.warning("LLM call failed (%s); using rule-based fallback", self.last_error)
        if self.consecutive_failures >= self.s.llm_breaker_threshold:
            self.open_until = time.monotonic() + self.s.llm_breaker_cooldown_s
            self.consecutive_failures = 0


def build_llm(settings: Settings) -> LLMClient:
    t: Optional[_Transport] = None
    if settings.llm_provider == "gemini":
        if not settings.gemini_api_key:
            log.warning("LLM_PROVIDER=gemini but GEMINI_API_KEY missing; running rule-based only")
        else:
            t = GeminiTransport(settings.gemini_api_key, settings.gemini_model, settings.llm_timeout_s)
    elif settings.llm_provider == "openai_compat":
        t = OpenAICompatTransport(settings.openai_compat_base_url, settings.openai_compat_api_key,
                                  settings.openai_compat_model, settings.llm_timeout_s)
    return LLMClient(t, settings)
