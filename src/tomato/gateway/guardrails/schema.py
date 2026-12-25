"""Structured output: JSON-schema validation with exactly one automatic repair retry.

Flow (executor): call model -> extract JSON -> validate against response_format.json_schema.schema
  -> if invalid: append the bad output + the validator errors and ask the model to fix it (one retry)
  -> still invalid: return 422 schema_validation_failed with the errors (never silently pass bad JSON).
Models without native json_schema support get a prompted-JSON system instruction plus json_object mode.
Tool-call arguments are validated against each tool's ``parameters`` schema the same way.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import orjson
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

_FENCE = re.compile(r"^\s*```(?:json|JSON)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL)


@dataclass
class OutputSpec:
    mode: str  # "json_object" | "json_schema"
    schema: dict[str, Any] | None = None
    name: str = "output"
    strict: bool = False


def output_spec(body: dict[str, Any]) -> OutputSpec | None:
    rf = body.get("response_format")
    if not isinstance(rf, dict):
        return None
    t = rf.get("type")
    if t == "json_object":
        return OutputSpec("json_object")
    if t == "json_schema":
        js = rf.get("json_schema") or {}
        schema = js.get("schema")
        if not isinstance(schema, dict):
            return OutputSpec("json_object")
        return OutputSpec("json_schema", schema, str(js.get("name") or "output"), bool(js.get("strict")))
    return None


def check_schema(schema: dict[str, Any]) -> str | None:
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as e:
        return e.message
    return None


def extract_json(text: str | None) -> tuple[Any, str | None]:
    """Parse model output as JSON, tolerating code fences and leading/trailing chatter."""
    if text is None:
        return None, "empty output"
    t = text.strip()
    m = _FENCE.match(t)
    if m:
        t = m.group(1).strip()
    try:
        return orjson.loads(t), None
    except orjson.JSONDecodeError as e:
        first_err = str(e)
    starts = [i for i in (t.find("{"), t.find("[")) if i >= 0]
    if starts:
        start = min(starts)
        end = max(t.rfind("}"), t.rfind("]"))
        if end > start:
            try:
                return orjson.loads(t[start : end + 1]), None
            except orjson.JSONDecodeError:
                pass
    return None, f"invalid JSON: {first_err}"


def validate(instance: Any, schema: dict[str, Any] | None, limit: int = 8) -> list[str]:
    if schema is None:
        return [] if isinstance(instance, (dict, list)) else ["output must be a JSON object"]
    v = Draft202012Validator(schema)
    errs = sorted(v.iter_errors(instance), key=lambda e: list(e.absolute_path))
    out = []
    for e in errs[:limit]:
        path = "$" + "".join(f"[{p!r}]" if isinstance(p, int) else f".{p}" for p in e.absolute_path)
        out.append(f"{path}: {e.message}")
    return out


def check_output(text: str | None, spec: OutputSpec) -> tuple[Any, list[str]]:
    obj, err = extract_json(text)
    if err:
        return None, [err]
    errors = validate(obj, spec.schema if spec.mode == "json_schema" else None)
    return obj, errors


def prompted_json_instruction(spec: OutputSpec) -> str:
    if spec.mode == "json_schema" and spec.schema is not None:
        return (
            "Respond with a single JSON value only (no prose, no markdown fences) that validates against this "
            f"JSON Schema named '{spec.name}':\n{orjson.dumps(spec.schema).decode()}"
        )
    return "Respond with a single valid JSON object only (no prose, no markdown fences)."


def adapt_body_for_model(body: dict[str, Any], spec: OutputSpec | None, native_schema: bool) -> dict[str, Any]:
    """Downgrade json_schema to json_object + prompted schema for models without native structured outputs."""
    if spec is None:
        return body
    if spec.mode == "json_schema" and native_schema:
        return body
    b = dict(body)
    b["response_format"] = {"type": "json_object"}
    msgs = list(b["messages"])
    instr = prompted_json_instruction(spec)
    if msgs and msgs[0].get("role") == "system" and isinstance(msgs[0].get("content"), str):
        msgs[0] = {**msgs[0], "content": msgs[0]["content"] + "\n\n" + instr}
    else:
        msgs.insert(0, {"role": "system", "content": instr})
    # json_object mode on most providers requires the word "JSON" in the messages; the instruction has it.
    b["messages"] = msgs
    return b


def repair_messages(messages: list[dict[str, Any]], bad_output: str | None, errors: list[str], spec: OutputSpec) -> list[dict[str, Any]]:
    schema_txt = orjson.dumps(spec.schema).decode() if spec.schema is not None else "a JSON object"
    fix = (
        "Your previous reply was not valid for the required output format.\n"
        "Problems:\n- " + "\n- ".join(errors[:8]) + "\n"
        f"Return ONLY corrected JSON that validates against: {schema_txt}"
    )
    return [*messages, {"role": "assistant", "content": (bad_output or "")[:8000]}, {"role": "user", "content": fix}]


def validate_tool_calls(message: dict[str, Any], tools: list[dict[str, Any]] | None) -> list[str]:
    calls = message.get("tool_calls") or []
    if not calls or not tools:
        return []
    by_name = {t.get("function", {}).get("name"): t.get("function", {}).get("parameters") for t in tools if isinstance(t, dict)}
    errors: list[str] = []
    for c in calls:
        fn = c.get("function") or {}
        name = fn.get("name")
        if name not in by_name:
            errors.append(f"tool '{name}' is not one of the provided tools")
            continue
        args_raw = fn.get("arguments") or "{}"
        try:
            args = orjson.loads(args_raw) if isinstance(args_raw, str) else args_raw
        except orjson.JSONDecodeError as e:
            errors.append(f"tool '{name}' arguments are not valid JSON: {e}")
            continue
        schema = by_name[name]
        if isinstance(schema, dict) and schema:
            try:
                errors.extend(f"tool '{name}' {m}" for m in validate(args, schema, limit=4))
            except SchemaError:
                pass
    return errors
