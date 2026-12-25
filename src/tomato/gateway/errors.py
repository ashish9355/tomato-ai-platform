"""OpenAI-style error responses."""
from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse


class GatewayError(Exception):
    def __init__(
        self,
        status: int,
        message: str,
        type_: str = "invalid_request_error",
        code: str | None = None,
        param: str | None = None,
        headers: dict[str, str] | None = None,
        extra: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.message = message
        self.type = type_
        self.code = code
        self.param = param
        self.headers = headers or {}
        self.extra = extra or {}

    def body(self) -> dict[str, Any]:
        err: dict[str, Any] = {"message": self.message, "type": self.type, "param": self.param, "code": self.code}
        err.update(self.extra)
        return {"error": err}

    def response(self, extra_headers: dict[str, str] | None = None) -> JSONResponse:
        h = dict(self.headers)
        if extra_headers:
            h.update(extra_headers)
        return JSONResponse(self.body(), status_code=self.status, headers=h)


def unauthorized(msg: str = "Invalid or missing API key. Pass it as 'Authorization: Bearer <key>'.") -> GatewayError:
    return GatewayError(401, msg, "authentication_error", "invalid_api_key")


def bad_request(msg: str, param: str | None = None, code: str | None = None) -> GatewayError:
    return GatewayError(400, msg, "invalid_request_error", code, param)
