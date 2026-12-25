"""Distributed circuit breaker per provider (Redis Lua, shared by every gateway replica).

closed --(failure rate >= 50% over >= 10 calls in 30s, or 5 consecutive failures)--> open
open --(cooldown elapsed; cooldown starts at 15s, doubles on each re-open up to 120s)--> half_open
half_open --(3 probe successes)--> closed  |  --(any probe failure)--> open (cooldown x2)

The hot path reads a local snapshot (refreshed every second and after every state change it observes),
so a healthy provider costs zero Redis round trips. Only when the snapshot says the circuit is open and
the cooldown has elapsed, or the circuit is half-open, does a request call ``acquire`` to claim a probe slot.
Outcomes are recorded off the hot path.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

from redis.asyncio import Redis

from tomato.common.config import get_settings
from tomato.gateway.metrics import BREAKER_STATE

log = logging.getLogger("tomato.breaker")

STATE_NUM = {"closed": 0, "half_open": 1, "open": 2}

_COMMON = r"""
local function trim(now, window)
  redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now - window)
  redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', now - window)
end
local function open_circuit(now, cooldown, reason)
  redis.call('HSET', KEYS[1], 'state', 'open', 'opened_at', now, 'cooldown', cooldown, 'probes', 0,
             'probe_ok', 0, 'consec', 0, 'reason', reason, 'changed_at', now)
  redis.call('HINCRBY', KEYS[1], 'opens', 1)
  redis.call('DEL', KEYS[2], KEYS[3])
end
"""

# KEYS: hash, calls zset, fails zset
# ARGV: now, ok(1/0), member, window, min_calls, rate, consec_limit, base_cooldown, max_cooldown, probes
RECORD_LUA = _COMMON + r"""
local now = tonumber(ARGV[1]); local ok = ARGV[2] == '1'; local member = ARGV[3]
local window = tonumber(ARGV[4]); local min_calls = tonumber(ARGV[5]); local rate = tonumber(ARGV[6])
local consec_limit = tonumber(ARGV[7]); local base_cd = tonumber(ARGV[8]); local max_cd = tonumber(ARGV[9])
local probes = tonumber(ARGV[10])
local state = redis.call('HGET', KEYS[1], 'state') or 'closed'
if state == 'closed' then
  redis.call('ZADD', KEYS[2], now, member)
  local consec = 0
  if ok then
    redis.call('HSET', KEYS[1], 'consec', 0)
  else
    redis.call('ZADD', KEYS[3], now, member)
    consec = redis.call('HINCRBY', KEYS[1], 'consec', 1)
  end
  trim(now, window)
  redis.call('EXPIRE', KEYS[2], window * 2); redis.call('EXPIRE', KEYS[3], window * 2)
  if not ok then
    local calls = redis.call('ZCARD', KEYS[2]); local fails = redis.call('ZCARD', KEYS[3])
    if consec >= consec_limit then
      open_circuit(now, base_cd, 'consecutive_failures:' .. consec); return 'open'
    end
    if calls >= min_calls and fails / calls >= rate then
      open_circuit(now, base_cd, 'failure_rate:' .. fails .. '/' .. calls); return 'open'
    end
  end
  return 'closed'
elseif state == 'half_open' then
  local inflight = tonumber(redis.call('HGET', KEYS[1], 'probes') or '0')
  if inflight > 0 then redis.call('HINCRBY', KEYS[1], 'probes', -1) end
  if ok then
    local good = redis.call('HINCRBY', KEYS[1], 'probe_ok', 1)
    if good >= probes then
      redis.call('HSET', KEYS[1], 'state', 'closed', 'consec', 0, 'probes', 0, 'probe_ok', 0,
                 'cooldown', base_cd, 'reason', 'probes_succeeded', 'changed_at', now)
      redis.call('DEL', KEYS[2], KEYS[3])
      return 'closed'
    end
    return 'half_open'
  else
    local cd = tonumber(redis.call('HGET', KEYS[1], 'cooldown') or base_cd)
    cd = math.min(cd * 2, max_cd)
    open_circuit(now, cd, 'probe_failed')
    return 'open'
  end
end
return state
"""

# KEYS: hash. ARGV: now, probes, probe_timeout
# Returns 'allow' (closed), 'probe' (claimed a half-open slot) or 'deny'.
ACQUIRE_LUA = r"""
local now = tonumber(ARGV[1]); local probes = tonumber(ARGV[2]); local probe_timeout = tonumber(ARGV[3])
local h = redis.call('HMGET', KEYS[1], 'state', 'opened_at', 'cooldown', 'probes', 'probe_started')
local state = h[1] or 'closed'
if state == 'closed' then return 'allow' end
if state == 'open' then
  local opened = tonumber(h[2] or '0'); local cd = tonumber(h[3] or '0')
  if now < opened + cd then return 'deny' end
  redis.call('HSET', KEYS[1], 'state', 'half_open', 'probes', 0, 'probe_ok', 0, 'probe_started', now, 'changed_at', now)
  h[4] = '0'; h[5] = tostring(now)
end
local inflight = tonumber(h[4] or '0')
local started = tonumber(h[5] or '0')
if inflight > 0 and now - started > probe_timeout then
  inflight = 0  -- probes that never reported back (crashed replica) must not wedge the circuit
  redis.call('HSET', KEYS[1], 'probes', 0)
end
if inflight < probes then
  redis.call('HINCRBY', KEYS[1], 'probes', 1)
  redis.call('HSET', KEYS[1], 'probe_started', now)
  return 'probe'
end
return 'deny'
"""


@dataclass
class CircuitView:
    state: str = "closed"
    opened_at: float = 0.0
    cooldown: float = 0.0
    reason: str = ""
    opens: int = 0
    changed_at: float = 0.0

    def to_dict(self, now: float | None = None) -> dict[str, Any]:
        now = now or time.time()
        retry_in = max(0.0, self.opened_at + self.cooldown - now) if self.state == "open" else 0.0
        return {"state": self.state, "reason": self.reason, "opens": self.opens, "cooldown_s": self.cooldown,
                "opened_at": self.opened_at or None, "half_open_in_s": round(retry_in, 2), "changed_at": self.changed_at or None}


class CircuitBreaker:
    def __init__(self, redis: Redis, providers: list[str]):
        self.r = redis
        self.s = get_settings()
        self.providers = list(providers)
        self.local: dict[str, CircuitView] = {p: CircuitView() for p in providers}
        self._record = redis.register_script(RECORD_LUA)
        self._acquire = redis.register_script(ACQUIRE_LUA)
        self._task: asyncio.Task | None = None
        for p in providers:
            BREAKER_STATE.labels(p).set(0)

    @staticmethod
    def _keys(p: str) -> list[str]:
        return [f"tomato:cb:{p}", f"tomato:cb:{p}:calls", f"tomato:cb:{p}:fails"]

    def _set_local(self, p: str, state: str, **kw: Any) -> None:
        v = self.local.setdefault(p, CircuitView())
        if state != v.state:
            log.warning("circuit %s: %s -> %s %s", p, v.state, state, kw.get("reason", ""))
        v.state = state
        for k, val in kw.items():
            setattr(v, k, val)
        BREAKER_STATE.labels(p).set(STATE_NUM.get(state, 0))

    async def refresh(self) -> None:
        pipe = self.r.pipeline(transaction=False)
        for p in self.providers:
            pipe.hgetall(f"tomato:cb:{p}")
        results = await pipe.execute()
        for p, h in zip(self.providers, results):
            h = h or {}
            self._set_local(p, h.get("state", "closed"), opened_at=float(h.get("opened_at") or 0),
                            cooldown=float(h.get("cooldown") or 0), reason=h.get("reason", ""),
                            opens=int(h.get("opens") or 0), changed_at=float(h.get("changed_at") or 0))

    async def run(self, interval: float = 1.0) -> None:
        while True:
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # pragma: no cover - redis hiccup; keep last snapshot
                log.debug("breaker refresh failed: %s", e)
            await asyncio.sleep(interval)

    def start(self) -> None:
        self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    def is_available(self, p: str, now: float | None = None) -> bool:
        """Cheap local check used to order/filter candidates. Half-open/expired-open counts as available
        (``acquire`` then decides whether this request becomes a probe)."""
        v = self.local.get(p)
        if not v or v.state == "closed":
            return True
        if v.state == "open":
            return (now or time.time()) >= v.opened_at + v.cooldown
        return True

    async def acquire(self, p: str) -> str:
        v = self.local.get(p)
        if not v or v.state == "closed":
            return "allow"
        now = time.time()
        if v.state == "open" and now < v.opened_at + v.cooldown:
            return "deny"
        try:
            res = await self._acquire(keys=[f"tomato:cb:{p}"], args=[now, self.s.breaker_half_open_probes, self.s.attempt_timeout_s + 5])
        except Exception:
            return "allow"  # fail open if redis is unavailable: provider errors still fall back
        if res == "allow":
            self._set_local(p, "closed")
        elif res == "probe":
            self._set_local(p, "half_open")
        return res

    async def record(self, p: str, ok: bool) -> str | None:
        s = self.s
        try:
            state = await self._record(
                keys=self._keys(p),
                args=[time.time(), 1 if ok else 0, uuid.uuid4().hex[:12], s.breaker_window_s, s.breaker_min_calls,
                      s.breaker_failure_rate, s.breaker_consecutive_failures, s.breaker_cooldown_s,
                      s.breaker_max_cooldown_s, s.breaker_half_open_probes],
            )
        except Exception as e:
            log.debug("breaker record failed: %s", e)
            return None
        v = self.local.get(p)
        if v is None or state != v.state:
            await self.refresh()
        return state

    async def force(self, p: str, state: str, cooldown: float | None = None) -> None:
        key = f"tomato:cb:{p}"
        now = time.time()
        if state == "closed" or state == "reset":
            await self.r.delete(*self._keys(p))
        elif state == "open":
            cd = cooldown or self.s.breaker_cooldown_s
            await self.r.hset(key, mapping={"state": "open", "opened_at": now, "cooldown": cd, "probes": 0, "probe_ok": 0,
                                            "consec": 0, "reason": "forced_by_admin", "changed_at": now})
            await self.r.hincrby(key, "opens", 1)
        elif state == "half_open":
            await self.r.hset(key, mapping={"state": "half_open", "probes": 0, "probe_ok": 0, "probe_started": now,
                                            "reason": "forced_by_admin", "changed_at": now})
        else:
            raise ValueError(state)
        await self.refresh()

    def snapshot(self) -> dict[str, dict[str, Any]]:
        now = time.time()
        return {p: v.to_dict(now) for p, v in self.local.items()}
