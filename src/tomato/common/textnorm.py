"""Text normalisation helpers shared by the semantic cache and topic guard.

Works for English, Hindi (Devanagari) and romanised Hindi. Used to build guard signatures so the semantic
cache never serves an answer for a query that differs in numbers, IDs, negation or key content words.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata

from tomato.common.pii import normalize_digits

_WS = re.compile(r"\s+")
_TOKEN = re.compile(r"\[[A-Z]+_\d+\]|[a-z0-9]+(?:'[a-z]+)?|[\u0900-\u097F]+")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_PLACEHOLDER = re.compile(r"\[[A-Z]+(?:_\d+)?\]")
_ALNUM_ID = re.compile(r"\b(?=[a-z0-9_-]*\d)(?=[a-z0-9_-]*[a-z])[a-z0-9_-]{3,}\b")

STOPWORDS_EN = set(
    """a an the is are was were be been being am do does did doing have has had having i me my mine myself we us our
    ours you your yours he him his she her hers it its they them their theirs this that these those what which who whom
    whose when where why how there here of in on at by for with about against between into through during before after
    above below to from up down out off over under again further then once and but or nor so than too very just can could
    will would shall should may might must also please kindly tell me know let explain describe show give want need like
    some any all each every both few more most other such only own same s t ok okay hi hello hey thanks thank dear sir
    madam regarding re get got getting""".split()
)
STOPWORDS_HI = set(
    """का के की को से में पर है हैं था थे थी हो होना और या लेकिन तो भी ही यह वह ये वो इस उस इन उन मैं मुझे मेरा मेरी मेरे हम
    हमें हमारा आप आपका आपकी आपके तुम क्या कैसे कब कहाँ कहां क्यों कौन कितना कितनी कृपया जी एक बताइए बताओ बताएं चाहिए
    चाहता चाहती करना करें करो कर रहा रही रहे गया गई गए""".split()
)
STOPWORDS_HINGLISH = set(
    """ka ke ki ko se mein me main mai par hai hain tha the thi ho aur ya lekin toh to bhi hi yeh ye woh wo is us mujhe
    mera meri mere hum hamara aap aapka aapki tum kya kaise kab kahan kyun kaun kitna kitni kripya ji bataiye batao
    chahiye chahta chahti karna karo kar raha rahi rahe gaya gayi""".split()
)
STOPWORDS = STOPWORDS_EN | STOPWORDS_HI | STOPWORDS_HINGLISH

NEGATIONS = {
    "not", "no", "never", "none", "nothing", "nobody", "neither", "nor", "without", "cannot", "can't", "don't",
    "doesn't", "didn't", "isn't", "aren't", "wasn't", "weren't", "won't", "wouldn't", "shouldn't", "couldn't",
    "haven't", "hasn't", "hadn't", "dont", "doesnt", "didnt", "isnt", "cant", "wont", "except", "unless",
    "नहीं", "नही", "ना", "न", "मत", "बिना", "nahi", "nahin", "nai", "mat", "na", "bina",
}

# Small domain synonym map so trivially rephrased questions still hit the cache.
PHRASE_SYNONYMS = [
    (re.compile(r"\bmoney back\b"), "refund"),
    (re.compile(r"\bget (?:my )?money returned\b"), "refund"),
    (re.compile(r"\bcustomer (?:care|support|service)\b"), "support"),
    (re.compile(r"\bhelp ?desk\b"), "support"),
    (re.compile(r"\bhow long\b"), "duration"),
    (re.compile(r"\bhow much time\b"), "duration"),
]
WORD_SYNONYMS = {
    "reimburse": "refund", "reimbursement": "refund", "refunds": "refund", "refunded": "refund", "rifund": "refund",
    "purchase": "order", "purchased": "order", "bought": "order", "buy": "order", "orders": "order", "ordered": "order",
    "cancellation": "cancel", "cancelled": "cancel", "canceled": "cancel", "cancelling": "cancel", "canceling": "cancel",
    "shipping": "delivery", "shipment": "delivery", "deliver": "delivery", "delivered": "delivery", "deliveries": "delivery",
    "cost": "price", "charge": "price", "charges": "price", "fee": "price", "fees": "price", "pricing": "price",
    "policies": "policy", "rules": "policy", "rule": "policy", "terms": "policy",
    "days": "day", "hours": "hour", "hrs": "hour", "hr": "hour", "mins": "minute", "min": "minute", "minutes": "minute",
    "timeline": "duration", "time": "duration", "takes": "take", "taking": "take", "took": "take",
    "rupees": "inr", "rupee": "inr", "rs": "inr", "₹": "inr",
    "रिफंड": "refund", "वापसी": "refund", "ऑर्डर": "order", "आर्डर": "order", "डिलीवरी": "delivery",
}


def normalize_query(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "")
    t = normalize_digits(t).lower()
    t = t.replace("’", "'").replace("‘", "'")
    t = _WS.sub(" ", t).strip()
    return t.rstrip("?.!। ")


def _stem(w: str) -> str:
    if not w.isascii() or len(w) <= 4 or w.startswith("["):
        return w
    for suf, keep in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("ly", ""), ("s", "")):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            if suf == "s" and w.endswith("ss"):
                return w
            return w[: -len(suf)] + keep
    return w


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(normalize_query(text))


def content_tokens(text: str) -> list[str]:
    t = normalize_query(text)
    for pat, rep in PHRASE_SYNONYMS:
        t = pat.sub(rep, t)
    out = set()
    for w in _TOKEN.findall(t):
        if w in STOPWORDS or w in NEGATIONS:
            continue
        w = WORD_SYNONYMS.get(w, w)
        w = _stem(w)
        w = WORD_SYNONYMS.get(w, w)
        out.add(w)
    return sorted(out)


def entities(text: str) -> list[str]:
    """Numbers, IDs and PII placeholders: anything where a one-character change changes the answer."""
    raw = unicodedata.normalize("NFKC", normalize_digits(text or ""))
    found = set(_PLACEHOLDER.findall(raw))
    low = raw.lower()
    found.update(n.replace(",", "") for n in _NUMBER.findall(low))
    found.update(_ALNUM_ID.findall(low))
    return sorted(found)


def has_negation(text: str) -> bool:
    toks = _TOKEN.findall(normalize_query(text))
    return any(t in NEGATIONS or t.endswith("n't") for t in toks)


def guard_signature(text: str) -> str:
    """Hash of the facts that must match exactly for a semantic cache hit to be safe."""
    sig = "|".join(entities(text)) + f"#neg={int(has_negation(text))}"
    return hashlib.sha1(sig.encode("utf-8")).hexdigest()[:16]


def token_diff_ratio(a: list[str] | set[str], b: list[str] | set[str]) -> float:
    """Jaccard distance between content-word sets (0 = identical)."""
    sa, sb = set(a), set(b)
    union = sa | sb
    if not union:
        return 0.0
    return len(sa ^ sb) / len(union)


def stable_hash(*parts: object) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(repr(p).encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()[:32]
