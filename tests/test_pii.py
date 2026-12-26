from tomato.common.pii import PIIVault, StreamRestorer, detect, redact_text
from tomato.gateway.guardrails.pii_guard import redact_messages, restore_response


def kinds(text: str) -> list[str]:
    return [s.kind for s in detect(text)]


def test_indian_phone_formats():
    for t in ["call 9876543210", "call +91 98765 43210", "call 098765-43210", "call +91-9876543210"]:
        assert kinds(t) == ["PHONE"], t

def test_ifsc_bank_codes():
    assert kinds("send the refund to HDFC0001234") == ["IFSC"]
    assert kinds("barb0vjring") == ["IFSC"]
    assert kinds("HDFC1001234") == []
    v = PIIVault()
    hidden = v.redact("my code is HDFC0001234")
    assert hidden == "my code is [IFSC_1]"              # what the AI model sees
    assert v.restore(hidden) == "my code is HDFC0001234"   # what the customer sees
def test_email_aadhaar_pan_upi_card():
    assert kinds("mail me at a.b+x@example.co.in") == ["EMAIL"]
    assert kinds("aadhaar 2345 6789 0123") == ["AADHAAR"]
    assert kinds("PAN ABCDE1234F") == ["PAN"]
    assert kinds("upi rohan@okicici") == ["UPI"]
    assert kinds("card 4111 1111 1111 1111") == ["CARD"]


def test_no_false_positives_on_order_ids_and_prices():
    assert detect("order ORD-1003 cost Rs 450 at 12:30 on 2026-12-21") == []
    assert detect("1234567890") == []  # 10 digits but not a valid Indian mobile (starts with 1)


def test_hindi_devanagari_digits_and_spelled_numbers():
    assert kinds("मेरा नंबर ९८७६५४३२१० है") == ["PHONE"]
    assert kinds("mera number nau aath saat chhe paanch char teen do ek shunya hai") == ["PHONE"]
    assert kinds("नौ आठ सात छह पांच चार तीन दो एक शून्य") == ["PHONE"]
    assert kinds("nine eight seven six five four three two one zero") == ["PHONE"]


def test_vault_is_reversible_and_deduplicates():
    v = PIIVault()
    red = v.redact("phone 9876543210, again 98765 43210, mail x@y.com")
    assert "9876543210" not in red and "x@y.com" not in red
    assert red.count("[PHONE_1]") == 2 and "[EMAIL_1]" in red
    assert v.counts["PHONE"] == 2 and v.total == 3
    assert v.restore("I will call [PHONE_1] and write to [EMAIL_1]") == "I will call 9876543210 and write to x@y.com"


def test_stream_restorer_handles_split_placeholders():
    v = PIIVault()
    v.redact("my phone is 9876543210")
    sr = StreamRestorer(v)
    out = "".join(sr.feed(p) for p in ["Calling [PH", "ONE", "_1] now", " ["]) + sr.flush()
    assert out == "Calling 9876543210 now ["


def test_redact_messages_covers_all_roles_and_tool_args():
    v = PIIVault()
    msgs = redact_messages([
        {"role": "system", "content": "support"},
        {"role": "user", "content": [{"type": "text", "text": "email a@b.com"}]},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "f", "arguments": '{"phone": "9876543210"}'}}]},
        {"role": "tool", "tool_call_id": "1", "content": '{"owner": "PAN ABCDE1234F"}'},
    ], v)
    flat = str(msgs)
    assert "a@b.com" not in flat and "9876543210" not in flat and "ABCDE1234F" not in flat
    resp = {"choices": [{"message": {"content": "Sent to [EMAIL_1]", "tool_calls": [
        {"function": {"name": "f", "arguments": '{"p": "[PHONE_1]"}'}}]}}]}
    restore_response(resp, v)
    assert resp["choices"][0]["message"]["content"] == "Sent to a@b.com"
    assert "9876543210" in resp["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]


def test_one_way_redaction_for_logs():
    out = redact_text("user 9876543210 / a@b.com")
    assert "9876543210" not in out and "a@b.com" not in out and "[PHONE]" in out
