"""Prompt registry, gateway side.

Clients reference a prompt instead of hard-coding it:
    {"model": "auto", "prompt": {"name": "refund-decision", "label": "production", "variables": {...}}, "messages": [...]}
(OpenAI SDK: pass it via ``extra_body``; or the header ``X-Tomato-Prompt: refund-decision@production``.)
The gateway renders the version's Jinja templates (sandboxed, StrictUndefined), prepends them to the messages and
applies its default params. Promotion moves a label to another version in the control plane, which publishes an
invalidation so every gateway replica picks it up within milliseconds: no deploy.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any

import asyncpg
from jinja2 import StrictUndefined, TemplateError, UndefinedError
from jinja2.sandbox import SandboxedEnvironment

from tomato.gateway.errors import GatewayError

_env = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False, trim_blocks=True, lstrip_blocks=True)
DEFAULT_LABEL = "production"
TTL_S = 60.0


@dataclass
class PromptVersion:
    prompt_id: str
    name: str
    version: int
    template: list[dict[str, Any]]
    variables: list[Any]
    params: dict[str, Any]
    label: str | None = None

    @property
    def ref(self) -> str:
        return f"{self.name}@v{self.version}"


@dataclass
class PromptRef:
    name: str
    version: int | None = None
    label: str | None = None
    variables: dict[str, Any] | None = None


def parse_prompt_ref(body_value: Any, header: str | None) -> PromptRef | None:
    v = body_value
    if v is None and header:
        v = header
    if v is None:
        return None
    if isinstance(v, str):
        name, _, sel = v.partition("@")
        ref = PromptRef(name.strip())
        sel = sel.strip()
        if sel:
            if sel.lstrip("v").isdigit():
                ref.version = int(sel.lstrip("v"))
            else:
                ref.label = sel
        return ref
    if isinstance(v, dict) and v.get("name"):
        ver = v.get("version")
        if ver is not None:
            try:
                ver = int(str(ver).lstrip("v"))
            except ValueError:
                raise GatewayError(400, "prompt.version must be an integer.", param="prompt.version") from None
        vars_ = v.get("variables")
        if vars_ is not None and not isinstance(vars_, dict):
            raise GatewayError(400, "prompt.variables must be an object.", param="prompt.variables")
        return PromptRef(str(v["name"]), ver, v.get("label"), vars_)
    raise GatewayError(400, "prompt must be a string 'name@label' or an object {name, version|label, variables}.", param="prompt")


class PromptStore:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool
        self._cache: dict[tuple, tuple[float, PromptVersion]] = {}

    def invalidate(self) -> None:
        self._cache.clear()

    async def resolve(self, team_id: str, ref: PromptRef) -> PromptVersion:
        label = None if ref.version is not None else (ref.label or DEFAULT_LABEL)
        key = (team_id, ref.name, ref.version, label)
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < TTL_S:
            return hit[1]
        # team-owned prompt first, then the global (team_id NULL) one
        p = await self.pool.fetchrow(
            "SELECT id, name FROM prompts WHERE name = $1 AND (team_id = $2 OR team_id IS NULL) "
            "ORDER BY team_id NULLS LAST LIMIT 1", ref.name, uuid.UUID(team_id))
        if p is None:
            raise GatewayError(404, f"Prompt '{ref.name}' not found.", "invalid_request_error", "prompt_not_found", "prompt")
        version = ref.version
        if version is None:
            version = await self.pool.fetchval("SELECT version FROM prompt_labels WHERE prompt_id = $1 AND label = $2", p["id"], label)
            if version is None:
                if ref.label:
                    raise GatewayError(404, f"Prompt '{ref.name}' has no label '{label}'.", "invalid_request_error",
                                       "prompt_label_not_found", "prompt")
                version = await self.pool.fetchval("SELECT max(version) FROM prompt_versions WHERE prompt_id = $1", p["id"])
        row = await self.pool.fetchrow(
            "SELECT version, template, variables, params FROM prompt_versions WHERE prompt_id = $1 AND version = $2",
            p["id"], version)
        if row is None:
            raise GatewayError(404, f"Prompt '{ref.name}' version {version} not found.", "invalid_request_error",
                               "prompt_version_not_found", "prompt")
        pv = PromptVersion(str(p["id"]), p["name"], row["version"], list(row["template"]), list(row["variables"] or []),
                           dict(row["params"] or {}), label)
        self._cache[key] = (time.monotonic(), pv)
        return pv


def render(pv: PromptVersion, variables: dict[str, Any] | None) -> list[dict[str, Any]]:
    vars_ = dict(variables or {})
    for spec in pv.variables:
        if isinstance(spec, dict) and spec.get("name") and spec["name"] not in vars_ and "default" in spec:
            vars_[spec["name"]] = spec["default"]
    out = []
    for m in pv.template:
        try:
            content = _env.from_string(str(m.get("content", ""))).render(**vars_)
        except UndefinedError as e:
            raise GatewayError(400, f"Prompt {pv.ref} is missing a variable: {e.message}", "invalid_request_error",
                               "missing_prompt_variable", "prompt.variables") from None
        except TemplateError as e:
            raise GatewayError(400, f"Prompt {pv.ref} failed to render: {e}", "invalid_request_error",
                               "prompt_render_error", "prompt") from None
        out.append({"role": m.get("role", "system"), "content": content})
    return out


PARAM_KEYS = ("temperature", "top_p", "max_tokens", "response_format", "stop", "seed")


def apply(pv: PromptVersion, body: dict[str, Any], variables: dict[str, Any] | None) -> dict[str, Any]:
    b = dict(body)
    b["messages"] = [*render(pv, variables), *(body.get("messages") or [])]
    for k in PARAM_KEYS:
        if k in pv.params and b.get(k) is None:
            b[k] = pv.params[k]
    return b
