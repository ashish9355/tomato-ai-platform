"""Prompt registry, eval datasets and eval runs."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from tomato.common.config import get_settings
from tomato.control.common import as_uuid, audit, invalidate, not_found, require_admin, row_dict, st
from tomato.gateway.errors import GatewayError, bad_request
from tomato.gateway.prompts import PromptVersion, render

router = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])


class PromptVersionBody(BaseModel):
    template: list[dict[str, Any]]
    variables: list[Any] = Field(default_factory=list)
    params: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""


class PromptCreate(PromptVersionBody):
    name: str
    description: str = ""
    team_id: str | None = None


class Promote(BaseModel):
    version: int
    label: str = "production"


class RenderBody(BaseModel):
    version: int | None = None
    label: str | None = None
    variables: dict[str, Any] = Field(default_factory=dict)


class DatasetCreate(BaseModel):
    name: str
    description: str = ""
    scorer: dict[str, Any] = Field(default_factory=lambda: {"type": "exact"})
    items: list[dict[str, Any]] = Field(default_factory=list)


class ItemsBody(BaseModel):
    items: list[dict[str, Any]]


class EvalCreate(BaseModel):
    dataset_id: str
    prompt_id: str
    versions: list[int] = Field(min_length=1, max_length=6)
    models: list[str] = Field(min_length=1, max_length=6)


def _check_template(v: PromptVersionBody) -> None:
    if not v.template:
        raise bad_request("template must contain at least one message.", "template")
    for i, m in enumerate(v.template):
        if m.get("role") not in ("system", "developer", "user", "assistant") or not isinstance(m.get("content"), str):
            raise bad_request(f"template[{i}] must be {{role, content}} with a valid role.", f"template[{i}]")
    pv = PromptVersion("x", "check", 0, v.template, v.variables, v.params)
    dummy = {spec["name"]: "x" for spec in v.variables if isinstance(spec, dict) and spec.get("name")}
    try:
        render(pv, dummy)
    except GatewayError as e:
        raise bad_request(f"Template does not render with its declared variables: {e.message}", "template") from None


# ---- prompts ----------------------------------------------------------------------------------------------------
@router.get("/prompts")
async def list_prompts(request: Request) -> list[dict[str, Any]]:
    rows = await st(request).pool.fetch(
        "SELECT p.id, p.team_id, p.name, p.description, p.created_at, "
        "(SELECT max(version) FROM prompt_versions v WHERE v.prompt_id = p.id) AS latest_version, "
        "(SELECT jsonb_object_agg(label, version) FROM prompt_labels l WHERE l.prompt_id = p.id) AS labels "
        "FROM prompts p ORDER BY p.name")
    out = []
    for r in rows:
        d = row_dict(r)
        d["labels"] = d.get("labels") or {}
        out.append(d)
    return out


@router.post("/prompts")
async def new_prompt(body: PromptCreate, request: Request) -> dict[str, Any]:
    s = st(request)
    _check_template(body)
    team = as_uuid(body.team_id, "team_id") if body.team_id else None
    async with s.pool.acquire() as conn, conn.transaction():
        if await conn.fetchval("SELECT 1 FROM prompts WHERE name = $1 AND team_id IS NOT DISTINCT FROM $2", body.name, team):
            raise GatewayError(409, f"Prompt '{body.name}' already exists.", "invalid_request_error", "conflict")
        pid = await conn.fetchval("INSERT INTO prompts (team_id, name, description) VALUES ($1,$2,$3) RETURNING id",
                                  team, body.name, body.description)
        await conn.execute("INSERT INTO prompt_versions (prompt_id, version, template, variables, params, notes) "
                           "VALUES ($1, 1, $2, $3, $4, $5)", pid, body.template, body.variables, body.params, body.notes)
        await conn.execute("INSERT INTO prompt_labels (prompt_id, label, version) VALUES ($1, 'production', 1)", pid)
        await conn.execute("INSERT INTO prompt_label_history (prompt_id, label, from_version, to_version) VALUES ($1,'production',NULL,1)", pid)
    await audit(s, "prompt.create", body.name)
    await invalidate(s, "prompts")
    return await get_prompt(str(pid), request)


@router.get("/prompts/{prompt_id}")
async def get_prompt(prompt_id: str, request: Request) -> dict[str, Any]:
    pool = st(request).pool
    pid = as_uuid(prompt_id)
    p = await pool.fetchrow("SELECT id, team_id, name, description, created_at FROM prompts WHERE id = $1", pid)
    if p is None:
        raise not_found("Prompt")
    d = row_dict(p)
    d["versions"] = [row_dict(r) for r in await pool.fetch(
        "SELECT version, template, variables, params, notes, created_by, created_at FROM prompt_versions "
        "WHERE prompt_id = $1 ORDER BY version DESC", pid)]
    d["labels"] = {r["label"]: r["version"] for r in await pool.fetch(
        "SELECT label, version FROM prompt_labels WHERE prompt_id = $1", pid)}
    d["history"] = [row_dict(r) for r in await pool.fetch(
        "SELECT label, from_version, to_version, actor, at FROM prompt_label_history WHERE prompt_id = $1 ORDER BY id DESC LIMIT 50", pid)]
    d["latest_version"] = d["versions"][0]["version"] if d["versions"] else None
    return d


@router.post("/prompts/{prompt_id}/versions")
async def new_version(prompt_id: str, body: PromptVersionBody, request: Request) -> dict[str, Any]:
    s = st(request)
    _check_template(body)
    pid = as_uuid(prompt_id)
    async with s.pool.acquire() as conn, conn.transaction():
        if not await conn.fetchval("SELECT 1 FROM prompts WHERE id = $1 FOR UPDATE", pid):
            raise not_found("Prompt")
        v = await conn.fetchval("SELECT COALESCE(max(version), 0) + 1 FROM prompt_versions WHERE prompt_id = $1", pid)
        await conn.execute("INSERT INTO prompt_versions (prompt_id, version, template, variables, params, notes) "
                           "VALUES ($1,$2,$3,$4,$5,$6)", pid, v, body.template, body.variables, body.params, body.notes)
    await audit(s, "prompt.version", prompt_id, {"version": v, "notes": body.notes})
    return {"version": v}


@router.post("/prompts/{prompt_id}/promote")
async def promote(prompt_id: str, body: Promote, request: Request) -> dict[str, Any]:
    s = st(request)
    pid = as_uuid(prompt_id)
    if not body.label or len(body.label) > 32:
        raise bad_request("Invalid label.", "label")
    async with s.pool.acquire() as conn, conn.transaction():
        if not await conn.fetchval("SELECT 1 FROM prompt_versions WHERE prompt_id = $1 AND version = $2", pid, body.version):
            raise not_found(f"Prompt version {body.version}")
        prev = await conn.fetchval("SELECT version FROM prompt_labels WHERE prompt_id = $1 AND label = $2 FOR UPDATE", pid, body.label)
        await conn.execute(
            "INSERT INTO prompt_labels (prompt_id, label, version, updated_at) VALUES ($1,$2,$3,now()) "
            "ON CONFLICT (prompt_id, label) DO UPDATE SET version = EXCLUDED.version, updated_at = now()",
            pid, body.label, body.version)
        await conn.execute("INSERT INTO prompt_label_history (prompt_id, label, from_version, to_version) VALUES ($1,$2,$3,$4)",
                           pid, body.label, prev, body.version)
    await audit(s, "prompt.promote", prompt_id, {"label": body.label, "from": prev, "to": body.version})
    await invalidate(s, "prompts")  # every gateway replica drops its prompt cache: live without a deploy
    return {"ok": True, "label": body.label, "version": body.version, "previous": prev}


@router.post("/prompts/{prompt_id}/render")
async def render_prompt(prompt_id: str, body: RenderBody, request: Request) -> dict[str, Any]:
    pool = st(request).pool
    pid = as_uuid(prompt_id)
    p = await pool.fetchrow("SELECT name FROM prompts WHERE id = $1", pid)
    if p is None:
        raise not_found("Prompt")
    version = body.version
    if version is None:
        version = await pool.fetchval("SELECT version FROM prompt_labels WHERE prompt_id = $1 AND label = $2",
                                      pid, body.label or "production")
    row = await pool.fetchrow("SELECT version, template, variables, params FROM prompt_versions WHERE prompt_id=$1 AND version=$2",
                              pid, version)
    if row is None:
        raise not_found("Prompt version")
    pv = PromptVersion(prompt_id, p["name"], row["version"], list(row["template"]), list(row["variables"]), dict(row["params"]))
    return {"version": pv.version, "messages": render(pv, body.variables), "params": pv.params}


# ---- datasets ---------------------------------------------------------------------------------------------------
def _check_items(items: list[dict[str, Any]]) -> None:
    for i, it in enumerate(items):
        if "expected" not in it:
            raise bad_request(f"items[{i}] needs 'expected'.", f"items[{i}]")
        if not isinstance(it.get("variables", {}), dict):
            raise bad_request(f"items[{i}].variables must be an object.", f"items[{i}]")


@router.get("/datasets")
async def list_datasets(request: Request) -> list[dict[str, Any]]:
    rows = await st(request).pool.fetch(
        "SELECT d.*, (SELECT count(*) FROM dataset_items i WHERE i.dataset_id = d.id) AS item_count FROM datasets d ORDER BY name")
    return [row_dict(r) for r in rows]


@router.post("/datasets")
async def new_dataset(body: DatasetCreate, request: Request) -> dict[str, Any]:
    s = st(request)
    if body.scorer.get("type") not in ("exact", "contains", "json_match"):
        raise bad_request("scorer.type must be exact | contains | json_match", "scorer")
    _check_items(body.items)
    async with s.pool.acquire() as conn, conn.transaction():
        if await conn.fetchval("SELECT 1 FROM datasets WHERE name = $1", body.name):
            raise GatewayError(409, f"Dataset '{body.name}' already exists.", "invalid_request_error", "conflict")
        did = await conn.fetchval("INSERT INTO datasets (name, description, scorer) VALUES ($1,$2,$3) RETURNING id",
                                  body.name, body.description, body.scorer)
        if body.items:
            await conn.executemany("INSERT INTO dataset_items (dataset_id, variables, expected, tags) VALUES ($1,$2,$3,$4)",
                                   [(did, it.get("variables") or {}, it["expected"], it.get("tags") or []) for it in body.items])
    await audit(s, "dataset.create", body.name, {"items": len(body.items)})
    return await get_dataset(str(did), request)


@router.get("/datasets/{dataset_id}")
async def get_dataset(dataset_id: str, request: Request) -> dict[str, Any]:
    pool = st(request).pool
    d = await pool.fetchrow("SELECT * FROM datasets WHERE id = $1", as_uuid(dataset_id))
    if d is None:
        raise not_found("Dataset")
    out = row_dict(d)
    out["items"] = [row_dict(r) for r in await pool.fetch(
        "SELECT id, variables, expected, tags FROM dataset_items WHERE dataset_id = $1 ORDER BY created_at, id", d["id"])]
    out["item_count"] = len(out["items"])
    return out


@router.post("/datasets/{dataset_id}/items")
async def add_items(dataset_id: str, body: ItemsBody, request: Request) -> dict[str, Any]:
    s = st(request)
    did = as_uuid(dataset_id)
    if not await s.pool.fetchval("SELECT 1 FROM datasets WHERE id = $1", did):
        raise not_found("Dataset")
    _check_items(body.items)
    await s.pool.executemany("INSERT INTO dataset_items (dataset_id, variables, expected, tags) VALUES ($1,$2,$3,$4)",
                             [(did, it.get("variables") or {}, it["expected"], it.get("tags") or []) for it in body.items])
    return {"added": len(body.items)}


# ---- eval runs --------------------------------------------------------------------------------------------------
RUN_SQL = ("SELECT r.*, d.name AS dataset_name, p.name AS prompt_name FROM eval_runs r "
           "JOIN datasets d ON d.id = r.dataset_id JOIN prompts p ON p.id = r.prompt_id")


@router.get("/evals")
async def list_evals(request: Request, limit: int = 50) -> list[dict[str, Any]]:
    rows = await st(request).pool.fetch(RUN_SQL + " ORDER BY r.created_at DESC LIMIT $1", min(max(limit, 1), 500))
    return [row_dict(r) for r in rows]


@router.post("/evals")
async def new_eval(body: EvalCreate, request: Request) -> dict[str, Any]:
    s = st(request)
    did, pid = as_uuid(body.dataset_id, "dataset_id"), as_uuid(body.prompt_id, "prompt_id")
    n_items = await s.pool.fetchval("SELECT count(*) FROM dataset_items WHERE dataset_id = $1", did)
    if not n_items:
        raise bad_request("Dataset not found or empty.", "dataset_id")
    have = {r["version"] for r in await s.pool.fetch("SELECT version FROM prompt_versions WHERE prompt_id = $1", pid)}
    missing = [v for v in body.versions if v not in have]
    if missing:
        raise bad_request(f"Prompt versions not found: {missing}", "versions")
    bad = [m for m in body.models if s.catalog.get(m) is None]
    if bad:
        raise bad_request(f"Unknown models: {bad}", "models")
    disabled = [m for m in body.models if not s.catalog.provider_enabled(s.catalog.get(m).provider)]
    if disabled:
        raise bad_request(f"Models whose provider is not configured: {disabled}", "models")
    total = n_items * len(body.versions) * len(body.models)
    rid = await s.pool.fetchval(
        "INSERT INTO eval_runs (dataset_id, prompt_id, versions, models, total) VALUES ($1,$2,$3,$4,$5) RETURNING id",
        did, pid, sorted(set(body.versions)), list(dict.fromkeys(body.models)), total)
    await s.redis.xadd(get_settings().eval_stream, {"run_id": str(rid)}, maxlen=10_000, approximate=True)
    await audit(s, "eval.create", str(rid), body.model_dump())
    return row_dict(await s.pool.fetchrow(RUN_SQL + " WHERE r.id = $1", rid))


@router.get("/evals/{run_id}")
async def get_eval(run_id: str, request: Request) -> dict[str, Any]:
    pool = st(request).pool
    r = await pool.fetchrow(RUN_SQL + " WHERE r.id = $1", as_uuid(run_id))
    if r is None:
        raise not_found("Eval run")
    out = row_dict(r)
    out["results"] = [row_dict(x) for x in await pool.fetch(
        "SELECT e.item_id, e.prompt_version, e.model, e.output, i.expected, i.variables, e.score, e.passed, e.latency_ms, "
        "e.cost_inr, e.tokens_in, e.tokens_out, e.served_by, e.error, e.trace_id FROM eval_results e "
        "JOIN dataset_items i ON i.id = e.item_id WHERE e.run_id = $1 ORDER BY e.item_id, e.prompt_version, e.model", r["id"])]
    return out
