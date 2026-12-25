"""Distributed circuit breaker and budget/RPM limiter against a real Redis (Lua scripts)."""
import asyncio
import uuid

import pytest

from tomato.common.teamstore import KeyInfo, Team
from tomato.gateway.errors import GatewayError
from tomato.gateway.limits import Limiter
from tomato.gateway.routing.breaker import CircuitBreaker


@pytest.fixture
async def breaker(redis):
    b = CircuitBreaker(redis, ["p"])
    b.s = b.s.model_copy(update={"breaker_min_calls": 10, "breaker_failure_rate": 0.5,
                                 "breaker_consecutive_failures": 5, "breaker_cooldown_s": 0.3,
                                 "breaker_max_cooldown_s": 2.0, "breaker_half_open_probes": 2})
    return b


async def test_consecutive_failures_open_the_circuit(breaker):
    for _ in range(4):
        assert await breaker.record("p", False) == "closed"
    assert await breaker.record("p", False) == "open"
    assert await breaker.acquire("p") == "deny"


async def test_failure_rate_opens_even_without_a_consecutive_streak(breaker):
    states = []
    for i in range(12):
        states.append(await breaker.record("p", i % 2 == 0))  # 50% failures, never 5 in a row
    assert "open" in states


async def test_half_open_probes_close_or_reopen_with_backoff(breaker):
    for _ in range(5):
        await breaker.record("p", False)
    assert await breaker.acquire("p") == "deny"
    await asyncio.sleep(0.35)
    assert await breaker.acquire("p") == "probe"
    assert await breaker.acquire("p") == "probe"
    assert await breaker.acquire("p") == "deny"  # only 2 probes in flight
    assert await breaker.record("p", False) == "open"  # a probe failed -> reopen
    await breaker.refresh()
    assert breaker.local["p"].cooldown == pytest.approx(0.6)  # cooldown doubled
    await asyncio.sleep(0.65)
    assert await breaker.acquire("p") == "probe"
    assert await breaker.record("p", True) == "half_open"
    assert await breaker.acquire("p") == "probe"
    assert await breaker.record("p", True) == "closed"
    assert await breaker.acquire("p") == "allow"


class FakePool:
    async def fetchrow(self, *a):
        return {"c": 0, "t": 0}


def key(team: Team, rpm: int = 1000) -> KeyInfo:
    return KeyInfo(key_id=str(uuid.uuid4()), key_prefix="tk_x", name="k", rpm_limit=rpm, team=team)


async def test_rpm_limit_returns_429_with_retry_after(redis):
    lim = Limiter(redis, FakePool())
    ki = key(Team(id=str(uuid.uuid4()), name="t"), rpm=3)
    for _ in range(3):
        await lim.check_and_reserve(ki, 0, 0)
    with pytest.raises(GatewayError) as e:
        await lim.check_and_reserve(ki, 0, 0)
    assert e.value.status == 429 and e.value.code == "rate_limit_exceeded" and int(e.value.headers["Retry-After"]) >= 1


async def test_budget_reservation_settles_to_actual_cost(redis):
    team = Team(id=str(uuid.uuid4()), name="t", budget_inr=1.0)  # 1e8 micro-paise
    lim = Limiter(redis, FakePool())
    ki = key(team)
    res = await lim.check_and_reserve(ki, 60_000_000, 500)
    await lim.settle(res, 30_000_000, 200)
    usage = await lim.usage(team)
    assert usage["spent_inr"] == pytest.approx(0.3) and usage["tokens"] == 200
    res2 = await lim.check_and_reserve(ki, 60_000_000, 500)  # 0.3 spent < 1.0 -> admitted
    await lim.settle(res2, 80_000_000, 100)  # now 1.1 spent
    with pytest.raises(GatewayError) as e:
        await lim.check_and_reserve(ki, 1, 1)
    assert e.value.status == 429 and e.value.code == "budget_exceeded" and e.value.type == "insufficient_quota"


async def test_token_budget_and_cache_hits_cost_nothing(redis):
    team = Team(id=str(uuid.uuid4()), name="t", token_budget=1000)
    lim = Limiter(redis, FakePool())
    ki = key(team)
    res = await lim.check_and_reserve(ki, 0, 900)
    await lim.settle(res, 0, 0)  # cache hit: reservation fully refunded
    assert (await lim.usage(team))["tokens"] == 0
    res = await lim.check_and_reserve(ki, 0, 900)
    await lim.settle(res, 0, 1000)
    with pytest.raises(GatewayError) as e:
        await lim.check_and_reserve(ki, 0, 1)
    assert e.value.code == "budget_exceeded"
