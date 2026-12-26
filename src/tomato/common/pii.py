"""PII detection and reversible redaction.

Covers Indian phone numbers, email, Aadhaar, PAN, UPI IDs, bank IFSC codes and card numbers, including Hindi/Hinglish input:
any Unicode decimal digits (e.g. Devanagari ०-९) are normalised before matching, and phone/Aadhaar numbers
spelled out in English, Hindi (देवनागरी) or romanised Hindi ("nau aath saat ...") are detected too.

Redaction replaces each distinct value with a typed placeholder such as ``[PHONE_1]``. The mapping lives only
in memory for the duration of a request (``PIIVault``) so the gateway can optionally restore values in the
response for the caller, while providers, logs and traces only ever see placeholders.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

PII_TYPES = ("CARD", "AADHAAR", "PAN", "EMAIL", "UPI", "PHONE","IFSC")

_EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])")
_UPI = re.compile(r"(?<![\w.+-])[A-Za-z0-9._-]{2,}@[A-Za-z]{2,}(?![\w.@-])")
_PAN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{5}[0-9]{4}[A-Za-z](?![A-Za-z0-9])")
_IFSC = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{4}0[A-Za-z0-9]{6}(?![A-Za-z0-9])")
_CARD = re.compile(r"(?<![\d-])(?:\d{13,19}|\d{4}(?:[ -]\d{4}){3}(?:[ -]\d{1,3})?)(?!\d)")
_AADHAAR = re.compile(r"(?<!\d)(?<!\d[ -])\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)(?![ -]\d{4})")
_PHONE_IN = re.compile(r"(?<![\d+])(?:(?:\+|00)?91[ -]*|0)?[6-9](?:[ -]?\d){9}(?!\d)(?!-\d)")
_PHONE_INTL = re.compile(r"(?<![\d+])\+\d{1,3}[ -]?\d(?:[ -]?\d){6,12}(?!\d)")

_DIGIT_WORDS = {
    # English
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9",
    # Hindi (Devanagari)
    "शून्य": "0", "सुन्न": "0", "जीरो": "0", "ज़ीरो": "0", "एक": "1", "दो": "2", "तीन": "3", "चार": "4",
    "पांच": "5", "पाँच": "5", "छह": "6", "छः": "6", "छे": "6", "सात": "7", "आठ": "8", "नौ": "9",
    # Romanised Hindi (Hinglish)
    "shunya": "0", "sunya": "0", "ek": "1", "do": "2", "teen": "3", "tin": "3", "char": "4", "chaar": "4",
    "paanch": "5", "panch": "5", "chhe": "6", "che": "6", "chhah": "6", "saat": "7", "sat": "7",
    "aath": "8", "ath": "8", "nau": "9",
}
_MULTIPLIERS = {"double": 2, "triple": 3, "डबल": 2, "ट्रिपल": 3}
_WORD_TOKEN = re.compile(r"[A-Za-z\u0900-\u097F]+|\d+")
_SEP_ONLY = re.compile(r"^[\s,.\-–/]*$")


def normalize_digits(text: str) -> str:
    """Map any Unicode decimal digit (Devanagari, Bengali, ...) to ASCII, preserving string length."""
    if text.isascii():
        return text
    out = []
    for ch in text:
        if not ch.isascii() and ch.isdecimal():
            out.append(str(unicodedata.decimal(ch)))
        else:
            out.append(ch)
    return "".join(out)


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for d in reversed(digits):
        n = int(d)
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alt = not alt
    return total % 10 == 0


@dataclass
class Span:
    start: int
    end: int
    kind: str
    value: str  # canonical value used for de-duplication / restore


def _overlaps(spans: list[Span], s: int, e: int) -> bool:
    return any(not (e <= x.start or s >= x.end) for x in spans)


def _spelled_number_spans(text: str) -> list[Span]:
    """Find runs of spelled-out digits (EN/HI/Hinglish) that form a phone or Aadhaar number."""
    toks = list(_WORD_TOKEN.finditer(text))
    spans: list[Span] = []
    i = 0
    while i < len(toks):
        j = i
        digits = ""
        has_word = False
        pending_mult = 1
        last_end = toks[i].start()
        while j < len(toks):
            t = toks[j]
            if j > i and not _SEP_ONLY.match(text[last_end:t.start()]):
                break
            w = t.group().lower()
            if w.isdigit():
                digits += w * pending_mult if pending_mult > 1 and len(w) == 1 else w
                pending_mult = 1
            elif w in _MULTIPLIERS:
                pending_mult = _MULTIPLIERS[w]
            elif w in _DIGIT_WORDS:
                digits += _DIGIT_WORDS[w] * pending_mult
                pending_mult = 1
                has_word = True
            else:
                break
            last_end = t.end()
            j += 1
        if has_word and 10 <= len(digits) <= 13:
            kind = "AADHAAR" if len(digits) == 12 and not digits.startswith("91") else "PHONE"
            spans.append(Span(toks[i].start(), toks[j - 1].end(), kind, digits))
            i = j
        else:
            i += 1
    return spans


def detect(text: str) -> list[Span]:
    """Return non-overlapping PII spans, highest-priority types first."""
    if not text:
        return []
    norm = normalize_digits(text)
    spans: list[Span] = []

    def add(s: int, e: int, kind: str, value: str) -> None:
        if not _overlaps(spans, s, e):
            spans.append(Span(s, e, kind, value))

    for m in _EMAIL.finditer(norm):
        add(m.start(), m.end(), "EMAIL", m.group().lower())
    for m in _CARD.finditer(norm):
        d = re.sub(r"\D", "", m.group())
        if 13 <= len(d) <= 19 and _luhn_ok(d) and len(d) != 12:
            add(m.start(), m.end(), "CARD", d)
    for m in _PHONE_IN.finditer(norm):
        d = re.sub(r"\D", "", m.group())
        raw = m.group()
        explicit_prefix = raw.startswith(("+", "0")) or bool(re.match(r"91[ -]", raw))
        if len(d) == 12 and not explicit_prefix and re.fullmatch(r"\d{4}[ -]\d{4}[ -]\d{4}", raw.strip()):
            continue  # 4-4-4 grouping is an Aadhaar, not +91 phone
        add(m.start(), m.end(), "PHONE", d[-10:])
    for m in _AADHAAR.finditer(norm):
        add(m.start(), m.end(), "AADHAAR", re.sub(r"\D", "", m.group()))
    for m in _PHONE_INTL.finditer(norm):
        add(m.start(), m.end(), "PHONE", re.sub(r"\D", "", m.group()))
    for m in _IFSC.finditer(norm):
        add(m.start(), m.end(), "IFSC", m.group().upper())
    for m in _PAN.finditer(norm):
        add(m.start(), m.end(), "PAN", m.group().upper())
    for m in _UPI.finditer(norm):
        add(m.start(), m.end(), "UPI", m.group().lower())
    for sp in _spelled_number_spans(norm):
        add(sp.start, sp.end, sp.kind, sp.value)
    spans.sort(key=lambda s: s.start)
    return spans


@dataclass
class PIIVault:
    """Per-request reversible tokenisation."""

    forward: dict[tuple[str, str], str] = field(default_factory=dict)
    reverse: dict[str, str] = field(default_factory=dict)
    originals: dict[str, str] = field(default_factory=dict)
    counts: Counter = field(default_factory=Counter)

    def _placeholder(self, kind: str, value: str, original: str) -> str:
        key = (kind, value)
        ph = self.forward.get(key)
        if ph is None:
            n = sum(1 for k in self.forward if k[0] == kind) + 1
            ph = f"[{kind}_{n}]"
            self.forward[key] = ph
            self.reverse[ph] = original
        self.counts[kind] += 1
        return ph

    def redact(self, text: str) -> str:
        if not text:
            return text
        spans = detect(text)
        if not spans:
            return text
        out, pos = [], 0
        for sp in spans:
            out.append(text[pos:sp.start])
            out.append(self._placeholder(sp.kind, sp.value, text[sp.start:sp.end]))
            pos = sp.end
        out.append(text[pos:])
        return "".join(out)

    def restore(self, text: str) -> str:
        if not text or not self.reverse or "[" not in text:
            return text
        return _PLACEHOLDER.sub(lambda m: self.reverse.get(m.group(), m.group()), text)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


_PLACEHOLDER = re.compile(r"\[(?:CARD|AADHAAR|PAN|EMAIL|UPI|PHONE|IFSC)_\d+\]")



class StreamRestorer:
    """Restores placeholders in streamed text, holding back a possibly-split ``[PHONE_1]`` token."""

    MAX_HOLD = 16

    def __init__(self, vault: PIIVault):
        self.vault = vault
        self.buf = ""

    def feed(self, piece: str) -> str:
        if not self.vault.reverse:
            return piece
        self.buf += piece
        idx = self.buf.rfind("[")
        if idx != -1 and "]" not in self.buf[idx:] and len(self.buf) - idx <= self.MAX_HOLD:
            emit, self.buf = self.buf[:idx], self.buf[idx:]
        else:
            emit, self.buf = self.buf, ""
        return self.vault.restore(emit)

    def flush(self) -> str:
        out, self.buf = self.vault.restore(self.buf), ""
        return out


def redact_text(text: str) -> str:
    """One-way redaction (for logs/traces): ``[PHONE]`` style placeholders without numbering."""
    if not text:
        return text
    spans = detect(text)
    if not spans:
        return text
    out, pos = [], 0
    for sp in spans:
        out.append(text[pos:sp.start])
        out.append(f"[{sp.kind}]")
        pos = sp.end
    out.append(text[pos:])
    return "".join(out)


class RedactingLogFilter(logging.Filter):
    """Ensures nothing that looks like PII reaches log sinks."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        red = redact_text(msg)
        if red != msg:
            record.msg, record.args = red, ()
        return True


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingLogFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers[:] = []
        lg.propagate = True
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
