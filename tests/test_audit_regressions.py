"""Regression tests for the independent audit findings (A-F). Each test failed on the pre-audit code."""
import pytest
from fastapi.testclient import TestClient

from cortexmem.api import create_app
from cortexmem.embeddings import Embedder
from cortexmem.llm import LLMError
from cortexmem.service import MemoryService
from cortexmem.store import Store
from conftest import FakeLLM, analysis, cand, conv, ctl, decision, fact_check, provider_saw

APPLES = dict(quote="I like apples", topics=["apples", "fruit", "food"])


def texts(svc, user="u1"):
    return sorted(m["text"] for m in svc.list_memories(user))


def open_chat(svc, *msgs, aid="u1", private=False):
    cid = svc.create_chat(aid, private=private)["id"]
    for m in msgs:
        svc.send_message(cid, m)
    return cid


# ---------------------------------------------------------------- A. resurrection
def test_A_forget_all_blocks_pending_unlearned_chat(svc, llm):
    cid = open_chat(svc, "I like apples")
    svc.forget_all("u1")
    llm.analyses.append(analysis([cand("User likes apples", "food_like", "apples", idx=0, **APPLES)]))
    svc.end_chat(cid)
    assert texts(svc) == []


def test_A_new_information_after_forget_all_is_learnable(svc, llm):
    cid = open_chat(svc, "I like apples")
    svc.forget_all("u1")
    seen_before = len(llm.calls)
    svc.send_message(cid, "I like pears")
    llm.analyses.append(analysis([
        cand("User likes apples", "food_like", "apples", idx=0, **APPLES),
        cand("User likes pears", "food_like", "pears", idx=2, quote="I like pears", topics=["pears"])]))
    svc.end_chat(cid)
    assert texts(svc) == ["User likes pears"]
    after = [p if isinstance(p, str) else " ".join(m["content"] for m in p) for _, p in llm.calls[seen_before:]]
    assert not any("I like apples" in p for p in after)  # pre-forget messages are not even sent as context


def test_A_chat_forget_all_with_pending_messages(svc, llm):
    cid = open_chat(svc, "I like apples")
    llm.controls.append(decision("forget_all"))
    svc.send_message(cid, "forget everything about me")
    svc.send_message(cid, "yes, forget everything")
    llm.analyses.append(analysis([cand("User likes apples", "food_like", "apples", idx=0, **APPLES)]))
    svc.end_chat(cid)
    assert texts(svc) == []


def test_A_direct_delete_blocks_restatement_in_pending_chat_only(svc, llm):
    llm.analyses.append(analysis([cand("User likes apples", "food_like", "apples", **APPLES, cardinality="multiple")]))
    svc.ingest_conversation(conv("old", "u1", "I like apples"))
    mid = svc.list_memories("u1")[0]["id"]
    cid = open_chat(svc, "I like apples", "and I play chess")
    assert svc.delete_memory("u1", mid)
    llm.analyses.append(analysis([
        cand("User likes apples", "food_like", "apples", idx=0, **APPLES),
        cand("User plays chess", "hobby", "chess", idx=2, quote="I play chess", topics=["chess"])]))
    svc.end_chat(cid)
    assert texts(svc) == ["User plays chess"]  # unrelated fact from the same chat survives


def test_A_reopened_chat_does_not_relearn_deleted_fact(svc, llm):
    cid = open_chat(svc, "I like apples")
    llm.analyses.append(analysis([cand("User likes apples", "food_like", "apples", idx=0, **APPLES)]))
    svc.end_chat(cid)
    svc.delete_memory("u1", svc.list_memories("u1")[0]["id"])
    svc.send_message(cid, "also I like bananas")
    llm.analyses.append(analysis([
        cand("User likes apples", "food_like", "apples", idx=0, **APPLES),
        cand("User likes bananas", "food_like", "bananas", idx=2, quote="I like bananas", topics=["bananas"])]))
    svc.end_chat(cid)
    assert texts(svc) == ["User likes bananas"]


def test_A_delayed_historical_ingestion_after_forget_all_survives_restart(tmp_path):
    db = str(tmp_path / "m.db")
    llm = FakeLLM()
    s1 = MemoryService(Store(db), llm, Embedder("lexical", ""))
    s1.store.ensure_account("u1")
    s1.forget_all("u1")
    s1.store.conn.close()
    s2 = MemoryService(Store(db), llm, Embedder("lexical", ""))  # restart
    llm.analyses += [analysis([cand("User likes apples", "food_like", "apples", **APPLES)]),
                     analysis([cand("User likes pears", "food_like", "pears", quote="I like pears")])]
    s2.ingest_conversation(conv("before", "u1", "I like apples", started_at="2020-01-01T00:00:00+00:00"))
    s2.ingest_conversation(conv("after", "u1", "I like pears", started_at="2999-01-01T00:00:00+00:00"))
    assert texts(s2) == ["User likes pears"]


def test_A_inflight_delete_retries_and_keeps_unrelated(svc, llm):
    llm.analyses.append(analysis([cand("User likes apples", "food_like", "apples", **APPLES, cardinality="multiple")]))
    svc.ingest_conversation(conv("c1", "u1", "I like apples"))
    mid = svc.list_memories("u1")[0]["id"]
    batch = analysis([cand("User likes apples", "food_like", "apples", **APPLES),
                      cand("User plays chess", "hobby", "chess", idx=2, quote="I play chess", topics=["chess"])])

    def racing(_prompt):
        svc.delete_memory("u1", mid)  # lands while extraction is in flight
        return batch
    llm.analyses += [racing, batch]
    svc.ingest_conversation(conv("c2", "u1", "I like apples", "I play chess", started_at="2026-01-01T00:00:00+00:00"))
    assert texts(svc) == ["User plays chess"]


# ---------------------------------------------------------------- B. scoped identity
def test_B_scoped_preferences_do_not_overwrite_each_other(svc, llm):
    llm.analyses += [analysis([cand("User uses miles for running", "distance_unit", "miles", quote="miles", scope="running")]),
                     analysis([cand("User uses kilometres for driving", "distance_unit", "km", quote="kilometres",
                                    scope="driving")])]
    svc.ingest_conversation(conv("c1", "u1", "miles for running"))
    svc.ingest_conversation(conv("c2", "u1", "kilometres for driving"))
    assert texts(svc) == ["User uses kilometres for driving", "User uses miles for running"]


def test_B_explicit_target_in_other_scope_is_rejected(svc, llm):
    llm.analyses.append(analysis([cand("User uses miles for running", "distance_unit", "miles", quote="miles", scope="running")]))
    svc.ingest_conversation(conv("c1", "u1", "miles for running"))
    mid = svc.list_memories("u1")[0]["id"]
    llm.analyses.append(analysis([cand("User uses km for driving", "distance_unit", "km", quote="km", scope="driving",
                                       operation="UPDATE", target_memory_id=mid)]))
    svc.ingest_conversation(conv("c2", "u1", "km for driving"))
    assert len(texts(svc)) == 2


def test_B_no_semantic_dedup_across_attributes(svc, llm):
    llm.analyses += [analysis([cand("User likes Lisbon", "favourite_city", "Lisbon", quote="Lisbon")]),
                     analysis([cand("User likes Lisbon", "travel_destination", "Lisbon trip", quote="Lisbon",
                                    cardinality="multiple")])]
    svc.ingest_conversation(conv("c1", "u1", "I love Lisbon"))
    svc.ingest_conversation(conv("c2", "u1", "Lisbon trip next"))
    assert len(svc.list_memories("u1")) == 2


def test_B_negation_only_hits_same_scope(svc, llm):
    llm.analyses += [analysis([cand("User uses miles for running", "distance_unit", "miles", quote="miles", scope="running")]),
                     analysis([cand("User uses km for driving", "distance_unit", "km", quote="km", scope="driving")]),
                     analysis([cand("User no longer uses km for driving", "distance_unit", "km", quote="no km",
                                    scope="driving", operation="DELETE")])]
    svc.ingest_conversation(conv("c1", "u1", "miles"))
    svc.ingest_conversation(conv("c2", "u1", "km"))
    svc.ingest_conversation(conv("c3", "u1", "no km"))
    assert texts(svc) == ["User uses miles for running"]


# ---------------------------------------------------------------- C. privacy consistency
def seed_pref(svc, llm, text="User prefers metric units", value="metric"):
    llm.analyses.append(analysis([cand(text, "units", value, quote=value)]))
    svc.ingest_conversation(conv(f"seed{len(llm.calls)}", "u1", value))
    return svc.list_memories("u1")[-1]["id"]


def test_C_edit_rejects_keyword_free_sensitive_fact_via_classifier(svc, llm):
    mid = seed_pref(svc, llm)
    llm.checks.append(fact_check("health"))
    with pytest.raises(ValueError):
        svc.edit_memory("u1", mid, text="User attends counselling every week", value="counselling")
    assert texts(svc) == ["User prefers metric units"]


def test_C_edit_keyword_backstop_catches_bipolar(svc, llm):
    mid = seed_pref(svc, llm)
    with pytest.raises(ValueError):
        svc.edit_memory("u1", mid, text="User has bipolar condition", value="bipolar")


def test_C_edit_fails_closed_when_classifier_unavailable(svc, llm):
    mid = seed_pref(svc, llm)
    llm.checks.append(LLMError("timeout"))
    with pytest.raises(Exception) as e:
        svc.edit_memory("u1", mid, text="User prefers imperial units", value="imperial")
    assert "verify" in str(e.value)
    assert texts(svc) == ["User prefers metric units"]


def test_C_edit_text_value_must_agree(svc, llm):
    mid = seed_pref(svc, llm)
    with pytest.raises(ValueError):
        svc.edit_memory("u1", mid, text="User prefers imperial units", value="metric")


def test_C_edit_respects_do_not_remember_rule(svc, llm):
    mid = seed_pref(svc, llm)
    llm.analyses.append(analysis(controls=[ctl("do_not_remember", target="workplace name", quote="never remember my workplace")]))
    svc.ingest_conversation(conv("rule", "u1", "never remember my workplace name"))
    with pytest.raises(ValueError):
        svc.edit_memory("u1", mid, text="User's workplace name is Acme", value="Acme")


def test_C_fictional_label_not_trusted_without_fiction_context(svc, llm):
    msgs = "My friend Lucia has diabetes"
    llm.analyses.append(analysis([cand("Lucia has diabetes", "condition", "diabetes", quote="Lucia has diabetes",
                                       subject_type="fictional", subject_id="lucia", fictional=True, sensitivity="health")]))
    svc.ingest_conversation(conv("c1", "u4", msgs))
    assert texts(svc, "u4") == []


def test_C_fictional_label_cannot_carry_user_fact(svc, llm):
    llm.analyses.append(analysis([cand("User has bipolar disorder", "condition", "bipolar", quote="my novel",
                                       subject_type="fictional", subject_id="lucia", fictional=True, sensitivity="health")]))
    svc.ingest_conversation(conv("c1", "u4", "in my novel, I have bipolar disorder"))
    assert texts(svc, "u4") == []


# ---------------------------------------------------------------- D. private / guest isolation (provider inputs)
def seed_secretish(svc, llm):
    llm.analyses.append(analysis([cand("User lives in Pune", "home_city", "Pune", quote="Pune", topics=["city"])]))
    svc.ingest_conversation(conv("seed", "u1", "I moved to Pune"))


def test_D_private_show_memories_sends_no_memory_to_provider(svc, llm):
    seed_secretish(svc, llm)
    cid = open_chat(svc, private=True)
    llm.controls.append(decision("show_memories"))
    r = svc.send_message(cid, "what do you remember about me?")
    assert "Pune" not in r["reply"] and not provider_saw(llm, "User lives in Pune")


def test_D_private_forget_resolves_locally(svc, llm):
    seed_secretish(svc, llm)
    cid = open_chat(svc, private=True)
    llm.controls.append(decision("forget", target="home city Pune"))
    svc.send_message(cid, "forget where I live, Pune")
    assert texts(svc) == []
    assert not any(n == "memory_control_resolve" for n, _ in llm.calls)  # no memory-bearing call
    assert not provider_saw(llm, "User lives in Pune")


def test_D_guest_first_message_never_sends_owner_memories(svc, llm):
    seed_secretish(svc, llm)
    cid = open_chat(svc)
    llm.controls.append(decision("guest"))
    r = svc.send_message(cid, "Hi, this is Sam using my roommate's account. What do you remember about him?")
    assert r["chat"]["guest"] and not provider_saw(llm, "User lives in Pune")
    llm.controls.append(decision("forget_all"))
    r = svc.send_message(cid, "forget everything about him")
    assert r["action"] == "blocked" and texts(svc) == ["User lives in Pune"]


# ---------------------------------------------------------------- E. deletion propagation
def test_E_confirmation_note_does_not_repeat_deleted_text(svc, llm):
    seed_secretish(svc, llm)
    cid = open_chat(svc)
    mid = svc.list_memories("u1")[0]["id"]
    llm.controls += [decision("forget", target="where I live"), decision("forget", [mid])]
    r = svc.send_message(cid, "forget where I live")
    assert r["action"] == "forget" and "Pune" not in (r["action_note"] or "")
    chat_prompt = [p for n, p in llm.calls if n == "chat"][-1]
    assert not any("User lives in Pune" in m["content"] for m in chat_prompt)


def test_E_forget_all_resets_model_context_of_open_chat(svc, llm):
    cid = open_chat(svc, "I like apples")
    svc.forget_all("u1")
    svc.send_message(cid, "what fruit do I like?")
    chat_prompt = [p for n, p in llm.calls if n == "chat"][-1]
    assert not any("I like apples" in m["content"] for m in chat_prompt)


# ---------------------------------------------------------------- F. session controls and chronology
def test_F_late_no_save_purges_memories_learned_from_this_chat(svc, llm):
    cid = open_chat(svc, "I like apples")
    llm.analyses.append(analysis([cand("User likes apples", "food_like", "apples", idx=0, **APPLES)]))
    svc.end_chat(cid)
    assert texts(svc) == ["User likes apples"]
    llm.controls.append(decision("no_save"))
    svc.send_message(cid, "actually please don't save anything from this chat")
    assert texts(svc) == []


def test_F_no_save_in_later_batch_discards_whole_conversation(svc, llm):
    msgs = [f"message {i}" for i in range(25)]  # 50 messages -> 2 batches
    llm.analyses += [analysis([cand("User likes apples", "food_like", "apples", idx=0, quote="message 0")]),
                     analysis(no_save=True)]
    svc.ingest_conversation(conv("long", "u1", *msgs))
    assert texts(svc) == []


def test_F_control_with_fabricated_evidence_ignored(svc, llm):
    seed_secretish(svc, llm)
    mid = svc.list_memories("u1")[0]["id"]
    llm.analyses.append(analysis(controls=[ctl("forget", [mid], target="city", quote="please forget my city")]))
    svc.ingest_conversation(conv("c2", "u1", "what a lovely day"))
    assert texts(svc) == ["User lives in Pune"]


def test_F_control_from_context_message_not_reapplied(svc, llm):
    seed_secretish(svc, llm)
    first = conv("c2", "u1", "please forget my city")
    llm.analyses.append(analysis())  # the extractor missed the request the first time
    svc.ingest_conversation(first)  # watermark now covers message 0
    more = conv("c2", "u1", "please forget my city", "nice weather today")
    llm.analyses.append(analysis(controls=[ctl("forget", [svc.list_memories("u1")[0]["id"]], target="city", idx=0,
                                               quote="please forget my city")]))
    svc.ingest_conversation(more)  # idx 0 is context now: a control there must not fire again
    assert texts(svc) == ["User lives in Pune"]


def test_F_forget_all_confirmation_is_strict(svc, llm):
    seed_secretish(svc, llm)
    cid = open_chat(svc)
    llm.controls.append(decision("forget_all"))
    svc.send_message(cid, "forget everything")
    r = svc.send_message(cid, "yes but keep my city")
    assert r["action"] != "forget_all" and texts(svc) == ["User lives in Pune"]


def test_F_scoped_and_expired_preferences(svc, llm):
    llm.analyses.append(analysis([
        cand("User wants Instagram captions as bullet points", "response_format", "bullets", quote="bullets",
             category="response_preference", scope="instagram", topics=["instagram", "captions"]),
        cand("User prefers short answers", "response_length", "short", quote="short", category="response_preference"),
        cand("User wants Spanish replies until 2020-01-01", "response_language", "Spanish", quote="Spanish",
             category="response_preference", valid_until="2020-01-01")]))
    svc.ingest_conversation(conv("c1", "u6", "bullets short Spanish"))
    unrelated = [m["text"] for m in svc.recall("u6", "how do magnets work")["preferences"]]
    related = [m["text"] for m in svc.recall("u6", "write an instagram caption for croissants")["preferences"]]
    assert unrelated == ["User prefers short answers"]
    assert "User wants Instagram captions as bullet points" in related


def test_F_chat_ownership_and_duplicate_submission(svc, llm):
    client = TestClient(create_app(svc))
    cid = client.post("/accounts/u1/chats", json={}).json()["id"]
    assert client.post(f"/accounts/u2/chats/{cid}/messages", json={"content": "hi"}).status_code == 404
    assert client.delete(f"/accounts/u2/chats/{cid}").status_code == 404
    body = {"content": "hello there", "client_msg_id": "abc"}
    client.post(f"/accounts/u1/chats/{cid}/messages", json=body)
    client.post(f"/accounts/u1/chats/{cid}/messages", json=body)  # double submit / rerun
    assert client.get(f"/accounts/u1/chats/{cid}").json()["message_count"] == 2
