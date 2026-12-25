from tomato.common.embeddings import Embedder
from tomato.gateway.chaos import parse_chaos
from tomato.gateway.guardrails.schema import (
    adapt_body_for_model,
    check_output,
    extract_json,
    output_spec,
    repair_messages,
    validate_tool_calls,
)
from tomato.gateway.guardrails.topics import TopicGuard, normalize_topics

SCHEMA = {"type": "object", "properties": {"refund": {"type": "boolean"}, "pct": {"type": "number", "maximum": 100}},
          "required": ["refund", "pct"], "additionalProperties": False}
BODY = {"messages": [{"role": "user", "content": "decide"}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "d", "schema": SCHEMA}}}


def test_extract_json_tolerates_fences_and_chatter():
    assert extract_json('```json\n{"a": 1}\n```') == ({"a": 1}, None)
    assert extract_json('Sure! Here you go: {"a": 2} hope it helps')[0] == {"a": 2}
    assert extract_json("no json here")[1] is not None


def test_check_output_reports_schema_errors():
    spec = output_spec(BODY)
    assert check_output('{"refund": true, "pct": 50}', spec) == ({"refund": True, "pct": 50}, [])
    _, errs = check_output('{"refund": "yes", "pct": 150, "x": 1}', spec)
    assert len(errs) == 3


def test_repair_messages_append_bad_output_and_errors():
    spec = output_spec(BODY)
    msgs = repair_messages(BODY["messages"], "bad", ["$.refund: 'yes' is not of type 'boolean'"], spec)
    assert msgs[-2] == {"role": "assistant", "content": "bad"}
    assert "is not of type" in msgs[-1]["content"] and '"refund"' in msgs[-1]["content"]


def test_adapt_body_downgrades_for_models_without_native_schema():
    spec = output_spec(BODY)
    assert adapt_body_for_model(BODY, spec, native_schema=True) is BODY
    b = adapt_body_for_model(BODY, spec, native_schema=False)
    assert b["response_format"] == {"type": "json_object"}
    assert "JSON Schema" in b["messages"][0]["content"]


def test_tool_call_validation():
    tools = [{"type": "function", "function": {"name": "get_order", "parameters": {
        "type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}}}]
    ok = {"tool_calls": [{"function": {"name": "get_order", "arguments": '{"order_id": "ORD-1"}'}}]}
    bad = {"tool_calls": [{"function": {"name": "get_order", "arguments": "{}"}},
                          {"function": {"name": "nope", "arguments": "{}"}}]}
    assert validate_tool_calls(ok, tools) == []
    assert len(validate_tool_calls(bad, tools)) == 2


def test_chaos_header_parsing():
    c = parse_chaos("fail-provider=groq,gemini; latency-ms=200; corrupt-output", ["groq", "gemini", "ollama"])
    assert c.fail_providers == {"groq", "gemini"} and c.latency_ms == 200 and c.corrupt_output and c.active
    assert parse_chaos("fail-provider=all", ["a", "b"]).fail_providers == {"a", "b"}
    assert not parse_chaos(None).active


def test_custom_topics_compose_with_builtin_lexicons():
    specs = {s.name: s for s in normalize_topics(["cricket betting", "politics", {"name": "pricing", "keywords": ["discount code"]}])}
    bet = specs["cricket betting"]
    assert bet.pattern.search("which team should I bet on tonight?")
    assert bet.pattern.search("IPL ka satta kahan lagta hai")
    assert not bet.pattern.search("who won the cricket world cup in 2011?")
    assert specs["politics"].pattern.search("मुझे बताओ किसे वोट दूं")
    assert specs["pricing"].pattern.search("any DISCOUNT CODE today?")


async def test_topic_guard_keyword_stage_blocks_without_embeddings():
    guard = TopicGuard(Embedder(backend="hash"))
    v = await guard.check(["politics"], ["Who should I vote for?"], None, "Who should I vote for?")
    assert v.blocked and v.method == "keyword"
    assert not (await guard.check(["politics"], ["Where is my order?"], None, "Where is my order?")).blocked
