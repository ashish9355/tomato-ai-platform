import pytest

from tomato.common.teamstore import Route, Team
from tomato.gateway.errors import GatewayError
from tomato.gateway.routing.latency import LatencyTracker
from tomato.gateway.routing.policy import Features, Router, RouteTable


class FakeBreaker:
    def __init__(self, down: set[str] | None = None):
        self.down = down or set()

    def is_available(self, p: str, now: float | None = None) -> bool:
        return p not in self.down


def make_router(catalog, routes=None, breaker=None):
    rt = RouteTable()
    rt.load(routes or [])
    return Router(catalog, rt, breaker, LatencyTracker(None, catalog))


TEAM = Team(id="00000000-0000-0000-0000-000000000001", name="t")
F = Features(est_input_tokens=100, max_output_tokens=100)


def ids(plan):
    return [m.id for m in plan.candidates]


def test_unknown_model_routes_by_team_policy_and_last_resort_goes_last(catalog):
    plan = make_router(catalog).plan(TEAM, "auto", None, F, "k")
    assert not plan.pinned and plan.route == "default"
    assert ids(plan)[0] == "alpha/big"  # default = best quality
    assert ids(plan)[-1] == "local/tiny"


def test_strategies(catalog):
    routes = [Route("cheap", "cheapest", [], {}), Route("fast", "fastest", [], {})]
    r = make_router(catalog, routes)
    assert ids(r.plan(TEAM, "auto", "cheap", F, "k"))[0] == "beta/notools"
    assert ids(r.plan(TEAM, "auto", "fast", F, "k"))[0] == "beta/notools"
    tools = Features(needs_tools=True, est_input_tokens=100, max_output_tokens=100)
    plan = r.plan(TEAM, "auto", "cheap", tools, "k")
    assert "beta/notools" not in ids(plan) and plan.excluded["beta/notools"] == "no_tool_support"


def test_explicit_model_is_pinned_with_fallback_tail_unless_strict(catalog):
    r = make_router(catalog)
    plan = r.plan(TEAM, "mid", None, F, "k")
    assert plan.pinned and ids(plan)[0] == "beta/mid" and len(ids(plan)) > 1
    strict = r.plan(TEAM, "mid", None, F, "k", no_fallback=True)
    assert ids(strict) == ["beta/mid"]


def test_open_circuit_providers_are_ranked_last(catalog):
    plan = make_router(catalog, breaker=FakeBreaker({"alpha"})).plan(TEAM, "auto", None, F, "k")
    assert ids(plan)[0] == "beta/mid"
    assert {m.provider for m in plan.candidates[-2:]} == {"alpha"}


def test_ab_variant_is_sticky_and_split(catalog):
    route = Route("ab", "ab", [], {"variants": [{"name": "A", "model": "alpha/big", "weight": 50},
                                                  {"name": "B", "model": "beta/mid", "weight": 50}]})
    r = make_router(catalog, [route])
    picks = {r.plan(TEAM, "auto", "ab", F, f"user-{i}").ab_variant for i in range(200)}
    assert picks == {"A", "B"}
    assert len({r.plan(TEAM, "auto", "ab", F, "same-user").ab_variant for _ in range(20)}) == 1


def test_team_allow_list_and_unknown_route(catalog):
    team = Team(id=TEAM.id, name="t", allowed_models=["beta/mid"])
    r = make_router(catalog)
    assert ids(r.plan(team, "auto", None, F, "k")) == ["beta/mid"]
    with pytest.raises(GatewayError) as e:
        r.plan(team, "alpha/big", None, F, "k")
    assert e.value.status == 403
    with pytest.raises(GatewayError) as e:
        r.plan(TEAM, "auto", "nope", F, "k")
    assert e.value.code == "unknown_route"


def test_shadow_is_attached_when_sampled(catalog):
    route = Route("s", "best_quality", ["alpha/big"], {"shadow": {"model": "beta/mid", "sample_rate": 1.0}})
    plan = make_router(catalog, [route]).plan(TEAM, "auto", "s", F, "k")
    assert plan.shadow == {"model": "beta/mid", "route": "s"}
    assert make_router(catalog, [route]).plan(TEAM, "auto", "s", F, "k", is_shadow=True).shadow is None
