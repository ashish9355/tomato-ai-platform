"""The evaluation server's sample traffic and the reset of visitors' changes."""
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from tomato.common.config import get_settings
from tomato.common.keys import hash_key
from tomato.control.seed import restore, seed
from tomato.workers import sample_traffic
from tomato.workers.sample_traffic import CALLERS, SampleTraffic, sample_key


def make_traffic(monkeypatch, answer: str = "Yes, under Orders.", down: bool = False) -> tuple[SampleTraffic, list[httpx.Request]]:
    monkeypatch.setattr(sample_traffic.asyncio, "sleep", AsyncMock())
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if down:
            raise httpx.ConnectError("down")
        return httpx.Response(200, headers={"x-tomato-request-id": "chatcmpl-1"}, json={"choices": [{"message": {"content": answer}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test")
    return SampleTraffic(client, client, client), seen


async def test_every_gateway_request_is_tagged_and_uses_a_sample_key(monkeypatch):
    traffic, seen = make_traffic(monkeypatch)
    for scenario in traffic.rotation:
        await scenario()
    chats = [r for r in seen if r.url.path == "/v1/chat/completions"]
    assert {r.headers["x-tomato-tags"] for r in chats} == {"sample-traffic"}
    assert {r.headers["authorization"].split()[1] for r in chats} == {sample_key(c) for c in CALLERS}
    assert any(r.url.path == "/api/chat" for r in seen)


@pytest.mark.parametrize("answer, score", [("Yes, under Orders.", 1), ("word " * 16, 0), ("", 0)])
async def test_ab_feedback_scores_the_word_limit(monkeypatch, answer, score):
    traffic, seen = make_traffic(monkeypatch, answer)
    await traffic.ab_test()
    assert seen[-1].url.path == "/v1/feedback"
    assert json.loads(seen[-1].content) == {"request_id": "chatcmpl-1", "score": score, "label": "max-15-words"}


@pytest.mark.parametrize("ab_report, expected", [([], True), ([{"ab_variant": "gpt-oss-120b"}], False)])
async def test_burst_is_only_for_servers_without_recent_sample_traffic(ab_report, expected):
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=ab_report)), base_url="http://test")
    assert await SampleTraffic(client, client, client).needs_burst() is expected


async def test_burst_survives_an_outage_and_leaves_clean_orders(monkeypatch):
    traffic, seen = make_traffic(monkeypatch, down=True)
    await traffic.burst()
    assert seen[-1].url.path == "/api/reset"


async def test_restore_undoes_old_edits_and_keeps_everything_else(pg_pool):
    async def label(prompt: str) -> int:
        return await pg_pool.fetchval("SELECT version FROM prompt_labels l JOIN prompts p ON p.id = l.prompt_id "
                                      "WHERE p.name = $1 AND label = 'production'", prompt)

    async def audited() -> set[str]:
        return {r["target"] for r in await pg_pool.fetch("SELECT target FROM audit_log WHERE actor = 'auto-reset'")}

    await seed(pg_pool)
    for table in ("teams", "routes"):
        await pg_pool.execute(f"UPDATE {table} SET created_at = now() - interval '1 day', updated_at = now() - interval '1 day'")
    old, recent = "now() - interval '3 hours'", "now()"
    await pg_pool.execute(f"UPDATE teams SET budget_inr = 0, allowed_models = '[]', updated_at = {old} WHERE name = 'refunds'")
    await pg_pool.execute(f"UPDATE teams SET budget_inr = 1, updated_at = {recent} WHERE name = 'growth-marketing'")
    await pg_pool.execute("DELETE FROM teams WHERE name = 'search-ranking'")
    await pg_pool.execute(f"UPDATE routes SET strategy = 'cheapest', updated_at = {old} WHERE name = 'default'")
    await pg_pool.execute(f"UPDATE routes SET strategy = 'fastest', updated_at = {recent} WHERE name = 'cheap'")
    await pg_pool.execute("INSERT INTO teams (name, budget_inr) VALUES ('visitor-team', 5)")
    for prompt, version, at in (("refund-decision", 2, old), ("refund-agent-system", 1, recent)):
        await pg_pool.execute(f"UPDATE prompt_labels l SET version = $2, updated_at = {at} FROM prompts p "
                              "WHERE p.id = l.prompt_id AND p.name = $1 AND label = 'production'", prompt, version)
    await pg_pool.execute("UPDATE api_keys SET status = 'revoked'")

    for _ in range(2):  # the second pass must not find anything to undo
        await restore(pg_pool, datetime.now(UTC) - timedelta(hours=2))
        budgets = {r["name"]: r["budget_inr"] for r in await pg_pool.fetch("SELECT name, budget_inr FROM teams")}
        assert budgets == {"platform": None, "customer-support": 2000, "refunds": 1000, "growth-marketing": 1,
                           "search-ranking": 300, "visitor-team": 5}
        assert await pg_pool.fetchval("SELECT allowed_models IS NULL FROM teams WHERE name = 'refunds'")
        strategies = {r["name"]: r["strategy"] for r in await pg_pool.fetch("SELECT name, strategy FROM routes")}
        assert strategies["default"] == "best_quality" and strategies["cheap"] == "fastest"
        assert await label("refund-decision") == 1 and await label("refund-agent-system") == 1
        active = {r["key_hash"] for r in await pg_pool.fetch("SELECT key_hash FROM api_keys WHERE status = 'active'")}
        s = get_settings()
        assert {hash_key(s.platform_api_key), hash_key(s.refund_agent_api_key)} <= active
        assert await audited() == {"refunds", "default", "refund-decision@production"}
    assert await pg_pool.fetchval("SELECT count(*) FROM audit_log") == 3
