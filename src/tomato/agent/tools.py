"""Agent tools over the mock orders DB. The policy engine is deterministic code (the LLM decides *which* tool to
call; money movement is always re-validated server-side, so a hallucinating model cannot over-refund)."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any

from tomato.agent.db import IST, OrdersDB

ISSUES = ["not_delivered", "cancelled", "wrong_order", "missing_items", "quality_issue", "late_delivery", "changed_mind", "other"]

TOOLS: list[dict[str, Any]] = [
    {"type": "function", "function": {
        "name": "lookup_customer",
        "description": "Find a customer and their recent orders by phone number or email.",
        "parameters": {"type": "object", "properties": {
            "phone": {"type": "string", "description": "10-digit Indian mobile number"},
            "email": {"type": "string"}}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_order",
        "description": "Get full details of an order: items, value, status, promised and delivery times.",
        "parameters": {"type": "object", "properties": {"order_id": {"type": "string", "description": "e.g. ORD-1002"}},
                       "required": ["order_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "check_refund_policy",
        "description": "Apply Tomato's refund policy to an order and issue. Returns the decision and the maximum refund amount. "
                       "Must be called before issue_refund.",
        "parameters": {"type": "object", "properties": {
            "order_id": {"type": "string"},
            "issue_type": {"type": "string", "enum": ISSUES},
            "missing_items": {"type": "array", "items": {"type": "string"},
                              "description": "Names of missing items (only for issue_type=missing_items)"}},
            "required": ["order_id", "issue_type"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "issue_refund",
        "description": "Refund the customer. The amount must not exceed what check_refund_policy allowed.",
        "parameters": {"type": "object", "properties": {
            "order_id": {"type": "string"},
            "amount_inr": {"type": "number"},
            "issue_type": {"type": "string", "enum": ISSUES},
            "reason": {"type": "string"},
            "missing_items": {"type": "array", "items": {"type": "string"}}},
            "required": ["order_id", "amount_inr", "issue_type", "reason"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "escalate_to_human",
        "description": "Hand the case to a human support specialist (use when the policy says escalate).",
        "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}, "reason": {"type": "string"}},
                       "required": ["order_id", "reason"], "additionalProperties": False}}},
]


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


class Toolbox:
    def __init__(self, db: OrdersDB):
        self.db = db

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        fn = getattr(self, f"t_{name}", None)
        if fn is None:
            return {"error": f"unknown tool {name}"}
        try:
            return fn(**args)
        except TypeError as e:
            return {"error": f"bad arguments for {name}: {e}"}

    # ---- tools ------------------------------------------------------------------------------------------------
    def t_lookup_customer(self, phone: str | None = None, email: str | None = None) -> dict[str, Any]:
        digits = "".join(ch for ch in (phone or "") if ch.isdigit())[-10:]
        rows = []
        if digits:
            rows = self.db.query("SELECT * FROM customers WHERE phone = ?", (digits,))
        if not rows and email:
            rows = self.db.query("SELECT * FROM customers WHERE lower(email) = lower(?)", (email.strip(),))
        if not rows:
            return {"found": False, "message": "No customer with that phone/email."}
        c = rows[0]
        orders = self.db.query("SELECT id, restaurant, value_inr, status, placed_at FROM orders WHERE customer_id = ? "
                               "ORDER BY placed_at DESC", (c["id"],))
        return {"found": True, "customer": c, "orders": orders}

    def t_get_order(self, order_id: str) -> dict[str, Any]:
        o = self.db.order(order_id)
        if o is None:
            return {"found": False, "message": f"Order {order_id} not found."}
        cust = self.db.query("SELECT id, name, phone, email FROM customers WHERE id = ?", (o["customer_id"],))
        o["customer"] = cust[0] if cust else None
        o["refunds_last_30_days"] = self.db.refunds_last_30d(o["customer_id"])
        o["existing_refunds"] = self.db.query("SELECT id, amount_inr, reason, created_at FROM refunds WHERE order_id = ?", (o["id"],))
        o["now"] = datetime.now(IST).isoformat(timespec="minutes")
        return {"found": True, "order": o}

    def policy(self, order_id: str, issue_type: str, missing_items: list[str] | None = None) -> dict[str, Any]:
        o = self.db.order(order_id)
        if o is None:
            return {"decision": "error", "explanation": f"Order {order_id} not found."}
        now = datetime.now(IST)
        value = float(o["value_inr"])
        delivered, promised = _dt(o["delivered_at"]), _dt(o["promised_at"])
        refunded = sum(r["amount_inr"] for r in self.db.query("SELECT amount_inr FROM refunds WHERE order_id = ?", (o["id"],)))

        def res(decision: str, pct: float, rule: str, why: str) -> dict[str, Any]:
            amount = round(max(0.0, value * pct / 100 - refunded), 2) if decision.endswith("refund") and pct else 0.0
            return {"order_id": o["id"], "decision": decision, "refund_percent": round(pct, 1), "max_refund_inr": amount,
                    "rule": rule, "explanation": why, "order_value_inr": value, "already_refunded_inr": refunded}

        if refunded >= value:
            return res("no_refund", 0, "-", "This order has already been fully refunded.")
        n30 = self.db.refunds_last_30d(o["customer_id"])
        if value > 2000 or n30 >= 3:
            return res("escalate", 0, "R1", f"Order value Rs {value:.0f} or {n30} refunds in 30 days needs a human review.")
        if delivered and now - delivered > timedelta(hours=24):
            return res("no_refund", 0, "R2", "The complaint was raised more than 24 hours after delivery.")
        if o["status"] in ("not_delivered", "cancelled_by_restaurant"):
            return res("full_refund", 100, "R3", f"Order status is {o['status']}.")
        if issue_type in ("not_delivered", "cancelled"):
            return res("escalate", 0, "R3", "The order is marked delivered; non-delivery claims need a human check.")
        if issue_type == "wrong_order":
            return res("full_refund", 100, "R4", "A completely wrong order was delivered.")
        if issue_type == "missing_items":
            names = [m.lower().strip() for m in missing_items or []]
            missing_value = sum(i["qty"] * i["price_inr"] for i in o["items"]
                                if any(n and (n in i["name"].lower() or i["name"].lower() in n) for n in names))
            if not missing_value:
                return res("need_info", 0, "R5", f"Ask which items were missing. Items in this order: {[i['name'] for i in o['items']]}")
            return res("partial_refund", missing_value / value * 100, "R5", f"Missing items worth Rs {missing_value:.0f}.")
        if issue_type == "quality_issue":
            if delivered and now - delivered <= timedelta(hours=2):
                return res("partial_refund", 50, "R6", "Food quality issue reported within 2 hours of delivery.")
            return res("no_refund", 0, "R6", "Quality issues must be reported within 2 hours of delivery.")
        if issue_type == "late_delivery":
            if delivered and promised and delivered - promised > timedelta(minutes=30):
                late = int((delivered - promised).total_seconds() // 60)
                return res("partial_refund", 20, "R7", f"Delivered {late} minutes after the promised time.")
            return res("no_refund", 0, "R7", "The order was not more than 30 minutes late.")
        return res("no_refund", 0, "R8", "Changed mind / taste preference is not covered by the refund policy.")

    def t_check_refund_policy(self, order_id: str, issue_type: str, missing_items: list[str] | None = None) -> dict[str, Any]:
        return self.policy(order_id, issue_type, missing_items)

    def t_issue_refund(self, order_id: str, amount_inr: float, issue_type: str, reason: str,
                       missing_items: list[str] | None = None) -> dict[str, Any]:
        p = self.policy(order_id, issue_type, missing_items)
        if p["decision"] not in ("full_refund", "partial_refund"):
            return {"ok": False, "error": f"Policy does not allow a refund: {p['decision']} ({p['explanation']})"}
        if float(amount_inr) > p["max_refund_inr"] + 0.5:
            return {"ok": False, "error": f"Amount Rs {amount_inr} exceeds the policy maximum Rs {p['max_refund_inr']}."}
        rid = f"RF-{uuid.uuid4().hex[:8].upper()}"
        self.db.execute("INSERT INTO refunds VALUES (?,?,?,?,?,?,?)",
                        (rid, p["order_id"], float(amount_inr), reason[:300], p["rule"], datetime.now(IST).isoformat(), "agent"))
        return {"ok": True, "refund_id": rid, "amount_inr": float(amount_inr), "order_id": p["order_id"],
                "eta": "3-5 business days to the original payment method"}

    def t_escalate_to_human(self, order_id: str, reason: str) -> dict[str, Any]:
        tid = f"ESC-{uuid.uuid4().hex[:6].upper()}"
        self.db.execute("INSERT INTO escalations VALUES (?,?,?,?)", (tid, order_id, reason[:300], datetime.now(IST).isoformat()))
        return {"ok": True, "ticket_id": tid, "sla": "A specialist will contact the customer within 4 hours."}


def parse_args(raw: str | dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        v = json.loads(raw or "{}")
        return v if isinstance(v, dict) else {}
    except json.JSONDecodeError:
        return {}
