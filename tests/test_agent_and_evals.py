"""Refund policy engine of the reference agent and the eval scorer."""
import pytest

from tomato.agent.db import OrdersDB
from tomato.agent.tools import Toolbox
from tomato.workers.jobs_worker import score, summarize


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


def test_eval_scorers():
    assert score('{"decision": "full_refund"}', {"decision": "full_refund"}, {"type": "json_match", "field": "decision"}) == (1.0, True)
    assert score("```json\n{\"decision\": \"no_refund\"}\n```", {"decision": "full_refund"},
                 {"type": "json_match", "field": "decision"}) == (0.0, False)
    assert score("Paris is the capital", "paris", {"type": "contains"})[1]
    assert score(" Yes ", "yes", {"type": "exact"})[1]


def test_eval_summary_picks_best_cell():
    rows = [{"prompt_version": v, "model": m, "passed": p, "latency_ms": 100 * v, "cost_inr": 0.01, "error": None,
             "tokens_in": 1, "tokens_out": 1}
            for v, m, p in [(1, "a", False), (1, "a", True), (2, "a", True), (2, "a", True), (2, "b", True), (2, "b", False)]]
    s = summarize(rows)
    assert s["best"] == {"prompt_version": 2, "model": "a"}
    cell = next(c for c in s["cells"] if c["prompt_version"] == 1)
    assert cell["accuracy"] == 0.5 and cell["n"] == 2
