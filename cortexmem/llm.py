"""Groq provider: strict JSON-schema structured outputs validated by Pydantic, bounded retries, usage tracking.

Any object with the same two methods (`structured`, `chat`) can replace it (tests use a fake).
"""
import copy
import json
import logging
import threading

from pydantic import BaseModel, ValidationError

from . import config

log = logging.getLogger("cortexmem")


class LLMError(Exception):
    """Provider failed or returned unusable output. Callers treat it as retryable."""


class InvalidOutput(Exception):
    """Output did not match the schema (retried internally)."""


def strict_schema(model: type[BaseModel]) -> dict:
    """Pydantic schema -> OpenAI/Groq strict schema (refs inlined, all keys required, no extras)."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def fix(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return fix(copy.deepcopy(defs[node["$ref"].split("/")[-1]]))
            node = {k: fix(v) for k, v in node.items() if k not in ("title", "default", "description")}
            alts = node.get("anyOf")
            if alts and len(alts) == 2 and {"type": "null"} in alts:  # strict mode wants type: [X, "null"]
                other = next(x for x in alts if x != {"type": "null"})
                node = {**{k: v for k, v in node.items() if k != "anyOf"}, **other, "type": [other["type"], "null"]}
            if node.get("type") == "object":
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}))
            return node
        if isinstance(node, list):
            return [fix(x) for x in node]
        return node

    return fix(raw)


class GroqLLM:
    def __init__(self, model: str = config.LLM_MODEL, timeout: float = config.LLM_TIMEOUT_S):
        from groq import Groq
        # SDK retries 429/5xx/timeouts with backoff (max_retries); we add one retry for invalid output.
        self.client = Groq(timeout=timeout, max_retries=4)
        self.model = model
        self._lock = threading.Lock()
        self.usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}

    def _track(self, usage):
        if usage:
            with self._lock:
                self.usage["calls"] += 1
                self.usage["prompt_tokens"] += usage.prompt_tokens or 0
                self.usage["completion_tokens"] += usage.completion_tokens or 0

    def _create(self, temperature: float = 0, **kw):
        try:
            r = self.client.chat.completions.create(model=self.model, temperature=temperature,
                                                    reasoning_effort="low", **kw)
        except Exception as e:  # groq.APIError, timeouts, connection errors
            if "json_validate_failed" in str(e):
                raise InvalidOutput() from e
            raise LLMError(f"provider error: {type(e).__name__}") from e
        self._track(r.usage)
        return r.choices[0].message.content or ""

    def structured(self, system: str, user: str, model: type[BaseModel], name: str) -> BaseModel:
        # Deviation (README): Groq's strict json_schema mode for gpt-oss-20b rejected ~50% of generations for
        # this nested schema (json_validate_failed). JSON mode + schema in the prompt + Pydantic validation +
        # retries proved more reliable. Validation is still strict on our side.
        schema = json.dumps(strict_schema(model), separators=(",", ":"))
        msgs = [{"role": "system", "content": f"{system}\n\nJSON SCHEMA of the object:\n{schema}"},
                {"role": "user", "content": user}]
        for attempt in range(3):
            try:
                return model.model_validate_json(self._create(temperature=0.3 * attempt, messages=msgs,
                                                              response_format={"type": "json_object"}))
            except (InvalidOutput, ValidationError):
                log.warning("invalid structured output for %s (attempt %d)", name, attempt + 1)
        raise LLMError("invalid structured output")

    def chat(self, messages: list[dict]) -> str:
        return self._create(messages=messages)
