"""Providers for the browser acceptance run.

RuleLLM   deterministic stand-in for Groq (mocked run): small keyword rules that emit the same schemas the real
          extractor/interpreter emits. Deliberately labels 'bipolar' as sensitivity "none" to exercise the
          deterministic keyword backstop. 
TracingLLM wraps any provider and appends every provider input to a JSONL trace, so the run can assert what the
          provider actually received (not just what the UI showed).
"""
import json
import os
import re
from pathlib import Path

from cortexmem.llm import LLMError
from cortexmem.models import Analysis, Candidate, ControlDecision, ControlOp, FactCheck  # noqa: F401


def _cand(text, attr, value, idx, quote, topics, cardinality="single", sensitivity="none", category="preference"):
    return Candidate(operation="ADD", target_memory_id=None, text=text, category=category, subject_type="user",
                     subject_id="user", attribute=attr, scope="general", value=value, cardinality=cardinality,
                     topics=topics, valid_until=None, evidence_message_index=idx, evidence_quote=quote,
                     sensitivity=sensitivity, fictional=False, durable=True, hypothetical_or_joke=False,
                     overrides_assistant_behavior=False, confidence=0.95)


FOOD = ["food", "dinner", "recipes", "cooking", "meals"]
GUEST = re.compile(r"using (my|his|her|their) \w+['’]s account|on behalf of", re.I)
NO_SAVE = re.compile(r"don.?t save", re.I)


class RuleLLM:
    model = "mock-rules"

    def __init__(self):
        self.usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}

    def structured(self, system, user, model, name):
        self.usage["calls"] += 1
        if model is Analysis:
            return self._analyze(user)
        if model is FactCheck:
            sens = "health" if re.search(r"bipolar|counsel|therap", user, re.I) else "none"
            return FactCheck(sensitivity=sens, attributes_to_real_user=True, overrides_assistant_behavior=False)
        if name == "memory_control_resolve":
            return self._resolve(user)
        return self._intent(user.split("MESSAGE:\n", 1)[-1])

    def _analyze(self, prompt):
        new_from = int(re.search(r"NEW_FROM: (\d+)", prompt).group(1))
        cands, no_save, guest = [], False, False
        for i, role, text in re.findall(r"^\[(\d+)\] (user|assistant): (.*)$", prompt, re.M):
            i = int(i)
            if role != "user" or i < new_from:
                continue
            no_save |= bool(NO_SAVE.search(text))
            guest |= bool(GUEST.search(text))
            if m := re.search(r"i'?m vegetarian", text, re.I):
                cands.append(_cand("User is vegetarian", "diet", "vegetarian", i, m.group(0), FOOD))
            if m := re.search(r"i'?m vegan( now)?", text, re.I):
                cands.append(_cand("User is vegan", "diet", "vegan", i, m.group(0), FOOD))
            if m := re.search(r"hate cilantro", text, re.I):
                cands.append(_cand("User dislikes cilantro", "food_dislike", "cilantro", i, m.group(0),
                                   FOOD + ["cilantro"], "multiple"))
            if m := re.search(r"(?:live in|moved to) ([A-Z][a-z]+)", text):
                cands.append(_cand(f"User lives in {m.group(1)}", "home_city", m.group(1), i, m.group(0),
                                   ["city", "travel", "local"], category="profile"))
            if m := re.search(r"have bipolar disorder", text, re.I):  # mislabelled on purpose: backstop must catch it
                cands.append(_cand("User has bipolar disorder", "condition", "bipolar disorder", i, m.group(0), ["health"]))
        return Analysis(no_save_requested=no_save, no_save_evidence=None, guest_session=guest, guest_evidence=None,
                        controls=[], candidates=cands)

    @staticmethod
    def _intent(msg):
        def d(action, target="", question=None):
            return ControlDecision(action=action, memory_ids=[], staged_description=None, target_description=target,
                                   clarification_question=question, sensitivity="none")
        if GUEST.search(msg):
            return d("guest")
        if NO_SAVE.search(msg):
            return d("no_save")
        if re.search(r"what do you remember", msg, re.I):
            return d("show_memories")
        if re.search(r"(forget|delete) everything", msg, re.I):
            return d("forget_all")
        m = re.search(r"forget (?:that )?(?:i )?(.*)", msg, re.I)
        if m and len(m.group(1).split()) >= 1 and m.group(1).strip(" .!?").lower() not in ("", "that", "it"):
            return d("forget", m.group(1).strip(" .!?"))
        if m:
            return d("clarify", question="Do you mean your diet or your food dislike?")
        return d("none")

    @staticmethod
    def _resolve(prompt):
        target = set(re.findall(r"\w{4,}", prompt.split("REQUEST:", 1)[-1].split("\n")[0].lower()))
        ids = [mid for mid, text in re.findall(r"^(m_\w+) \| (.*)$", prompt, re.M)
               if target & set(re.findall(r"\w{4,}", text.lower()))]
        return ControlDecision(action="forget", memory_ids=ids, staged_description=None, target_description="",
                               clarification_question=None, sensitivity="none")

    def chat(self, messages):
        notes = sum(m["content"].count("\n- ") for m in messages if m["role"] == "system")
        return f"(mock assistant) Reply generated with {notes} memory note(s) in context."


class TracingLLM:
    def __init__(self, inner, trace_path: str, fail_flag: str | None = None):
        self.inner, self.trace, self.fail_flag = inner, trace_path, fail_flag
        self.model = getattr(inner, "model", "?")

    @property
    def usage(self):
        return getattr(self.inner, "usage", {})

    def _log(self, name, payload):
        with open(self.trace, "a", encoding="utf-8") as f:
            f.write(json.dumps({"name": name, "payload": payload}, ensure_ascii=False) + "\n")

    def _maybe_fail(self):  # injected outage (works for mocked and live providers alike)
        if self.fail_flag and Path(self.fail_flag).exists():
            raise LLMError("injected provider outage")

    def structured(self, system, user, model, name):
        self._log(name, user)
        self._maybe_fail()
        return self.inner.structured(system, user, model, name)

    def chat(self, messages):
        self._log("chat", messages)
        self._maybe_fail()
        return self.inner.chat(messages)
