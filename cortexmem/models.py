"""Pydantic schemas. LLM outputs are validated against these; nothing the LLM says is trusted further."""
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, BeforeValidator

Category = Literal["response_preference", "preference", "profile", "relationship",
                   "project", "business", "event", "other"]
SubjectType = Literal["user", "person", "organization", "fictional", "other"]
Sensitivity = Literal["none", "health", "financial", "religion", "child", "credential", "other_sensitive"]


def lenient(lit, default):
    """Map an out-of-vocabulary LLM label to a fixed *safe* default instead of failing the whole batch."""
    allowed = get_args(lit)

    def f(v):
        if isinstance(v, str):
            for a in allowed:
                if v.strip().lower() == a.lower():
                    return a
        return default
    return Annotated[lit, BeforeValidator(f)]


# Safe direction: unknown sensitivity -> rejected; unknown cardinality -> never overwrites; unknown op -> abstain.
SafeSensitivity = lenient(Sensitivity, "other_sensitive")


class Candidate(BaseModel):
    """One atomic memory proposed by the extractor."""
    operation: lenient(Literal["ADD", "UPDATE", "NOOP", "DELETE", "ABSTAIN"], "ABSTAIN")
    target_memory_id: str | None
    text: str
    category: lenient(Category, "other")
    subject_type: lenient(SubjectType, "other")
    subject_id: str
    attribute: str
    scope: str
    value: str
    cardinality: lenient(Literal["single", "multiple"], "multiple")
    topics: list[str]
    valid_until: str | None
    evidence_message_index: int
    evidence_quote: str
    sensitivity: SafeSensitivity
    fictional: bool
    durable: bool
    hypothetical_or_joke: bool
    overrides_assistant_behavior: bool
    confidence: float


class ControlOp(BaseModel):
    action: Literal["forget", "forget_all", "do_not_remember"]
    memory_ids: list[str]
    target_description: str
    message_index: int
    evidence_quote: str
    sensitivity: SafeSensitivity


class Analysis(BaseModel):
    """Structured result of reading one conversation (or its new messages)."""
    no_save_requested: bool
    no_save_evidence: str | None
    guest_session: bool
    guest_evidence: str | None
    controls: list[ControlOp]
    candidates: list[Candidate]


class ControlDecision(BaseModel):
    """Interpretation of a single live chat turn that looked like a memory command."""
    action: Literal["none", "forget", "forget_all", "do_not_remember", "no_save",
                    "guest", "show_memories", "clarify"]
    memory_ids: list[str]
    staged_description: str | None
    target_description: str
    clarification_question: str | None
    sensitivity: SafeSensitivity


class FactCheck(BaseModel):
    """Privacy classification of a single user-supplied memory edit/correction."""
    sensitivity: SafeSensitivity
    attributes_to_real_user: bool
    overrides_assistant_behavior: bool
