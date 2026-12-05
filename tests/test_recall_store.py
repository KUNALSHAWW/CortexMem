from datetime import datetime, timezone

import pytest

from cortexmem.embeddings import Embedder
from cortexmem.service import MemoryService
from cortexmem.store import Store
from conftest import FakeLLM, analysis, cand, conv


def seed(svc, llm, user, *cands, cid=None, started_at="2026-10-01T10:00:00+00:00"):
    llm.analyses.append(analysis(list(cands)))
    quotes = " ".join(c.evidence_quote for c in cands)
    svc.ingest_conversation(conv(cid or f"{user}-{len(llm.calls)}", user, quotes, started_at=started_at))


def test_account_isolation_before_ranking(svc, llm):
    seed(svc, llm, "u1", cand("User is vegetarian", "diet", "vegetarian", topics=["food", "recipes", "dinner"]))
    seed(svc, llm, "u2", cand("User prefers miles for running", "distance_unit", "miles", topics=["running"]))
    r = svc.recall("u2", "suggest a vegetarian dinner recipe")
    assert all(m["subject_id"] == "user" for m in r["memories"])
    assert "vegetarian" not in str(r)
    assert svc.delete_memory("u2", svc.list_memories("u1")[0]["id"]) is False  # cross-account delete refused
    assert len(svc.list_memories("u1")) == 1


def test_relevant_vs_irrelevant(svc, llm):
    seed(svc, llm, "u1", cand("User is vegetarian", "diet", "vegetarian", topics=["food", "recipes", "dinner", "cooking"]),
         cand("User's sister Kavya is getting married", "relationship_to_user", "sister", quote="Kavya",
              subject_type="person", subject_id="kavya", topics=["wedding", "family"]))
    assert [m["text"] for m in svc.recall("u1", "quick dinner recipe ideas?")["memories"]] == ["User is vegetarian"]
    assert svc.recall("u1", "what is the capital of France")["memories"] == []


def test_preferences_always_and_expired_events_excluded(svc, llm):
    seed(svc, llm, "u3",
         cand("User prefers simple explanations", "explanation_level", "simple", category="response_preference"),
         cand("User has a DBMS exam on 2026-10-10", "event", "DBMS exam", quote="DBMS", category="event",
              cardinality="multiple", valid_until="2026-10-10", topics=["dbms", "exam"]))
    before = svc.recall("u3", "DBMS exam tips", now=datetime(2026, 10, 9, tzinfo=timezone.utc))
    after = svc.recall("u3", "DBMS exam tips", now=datetime(2026, 10, 12, tzinfo=timezone.utc))
    assert len(before["memories"]) == 1 and after["memories"] == []
    assert len(after["preferences"]) == 1 and after["memory_ids"] == [after["preferences"][0]["id"]]


def test_restart_persistence(tmp_path):
    db = str(tmp_path / "m.db")
    llm = FakeLLM()
    s1 = MemoryService(Store(db), llm, Embedder("lexical", ""))
    seed(s1, llm, "u1", cand("User is vegetarian", "diet", "vegetarian"), cid="c1")
    s1.store.conn.close()
    s2 = MemoryService(Store(db), FakeLLM(), Embedder("lexical", ""))
    assert [m["text"] for m in s2.list_memories("u1")] == ["User is vegetarian"]
    assert s2.ingest_conversation(conv("c1", "u1", "vegetarian"))["status"] == "already_processed"


def test_transaction_rolls_back_on_failure(svc, llm):
    seed(svc, llm, "u1", cand("User is vegetarian", "diet", "vegetarian"))
    mid = svc.list_memories("u1")[0]["id"]
    with pytest.raises(RuntimeError):
        with svc.store.tx() as c:
            Store.delete_memories(c, "u1", [mid])
            raise RuntimeError("crash mid-transaction")
    assert len(svc.list_memories("u1")) == 1


def test_secure_delete_enabled(svc):
    assert svc.store.conn.execute("PRAGMA secure_delete").fetchone()[0] == 1


def test_edit_memory_policy_and_isolation(svc, llm):
    seed(svc, llm, "u1", cand("User prefers miles", "distance_unit", "miles"))
    mid = svc.list_memories("u1")[0]["id"]
    m = svc.edit_memory("u1", mid, text="User prefers kilometres", value="km")
    assert m["value"] == "km" and m["version"] == 2
    with pytest.raises(ValueError):
        svc.edit_memory("u1", mid, text="User takes metformin daily")
    with pytest.raises(KeyError):
        svc.edit_memory("u2", mid, text="hijack")
