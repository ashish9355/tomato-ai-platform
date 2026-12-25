"""PII redaction applied to OpenAI message structures (before the provider) and restoration on the way back."""
from __future__ import annotations

from typing import Any

from tomato.common.pii import PIIVault, redact_text


def redact_messages(messages: list[dict[str, Any]], vault: PIIVault) -> list[dict[str, Any]]:
    out = []
    for m in messages:
        m2 = dict(m)
        c = m.get("content")
        if isinstance(c, str):
            m2["content"] = vault.redact(c)
        elif isinstance(c, list):
            parts = []
            for p in c:
                if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str):
                    p = {**p, "text": vault.redact(p["text"])}
                parts.append(p)
            m2["content"] = parts
        if m.get("tool_calls"):
            calls = []
            for tc in m["tool_calls"]:
                fn = dict(tc.get("function") or {})
                if isinstance(fn.get("arguments"), str):
                    fn["arguments"] = vault.redact(fn["arguments"])
                calls.append({**tc, "function": fn})
            m2["tool_calls"] = calls
        out.append(m2)
    return out


def _map_message(msg: dict[str, Any], fn) -> None:
    if isinstance(msg.get("content"), str):
        msg["content"] = fn(msg["content"])
    for tc in msg.get("tool_calls") or []:
        f = tc.get("function") or {}
        if isinstance(f.get("arguments"), str):
            f["arguments"] = fn(f["arguments"])


def restore_response(resp: dict[str, Any], vault: PIIVault) -> None:
    if not vault.reverse:
        return
    for ch in resp.get("choices") or []:
        _map_message(ch.get("message") or {}, vault.restore)


def redact_response(resp: dict[str, Any]) -> None:
    """One-way: strip PII the model produced (team policy pii_redact_output)."""
    for ch in resp.get("choices") or []:
        _map_message(ch.get("message") or {}, redact_text)


def user_texts(messages: list[dict[str, Any]]) -> list[str]:
    out = []
    for m in messages:
        if m.get("role") != "user":
            continue
        c = m.get("content")
        if isinstance(c, str):
            out.append(c)
        elif isinstance(c, list):
            out.extend(p["text"] for p in c if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str))
    return out
