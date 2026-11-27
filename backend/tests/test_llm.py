"""LLM layer: validation, retries, circuit breaker, guard-rails, and the full flow with a fake model."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents.comms import BUILTIN, valid_template
from app.agents.reasoning import DetectionReview
from app.config import Settings
from app.llm.client import LLMClient, LLMUnavailable
from app.main import create_app

from .conftest import OPS_DATE, only_incident, run


class FakeTransport:
    name, model = "fake", "fake-1"

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    async def complete(self, system, prompt):
        self.prompts.append(prompt)
        r = self.replies.pop(0) if self.replies else "{}"
        if isinstance(r, Exception):
            raise r
        return r


def S(**kw):
    return Settings(ops_date=OPS_DATE, _env_file=None, **{"auth_required": False, **kw})  # type: ignore[call-arg]


async def test_valid_json_in_code_fence():
    llm = LLMClient(FakeTransport(['```json\n{"is_genuine": true, "confidence_adjustment": 0.1, "reasoning": "ok"}\n```']), S())
    r = await llm.json("s", "p", DetectionReview)
    assert r.is_genuine and r.confidence_adjustment == 0.1


async def test_invalid_then_corrected():
    t = FakeTransport(['{"is_genuine": true, "confidence_adjustment": 5, "reasoning": "x"}',
                       '{"is_genuine": true, "confidence_adjustment": 0.2, "reasoning": "x"}'])
    llm = LLMClient(t, S(llm_max_retries=1))
    r = await llm.json("s", "p", DetectionReview)
    assert r.confidence_adjustment == 0.2
    assert "previous answer was invalid" in t.prompts[1]


async def test_transport_error_raises_and_breaker_opens():
    t = FakeTransport([httpx.ConnectTimeout("t")] * 10)
    llm = LLMClient(t, S(llm_breaker_threshold=2, llm_breaker_cooldown_s=60))
    for _ in range(2):
        with pytest.raises(LLMUnavailable):
            await llm.json("s", "p", DetectionReview)
    calls = len(t.prompts)
    with pytest.raises(LLMUnavailable, match="circuit open"):
        await llm.json("s", "p", DetectionReview)
    assert len(t.prompts) == calls  # no call made while open
    assert llm.status()["circuit_open"]


def test_builtin_templates_all_valid():
    for lang, cases in BUILTIN.items():
        for case, (subj, body) in cases.items():
            assert valid_template(subj, body), (lang, case)
    assert not valid_template("x", "Hello {nam}")
    assert not valid_template("x", "Hello {name} {__class__}")
    assert not valid_template("x", "Hello {name} {{oops")


class ScriptedLLM:
    """Answers each agent's schema with plausible JSON, recommending a *bad* option to test guard-rails."""
    name, model = "scripted", "scripted-1"

    async def complete(self, system, prompt):
        if "Double-check" in prompt:
            return json.dumps({"is_genuine": True, "confidence_adjustment": 0.05, "reasoning": "Corroborated."})
        if "situation summary" in prompt:
            return json.dumps({"narrative": "LLM narrative.", "key_risks": ["risk one"]})
        if "Compare these recovery options" in prompt:
            codes = [c for c in "ABCD" if f"\n{c} '" in prompt]
            return json.dumps({"options": [{"code": c, "pros": ["p"], "cons": ["c"], "explanation": f"LLM {c}",
                                            "robustness": 0.9} for c in codes],
                               "recommended_code": "A", "rationale": "LLM prefers A."})
        if "notification templates" in prompt:
            return json.dumps({"templates": {"rebooked": ["Rebooked", "Dear {name}, new trip {itinerary} {arrival}."],
                                             "delayed": ["Late", "Dear {name}, {service} late {{oops"]}})
        if "work order" in prompt:
            return json.dumps({"probable_cause": "LLM cause", "checks": ["check cable"]})
        return "{}"


@pytest.fixture
def llm_client(tmp_path, monkeypatch):
    import app.main as main
    monkeypatch.setattr(main, "build_llm", lambda s: LLMClient(ScriptedLLM(), s))
    with TestClient(create_app(S(db_path=str(tmp_path / "t.db"), llm_provider="gemini"))) as c:
        yield c


def test_flow_with_llm_and_guardrails(llm_client):
    c = llm_client
    run(c, "storm_hub")
    inc = only_incident(c)
    plan = c.get(f"/incidents/{inc['id']}").json()["plans"][-1]
    assert plan["impact"]["narrative"] == "LLM narrative."
    assert plan["impact"]["narrative_source"] == "llm"
    assert all(o["explanation_source"] == "llm" for o in plan["options"])
    rec = next(o for o in plan["options"] if o["id"] == plan["recommended_option_id"])
    best = max(o["utility"] for o in plan["options"])
    # LLM asked for A, which is far below the best utility: guard keeps the rule ranking.
    if next(o for o in plan["options"] if o["code"] == "A")["utility"] < best - 10:
        assert rec["code"] != "A" and "guard-rails" in plan["recommendation_rationale"]
    assert c.post(f"/incidents/{inc['id']}/decision", json={"type": "approve", "controller": "z"}).status_code == 200
    notes = c.get(f"/incidents/{inc['id']}/notifications",
                  params={"recipient_type": "passenger", "limit": 1000}).json()["items"]
    en_rebooked = [n for n in notes if n["language"] == "en" and n["subject"] == "Rebooked"]
    assert en_rebooked and en_rebooked[0]["body"].startswith("Dear ")
    # The malformed 'delayed' template was rejected in favour of the built-in one.
    assert not any("{oops" in n["body"] or "{{oops" in n["body"] for n in notes)


def test_llm_failure_never_blocks_pipeline(tmp_path, monkeypatch):
    import app.main as main
    monkeypatch.setattr(main, "build_llm", lambda s: LLMClient(FakeTransport([httpx.ReadTimeout("t")] * 50), s))
    with TestClient(create_app(S(db_path=str(tmp_path / "t.db"), llm_provider="gemini"))) as c:
        run(c, "rail_signal_failure")
        inc = only_incident(c)
        assert inc["state"] == "awaiting_approval"
        plan = c.get(f"/incidents/{inc['id']}").json()["plans"][-1]
        assert plan["impact"]["narrative_source"] == "rules"
        assert c.get("/health").json()["llm"]["failures"] >= 1


async def test_openai_compat_retries_without_json_mode():
    """Providers that reject response_format (some NVIDIA NIM models) still work."""
    from app.llm.client import OpenAICompatTransport

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append("response_format" in body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": "response_format not supported"})
        return httpx.Response(200, json={"choices": [{"message": {"content":
            '{"is_genuine": true, "confidence_adjustment": 0, "reasoning": "ok"}'}}]})

    t = OpenAICompatTransport("https://integrate.api.nvidia.com/v1", "nvapi-test", "meta/llama-3.3-70b-instruct", 5)
    t._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm = LLMClient(t, S())
    r = await llm.json("s", "p", DetectionReview)
    assert r.is_genuine and seen == [True, False]
    await llm.json("s", "p", DetectionReview)
    assert seen == [True, False, False]   # remembered: no second rejected call


class SlowTransport:
    name, model = "slow", "slow-1"

    def __init__(self, delay):
        self.delay, self.calls = delay, 0

    async def complete(self, system, prompt):
        import asyncio
        self.calls += 1
        await asyncio.sleep(self.delay)
        return "{}"


def test_plan_is_instant_and_approval_never_waits_for_ai(tmp_path, monkeypatch):
    import time
    import app.main as main
    slow = SlowTransport(3.0)
    monkeypatch.setattr(main, "build_llm", lambda s: LLMClient(slow, s))
    settings = S(db_path=str(tmp_path / "t.db"), llm_provider="gemini", llm_enrich_budget_s=1.0)
    with TestClient(create_app(settings)) as c:
        t0 = time.monotonic()
        run(c, "rail_signal_failure")          # waits for queue + background review (budget 1s)
        assert time.monotonic() - t0 < 2.5, "a slow model must not hold up the plan"
        inc = only_incident(c)
        plan = c.get(f"/incidents/{inc['id']}").json()["plans"][-1]
        assert inc["state"] == "awaiting_approval"
        assert plan["ai_status"] == "partial" and plan["impact"]["narrative"]
        calls = slow.calls
        t1 = time.monotonic()
        assert c.post(f"/incidents/{inc['id']}/decision", json={"type": "approve", "controller": "z"}).status_code == 200
        assert time.monotonic() - t1 < 1.5 and slow.calls == calls, "approval must not call the LLM"
        audit = [a["action"] for a in c.get(f"/incidents/{inc['id']}/audit").json()]
        assert "ai_review" in audit


async def test_failover_to_backup_on_rate_limit():
    from app.llm.client import FailoverTransport, RateLimited

    class Primary:
        name, model, calls = "groq", "p", 0

        async def complete(self, system, prompt):
            self.calls += 1
            raise RateLimited("429", retry_after=30)

    class Backup:
        name, model, calls = "nvidia", "b", 0

        async def complete(self, system, prompt):
            self.calls += 1
            return '{"is_genuine": true, "confidence_adjustment": 0, "reasoning": "backup"}'

    p, b = Primary(), Backup()
    ft = FailoverTransport([p, b])
    llm = LLMClient(ft, S())
    assert (await llm.json("s", "x", DetectionReview)).reasoning == "backup"
    assert (await llm.json("s", "x", DetectionReview)).reasoning == "backup"
    assert p.calls == 1 and b.calls == 2          # rate-limited primary is rested, not hammered
    assert llm.status()["failovers"] == 2 and llm.status()["last_provider_used"] == "nvidia:b"


def test_compact_shape_is_short():
    from app.llm.client import compact_shape
    from app.agents.reasoning import PlanReview
    shape = compact_shape(PlanReview)
    assert len(shape) < len(json.dumps(PlanReview.model_json_schema())) / 2
    assert "recommended_code" in shape and "robustness" in shape
