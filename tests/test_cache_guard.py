"""The semantic cache's safety guard: high embedding similarity alone must never serve a wrong answer."""
from tomato.common.textnorm import content_tokens, guard_signature, normalize_query, token_diff_ratio


def same_guard(a: str, b: str) -> bool:
    return guard_signature(a) == guard_signature(b)


def test_different_order_ids_or_amounts_never_share_a_guard():
    assert not same_guard("What is the status of order ORD-1001?", "What is the status of order ORD-1002?")
    assert not same_guard("Refund Rs 450 to my card", "Refund Rs 4500 to my card")
    assert not same_guard("Call [PHONE_1] about it", "Call [PHONE_2] about it")


def test_negation_flips_the_guard():
    assert not same_guard("Is the restaurant open on Sunday?", "Is the restaurant not open on Sunday?")
    assert not same_guard("Can I cancel my order?", "Can't I cancel my order?")


def test_paraphrases_keep_the_guard_and_close_content_words():
    a, b = "How long does a refund take?", "how long does refund take"
    assert same_guard(a, b)
    assert token_diff_ratio(content_tokens(a), content_tokens(b)) == 0.0
    c, d = "What is the delivery fee?", "What are the delivery charges?"
    assert same_guard(c, d)
    assert token_diff_ratio(content_tokens(c), content_tokens(d)) <= 0.34


def test_topic_change_is_caught_by_content_words():
    a, b = "What is your refund policy?", "What is your cancellation policy?"
    assert token_diff_ratio(content_tokens(a), content_tokens(b)) > 0.34


def test_normalization_handles_case_punctuation_and_devanagari_digits():
    assert normalize_query("  Where is my ORDER?? ") == "where is my order"
    assert normalize_query("ऑर्डर ४५") == "ऑर्डर 45"
