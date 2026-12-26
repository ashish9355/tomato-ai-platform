"""Executor: fallback, retries, timeouts and breaker gating, using scripted fake providers."""
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest

from tomato.gateway.chaos import Chaos
from tomato.gateway.errors import GatewayError
from tomato.gateway.executor import ExecContext, Executor, MidStreamError
from tomato.gateway.providers.base import Provider, ProviderError
from tomato.gateway.routing.latency import LatencyTracker


class FakeBreaker:
    def __init__(self, deny: set[str] | None = None):
        self.deny = deny or set()
        self.records: list[tuple[str, bool]] = []

    async def acquire(self, p: str) -> str:
        return "deny" if p in self.deny else "allow"

    async def record(self, p: str, ok: bool) -> str:
        self.records.append((p, ok))
        return "closed"

    def is_available(self, p: str, now: float | None = None) -> bool:
        return p not in self.deny


class Scripted(Provider):
    """Fails with the queued errors (one per call), then succeeds."""

    type = "fake"

    def __init__(self, name: str, errors: list[ProviderError | None] | None = None, mid_stream_fail: bool = False):
        self.name = name
        self.errors = list(errors or [])
        self.calls = 0
        self.mid_stream_fail = mid_stream_fail

    def _maybe_fail(self, model) -> None:
        self.calls += 1
        if self.errors:
            e = self.errors.pop(0)
            if e is not None:
                raise e

    async def chat(self, model, body: dict[str, Any], timeout: float) -> dict[str, Any]:
        self._maybe_fail(model)
        return {"choices": [{"index": 0, "message": {"role": "assistant", "content": f"from {model.id}"},
                             "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}}

    async def stream(self, model, body, ttft_timeout, idle_timeout) -> AsyncIterator[dict[str, Any]]:
        self._maybe_fail(model)
        yield {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]}
        yield {"choices": [{"index": 0, "delta": {"content": f"from {model.id}"}}]}
        if self.mid_stream_fail:
            raise ProviderError(self.name, model.id, "protocol", "stream broken")
        yield {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}


def err(p: str, status: int | None, kind: str = "http", retry_after: float | None = None) -> ProviderError:
    return ProviderError(p, "m", kind, f"{kind} {status}", status, retry_after)


def ctx(chaos: Chaos | None = None, seconds: float = 30) -> ExecContext:
    return ExecContext("req", chaos or Chaos(), time.monotonic() + seconds)


def setup(catalog, providers: dict[str, Provider], breaker: FakeBreaker | None = None):
    ex = Executor(providers, breaker or FakeBreaker(), LatencyTracker(None, catalog))
    ex.s = ex.s.model_copy(update={"backoff_base_s": 0.0, "backoff_cap_s": 0.0})
    return ex


def cands(catalog, *ids):
    return [catalog.get(i) for i in ids]


async def test_5xx_retries_same_model_then_succeeds(catalog):
    a = Scripted("alpha", [err("alpha", 503)])
    ex = setup(catalog, {"alpha": a, "beta": Scripted("beta")})
    resp, served = await ex.run(cands(catalog, "alpha/big", "beta/mid"), {"messages": []}, c := ctx())
    assert served.id == "alpha/big" and a.calls == 2 and not c.fallback_used(served)


async def test_persistent_5xx_falls_back_to_other_provider_and_skips_dead_provider_models(catalog):
    a = Scripted("alpha", [err("alpha", 500), err("alpha", 500)])
    ex = setup(catalog, {"alpha": a, "beta": Scripted("beta")})
    c = ctx()
    resp, served = await ex.run(cands(catalog, "alpha/big", "alpha/small", "beta/mid"), {"messages": []}, c)
    assert served.id == "beta/mid" and c.fallback_used(catalog.get("alpha/big"))
    assert [x.outcome for x in c.attempts] == ["error", "error", "skipped", "ok"]


async def test_429_with_long_retry_after_moves_on_immediately(catalog):
    a = Scripted("alpha", [err("alpha", 429, retry_after=30)])
    br = FakeBreaker()
    ex = setup(catalog, {"alpha": a, "beta": Scripted("beta")}, br)
    t0 = time.perf_counter()
    _, served = await ex.run(cands(catalog, "alpha/big", "beta/mid"), {"messages": []}, ctx())
    assert served.id == "beta/mid" and a.calls == 1 and time.perf_counter() - t0 < 1
    # the rate-limited model is parked for a while; other models of the same provider are not
    c2 = ctx()
    _, served = await ex.run(cands(catalog, "alpha/big", "alpha/small"), {"messages": []}, c2)
    assert served.id == "alpha/small" and a.calls == 2
    assert c2.attempts[0].error == "rate_limited_cooldown"
    await ex.close()
    assert ("alpha", False) not in br.records  # 429 is quota, not ill-health: never trips the breaker


async def test_429_everywhere_tells_the_client_when_the_first_model_is_free_again(catalog):
    ex = setup(catalog, {"alpha": Scripted("alpha", [err("alpha", 429, retry_after=30)]),
                         "beta": Scripted("beta", [err("beta", 429, retry_after=7)])})
    with pytest.raises(GatewayError) as e:
        await ex.run(cands(catalog, "alpha/big", "beta/mid"), {"messages": []}, ctx())
    assert e.value.code == "upstream_rate_limited" and e.value.headers["Retry-After"] == "7"


async def test_timeout_is_not_retried_on_the_same_model(catalog):
    a = Scripted("alpha", [err("alpha", None, "timeout")])
    ex = setup(catalog, {"alpha": a, "beta": Scripted("beta")})
    _, served = await ex.run(cands(catalog, "alpha/big", "beta/mid"), {"messages": []}, ctx())
    assert served.id == "beta/mid" and a.calls == 1


async def test_chaos_fails_provider_without_network_call_or_breaker_record(catalog):
    a, b = Scripted("alpha"), Scripted("beta")
    br = FakeBreaker()
    ex = setup(catalog, {"alpha": a, "beta": b}, br)
    c = ctx(Chaos(fail_providers={"alpha"}))
    _, served = await ex.run(cands(catalog, "alpha/big", "beta/mid"), {"messages": []}, c)
    assert served.id == "beta/mid" and a.calls == 0
    assert c.attempts[0].kind == "chaos"
    await ex.close()
    assert ("alpha", False) not in br.records


async def test_open_circuit_is_skipped(catalog):
    a, b = Scripted("alpha"), Scripted("beta")
    ex = setup(catalog, {"alpha": a, "beta": b}, FakeBreaker(deny={"alpha"}))
    c = ctx()
    _, served = await ex.run(cands(catalog, "alpha/big", "beta/mid"), {"messages": []}, c)
    assert served.id == "beta/mid" and a.calls == 0 and c.attempts[0].error == "circuit_open"


async def test_everything_failing_gives_clear_503_with_attempts(catalog):
    ex = setup(catalog, {"alpha": Scripted("alpha", [err("alpha", 500)] * 4), "beta": Scripted("beta", [err("beta", 502)] * 4)})
    with pytest.raises(GatewayError) as e:
        await ex.run(cands(catalog, "alpha/big", "beta/mid"), {"messages": []}, ctx())
    assert e.value.status == 503 and e.value.code == "all_providers_failed" and e.value.extra["attempts"]


async def test_client_error_everywhere_is_reported_as_400(catalog):
    ex = setup(catalog, {"alpha": Scripted("alpha", [err("alpha", 400)]), "beta": Scripted("beta", [err("beta", 400)])})
    with pytest.raises(GatewayError) as e:
        await ex.run(cands(catalog, "alpha/big", "beta/mid"), {"messages": []}, ctx())
    assert e.value.status == 400 and e.value.code == "upstream_bad_request"


async def test_stream_fails_over_before_first_token(catalog):
    ex = setup(catalog, {"alpha": Scripted("alpha", [err("alpha", 503, "http")] * 2), "beta": Scripted("beta")})
    c = ctx()
    chunks = [ch async for ch in ex.stream(cands(catalog, "alpha/big", "beta/mid"), {"messages": []}, c)]
    text = "".join((ch["choices"][0]["delta"].get("content") or "") for ch in chunks if ch.get("choices"))
    assert text == "from beta/mid" and c.served.id == "beta/mid" and c.provider_ttft_ms is not None


async def test_stream_failure_after_first_token_is_surfaced(catalog):
    ex = setup(catalog, {"alpha": Scripted("alpha", mid_stream_fail=True), "beta": Scripted("beta")})
    got = []
    with pytest.raises(MidStreamError):
        async for ch in ex.stream(cands(catalog, "alpha/big", "beta/mid"), {"messages": []}, ctx()):
            got.append(ch)
    assert got  # tokens already sent are not silently replaced by another model
