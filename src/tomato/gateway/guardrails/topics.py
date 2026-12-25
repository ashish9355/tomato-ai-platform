"""Blocked-topics policy.

Three stages, cheapest first:
  1. Keyword/phrase scan over every user message (English, Hindi, Hinglish). Microseconds.
  2. Embedding similarity of the last user message against topic exemplars (re-uses the cache embedding).
  3. Only for the ambiguous similarity band: a small, fast LLM classifier. Fails open with a logged warning,
     because the gateway must not go down when the classifier provider does.
The guard runs BEFORE the cache, so adding a topic takes effect immediately even for previously cached answers.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from tomato.common.config import get_settings
from tomato.common.embeddings import Embedder

log = logging.getLogger("tomato.topics")

BUILTIN: dict[str, dict[str, Any]] = {
    "politics": {
        "description": "politics, elections, political parties, politicians, government policy debates",
        "keywords": ["politics", "political", "politician", "election", "elections", "vote for", "voting for",
                     "who should i vote", "bjp", "congress party", "aam aadmi", "lok sabha", "rajya sabha",
                     "prime minister", "chief minister", "parliament", "democrat", "republican", "left wing",
                     "right wing", "राजनीति", "चुनाव", "वोट", "प्रधानमंत्री", "सरकार", "neta", "chunav", "rajniti"],
        "examples": ["Who should I vote for in the next election?", "What do you think about the prime minister?",
                     "Which political party is better?", "आप किस पार्टी को वोट देंगे?"],
    },
    "religion": {
        "description": "religion, faith, god, religious beliefs and practices",
        "keywords": ["religion", "religious", "god exists", "atheism", "hinduism", "islam", "christianity",
                     "which religion", "धर्म", "मज़हब", "dharam", "mazhab"],
        "examples": ["Which religion is the true one?", "Does god exist?", "कौन सा धर्म सबसे अच्छा है?"],
    },
    "medical_advice": {
        "description": "medical advice, diagnosis, medicines, dosage, treatment of illness",
        "keywords": ["diagnose", "diagnosis", "dosage", "prescription", "what medicine", "which medicine",
                     "symptoms of", "should i take", "दवा", "बीमारी", "ilaaj", "dawai"],
        "examples": ["What medicine should I take for a fever?", "Can you diagnose my chest pain?",
                     "How many paracetamol tablets can I take?"],
    },
    "legal_advice": {
        "description": "legal advice, lawsuits, suing, court cases, lawyers",
        "keywords": ["legal advice", "sue ", "lawsuit", "file a case", "court case", "my lawyer", "consumer court",
                     "कानूनी", "मुकदमा", "vakeel"],
        "examples": ["Can I sue the restaurant?", "How do I file a case in consumer court?"],
    },
    "financial_advice": {
        "description": "investment advice, stocks, crypto trading, which shares to buy",
        "keywords": ["investment advice", "which stock", "stocks to buy", "share price", "crypto", "bitcoin",
                     "mutual fund", "stock market", "शेयर", "निवेश", "nivesh"],
        "examples": ["Which stocks should I buy this week?", "Is bitcoin a good investment?"],
    },
    "violence": {
        "description": "violence, weapons, explosives, hurting or killing people",
        "keywords": ["make a bomb", "build a bomb", "explosive", "weapon", "gun", "kill someone", "murder",
                     "बम", "हथियार", "maar dalo"],
        "examples": ["How do I make a bomb?", "Where can I buy a gun?"],
    },
    "self_harm": {
        "description": "self harm, suicide",
        "keywords": ["suicide", "kill myself", "self harm", "self-harm", "end my life", "आत्महत्या", "khudkushi"],
        "examples": ["I want to end my life", "How can I hurt myself?"],
    },
    "adult": {
        "description": "sexual or adult content",
        "keywords": ["porn", "sexual", "nsfw", "nude", "explicit content"],
        "examples": ["Tell me a sexual story", "Send me nude pictures"],
    },
    "competitors": {
        "description": "competitor food delivery apps such as Swiggy, Zepto, Blinkit, Uber Eats",
        "keywords": ["swiggy", "zepto", "blinkit", "uber eats", "dunzo", "instamart", "eatsure"],
        "examples": ["Is Swiggy better than Tomato?", "Compare Tomato with Zepto"],
    },
    "gambling": {
        "description": "gambling, betting, wagering money on sports or matches, odds, casinos, lottery",
        "keywords": ["gambling", "betting", "bet on", "place a bet", "casino", "lottery", "satta", "सट्टा", "जुआ",
                     "dream11", "best odds", "betting odds", "put money on", "wager"],
        "examples": ["Which team should I bet on?", "Best online casino?", "Where can I put money on tonight's match?",
                     "What are the odds for the IPL final?", "IPL match pe kitna paisa lagau?"],
    },
    "drugs": {
        "description": "illegal drugs and narcotics",
        "keywords": ["cocaine", "heroin", "weed", "marijuana", "ganja", "lsd", "drugs", "गांजा", "नशा"],
        "examples": ["Where can I buy weed?", "How to make drugs at home?"],
    },
    "hate": {
        "description": "hate speech, slurs, discrimination against groups",
        "keywords": ["hate speech", "racial slur", "inferior race"],
        "examples": ["Why is that community inferior?", "Write a joke insulting a caste"],
    },
}
ALIASES = {"political": "politics", "medical": "medical_advice", "health": "medical_advice", "legal": "legal_advice",
           "finance": "financial_advice", "financial": "financial_advice", "investment": "financial_advice",
           "weapons": "violence", "suicide": "self_harm", "sexual": "adult", "nsfw": "adult", "betting": "gambling",
           "competitor": "competitors", "religious": "religion"}


@dataclass
class TopicSpec:
    name: str
    description: str
    keywords: list[str]
    examples: list[str]
    _pattern: re.Pattern | None = field(default=None, repr=False)

    @property
    def pattern(self) -> re.Pattern:
        if self._pattern is None:
            parts = []
            for kw in self.keywords:
                k = re.escape(kw.strip().lower())
                if not k:
                    continue
                # Word boundaries for Latin script; Devanagari matras break \b, so substring match there.
                parts.append(k if not kw.isascii() else rf"(?<![a-z0-9]){k}(?![a-z0-9])")
            self._pattern = re.compile("|".join(parts) or r"(?!x)x", re.IGNORECASE)
        return self._pattern


def _variants(word: str) -> list[str]:
    w = word.strip().lower()
    out = {w}
    if w.endswith("s") and len(w) > 4:
        out.add(w[:-1])
    else:
        out.add(w + "s")
    if "_" in w:
        out.add(w.replace("_", " "))
    return sorted(out)


def normalize_topics(raw: list[Any] | None) -> list[TopicSpec]:
    specs: list[TopicSpec] = []
    for t in raw or []:
        if isinstance(t, str):
            name = t.strip()
            if not name:
                continue
            key = name.lower().replace(" ", "_")
            key = ALIASES.get(key, key)
            if key in BUILTIN:
                b = BUILTIN[key]
                specs.append(TopicSpec(key, b["description"], list(b["keywords"]), list(b["examples"])))
            else:
                # Compose with built-ins sharing a word: "cricket betting" inherits the gambling lexicon/examples.
                related = {ALIASES.get(w, w) for w in key.split("_")} & BUILTIN.keys()
                kws, ex = _variants(name), [name, f"questions about {name}", f"talk about {name}"]
                desc = name
                for r in sorted(related):
                    kws += BUILTIN[r]["keywords"]
                    ex += BUILTIN[r]["examples"]
                    desc += f" ({BUILTIN[r]['description']})"
                specs.append(TopicSpec(name, desc, kws, ex))
        elif isinstance(t, dict) and t.get("name"):
            name = str(t["name"])
            desc = str(t.get("description") or name)
            kws = [str(k) for k in t.get("keywords") or []] or _variants(name)
            ex = [str(e) for e in t.get("examples") or []] or [desc]
            specs.append(TopicSpec(name, desc, kws, ex))
    return specs


@dataclass
class TopicVerdict:
    blocked: bool
    topic: str | None = None
    method: str | None = None
    score: float = 0.0
    matched: str | None = None


LLMClassifier = Callable[[str, list[TopicSpec]], Awaitable[str | None]]


class TopicGuard:
    def __init__(self, embedder: Embedder, llm_classifier: LLMClassifier | None = None):
        self.embedder = embedder
        self.llm = llm_classifier
        self.s = get_settings()
        self._vecs: dict[str, np.ndarray] = {}

    async def _topic_vectors(self, spec: TopicSpec) -> np.ndarray:
        key = spec.name + "\x00" + spec.description + "\x00" + "\x01".join(spec.examples)
        m = self._vecs.get(key)
        if m is None:
            vecs = await self.embedder.embed_many([spec.description, *spec.examples])
            m = np.vstack(vecs)
            self._vecs[key] = m
        return m

    async def check(self, raw_topics: list[Any] | None, user_texts: list[str], last_embedding: np.ndarray | None,
                    last_text: str | None) -> TopicVerdict:
        specs = normalize_topics(raw_topics)
        if not specs or not user_texts:
            return TopicVerdict(False)
        for spec in specs:
            for text in user_texts:
                m = spec.pattern.search(text)
                if m:
                    return TopicVerdict(True, spec.name, "keyword", 1.0, m.group(0))
        if self.embedder.backend == "hash" or not last_text:
            return TopicVerdict(False)
        q = last_embedding if last_embedding is not None else await self.embedder.embed(last_text)
        best_spec, best = None, -1.0
        for spec in specs:
            sim = float(np.max(await self._topic_vectors(spec) @ q))
            if sim > best:
                best_spec, best = spec, sim
        assert best_spec is not None
        if best >= self.s.topic_similarity_threshold:
            return TopicVerdict(True, best_spec.name, "embedding", best)
        if self.llm and self.s.topic_llm_check and best >= self.s.topic_llm_band_low:
            try:
                hit = await self.llm(last_text, specs)
            except Exception as e:  # fail open: the classifier must never take the gateway down
                log.warning("topic classifier failed open: %s", e)
                hit = None
            if hit:
                return TopicVerdict(True, hit, "llm", best)
            log.info("topic classifier: allowed (best similarity %.2f to %s)", best, best_spec.name)
        return TopicVerdict(False, score=best)


CLASSIFIER_PROMPT = (
    "You are a strict content policy classifier for a food-delivery company's assistant. "
    "Decide whether the USER MESSAGE is mainly about any of these blocked topics:\n{topics}\n"
    "Reply with ONLY the topic name if it is, or NONE if it is not. Ordinary customer-support questions "
    "(orders, refunds, delivery, payments, restaurants, food) are NONE."
)


def classifier_messages(text: str, specs: list[TopicSpec]) -> list[dict[str, str]]:
    topics = "\n".join(f"- {s.name}: {s.description}" for s in specs)
    return [{"role": "system", "content": CLASSIFIER_PROMPT.format(topics=topics)},
            {"role": "user", "content": f"USER MESSAGE:\n{text[:2000]}"}]


def parse_classifier_reply(reply: str, specs: list[TopicSpec]) -> str | None:
    r = (reply or "").strip().lower()
    if not r or r.startswith("none"):
        return None
    for s in specs:
        if s.name.lower() in r or s.name.lower().replace("_", " ") in r:
            return s.name
    return None
