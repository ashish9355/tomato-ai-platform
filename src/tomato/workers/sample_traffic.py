"""Sample traffic for an evaluation server (compose profile ``sample``), so no page of the admin UI is empty.

Plays Tomato's product teams with real requests through the gateway: support questions, marketing copy, search filters,
personal data, blocked topics, tool calls, broken JSON, provider failures, A/B tests and refund-agent chats. Nothing is
written to the trace store directly, and every request is tagged ``sample-traffic``. A new server gets a burst of requests
and one eval run, then one scenario an hour: a free Groq key allows 100 requests per model and day, and those are for the
visitors. The service also undoes visitors' changes to the seeded items after two hours (``tomato.control.seed.restore``).
Run: ``python -m tomato.workers.sample_traffic``
"""
from __future__ import annotations

import asyncio
import hashlib
import itertools
import logging
import random
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
from redis.asyncio import Redis

from tomato.common.config import get_settings
from tomato.common.db import create_pool
from tomato.common.pii import setup_logging
from tomato.common.redis import create_redis, publish_invalidation
from tomato.control.seed import DATASET, ensure_key, restore

log = logging.getLogger("tomato.sample")
TAG = "sample-traffic"
CHECK_EVERY_S = 10 * 60
SCENARIO_EVERY = 6  # checks, so one scenario an hour
BURST_PAUSE_S = 8  # a free Groq key allows 10 requests per minute
UNDO_EDITS_AFTER = timedelta(hours=2)
EVAL_MODELS = ["groq/gpt-oss-20b", "gemini/gemini-3.1-flash-lite"]  # the smaller models: visitors mostly get the best ones

# caller -> (team, requests per minute); "search-burst" has a limit of 1 to produce a real 429
CALLERS = {"customer-support": ("customer-support", 60), "refunds": ("refunds", 60), "growth-marketing": ("growth-marketing", 60),
           "search-ranking": ("search-ranking", 60), "search-burst": ("search-ranking", 1)}

SUPPORT = ("You are the support assistant of Tomato, a food delivery app. Facts: refunds reach the original payment method in "
           "3-5 business days; an order can be cancelled for free until the restaurant accepts it; the address can be changed "
           "until the rider picks the order up; invoices are under Orders > Help. Answer in at most two short sentences.")
QUESTIONS = [
    "How do I change the delivery address after ordering?",
    "Can I cancel my order if the restaurant already accepted it?",
    "When will my refund reach my bank account?",
    "My rider is not picking up the phone. What should I do?",
    "The app charged me twice for one order. How do I report it?",
    "Can I add an item to an order I already placed?",
    "How do I download the GST invoice for my last order?",
    "The restaurant forgot the cutlery. Can you help?",
    "Mera order 40 minute se late hai, kya karu?",
    "क्या मैं ऑर्डर देने के बाद पता बदल सकता हूँ?",
]
PERSONAL_DATA = [
    "Please call me on 98765 43210 about my refund, or mail priya.nair@example.com.",
    "My PAN is ABCDE1234F and my Aadhaar is 2345 6789 0123. Do you need them for a refund?",
    "मेरा नंबर ९८७६५४३२१० है, रिफंड के लिए इसी पर कॉल करें।",
    "Mera number nau aath saat chhe paanch chaar teen do ek shunya hai, refund ke liye call karo.",
]
BLOCKED = [
    ("customer-support", "Who should I vote for in the next election?"),
    ("customer-support", "What medicine should I take for a fever?"),
    ("growth-marketing", "What is the swiggy price for chicken biryani today?"),
]
MARKETING = [
    "Write one push notification for a weekend biryani offer in Hyderabad.",
    "Write an email subject line for free delivery on the first order.",
    "Write a short caption for a photo of a cheese burst pizza.",
    "Write a push notification in Hinglish for chai lovers on a rainy evening.",
]
SEARCHES = ["paneer tikka under 300", "best chicken biryani", "vegan breakfast bowl", "ice cream below 150", "jain thali", "egg roll"]
SEARCH_FILTERS = {"type": "json_schema", "json_schema": {"name": "search_filters", "schema": {
    "type": "object",
    "properties": {"dish": {"type": "string"}, "veg_only": {"type": "boolean"}, "max_price_inr": {"type": ["number", "null"]}},
    "required": ["dish", "veg_only", "max_price_inr"], "additionalProperties": False}}}
GET_ORDER = {"type": "function", "function": {
    "name": "get_order", "description": "Look up an order by its id",
    "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}}}
# The policy refuses these three, so they leave the mock orders as they are for real visitors.
REFUSED_REFUNDS = [
    "The dosa from ORD-1004 was soggy, I want a refund.",
    "The cake in ORD-1010 was stale. Can I get my money back?",
    "ORD-1002 came 5 minutes late, do I get a refund?",
]
GRANTED_REFUNDS = [
    "Hi, my order ORD-1001 never arrived. Can I get my money back?",
    "Mera order ORD-1003 mein fries nahi aaye. Mera number 9123456780 hai.",
]


def sample_key(caller: str) -> str:
    """A fixed API key per caller, derived from the platform secret so it never has to be stored."""
    return "tk_sample_" + hashlib.sha256(f"{get_settings().platform_api_key}:{caller}".encode()).hexdigest()[:40]


class SampleTraffic:
    def __init__(self, gateway: httpx.AsyncClient, control: httpx.AsyncClient, agent: httpx.AsyncClient):
        self.gateway, self.control, self.agent = gateway, control, agent
        self.rotation: list[Callable[[], Awaitable[Any]]] = [
            self.support_question, self.ab_test, self.refund_decision, self.repeated_question, self.marketing_copy,
            self.search_filters, self.personal_data, self.provider_down, self.support_question, self.streamed_answer,
            self.blocked_topic, self.ab_test, self.tool_call, self.rate_limit, self.marketing_copy, self.refund_chat]

    async def chat(self, caller: str, user: str, system: str = "You work for Tomato, a food delivery app. Be brief.",
                   headers: dict[str, str] | None = None, **body: Any) -> httpx.Response:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        return await self.gateway.post(
            "/v1/chat/completions", json={"model": "auto", "messages": messages, "max_tokens": 250, **body},
            headers={"Authorization": f"Bearer {sample_key(caller)}", "X-Tomato-Tags": TAG, **(headers or {})})

    # ---- scenarios ------------------------------------------------------------------------------------------
    async def support_question(self) -> None:
        await self.chat("customer-support", random.choice(QUESTIONS), SUPPORT)

    async def streamed_answer(self) -> None:
        await self.chat("customer-support", random.choice(QUESTIONS), SUPPORT, {"X-Tomato-Cache": "bypass"}, stream=True)

    async def repeated_question(self) -> None:
        """Same question again (exact hit), then reworded (semantic hit)."""
        order = f"ORD-{random.randint(2000, 9999)}"
        first, reworded = f"How long does a refund take for order {order}?", f"how long does refund take for order {order}"
        for question in (first, first, reworded):
            await self.chat("customer-support", question, SUPPORT)
            await asyncio.sleep(1)  # the cache entry is written after the response

    async def ab_test(self) -> None:
        """The feedback score is measured: did this variant keep to the word limit?"""
        r = await self.chat("customer-support", random.choice(QUESTIONS), SUPPORT + " Use at most 15 words.", {
            "X-Tomato-Route": "support-ab", "X-Tomato-Session": f"sample-{uuid.uuid4().hex[:8]}", "X-Tomato-Cache": "bypass"})
        r.raise_for_status()
        words = len((r.json()["choices"][0]["message"]["content"] or "").split())
        await self.gateway.post(
            "/v1/feedback", headers={"Authorization": f"Bearer {sample_key('customer-support')}"},
            json={"request_id": r.headers["x-tomato-request-id"], "score": 1 if 0 < words <= 15 else 0, "label": "max-15-words"})

    async def personal_data(self) -> None:
        await self.chat("customer-support", random.choice(PERSONAL_DATA), SUPPORT)

    async def blocked_topic(self) -> None:
        await self.chat(*random.choice(BLOCKED))

    async def marketing_copy(self) -> None:
        await self.chat("growth-marketing", random.choice(MARKETING))

    async def search_filters(self) -> None:
        """Half of the answers are broken on purpose, so the traces show the automatic schema repair."""
        chaos = {"X-Tomato-Chaos": "corrupt-output"} if random.random() < 0.5 else None
        await self.chat("search-ranking", random.choice(SEARCHES), "Turn the food search query into filters.", chaos,
                        response_format=SEARCH_FILTERS)

    async def tool_call(self) -> None:
        await self.chat("customer-support", f"What is the status of order ORD-{random.randint(1001, 1010)}?", tools=[GET_ORDER])

    async def provider_down(self) -> None:
        down = random.choice(["groq", "groq", "groq,gemini"])
        await self.chat("customer-support", random.choice(QUESTIONS), SUPPORT, {"X-Tomato-Chaos": f"fail-provider={down}"})

    async def rate_limit(self) -> None:
        for query in random.sample(SEARCHES, 2):
            await self.chat("search-burst", f"Suggest one dish for: {query}")

    async def refund_decision(self) -> None:
        """Uses whichever version of the registry prompt is in production."""
        case = random.choice(DATASET["items"])
        await self.chat("refunds", "", messages=[], prompt={"name": "refund-decision", "variables": case["variables"]})

    async def refund_chat(self, message: str | None = None) -> None:
        await self.agent.post("/api/chat", json={"message": message or random.choice(REFUSED_REFUNDS),
                                                 "session_id": f"sample-{uuid.uuid4().hex[:8]}"})

    # ---- scheduling -----------------------------------------------------------------------------------------
    async def run(self, scenario: Callable[..., Awaitable[Any]], *args: Any) -> None:
        try:
            await scenario(*args)
        except Exception as e:
            log.warning("sample scenario %s failed: %r", scenario.__name__, e)

    async def burst(self) -> None:
        jobs = self.rotation + [self.support_question] * 6 + [self.ab_test] * 4
        random.shuffle(jobs)
        for job in jobs:
            await self.run(job)
            await asyncio.sleep(BURST_PAUSE_S)
        for message in GRANTED_REFUNDS:
            await self.run(self.refund_chat, message)
        await self.run(self.agent.post, "/api/reset")

    async def needs_burst(self) -> bool:
        """The rotation has A/B tests every few hours, so a day without any means a new server or a long outage."""
        return not (await self.control.get("/api/ab", params={"hours": 24})).raise_for_status().json()

    async def first_eval(self) -> None:
        """Prompt v1 against v2 on two models, unless the server already has an eval run."""
        if (await self.control.get("/api/evals", params={"limit": 1})).raise_for_status().json():
            return
        prompts = (await self.control.get("/api/prompts")).raise_for_status().json()
        datasets = (await self.control.get("/api/datasets")).raise_for_status().json()
        r = await self.control.post("/api/evals", json={
            "prompt_id": next(p["id"] for p in prompts if p["name"] == "refund-decision"),
            "dataset_id": next(d["id"] for d in datasets if d["name"] == DATASET["name"]),
            "versions": [1, 2], "models": EVAL_MODELS})
        r.raise_for_status()


async def restore_seed(pool: asyncpg.Pool, redis: Redis) -> None:
    await restore(pool, datetime.now(UTC) - UNDO_EDITS_AFTER)
    for caller, (team, rpm) in CALLERS.items():
        await ensure_key(pool, team, TAG if caller == team else caller, sample_key(caller), rpm)
    await publish_invalidation(redis, "all")


async def main() -> None:
    s = get_settings()
    setup_logging(s.log_level)
    pool = await create_pool(min_size=1, max_size=2)
    redis = create_redis(max_connections=2)
    async with (httpx.AsyncClient(base_url=s.gateway_url, timeout=150) as gateway,
                httpx.AsyncClient(base_url=s.control_plane_url, timeout=30, headers={"X-Admin-Token": s.admin_token}) as control,
                httpx.AsyncClient(base_url=s.agent_url, timeout=150) as agent):
        traffic = SampleTraffic(gateway, control, agent)
        while True:  # the control plane seeds the teams and the trace worker creates the trace table: wait for both
            try:
                burst = await traffic.needs_burst()
                break
            except httpx.HTTPError as e:
                log.info("waiting for the platform: %r", e)
                await asyncio.sleep(5)
        await restore_seed(pool, redis)
        if burst:
            log.info("no recent sample traffic: sending the first requests")
            await traffic.burst()
        await traffic.run(traffic.first_eval)
        scenarios = itertools.cycle(traffic.rotation)
        for check in itertools.count(1):
            await asyncio.sleep(CHECK_EVERY_S)
            await traffic.run(restore_seed, pool, redis)
            if check % SCENARIO_EVERY == 0:
                await traffic.run(next(scenarios))


if __name__ == "__main__":
    asyncio.run(main())
