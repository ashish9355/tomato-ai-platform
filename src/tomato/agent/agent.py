"""Refund-resolution agent loop. Talks to LLMs ONLY through the Tomato gateway (OpenAI SDK, team key)."""
from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from openai import APIStatusError, AsyncOpenAI

from tomato.agent.tools import TOOLS, Toolbox, parse_args
from tomato.common.config import get_settings

log = logging.getLogger("tomato.agent")
MAX_STEPS = 8


@dataclass
class Session:
    id: str
    customer_name: str = "the customer"
    messages: list[dict[str, Any]] = field(default_factory=list)
    request_ids: list[str] = field(default_factory=list)
    updated: float = field(default_factory=time.time)


class RefundAgent:
    def __init__(self, toolbox: Toolbox, api_key: str | None = None, base_url: str | None = None, model: str = "auto"):
        s = get_settings()
        self.toolbox = toolbox
        self.model = model
        self.client = AsyncOpenAI(base_url=(base_url or s.gateway_url).rstrip("/") + "/v1",
                                  api_key=api_key or s.refund_agent_api_key, max_retries=1, timeout=120)
        self.sessions: dict[str, Session] = {}

    def session(self, sid: str | None, customer_name: str | None = None) -> Session:
        if sid and sid in self.sessions:
            return self.sessions[sid]
        if len(self.sessions) > 200:  # tiny in-memory store: drop the oldest
            oldest = min(self.sessions.values(), key=lambda x: x.updated)
            self.sessions.pop(oldest.id, None)
        sess = Session(id=sid or f"sess-{uuid.uuid4().hex[:12]}", customer_name=customer_name or "the customer")
        self.sessions[sess.id] = sess
        return sess

    async def turn(self, sess: Session, user_message: str, chaos: str | None = None) -> dict[str, Any]:
        sess.messages.append({"role": "user", "content": user_message})
        sess.updated = time.time()
        steps: list[dict[str, Any]] = []
        headers = {"X-Tomato-Session": sess.id, "X-Tomato-Tags": "refund-agent"}
        if chaos:
            headers["X-Tomato-Chaos"] = chaos
        for step in range(MAX_STEPS):
            try:
                raw = await self.client.chat.completions.with_raw_response.create(
                    model=self.model, messages=sess.messages, tools=TOOLS, tool_choice="auto", temperature=0.2,
                    extra_headers=headers,
                    extra_body={"prompt": {"name": "refund-agent-system", "variables": {"customer_name": sess.customer_name}}})
            except APIStatusError as e:
                rid = e.response.headers.get("x-tomato-request-id")
                if rid:
                    sess.request_ids.append(rid)
                msg = "Sorry, I can't help with that request." if e.status_code == 400 else \
                    "Sorry, our assistant is temporarily unavailable. Please try again in a minute."
                try:
                    detail = e.response.json()["error"]["message"]
                except Exception:
                    detail = str(e)
                steps.append({"type": "error", "status": e.status_code, "detail": detail, "request_id": rid})
                sess.messages.pop()  # don't keep a turn the gateway rejected
                return {"session_id": sess.id, "reply": msg, "steps": steps, "request_ids": sess.request_ids[-20:]}
            resp = raw.parse()
            meta = {"request_id": raw.headers.get("x-tomato-request-id"), "model": raw.headers.get("x-tomato-model"),
                    "provider": raw.headers.get("x-tomato-provider"), "fallback": raw.headers.get("x-tomato-fallback") == "true",
                    "cost_inr": float(raw.headers.get("x-tomato-cost-inr") or 0), "latency_ms": raw.headers.get("x-tomato-latency-ms"),
                    "pii_redacted": int(raw.headers.get("x-tomato-pii-redacted") or 0), "cache": raw.headers.get("x-tomato-cache")}
            if meta["request_id"]:
                sess.request_ids.append(meta["request_id"])
            msg = resp.choices[0].message
            calls = msg.tool_calls or []
            assistant: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
            if calls:
                assistant["tool_calls"] = [{"id": c.id, "type": "function",
                                            "function": {"name": c.function.name, "arguments": c.function.arguments or "{}"}}
                                           for c in calls]
            sess.messages.append(assistant)
            steps.append({"type": "llm", "step": step, **meta, "tool_calls": [c.function.name for c in calls]})
            if not calls:
                return {"session_id": sess.id, "reply": msg.content or "", "steps": steps, "request_ids": sess.request_ids[-20:]}
            for c in calls:
                args = parse_args(c.function.arguments)
                result = self.toolbox.call(c.function.name, args)
                steps.append({"type": "tool", "name": c.function.name, "arguments": args, "result": result})
                sess.messages.append({"role": "tool", "tool_call_id": c.id, "content": json.dumps(result, default=str)})
        reply = "I need a specialist to look at this. I've noted your request and someone will contact you shortly."
        sess.messages.append({"role": "assistant", "content": reply})
        return {"session_id": sess.id, "reply": reply, "steps": steps, "request_ids": sess.request_ids[-20:]}
