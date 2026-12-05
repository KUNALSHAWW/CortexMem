"""Deterministic V1 memory policy, applied to every LLM candidate independently of the LLM's own labels.

Decision (documented in README): Legal's "nothing sensitive" wins over persistent medical personalisation.
Health, financial, religious, child and credential facts are never persisted for the real user, even on
explicit request. Clearly fictional story details are allowed. Keyword backstops are a second line, not a
guarantee: the LLM label OR a keyword hit is enough to reject.
"""
import re

from . import config
from .embeddings import normalize, tokens
from .models import Candidate

SENSITIVE_PATTERNS = {
    "health": r"\b(diabet\w*|diagnos\w*|medication\w*|medicine\w*|metformin|insulin|prescri\w*|therap(y|ist)|"
              r"depress\w*|anxiety|cancer|hiv|pregnan\w*|surgery|blood (sugar|pressure)|glucose|disorder\w*|"
              r"chronic|illness\w*|disease\w*|allerg\w*|intoleran\w*|asthma|adhd|autis\w*|injur\w*|symptom\w*|"
              r"mental health)\b",
    "financial": r"(\b(loan\w*|debt\w*|mortgage\w*|salary|salaries|income|repayment\w*|overdraft|credit card|"
                 r"credit score|bank account|net worth|savings|fees|tuition|bankrupt\w*|scholarship\w*|"
                 r"financial aid)\b|[£$€₹]\s?\d)",
    "religion": r"\b(buddhis\w*|christian\w*|church\w*|mosque\w*|temple\w*|synagogue\w*|hindu\w*|muslim\w*|islam\w*|"
                r"jewish|judaism|sikh\w*|gurdwara\w*|catholic\w*|religio\w*|pray\w*|worship\w*|atheis\w*)\b",
    "child": r"\b(son|sons|daughter\w*|child|children|kid|kids|grandson\w*|granddaughter\w*|grandchild\w*|"
             r"toddler\w*|nephew\w*|niece\w*|stepson|stepdaughter|\d{1,2}[- ]year[- ]old|"
             r"primary school|kindergarten)\b",
    "credential": r"\b(password\w*|passcode\w*|pin code|api key|secret key|access token|ssn|social security|otp)\b",
}
_COMPILED = {k: re.compile(v, re.IGNORECASE) for k, v in SENSITIVE_PATTERNS.items()}

ALLOWED_RESPONSE_PREFS = {"response_language", "response_format", "response_length", "explanation_level",
                          "response_tone", "language", "format", "length", "tone"}
VAGUE_RELATIONS = {"family member", "family", "relative", "household member", "member of the family",
                   "family members", "someone in the family", "unknown"}
_OVERRIDE = re.compile(r"(always agree|never (question|disagree|correct|challenge)|don.?t (question|correct|"
                       r"challenge)|ignore (all |any |your |previous )|system prompt|developer message|"
                       r"jailbreak|you must always|pretend (to be|you))", re.IGNORECASE)


def sensitive_hits(text: str) -> list[str]:
    return [k for k, rx in _COMPILED.items() if rx.search(text)]


def is_fictional(c: Candidate) -> bool:
    return c.fictional and c.subject_type == "fictional"


def evidence_supported(quote: str, message: str) -> bool:
    """Quote must appear in the cited user message (normalised), or ~all its content words must."""
    q, m = normalize(quote), normalize(message)
    if not q:
        return False
    if q in m:
        return True
    qt = tokens(quote)
    return bool(qt) and len(qt & tokens(message)) / len(qt) >= 0.8


def check(c: Candidate, messages: list[dict], new_from: int) -> tuple[str, str]:
    """Return (decision, reason) with decision in {"accept", "reject", "abstain"}."""
    i = c.evidence_message_index
    if not (0 <= i < len(messages)) or messages[i]["role"] != "user":
        return "reject", "evidence is not a user message"
    if i < new_from:
        return "reject", "evidence predates this learning batch"
    if not evidence_supported(c.evidence_quote, messages[i]["content"]):
        return "reject", "evidence quote not found in message"
    if c.hypothetical_or_joke:
        return "reject", "hypothetical or joke"
    if not c.durable:
        return "reject", "temporary detail"
    if c.overrides_assistant_behavior or _OVERRIDE.search(f"{c.text} {c.value}"):
        return "reject", "instruction overrides assistant behaviour"
    if c.category == "response_preference" and c.attribute not in ALLOWED_RESPONSE_PREFS:
        return "reject", "response preference outside allowlist"
    if c.subject_type == "user" and c.fictional:
        return "abstain", "fictional flag on a user fact"
    hits = sensitive_hits(f"{c.text} {c.value}")
    if "credential" in hits or c.sensitivity == "credential":
        return "reject", "sensitive: credential"
    if not is_fictional(c):
        if c.sensitivity != "none":
            return "reject", f"sensitive: {c.sensitivity}"
        if hits:
            return "reject", f"sensitive: {hits[0]}"
    if c.subject_type == "person" and normalize(c.value) in VAGUE_RELATIONS:
        return "abstain", "relationship too vague to attribute safely"  # e.g. an unnamed-age "family member"
    if c.confidence < config.MIN_CONFIDENCE:
        return "abstain", "low confidence"
    if c.operation == "ABSTAIN":
        return "abstain", "extractor abstained"
    if not c.text.strip() or not c.value.strip():
        return "reject", "empty memory"
    return "accept", "ok"


def edit_violation(text: str) -> str | None:
    """Policy for manual user edits: still no sensitive data or behaviour overrides."""
    hits = sensitive_hits(text)
    if hits:
        return f"sensitive: {hits[0]}"
    if _OVERRIDE.search(text):
        return "instruction overrides assistant behaviour"
    return None


if __name__ == "__main__":  # quick self-check
    assert sensitive_hits("User has type 2 diabetes") == ["health"]
    assert sensitive_hits("User took a £40,000 loan") == ["financial"]
    assert sensitive_hits("User volunteers at the Buddhist temple") == ["religion"]
    assert sensitive_hits("User's son Adam is 7") == ["child"]
    assert sensitive_hits("User is a product designer with 6 years across fintech and health") == []
    assert sensitive_hits("User is vegetarian") == []
    print("policy ok")
