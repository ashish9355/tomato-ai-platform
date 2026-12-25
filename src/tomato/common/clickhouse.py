"""Minimal async ClickHouse client over the HTTP interface (JSONEachRow)."""
from __future__ import annotations

from typing import Any

import httpx
import orjson

from tomato.common.config import get_settings


class ClickHouse:
    def __init__(self, url: str | None = None, timeout: float = 30.0):
        s = get_settings()
        self.url = (url or s.clickhouse_url).rstrip("/")
        self.db = s.clickhouse_db
        self.client = httpx.AsyncClient(
            base_url=self.url, timeout=timeout, auth=(s.clickhouse_user, s.clickhouse_password)
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def command(self, sql: str) -> None:
        r = await self.client.post("/", params={"database": self.db}, content=sql.encode("utf-8"))
        if r.status_code != 200:
            raise RuntimeError(f"clickhouse error {r.status_code}: {r.text[:500]}")

    async def insert(self, table: str, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        body = b"\n".join(orjson.dumps(r) for r in rows)
        r = await self.client.post(
            "/",
            params={
                "database": self.db,
                "query": f"INSERT INTO {table} FORMAT JSONEachRow",
                "input_format_skip_unknown_fields": 1,
                "date_time_input_format": "best_effort",
            },
            content=body,
        )
        if r.status_code != 200:
            raise RuntimeError(f"clickhouse insert error {r.status_code}: {r.text[:500]}")

    async def query(self, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Run a SELECT. Use ClickHouse query parameters, e.g. ``WHERE team_id = {team:String}``."""
        q: dict[str, Any] = {"database": self.db, "default_format": "JSONEachRow",
                             "output_format_json_quote_64bit_integers": 0, "output_format_json_quote_denormals": 0}
        for k, v in (params or {}).items():
            q[f"param_{k}"] = v
        r = await self.client.post("/", params=q, content=sql.encode("utf-8"))
        if r.status_code != 200:
            raise RuntimeError(f"clickhouse query error {r.status_code}: {r.text[:500]}")
        return [orjson.loads(line) for line in r.content.splitlines() if line.strip()]

    async def ping(self) -> bool:
        try:
            r = await self.client.get("/ping")
            return r.status_code == 200
        except httpx.HTTPError:
            return False
