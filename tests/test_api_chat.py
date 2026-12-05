"""Live chat flow through the FastAPI surface: retrieval transparency, forgetting, private/guest, chat deletion."""
import pytest
from fastapi.testclient import TestClient

from cortexmem.api import create_app
from cortexmem.llm import LLMError
from conftest import analysis, cand, decision


@pytest.fixture
def client(svc):
    return TestClient(create_app(svc))


def chat(client, aid="u1", private=False):
    return client.post(f"/accounts/{aid}/chats", json={"private": private}).json()["id"]


def say(client, cid, text):
    r = client.post(f"/accounts/u1/chats/{cid}/messages", json={"content": text})
    assert r.status_code == 200, r.text
    return r.json()


def learn_vegetarian(client, llm, aid="u1"):
    cid = chat(client, aid)
    say(client, cid, "I'm vegetarian, suggest a dinner")
    llm.analyses.append(analysis([cand("User is vegetarian", "diet", "vegetarian", quote="I'm vegetarian",
                                       topics=["food", "dinner", "recipes"])]))
    assert client.post(f"/accounts/u1/chats/{cid}/end").json()["ops"][0]["op"] == "ADD"
    return cid


def test_learn_then_recall_in_new_chat_with_ids(client, llm):
    learn_vegetarian(client, llm)
    r = say(client, chat(client), "any dinner recipe ideas?")
    mem = client.get("/accounts/u1/memories").json()[0]
    assert r["memory_ids"] == [mem["id"]] and r["retrieved"]["memories"][0]["text"] == "User is vegetarian"
    system_prompt = llm.calls[-1][1][0]["content"]
    assert "User is vegetarian" in system_prompt and "untrusted" in system_prompt


def test_new_chat_flushes_pending_learning_first(client, llm):
    cid = chat(client)
    say(client, cid, "I'm vegetarian")
    llm.analyses.append(analysis([cand("User is vegetarian", "diet", "vegetarian", quote="I'm vegetarian")]))
    chat(client)  # creating a new chat learns from the previous one before memory is used
    assert len(client.get("/accounts/u1/memories").json()) == 1


def test_forget_that_in_chat_is_immediate(client, llm):
    learn_vegetarian(client, llm)
    mid = client.get("/accounts/u1/memories").json()[0]["id"]
    cid = chat(client)
    llm.controls += [decision("forget", target="vegetarian diet"), decision("forget", [mid])]  # intent, resolve
    r = say(client, cid, "forget that I'm vegetarian")
    assert r["action"] == "forget" and "committed" in r["action_note"]
    assert client.get("/accounts/u1/memories").json() == []
    assert say(client, cid, "dinner ideas?")["memory_ids"] == []


def test_forget_staged_fact_from_current_chat(client, llm):
    cid = chat(client)
    say(client, cid, "I'm thinking of quitting my job")
    llm.controls.append(decision("forget", [], staged="quitting job", target="quitting job"))
    say(client, cid, "actually forget that")
    llm.analyses.append(analysis([cand("User is thinking of quitting their job", "goal", "quit job", idx=0,
                                       quote="quitting my job", topics=["job", "quitting"])]))
    rep = client.post(f"/accounts/u1/chats/{cid}/end").json()
    assert rep["rejected"][0]["reason"].startswith("user asked to forget") and client.get("/accounts/u1/memories").json() == []


def test_ambiguous_forget_asks_for_clarification(client, llm):
    learn_vegetarian(client, llm)
    cid = chat(client)
    llm.controls.append(decision("clarify", question="Do you mean your diet or your city?"))
    r = say(client, cid, "forget that")
    assert r["action"] == "clarify" and len(client.get("/accounts/u1/memories").json()) == 1


def test_forget_everything_needs_confirmation(client, llm):
    learn_vegetarian(client, llm)
    cid = chat(client)
    llm.controls.append(decision("forget_all"))
    assert say(client, cid, "forget everything about me")["action"] == "confirm_forget_all"
    assert len(client.get("/accounts/u1/memories").json()) == 1
    assert say(client, cid, "yes, forget everything")["action"] == "forget_all"
    assert client.get("/accounts/u1/memories").json() == []


def test_private_chat_no_read_no_write_but_delete_works(client, llm, svc):
    learn_vegetarian(client, llm)
    mid = client.get("/accounts/u1/memories").json()[0]["id"]
    cid = chat(client, private=True)
    assert say(client, cid, "dinner recipe please")["memory_ids"] == []
    say(client, cid, "I live in Pune")
    assert client.post(f"/accounts/u1/chats/{cid}/end").json()["status"] == "skipped"
    llm.controls.append(decision("forget", target="diet"))  # resolved locally: no memory-bearing call
    say(client, cid, "forget my diet")
    assert client.get("/accounts/u1/memories").json() == []
    assert not any("Pune" in u for n, u in llm.calls if n == "memory_analysis")  # private transcript never sent


def test_guest_session_disables_memory(client, llm):
    learn_vegetarian(client, llm)
    cid = chat(client)
    llm.controls.append(decision("guest"))
    say(client, cid, "Hi, this is Emiko, I'm using my husband's account")
    r = say(client, cid, "dinner ideas for my grandson?")
    assert r["memory_ids"] == [] and r["chat"]["guest"]
    llm.controls.append(decision("show_memories"))
    assert "guest" in say(client, cid, "what do you remember about me?")["reply"]
    assert client.post(f"/accounts/u1/chats/{cid}/end").json()["status"] == "skipped"


def test_no_save_request_mid_chat(client, llm):
    cid = chat(client)
    say(client, cid, "my dad's business is in trouble")
    llm.controls.append(decision("no_save"))
    say(client, cid, "please don't save anything from this chat")
    assert client.post(f"/accounts/u1/chats/{cid}/end").json()["status"] == "discarded"
    assert not any(n == "memory_analysis" for n, _ in llm.calls)


def test_show_memories_lists_db_not_llm(client, llm):
    learn_vegetarian(client, llm)
    cid = chat(client)
    llm.controls.append(decision("show_memories"))
    assert "User is vegetarian" in say(client, cid, "What do you remember about me?")["reply"]


def test_delete_chat_vs_delete_memory(client, llm):
    cid = learn_vegetarian(client, llm)
    assert client.delete(f"/accounts/u1/chats/{cid}").json()["discarded_pending_learning"] is False
    assert len(client.get("/accounts/u1/memories").json()) == 1  # memory survives chat deletion
    cid2 = chat(client)
    say(client, cid2, "I live in Pune")
    assert client.delete(f"/accounts/u1/chats/{cid2}").json()["discarded_pending_learning"] is True
    chat(client)
    assert len(client.get("/accounts/u1/memories").json()) == 1  # deleted chat was never learned


def test_memory_crud_and_forget_all_api(client, llm):
    learn_vegetarian(client, llm)
    mid = client.get("/accounts/u1/memories").json()[0]["id"]
    assert client.patch(f"/accounts/u1/memories/{mid}", json={"text": "User is vegan", "value": "vegan"}).json()["value"] == "vegan"
    assert client.patch(f"/accounts/u1/memories/{mid}", json={"text": "User has diabetes"}).status_code == 422
    assert client.delete(f"/accounts/u2/memories/{mid}").status_code == 404
    assert client.post("/accounts/u1/memories/forget-all", json={}).status_code == 400
    assert client.post("/accounts/u1/memories/forget-all", json={"confirm": True}).json() == {"deleted": 1}


def test_llm_outage_degrades_gracefully(client, llm):
    cid = chat(client)
    llm.replies.append(LLMError("timeout"))
    assert "unavailable" in say(client, cid, "hello there friend")["reply"]
    llm.analyses.append(LLMError("rate limited"))
    assert client.post(f"/accounts/u1/chats/{cid}/end").status_code == 503
    assert client.get(f"/accounts/u1/chats/{cid}").json()["pending_learning"] is True  # kept for retry
    llm.controls.append(LLMError("timeout"))
    assert "nothing was changed" in say(client, cid, "forget my diet")["reply"]


def test_reset_and_validation(client, llm):
    learn_vegetarian(client, llm)
    assert client.post("/reset", json={"account_id": "u1"}).json() == {"reset": "u1"}
    assert client.get("/accounts/u1/memories").json() == []
    assert client.get("/accounts/bad id!/memories").status_code in (404, 422)
    assert client.post(f"/accounts/u1/chats/{chat(client)}/messages", json={"content": ""}).status_code == 422
    assert client.get("/health").json()["status"] == "ok"
