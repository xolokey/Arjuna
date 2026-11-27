"""Provider-agnostic LLM client returning validated Pydantic objects.

Reliability rules (the orchestrator must never stall on the LLM):
  * every call has a hard timeout and a concurrency cap,
  * output is parsed as JSON and validated against a Pydantic schema,
    with one corrective retry on invalid output,
  * a primary provider can fail over to a backup provider (e.g. Groq -> NVIDIA)
    on rate limits, timeouts or 5xx; a rate-limited provider is rested briefly,
  * a circuit breaker skips the LLM for a cool-down after repeated failures,
  * any failure raises LLMUnavailable so callers fall back to rule-based logic.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, Optional, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ..config import Settings

log = logging.getLogger("llm")
T = TypeVar("T", bound=BaseModel)


class LLMUnavailable(Exception):
    pass


class RateLimited(LLMUnavailable):
    def __init__(self, msg: str, retry_after: float = 20.0):
        super().__init__(msg)
        self.retry_after = retry_after


class _Transport(Protocol):
    name: str
    model: str

    async def complete(self, system: str, prompt: str) -> str: ...


def _raise_for(provider: str, r: httpx.Response) -> None:
    if r.status_code == 429:
        try:
            wait = float(r.headers.get("retry-after", "20"))
        except ValueError:
            wait = 20.0
        raise RateLimited(f"{provider} rate limited (HTTP 429)", min(max(wait, 5.0), 120.0))
    raise LLMUnavailable(f"{provider} HTTP {r.status_code}: {r.text[:200]}")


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
            _raise_for("gemini", r)
        data = r.json()
        try:
            return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        except (KeyError, IndexError) as e:
            raise LLMUnavailable(f"gemini: unexpected response shape ({e})") from e


class OpenAICompatTransport:
    """Groq, NVIDIA NIM, OpenRouter, Cerebras, Together, local Ollama (`http://localhost:11434/v1`), ..."""

    def __init__(self, base_url: str, api_key: Optional[str], model: str, timeout: float,
                 reasoning_effort: Optional[str] = None, name: Optional[str] = None):
        self.model = model
        self.name = name or _host_label(base_url)
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.AsyncClient(timeout=timeout)
        self.json_mode = True
        self.reasoning_effort = reasoning_effort

    async def complete(self, system: str, prompt: str) -> str:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "temperature": 0.2,
        }
        if self.json_mode:
            body["response_format"] = {"type": "json_object"}
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        r = await self._http.post(self._url, json=body, headers=self._headers)
        if r.status_code in (400, 422) and (self.json_mode or self.reasoning_effort):
            # Some hosted models reject response_format / reasoning_effort. Drop the optional
            # fields for good and retry; the prompt still demands JSON and the parser validates it.
            self.json_mode = False
            self.reasoning_effort = None
            body.pop("response_format", None)
            body.pop("reasoning_effort", None)
            r = await self._http.post(self._url, json=body, headers=self._headers)
        if r.status_code != 200:
            _raise_for(self.name, r)
        try:
            return r.json()["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError) as e:
            raise LLMUnavailable(f"{self.name}: unexpected response shape ({e})") from e


def _host_label(url: str) -> str:
    host = re.sub(r"^https?://", "", url).split("/")[0]
    for k in ("groq", "nvidia", "openrouter", "cerebras", "together", "localhost"):
        if k in host:
            return "ollama" if k == "localhost" else k
    return host


class FailoverTransport:
    """Try providers/models in order; on rate limit / timeout / 5xx move to the next.

    Free tiers limit tokens per minute *per model*, so a chain such as
    groq:gpt-oss-120b -> groq:gpt-oss-20b -> nvidia multiplies usable capacity.
    A rate-limited entry is skipped until its retry-after has passed.
    """

    def __init__(self, chain: list[_Transport]):
        self.chain = chain
        self.name = "+".join(dict.fromkeys(t.name for t in chain))
        self.model = " > ".join(f"{t.name}:{t.model}" for t in chain)
        self._rest_until: dict[str, float] = {}
        self.last_used: Optional[str] = None
        self.failovers = 0

    async def complete(self, system: str, prompt: str) -> str:
        errors: list[str] = []
        for i, t in enumerate(self.chain):
            key = f"{t.name}:{t.model}"
            if time.monotonic() < self._rest_until.get(key, 0):
                errors.append(f"{key} resting after rate limit")
                continue
            try:
                out = await t.complete(system, prompt)
                self.last_used = key
                if i > 0:
                    self.failovers += 1
                return out
            except RateLimited as e:
                self._rest_until[key] = time.monotonic() + e.retry_after
                errors.append(f"{key} rate limited")
            except (httpx.HTTPError, LLMUnavailable) as e:
                errors.append(f"{key} {type(e).__name__} {str(e)[:80]}".strip())
        raise LLMUnavailable("all providers failed: " + "; ".join(errors))


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def _parse(text: str, schema: type[T]) -> T:
    cleaned = _FENCE.sub("", text.strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in response")
    return schema.model_validate(json.loads(cleaned[start:end + 1]))


def compact_shape(schema: type[BaseModel]) -> str:
    """A short JSON 'shape' of the schema (far fewer tokens than a full JSON Schema)."""
    full = schema.model_json_schema()
    defs = full.get("$defs", {})

    def walk(node: dict) -> Any:
        if "$ref" in node:
            return walk(defs[node["$ref"].split("/")[-1]])
        if "anyOf" in node:
            return " | ".join(str(walk(n)) for n in node["anyOf"])
        t = node.get("type")
        if t == "object" and "properties" in node:
            return {k: walk(v) for k, v in node["properties"].items()}
        if t == "object":
            add = node.get("additionalProperties")
            return {"<key>": walk(add)} if isinstance(add, dict) else "object"
        if t == "array":
            item = walk(node.get("items", {}))
            hint = f" (max {node['maxItems']})" if "maxItems" in node else ""
            return [item] if not hint else [f"{item}{hint}" if isinstance(item, str) else item]
        if t in ("number", "integer"):
            lo, hi = node.get("minimum"), node.get("maximum")
            return f"{t} {lo}..{hi}" if lo is not None and hi is not None else t
        if t == "string":
            return f"string (max {node['maxLength']} chars)" if "maxLength" in node else "string"
        return t or "any"

    return json.dumps(walk(full), ensure_ascii=False)


class LLMClient:
    def __init__(self, transport: Optional[_Transport], settings: Settings):
        self.transport = transport
        self.s = settings
        self.calls = 0
        self.failures = 0
        self.consecutive_failures = 0
        self.open_until = 0.0
        self.last_error: Optional[str] = None
        self.last_latency_s: Optional[float] = None
        self._sem = asyncio.Semaphore(max(1, settings.llm_max_concurrency))

    @property
    def enabled(self) -> bool:
        return self.transport is not None

    def status(self) -> dict:
        t = self.transport
        return {
            "provider": t.name if t else "none",
            "model": t.model if t else None,
            "calls": self.calls, "failures": self.failures,
            "circuit_open": time.monotonic() < self.open_until,
            "last_error": self.last_error,
            "last_latency_s": self.last_latency_s,
            "last_provider_used": getattr(t, "last_used", None),
            "failovers": getattr(t, "failovers", 0),
        }

    async def json(self, system: str, prompt: str, schema: type[T]) -> T:
        if self.transport is None:
            raise LLMUnavailable("no LLM provider configured")
        if time.monotonic() < self.open_until:
            raise LLMUnavailable("circuit open after repeated failures")
        full = f"{prompt}\n\nReply with ONLY one JSON object of this shape:\n{compact_shape(schema)}"
        attempt_prompt = full
        last: Exception | None = None
        async with self._sem:
            for _ in range(self.s.llm_max_retries + 1):
                self.calls += 1
                started = time.monotonic()
                try:
                    text = await self.transport.complete(system, attempt_prompt)
                    self.last_latency_s = round(time.monotonic() - started, 2)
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
        raise LLMUnavailable(f"{type(last).__name__}: {last}")

    def _fail(self, err: Exception | None) -> None:
        self.failures += 1
        self.consecutive_failures += 1
        self.last_error = f"{type(err).__name__}: {str(err)[:200]}"
        log.warning("LLM call failed (%s); using rule-based fallback", self.last_error)
        if self.consecutive_failures >= self.s.llm_breaker_threshold:
            self.open_until = time.monotonic() + self.s.llm_breaker_cooldown_s
            self.consecutive_failures = 0


def _compat(settings: Settings, base: str, key: Optional[str], model: str) -> OpenAICompatTransport:
    return OpenAICompatTransport(base, key, model, settings.llm_timeout_s,
                                 reasoning_effort=settings.openai_compat_reasoning_effort)


def _chain(settings: Settings, first_models: list[str]) -> Optional[_Transport]:
    """Primary provider with its models in the given order, then the backup provider."""
    chain: list[_Transport] = []
    if settings.llm_provider == "gemini":
        if not settings.gemini_api_key:
            log.warning("LLM_PROVIDER=gemini but GEMINI_API_KEY missing; running rule-based only")
            return None
        chain.append(GeminiTransport(settings.gemini_api_key, settings.gemini_model, settings.llm_timeout_s))
    elif settings.llm_provider == "openai_compat":
        for m in dict.fromkeys(first_models):   # de-duplicate, keep order
            chain.append(_compat(settings, settings.openai_compat_base_url, settings.openai_compat_api_key, m))
    else:
        return None
    if settings.backup_base_url and settings.backup_model:
        backup = OpenAICompatTransport(settings.backup_base_url, settings.backup_api_key, settings.backup_model,
                                       settings.llm_timeout_s)
        if backup.name in {t.name for t in chain}:
            backup.name = f"{backup.name}-backup"
        chain.append(backup)
    return chain[0] if len(chain) == 1 else FailoverTransport(chain)


def _extra_models(settings: Settings) -> list[str]:
    return [m.strip() for m in (settings.openai_compat_extra_models or "").split(",") if m.strip()]


def build_llm(settings: Settings) -> LLMClient:
    """Reasoning agents: primary model first, then extra models on the same provider, then backup."""
    return LLMClient(_chain(settings, [settings.openai_compat_model, *_extra_models(settings)]), settings)


def build_comms_llm(settings: Settings) -> Optional[LLMClient]:
    """Message-template writer on its own model (separate per-model rate limit), or None to share."""
    if settings.llm_provider != "openai_compat" or not settings.comms_model:
        return None
    return LLMClient(_chain(settings, [settings.comms_model, settings.openai_compat_model,
                                       *_extra_models(settings)]), settings)
