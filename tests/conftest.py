import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cortexmem.embeddings import Embedder  # noqa: E402
from cortexmem.models import Analysis, Candidate, ControlDecision, ControlOp, FactCheck  # noqa: E402
from cortexmem.service import MemoryService  # noqa: E402
from cortexmem.store import Store  # noqa: E402


class FakeLLM:
    """Deterministic stand-in for GroqLLM. Queue Analysis/ControlDecision objects, exceptions, or callables."""
    model = "fake"

    def __init__(self):
        self.analyses, self.controls, self.checks, self.replies, self.calls = [], [], [], [], []
        self.usage = {}

    def structured(self, system, user, model, name):
        self.calls.append((name, user))
        if model is Analysis:
            q, default = self.analyses, analysis()
        elif model is ControlDecision:
            q, default = self.controls, decision("none")
        else:  # FactCheck (edit-time privacy classifier)
            q, default = self.checks, fact_check()
        r = q.pop(0) if q else default
        if isinstance(r, Exception):
            raise r
        return r(user) if callable(r) else r

    def chat(self, messages):
        self.calls.append(("chat", messages))
        r = self.replies.pop(0) if self.replies else "ok"
        if isinstance(r, Exception):
            raise r
        return r


def cand(text, attribute, value, idx=0, quote=None, **kw) -> Candidate:
    base = dict(operation="ADD", target_memory_id=None, text=text, category="preference", subject_type="user",
                subject_id="user", attribute=attribute, scope="general", value=value, cardinality="single",
                topics=[], valid_until=None, evidence_message_index=idx, evidence_quote=quote or value,
                sensitivity="none", fictional=False, durable=True, hypothetical_or_joke=False,
                overrides_assistant_behavior=False, confidence=0.9)
    base.update(kw)
    return Candidate(**base)


def ctl(action, ids=(), target="", idx=0, sensitivity="none", quote=None) -> ControlOp:
    return ControlOp(action=action, memory_ids=list(ids), target_description=target, message_index=idx,
                     evidence_quote=quote if quote is not None else "", sensitivity=sensitivity)


def analysis(cands=(), controls=(), no_save=False, guest=False) -> Analysis:
    return Analysis(no_save_requested=no_save, no_save_evidence=None, guest_session=guest, guest_evidence=None,
                    controls=list(controls), candidates=list(cands))


def decision(action, ids=(), staged=None, target="", sensitivity="none", question=None) -> ControlDecision:
    return ControlDecision(action=action, memory_ids=list(ids), staged_description=staged,
                           target_description=target, clarification_question=question, sensitivity=sensitivity)


def fact_check(sensitivity="none", about_real_user=True, override=False) -> FactCheck:
    return FactCheck(sensitivity=sensitivity, attributes_to_real_user=about_real_user,
                     overrides_assistant_behavior=override)


def provider_saw(llm, text) -> bool:
    """True if `text` appeared in ANY prompt sent to the provider (structured or chat)."""
    for _name, payload in llm.calls:
        blob = payload if isinstance(payload, str) else " ".join(m["content"] for m in payload)
        if text.lower() in blob.lower():
            return True
    return False


def conv(cid, user, *user_msgs, started_at="2026-10-01T10:00:00+00:00"):
    msgs = []
    for m in user_msgs:
        msgs += [{"role": "user", "content": m}, {"role": "assistant", "content": "ok"}]
    return {"conversation_id": cid, "user_id": user, "started_at": started_at, "messages": msgs}


@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
def svc(llm):
    return MemoryService(Store(":memory:"), llm, Embedder("lexical", ""))
