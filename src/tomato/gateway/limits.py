"""Per-key RPM (sliding window) and per-team INR/token budgets, enforced atomically in one Redis Lua call.

Budgets use *reservations*: a request is admitted while (settled spend + in-flight reservations) is below the
budget, and then reserves an upper-bound estimate (input chars/4 at the primary model's input price + max_tokens at
its output price). After the response the reservation is reconciled to the exact provider-reported usage (or
refunded on cache hits / failures). Concurrent requests see each other's reservations, so overspend is bounded by
roughly one request's cost, without a database round trip on the hot path.

Spend counters live in Redis per budget period (IST calendar). If the counter is missing (Redis flushed,
period rolled over, budget newly configured) it is rehydrated from Postgres ``usage_daily``.
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone

import asyncpg
from redis.asyncio import Redis

from tomato.common.catalog import MICRO_PAISE_PER_INR
from tomato.common.teamstore import KeyInfo, Team
from tomato.gateway.errors import GatewayError

log = logging.getLogger("tomato.limits")
IST = timezone(timedelta(hours=5, minutes=30))

# KEYS: rpm zset, spend hash
# ARGV: now_ms, window_ms, rpm_limit, member, budget_micro (-1 unlimited), token_budget (-1), est_cost, est_tokens, ttl_s
CHECK_LUA = r"""
local now = tonumber(ARGV[1]); local window = tonumber(ARGV[2]); local limit = tonumber(ARGV[3])
local budget = tonumber(ARGV[5]); local tbudget = tonumber(ARGV[6])
local est_cost = tonumber(ARGV[7]); local est_tok = tonumber(ARGV[8]); local ttl = tonumber(ARGV[9])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
local count = redis.call('ZCARD', KEYS[1])
if limit > 0 and count >= limit then
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  local retry = window
  if oldest[2] then retry = tonumber(oldest[2]) + window - now end
  return {1, retry, count}
end
local tracked = budget >= 0 or tbudget >= 0
local cost = 0; local tok = 0
if tracked then
  if redis.call('EXISTS', KEYS[2]) == 0 then return {4, 0, count} end
  cost = tonumber(redis.call('HGET', KEYS[2], 'cost') or '0')
  tok = tonumber(redis.call('HGET', KEYS[2], 'tokens') or '0')
  if budget >= 0 and cost >= budget then return {2, cost, count} end
  if tbudget >= 0 and tok >= tbudget then return {3, tok, count} end
  redis.call('HINCRBY', KEYS[2], 'cost', est_cost)
  redis.call('HINCRBY', KEYS[2], 'tokens', est_tok)
  redis.call('EXPIRE', KEYS[2], ttl)
end
redis.call('ZADD', KEYS[1], now, ARGV[4])
redis.call('PEXPIRE', KEYS[1], window + 1000)
return {0, cost + est_cost, count + 1, tok + est_tok}
"""


def period_id(period: str, now: datetime | None = None) -> str:
    d = (now or datetime.now(UTC)).astimezone(IST)
    if period == "daily":
        return d.strftime("%Y-%m-%d")
    if period == "monthly":
        return d.strftime("%Y-%m")
    return "all"


def period_start(period: str, now: datetime | None = None) -> datetime | None:
    d = (now or datetime.now(UTC)).astimezone(IST)
    if period == "daily":
        return d.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "monthly":
        return d.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return None


def seconds_until_reset(period: str, now: datetime | None = None) -> int | None:
    d = (now or datetime.now(UTC)).astimezone(IST)
    start = period_start(period, d)
    if start is None:
        return None
    if period == "daily":
        nxt = start + timedelta(days=1)
    else:
        nxt = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return max(1, int((nxt - d).total_seconds()))


def spend_key(team_id: str, period: str) -> str:
    return f"tomato:spend:{team_id}:{period_id(period)}"


@dataclass
class Reservation:
    team_id: str
    key: str | None
    est_cost: int
    est_tokens: int
    tracked: bool
    remaining_requests: int = 0
    rpm_limit: int = 0
    budget_remaining_micro: int | None = None
    settled: bool = False

    def headers(self) -> dict[str, str]:
        h = {"X-RateLimit-Limit-Requests": str(self.rpm_limit),
             "X-RateLimit-Remaining-Requests": str(max(0, self.remaining_requests))}
        if self.budget_remaining_micro is not None:
            h["X-Tomato-Budget-Remaining-INR"] = f"{max(0, self.budget_remaining_micro) / MICRO_PAISE_PER_INR:.6f}"
        return h


class Limiter:
    def __init__(self, redis: Redis, pool: asyncpg.Pool):
        self.r = redis
        self.pool = pool
        self._check = redis.register_script(CHECK_LUA)

    async def _rehydrate(self, team: Team, key: str) -> None:
        start = period_start(team.budget_period)
        if start is None:
            row = await self.pool.fetchrow(
                "SELECT COALESCE(SUM(cost_micro),0) AS c, COALESCE(SUM(tokens_in+tokens_out),0) AS t FROM usage_daily WHERE team_id=$1",
                uuid.UUID(team.id))
        else:
            row = await self.pool.fetchrow(
                "SELECT COALESCE(SUM(cost_micro),0) AS c, COALESCE(SUM(tokens_in+tokens_out),0) AS t FROM usage_daily "
                "WHERE team_id=$1 AND day >= $2", uuid.UUID(team.id), start.date())
        pipe = self.r.pipeline(transaction=True)
        pipe.hsetnx(key, "cost", int(row["c"]))
        pipe.hsetnx(key, "tokens", int(row["t"]))
        pipe.expire(key, self._ttl(team))
        await pipe.execute()
        log.info("rehydrated spend for team %s: %s micro-paise, %s tokens", team.name, row["c"], row["t"])

    @staticmethod
    def _ttl(team: Team) -> int:
        return {"daily": 2 * 86400, "monthly": 35 * 86400}.get(team.budget_period, 400 * 86400)

    async def check_and_reserve(self, ki: KeyInfo, est_cost: int, est_tokens: int) -> Reservation:
        team = ki.team
        budget = team.budget_micro
        tbudget = team.token_budget
        tracked = budget is not None or tbudget is not None
        skey = spend_key(team.id, team.budget_period)
        args = [int(time.time() * 1000), 60_000, ki.rpm_limit, uuid.uuid4().hex,
                budget if budget is not None else -1, tbudget if tbudget is not None else -1,
                est_cost if tracked else 0, est_tokens if tracked else 0, self._ttl(team)]
        keys = [f"tomato:rpm:{ki.key_id}", skey]
        res = await self._check(keys=keys, args=args)
        if res[0] == 4:
            await self._rehydrate(team, skey)
            res = await self._check(keys=keys, args=args)
        code = int(res[0])
        if code == 1:
            retry = max(1, int((int(res[1]) + 999) // 1000))
            raise GatewayError(
                429, f"Rate limit exceeded: {ki.rpm_limit} requests per minute for this API key. Retry after {retry}s.",
                "rate_limit_error", "rate_limit_exceeded",
                headers={"Retry-After": str(retry), "X-RateLimit-Limit-Requests": str(ki.rpm_limit),
                         "X-RateLimit-Remaining-Requests": "0", "X-RateLimit-Reset-Requests": f"{retry}s"},
                extra={"limit_rpm": ki.rpm_limit, "retry_after_s": retry})
        if code in (2, 3):
            reset = seconds_until_reset(team.budget_period)
            hdrs = {"Retry-After": str(reset)} if reset else {}
            if code == 2:
                spent = int(res[1]) / MICRO_PAISE_PER_INR
                msg = (f"Team budget exceeded: spent ₹{spent:.6f} of ₹{team.budget_inr:.6f} ({team.budget_period}). "
                       "Ask your platform admin to raise the budget.")
                extra = {"budget_inr": team.budget_inr, "spent_inr": round(spent, 6), "period": team.budget_period,
                         "estimated_request_inr": round(est_cost / MICRO_PAISE_PER_INR, 6)}
            else:
                msg = (f"Team token budget exceeded: used {int(res[1])} of {tbudget} tokens ({team.budget_period}).")
                extra = {"token_budget": tbudget, "tokens_used": int(res[1]), "period": team.budget_period,
                         "estimated_request_tokens": est_tokens}
            raise GatewayError(429, msg, "insufficient_quota", "budget_exceeded", headers=hdrs, extra=extra)
        remaining = None
        if budget is not None:
            remaining = budget - int(res[1])
        return Reservation(team_id=team.id, key=skey if tracked else None, est_cost=est_cost if tracked else 0,
                           est_tokens=est_tokens if tracked else 0, tracked=tracked,
                           remaining_requests=ki.rpm_limit - int(res[2]), rpm_limit=ki.rpm_limit,
                           budget_remaining_micro=remaining)

    async def settle(self, res: Reservation, actual_cost: int, actual_tokens: int) -> None:
        """Replace the reservation with the actual cost (0 for cache hits/failures). Idempotent per reservation."""
        if res.settled or not res.tracked or res.key is None:
            res.settled = True
            return
        res.settled = True
        dc, dt = actual_cost - res.est_cost, actual_tokens - res.est_tokens
        if dc == 0 and dt == 0:
            return
        pipe = self.r.pipeline(transaction=False)
        pipe.hincrby(res.key, "cost", dc)
        pipe.hincrby(res.key, "tokens", dt)
        await pipe.execute()

    async def usage(self, team: Team) -> dict[str, float | int | None]:
        h = await self.r.hgetall(spend_key(team.id, team.budget_period))
        cost = int(h.get("cost", 0)) if h else 0
        tok = int(h.get("tokens", 0)) if h else 0
        return {"period": team.budget_period, "period_id": period_id(team.budget_period),
                "spent_inr": cost / MICRO_PAISE_PER_INR, "tokens": tok, "budget_inr": team.budget_inr,
                "token_budget": team.token_budget}
