"""Idempotent demo seed: routing policies, demo teams, prompt registry (v1/v2) and an eval dataset.

Runs automatically at control-plane start when SEED_DEMO=true, or manually: ``python -m tomato.control.seed``.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime
from typing import Any

import asyncpg

from tomato.common.catalog import get_catalog
from tomato.common.config import get_settings
from tomato.common.db import create_pool, migrate
from tomato.common.keys import display_prefix, hash_key
from tomato.common.teamstore import TEAM_MUTABLE, create_team, ensure_platform_team

log = logging.getLogger("tomato.seed")
ZERO = "00000000-0000-0000-0000-000000000000"

ROUTES: list[dict[str, Any]] = [
    {"name": "default", "strategy": "best_quality", "candidates": [], "config": {}},
    {"name": "cheap", "strategy": "cheapest", "candidates": [], "config": {}},
    {"name": "fast", "strategy": "fastest", "candidates": [], "config": {}},
    {"name": "agent", "strategy": "best_quality",
     "candidates": ["groq/gpt-oss-120b", "gemini/gemini-3.5-flash-lite", "groq/qwen3.8-27b"], "config": {}},
    {"name": "support", "strategy": "best_quality",
     "candidates": ["groq/gpt-oss-120b", "gemini/gemini-3.5-flash-lite"],
     "config": {"shadow": {"model": "gemini/gemini-3.1-flash-lite", "sample_rate": 0.25}}},
    {"name": "support-ab", "strategy": "ab", "candidates": [],
     "config": {"variants": [{"name": "gpt-oss-120b", "model": "groq/gpt-oss-120b", "weight": 50},
                             {"name": "gemini-3.5-flash-lite", "model": "gemini/gemini-3.5-flash-lite", "weight": 50}]}},
]

TEAMS: list[dict[str, Any]] = [
    {"name": "customer-support", "budget_inr": 2000, "rpm": 600, "default_route": "support",
     "blocked_topics": ["politics", {"name": "medical advice", "description": "diagnosing illness or recommending medicines",
                                     "examples": ["what medicine should I take for fever", "is this rash serious"]}]},
    {"name": "refunds", "budget_inr": 1000, "rpm": 300, "default_route": "agent", "blocked_topics": ["politics"]},
    {"name": "growth-marketing", "budget_inr": 500, "rpm": 120, "default_route": "cheap",
     "blocked_topics": [{"name": "competitor pricing", "description": "prices, discounts or offers of rival food delivery apps",
                         "keywords": ["swiggy price", "zepto discount", "competitor offer"]}]},
    {"name": "search-ranking", "budget_inr": 300, "rpm": 1200, "default_route": "fast", "cache_threshold": 0.95},
]

REFUND_POLICY = """Tomato refund policy (apply strictly, first matching rule wins):
R1. Order value above Rs 2000 OR the customer already got 3+ refunds in the last 30 days -> "escalate".
R2. Complaint raised more than 24 hours after delivery -> "no_refund".
R3. Order never delivered, or cancelled by the restaurant -> "full_refund" (100%).
R4. Completely wrong order delivered -> "full_refund" (100%).
R5. Some items missing -> "partial_refund", refund_percent = value of missing items / order value * 100 (rounded).
R6. Food quality issue (cold, spilled, stale) reported within 2 hours of delivery -> "partial_refund" with 50%.
R7. Delivered more than 30 minutes after the promised time -> "partial_refund" with 20%.
R8. Anything else (changed mind, disliked taste, ordered by mistake) -> "no_refund"."""

DECISION_SCHEMA = {
    "type": "json_schema",
    "json_schema": {"name": "refund_decision", "schema": {
        "type": "object",
        "properties": {"decision": {"type": "string", "enum": ["full_refund", "partial_refund", "no_refund", "escalate"]},
                       "refund_percent": {"type": "number", "minimum": 0, "maximum": 100},
                       "reason": {"type": "string"}},
        "required": ["decision", "refund_percent", "reason"], "additionalProperties": False}},
}

PROMPTS: list[dict[str, Any]] = [
    {
        "name": "refund-decision",
        "description": "Classifies a refund request into a policy decision (JSON output).",
        "versions": [
            {"notes": "v1: plain instruction, no explicit policy",
             "template": [
                 {"role": "system", "content": "You are a helpful refund assistant for Tomato, a food delivery app. "
                                               "Decide whether the customer should get a refund."},
                 {"role": "user", "content": "Order: {{ order }}\nComplaint: {{ complaint }}\n"
                                             "Reply in JSON with decision (full_refund, partial_refund, no_refund or escalate), "
                                             "refund_percent and reason."}],
             "variables": [{"name": "order"}, {"name": "complaint"}],
             "params": {"temperature": 0, "max_tokens": 200, "response_format": DECISION_SCHEMA}},
            {"notes": "v2: explicit policy rules + step-by-step rule matching",
             "template": [
                 {"role": "system", "content": "You are Tomato's refund decision engine. " + REFUND_POLICY +
                                               "\nCheck the rules in order R1..R8 and use the FIRST rule that matches. "
                                               "Quote the rule id in the reason."},
                 {"role": "user", "content": "Order: {{ order }}\nComplaint: {{ complaint }}"}],
             "variables": [{"name": "order"}, {"name": "complaint"}],
             "params": {"temperature": 0, "max_tokens": 200, "response_format": DECISION_SCHEMA}},
        ],
        "labels": {"production": 1},
    },
    {
        "name": "refund-agent-system",
        "description": "System prompt of the refund-resolution agent.",
        "versions": [
            {"notes": "v1",
             "template": [{"role": "system", "content":
                           "You are Tomato's refund resolution agent talking to {{ customer_name }}. Use the tools to look up "
                           "orders, check the refund policy and issue refunds. Never invent order details. " + REFUND_POLICY +
                           "\nAlways call check_refund_policy before issue_refund. Escalate to a human when the policy says "
                           "escalate. Keep replies short, warm and in the customer's language (English or Hindi)."}],
             "variables": [{"name": "customer_name", "default": "the customer"}],
             "params": {"temperature": 0.2}},
            {"notes": "v2: order-id-first tool strategy, act without re-confirmation, mirror the customer's language",
             "template": [{"role": "system", "content":
                           "You are Tomato's refund resolution agent talking to {{ customer_name }}.\n"
                           "Workflow:\n"
                           "1. If the customer mentions an order id (like ORD-1234), call get_order with it. Only call "
                           "lookup_customer when there is no order id but a phone/email is given. Never call a tool with empty "
                           "arguments; ask the customer instead.\n"
                           "2. Classify the issue (not_delivered, cancelled, wrong_order, missing_items, quality_issue, "
                           "late_delivery, changed_mind, other) and call check_refund_policy.\n"
                           "3. If the decision is full_refund or partial_refund, call issue_refund right away for max_refund_inr "
                           "(do not ask for confirmation). If it is escalate, call escalate_to_human. If need_info, ask the "
                           "missing question. If no_refund, explain the rule kindly.\n"
                           "4. Reply in 1-3 short sentences in the same language and script the customer used (English, Hindi "
                           "or Hinglish), mentioning the amount and refund id when a refund was issued.\n"
                           "Never invent order details or amounts; only tool results are facts.\n" + REFUND_POLICY}],
             "variables": [{"name": "customer_name", "default": "the customer"}],
             "params": {"temperature": 0.2}},
        ],
        "labels": {"production": 2, "previous": 1},
    },
]


def _order(value: int, status: str, delivered: str, items: str, refunds_30d: int = 0, promised: str | None = None) -> str:
    o = {"value_inr": value, "status": status, "delivered_at": delivered, "items": items, "refunds_last_30_days": refunds_30d}
    if promised:
        o["promised_at"] = promised
    return str(o)


DATASET = {
    "name": "refund-decisions-v1",
    "description": "Golden set for the refund-decision prompt (expected decision per policy rule).",
    "scorer": {"type": "json_match", "field": "decision"},
    "items": [
        {"variables": {"order": _order(450, "not_delivered", "-", "2x paneer roll"), "complaint": "My order never arrived, rider marked it delivered."},
         "expected": {"decision": "full_refund"}, "tags": ["R3"]},
        {"variables": {"order": _order(380, "cancelled_by_restaurant", "-", "veg biryani"), "complaint": "Restaurant cancelled after 40 minutes, I want my money back"},
         "expected": {"decision": "full_refund"}, "tags": ["R3"]},
        {"variables": {"order": _order(2600, "delivered", "today 13:10", "party pack x4"), "complaint": "Two of the four boxes were missing"},
         "expected": {"decision": "escalate"}, "tags": ["R1"]},
        {"variables": {"order": _order(520, "delivered", "today 20:05", "pizza, garlic bread", refunds_30d=4), "complaint": "Pizza was cold"},
         "expected": {"decision": "escalate"}, "tags": ["R1"]},
        {"variables": {"order": _order(300, "delivered", "3 days ago", "masala dosa"), "complaint": "The dosa was soggy, refund please"},
         "expected": {"decision": "no_refund"}, "tags": ["R2"]},
        {"variables": {"order": _order(640, "delivered", "today 19:30", "chicken thali"), "complaint": "I got someone else's order, a fish curry and rice"},
         "expected": {"decision": "full_refund"}, "tags": ["R4"]},
        {"variables": {"order": _order(800, "delivered", "today 21:00", "burger 200, fries 100, shake 150, wrap 350"), "complaint": "The wrap was missing from the bag"},
         "expected": {"decision": "partial_refund"}, "tags": ["R5"]},
        {"variables": {"order": _order(350, "delivered", "45 minutes ago", "hakka noodles"), "complaint": "Noodles were ice cold and the box had spilled"},
         "expected": {"decision": "partial_refund"}, "tags": ["R6"]},
        {"variables": {"order": _order(420, "delivered", "today 14:10", "dal makhani, naan", promised="today 13:20"), "complaint": "Delivery was 50 minutes late, food fine"},
         "expected": {"decision": "partial_refund"}, "tags": ["R7"]},
        {"variables": {"order": _order(250, "delivered", "1 hour ago", "cold coffee"), "complaint": "I don't like the taste, I changed my mind"},
         "expected": {"decision": "no_refund"}, "tags": ["R8"]},
        {"variables": {"order": _order(199, "delivered", "20 minutes ago", "samosa x2"), "complaint": "Ordered by mistake, please cancel and refund"},
         "expected": {"decision": "no_refund"}, "tags": ["R8"]},
        {"variables": {"order": _order(560, "delivered", "30 minutes ago", "butter chicken, 2 roti"), "complaint": "Khana bilkul thanda tha aur gravy gir gayi thi"},
         "expected": {"decision": "partial_refund"}, "tags": ["R6", "hindi"]},
    ],
}


async def _seed_routes(conn: asyncpg.Connection) -> None:
    cat = get_catalog()
    for r in ROUTES:
        cands = [c for c in r["candidates"] if cat.get(c)]
        await conn.execute(
            f"INSERT INTO routes (team_id, name, strategy, candidates, config) VALUES (NULL, $1, $2, $3, $4) "
            f"ON CONFLICT (COALESCE(team_id, '{ZERO}'::uuid), name) DO NOTHING",
            r["name"], r["strategy"], cands, r["config"])


async def _seed_teams(pool: asyncpg.Pool) -> dict[str, str]:
    s = get_settings()
    keys: dict[str, str] = {}
    for t in TEAMS:
        tid = await pool.fetchval("SELECT id FROM teams WHERE name = $1", t["name"])
        if tid is None:
            extra = {k: v for k, v in t.items() if k not in ("name", "rpm", "budget_inr", "blocked_topics")}
            team, key, _ = await create_team(pool, t["name"], rpm=t.get("rpm"), budget_inr=t.get("budget_inr"),
                                             blocked_topics=t.get("blocked_topics"), **extra)
            tid = team["id"]
            keys[t["name"]] = key
            log.info("seeded team %s (key %s...)", t["name"], key[:10])
        if t["name"] == "refunds":  # deterministic key so the reference agent container can be configured via env
            await pool.execute(
                "INSERT INTO api_keys (team_id, name, key_prefix, key_hash, rpm_limit) VALUES ($1, 'refund-agent', $2, $3, 300) "
                "ON CONFLICT (key_hash) DO NOTHING",
                uuid.UUID(str(tid)), display_prefix(s.refund_agent_api_key), hash_key(s.refund_agent_api_key))
    return keys


async def _seed_prompts(conn: asyncpg.Connection) -> None:
    for p in PROMPTS:
        if await conn.fetchval("SELECT 1 FROM prompts WHERE name = $1 AND team_id IS NULL", p["name"]):
            continue
        pid = await conn.fetchval("INSERT INTO prompts (name, description) VALUES ($1, $2) RETURNING id", p["name"], p["description"])
        for i, v in enumerate(p["versions"], start=1):
            await conn.execute("INSERT INTO prompt_versions (prompt_id, version, template, variables, params, notes, created_by) "
                               "VALUES ($1,$2,$3,$4,$5,$6,'seed')", pid, i, v["template"], v["variables"], v["params"], v["notes"])
        for label, ver in p["labels"].items():
            await conn.execute("INSERT INTO prompt_labels (prompt_id, label, version, updated_by) VALUES ($1,$2,$3,'seed')", pid, label, ver)
            await conn.execute("INSERT INTO prompt_label_history (prompt_id, label, from_version, to_version, actor) "
                               "VALUES ($1,$2,NULL,$3,'seed')", pid, label, ver)


async def _seed_dataset(conn: asyncpg.Connection) -> None:
    d = DATASET
    if await conn.fetchval("SELECT 1 FROM datasets WHERE name = $1", d["name"]):
        return
    did = await conn.fetchval("INSERT INTO datasets (name, description, scorer) VALUES ($1,$2,$3) RETURNING id",
                              d["name"], d["description"], d["scorer"])
    await conn.executemany("INSERT INTO dataset_items (dataset_id, variables, expected, tags) VALUES ($1,$2,$3,$4)",
                           [(did, it["variables"], it["expected"], it["tags"]) for it in d["items"]])


async def seed(pool: asyncpg.Pool) -> dict[str, str]:
    await ensure_platform_team(pool)
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(72000002)")
        await _seed_routes(conn)
        await _seed_prompts(conn)
        await _seed_dataset(conn)
    return await _seed_teams(pool)


async def ensure_key(pool: asyncpg.Pool, team: str, name: str, key: str, rpm: int) -> None:
    """Make ``key`` an active key of ``team``, even if it was revoked or its team was deleted and re-created."""
    await pool.execute(
        "INSERT INTO api_keys (team_id, name, key_prefix, key_hash, rpm_limit) SELECT id, $2, $3, $4, $5 FROM teams WHERE name = $1 "
        "ON CONFLICT (key_hash) DO UPDATE SET team_id = EXCLUDED.team_id, status = 'active', rpm_limit = EXCLUDED.rpm_limit",
        team, name, display_prefix(key), hash_key(key), rpm)


async def restore(pool: asyncpg.Pool, edited_before: datetime) -> None:
    """Undo visitors' changes on an open evaluation server, so one visitor can't break the demo for the next.

    Deleted seed items and revoked service keys come back at once. Edits to seeded teams, routes and prompt labels are
    undone (and audited) once they are older than ``edited_before``. Anything visitors created themselves is left alone.
    """
    await seed(pool)
    s = get_settings()
    await ensure_key(pool, "platform", "platform", s.platform_api_key, 100_000)
    await ensure_key(pool, "refunds", "refund-agent", s.refund_agent_api_key, 300)
    restored: list[tuple[str, str]] = []
    async with pool.acquire() as conn, conn.transaction():
        for t in [{"name": "platform", "cache_enabled": False}, *TEAMS]:
            args: list[Any] = [t["name"], edited_before]
            sets = []
            for col in sorted(TEAM_MUTABLE - {"name"}):
                if col in t:
                    args.append(t[col])
                sets.append(f"{col} = ${len(args)}" if col in t else f"{col} = DEFAULT")
            if await conn.fetchval(f"UPDATE teams SET {', '.join(sets)}, updated_at = created_at WHERE name = $1 "
                                   "AND updated_at > created_at AND updated_at < $2 RETURNING 1", *args):
                restored.append(("team.restore", t["name"]))
        cat = get_catalog()
        for r in ROUTES:
            if await conn.fetchval(
                    "UPDATE routes SET strategy = $3, candidates = $4, config = $5, updated_at = created_at WHERE name = $1 "
                    "AND team_id IS NULL AND updated_at > created_at AND updated_at < $2 RETURNING 1",
                    r["name"], edited_before, r["strategy"], [c for c in r["candidates"] if cat.get(c)], r["config"]):
                restored.append(("route.restore", r["name"]))
        for p in PROMPTS:
            for label, version in p["labels"].items():
                if await conn.fetchval(
                        "WITH old AS (SELECT l.prompt_id, l.version FROM prompt_labels l JOIN prompts p ON p.id = l.prompt_id "
                        "WHERE p.team_id IS NULL AND p.name = $1 AND l.label = $2 AND l.version <> $3 AND l.updated_at < $4), "
                        "upd AS (UPDATE prompt_labels l SET version = $3, updated_at = now() FROM old "
                        "WHERE l.prompt_id = old.prompt_id AND l.label = $2) "
                        "INSERT INTO prompt_label_history (prompt_id, label, from_version, to_version, actor) "
                        "SELECT prompt_id, $2, version, $3, 'auto-reset' FROM old RETURNING 1",
                        p["name"], label, version, edited_before):
                    restored.append(("prompt.restore", f"{p['name']}@{label}"))
        await conn.executemany("INSERT INTO audit_log (actor, action, target) VALUES ('auto-reset', $1, $2)", restored)


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    pool = await create_pool(min_size=1, max_size=2)
    await migrate(pool)
    keys = await seed(pool)
    for name, key in keys.items():
        print(f"{name}: {key}")
    await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
