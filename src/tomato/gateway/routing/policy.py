"""Turns (team, requested model, route, request features) into an ordered list of models to try."""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from tomato.common.catalog import Catalog, ModelSpec
from tomato.common.teamstore import Route, Team
from tomato.common.textnorm import stable_hash
from tomato.gateway.errors import GatewayError
from tomato.gateway.routing.breaker import CircuitBreaker
from tomato.gateway.routing.latency import LatencyTracker

STRATEGIES = ("cheapest", "fastest", "best_quality", "ab")
BUILTIN_ROUTE = Route(name="default", strategy="best_quality", candidates=[], config={})
MAX_CANDIDATES = 8


@dataclass
class Features:
    needs_tools: bool = False
    needs_json_schema: bool = False
    est_input_tokens: int = 0
    max_output_tokens: int = 256
    stream: bool = False


@dataclass
class Plan:
    route: str
    strategy: str
    candidates: list[ModelSpec]
    requested_model: str
    pinned: bool = False
    ab_variant: str | None = None
    shadow: dict[str, Any] | None = None
    strict: bool = False
    config: dict[str, Any] = field(default_factory=dict)
    excluded: dict[str, str] = field(default_factory=dict)

    @property
    def primary(self) -> ModelSpec:
        return self.candidates[0]


class RouteTable:
    def __init__(self) -> None:
        self.global_routes: dict[str, Route] = {}
        self.team_routes: dict[tuple[str, str], Route] = {}

    def load(self, routes: list[Route]) -> None:
        g: dict[str, Route] = {}
        t: dict[tuple[str, str], Route] = {}
        for r in routes:
            if r.team_id:
                t[(r.team_id, r.name)] = r
            else:
                g[r.name] = r
        self.global_routes, self.team_routes = g, t

    def get(self, team_id: str, name: str) -> Route | None:
        return self.team_routes.get((team_id, name)) or self.global_routes.get(name)


class Router:
    def __init__(self, catalog: Catalog, routes: RouteTable, breaker: CircuitBreaker | None, latency: LatencyTracker):
        self.catalog = catalog
        self.routes = routes
        self.breaker = breaker
        self.latency = latency

    # ---- helpers -------------------------------------------------------------------------------------
    def _est_cost(self, m: ModelSpec, f: Features) -> float:
        return m.price_in_inr_per_m * f.est_input_tokens + m.price_out_inr_per_m * f.max_output_tokens

    def _rank(self, models: list[ModelSpec], strategy: str, f: Features) -> list[ModelSpec]:
        if strategy == "cheapest":
            key = lambda m: (self._est_cost(m, f), -m.quality)  # noqa: E731
        elif strategy == "fastest":
            key = lambda m: (self.latency.get(m.id, f.stream), -m.quality)  # noqa: E731
        else:
            key = lambda m: (-m.quality, self._est_cost(m, f))  # noqa: E731
        ranked = sorted(models, key=key)
        # Local last-resort models (Ollama on a laptop CPU) only after every cloud option.
        ranked.sort(key=lambda m: m.last_resort)
        if self.breaker:
            ranked.sort(key=lambda m: not self.breaker.is_available(m.provider))
        return ranked

    def _eligible(self, team: Team, f: Features, ids: list[str] | None, excluded: dict[str, str]) -> list[ModelSpec]:
        pool = [self.catalog.get(i) for i in ids] if ids else list(self.catalog.models.values())
        out: list[ModelSpec] = []
        for m in pool:
            if m is None:
                continue
            if not self.catalog.provider_enabled(m.provider):
                excluded[m.id] = "provider_disabled"
            elif team.allowed_models is not None and m.id not in team.allowed_models:
                excluded[m.id] = "not_allowed_for_team"
            elif f.needs_tools and not m.tools:
                excluded[m.id] = "no_tool_support"
            elif f.est_input_tokens + f.max_output_tokens > m.context:
                excluded[m.id] = "context_too_small"
            else:
                out.append(m)
        return out

    def route_for(self, team: Team, name: str | None) -> Route:
        name = name or team.default_route or "default"
        r = self.routes.get(team.id, name)
        if r is None and name != "default":
            raise GatewayError(400, f"Unknown route '{name}'.", "invalid_request_error", "unknown_route", "X-Tomato-Route")
        return r or self.routes.get(team.id, "default") or BUILTIN_ROUTE

    @staticmethod
    def _pick_variant(variants: list[dict[str, Any]], sticky: str) -> dict[str, Any]:
        total = sum(max(0.0, float(v.get("weight", 0))) for v in variants) or 1.0
        bucket = int(stable_hash("ab", sticky)[:8], 16) / 0xFFFFFFFF * total
        acc = 0.0
        for v in variants:
            acc += max(0.0, float(v.get("weight", 0)))
            if bucket <= acc:
                return v
        return variants[-1]

    # ---- main ----------------------------------------------------------------------------------------
    def plan(self, team: Team, requested_model: str | None, route_name: str | None, f: Features,
             sticky_key: str, no_fallback: bool = False, is_shadow: bool = False) -> Plan:
        excluded: dict[str, str] = {}
        explicit = self.catalog.resolve(requested_model)
        route = self.route_for(team, route_name)
        cfg = dict(route.config or {})
        strict = bool(cfg.get("strict")) or no_fallback
        strategy = route.strategy
        ab_variant = None
        ids: list[str] | None = route.candidates or None

        if explicit is not None:
            if not self.catalog.provider_enabled(explicit.provider):
                raise GatewayError(400, f"Model '{explicit.id}' is not available (provider disabled).",
                                   "invalid_request_error", "model_not_available", "model")
            if team.allowed_models is not None and explicit.id not in team.allowed_models:
                raise GatewayError(403, f"Model '{explicit.id}' is not allowed for this team.",
                                   "permission_error", "model_not_allowed", "model")
            head = [explicit]
            strategy_used = "pinned"
            route_label = route_name or "direct"
        else:
            if strategy == "ab":
                variants = [v for v in (cfg.get("variants") or []) if isinstance(v, dict)]
                if not variants:
                    raise GatewayError(500, f"Route '{route.name}' is an A/B route without variants.", "server_error", "route_misconfigured")
                v = self._pick_variant(variants, sticky_key)
                ab_variant = str(v.get("name") or v.get("model") or "variant")
                if v.get("model"):
                    ids = [v["model"]]
                    strategy = "best_quality"
                else:
                    ids = v.get("candidates") or ids
                    strategy = v.get("strategy") or "best_quality"
            head = self._rank(self._eligible(team, f, ids, excluded), strategy, f)
            strategy_used = strategy
            route_label = route.name
        if not head:
            if strict:
                raise GatewayError(400, "No model in this route can serve the request "
                                   f"(excluded: {excluded}).", "invalid_request_error", "no_eligible_model")
        candidates = list(head)
        if not strict:
            seen = {m.id for m in candidates}
            tail = [m for m in self._eligible(team, f, None, {}) if m.id not in seen]
            candidates += self._rank(tail, "best_quality", f)
        if not candidates:
            raise GatewayError(400, f"No enabled model can serve this request (excluded: {excluded}).",
                               "invalid_request_error", "no_eligible_model")

        shadow = None
        sh = cfg.get("shadow")
        if (not is_shadow and isinstance(sh, dict) and sh.get("model")
                and random.random() < float(sh.get("sample_rate", 0.1))):
            sm = self.catalog.resolve(sh["model"])
            if sm and self.catalog.provider_enabled(sm.provider) and sm.id != candidates[0].id:
                shadow = {"model": sm.id, "route": route_label}

        return Plan(route=route_label, strategy=strategy_used, candidates=candidates[:MAX_CANDIDATES],
                    requested_model=requested_model or "", pinned=explicit is not None, ab_variant=ab_variant,
                    shadow=shadow, strict=strict, config=cfg, excluded=excluded)
