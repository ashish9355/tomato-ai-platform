"""Refund policy engine of the reference agent and the eval scorer."""
import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest

from tomato.agent.db import OrdersDB
from tomato.agent.main import reset_if_idle
from tomato.agent.tools import Toolbox
from tomato.workers.jobs_worker import JobsWorker, Pace, score, summarize


@pytest.fixture
def tb(tmp_path):
    return Toolbox(OrdersDB(str(tmp_path / "orders.db")))


@pytest.mark.parametrize("order, issue, decision, rule", [
    ("ORD-1001", "not_delivered", "full_refund", "R3"),
    ("ORD-1007", "cancelled", "full_refund", "R3"),
    ("ORD-1006", "missing_items", "escalate", "R1"),       # value > Rs 2000
    ("ORD-1008", "changed_mind", "escalate", "R1"),        # customer already has 3 refunds this month
    ("ORD-1004", "quality_issue", "no_refund", "R2"),      # complaint > 24h after delivery
    ("ORD-1002", "quality_issue", "partial_refund", "R6"),
    ("ORD-1005", "late_delivery", "partial_refund", "R7"),
    ("ORD-1003", "changed_mind", "no_refund", "R8"),
])
def test_policy_rules(tb, order, issue, decision, rule):
    p = tb.policy(order, issue)
    assert (p["decision"], p["rule"]) == (decision, rule)


def test_missing_items_refund_value_and_server_side_cap(tb):
    p = tb.policy("ORD-1003", "missing_items", ["fries"])
    assert p["decision"] == "partial_refund" and p["max_refund_inr"] == 120.0
    over = tb.call("issue_refund", {"order_id": "ORD-1003", "amount_inr": 999, "issue_type": "missing_items",
                                    "reason": "x", "missing_items": ["fries"]})
    assert not over["ok"]
    ok = tb.call("issue_refund", {"order_id": "ORD-1003", "amount_inr": 120, "issue_type": "missing_items",
                                  "reason": "x", "missing_items": ["fries"]})
    assert ok["ok"]
    assert tb.policy("ORD-1003", "missing_items", ["fries"])["max_refund_inr"] == 0.0  # no double refund


def test_orders_start_afresh_only_after_30_idle_minutes(tb):
    db, minute = tb.db, 60
    agent = SimpleNamespace(sessions={"s": SimpleNamespace(updated=db.seeded_at + 20 * minute)})
    assert tb.call("issue_refund", {"order_id": "ORD-1001", "amount_inr": 360, "issue_type": "not_delivered", "reason": "x"})["ok"]
    assert not reset_if_idle(db, agent, db.seeded_at + 45 * minute)  # last message was 25 minutes ago
    assert tb.policy("ORD-1001", "not_delivered")["decision"] == "no_refund"
    assert reset_if_idle(db, agent, db.seeded_at + 51 * minute)
    assert tb.policy("ORD-1001", "not_delivered")["decision"] == "full_refund" and not agent.sessions


def test_eval_scorers():
    assert score('{"decision": "full_refund"}', {"decision": "full_refund"}, {"type": "json_match", "field": "decision"}) == (1.0, True)
    assert score("```json\n{\"decision\": \"no_refund\"}\n```", {"decision": "full_refund"},
                 {"type": "json_match", "field": "decision"}) == (0.0, False)
    assert score("Paris is the capital", "paris", {"type": "contains"})[1]
    assert score(" Yes ", "yes", {"type": "exact"})[1]


async def test_eval_calls_are_spaced_only_after_a_rate_limit():
    pace, t0 = Pace(), time.monotonic()
    await asyncio.gather(*(pace.wait() for _ in range(5)))
    assert time.monotonic() - t0 < 0.05
    pace.rate_limited(0.1)
    starts = []
    for _ in range(3):
        await pace.wait()
        starts.append(time.monotonic() - t0)
    assert starts[0] >= 0.1 and starts[2] - starts[0] >= 0.2


@pytest.mark.parametrize("retry_after, calls", [("0", 3), ("864", 1)])
async def test_eval_retries_a_rate_limit_but_not_a_used_up_daily_quota(retry_after, calls):
    seen = []

    def gateway(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(429, headers={"retry-after": retry_after}, json={"error": {"message": "limited"}})

    worker = JobsWorker(None, None, None)
    worker.gw = httpx.AsyncClient(transport=httpx.MockTransport(gateway), base_url="http://test")
    resp, _, err = await worker._call({}, {}, attempts=3, pace=Pace())
    assert len(seen) == calls and resp.status_code == 429 and "limited" in err


def test_eval_summary_picks_best_cell():
    rows = [{"prompt_version": v, "model": m, "passed": p, "latency_ms": 100 * v, "cost_inr": 0.01, "error": None,
             "tokens_in": 1, "tokens_out": 1}
            for v, m, p in [(1, "a", False), (1, "a", True), (2, "a", True), (2, "a", True), (2, "b", True), (2, "b", False)]]
    s = summarize(rows)
    assert s["best"] == {"prompt_version": 2, "model": "a"}
    cell = next(c for c in s["cells"] if c["prompt_version"] == 1)
    assert cell["accuracy"] == 0.5 and cell["n"] == 2
