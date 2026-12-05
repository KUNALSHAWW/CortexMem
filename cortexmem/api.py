"""FastAPI surface over MemoryService. Run: uvicorn cortexmem.api:app --host 127.0.0.1 --port 8000

Demo-only auth: the account id in the path stands in for an authenticated principal. Production must derive
it from a verified session/token and never trust a client-supplied account id.
"""
import logging
import re

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import config
from .llm import LLMError
from .policy import PolicyUnavailable
from .service import MemoryService, build_service

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
ACCOUNT_RX = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")


class AccountIn(BaseModel):
    id: str
    display_name: str | None = None


class ChatIn(BaseModel):
    private: bool = False


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    client_msg_id: str | None = Field(default=None, max_length=64)  # idempotency key for retries/reruns


class EditIn(BaseModel):
    text: str | None = Field(default=None, max_length=300)
    value: str | None = Field(default=None, max_length=300)


class ConfirmIn(BaseModel):
    confirm: bool = False


class Msg(BaseModel):
    role: str
    content: str


class ConversationIn(BaseModel):
    conversation_id: str
    user_id: str
    started_at: str | None = None
    messages: list[Msg] = []


class ResetIn(BaseModel):
    account_id: str | None = None


def create_app(svc: MemoryService | None = None) -> FastAPI:
    app = FastAPI(title="CortexMem", version="1.0")
    state = {"svc": svc}

    def S() -> MemoryService:
        if state["svc"] is None:
            state["svc"] = build_service()
        return state["svc"]

    def acct(aid: str) -> str:
        if not ACCOUNT_RX.match(aid):
            raise HTTPException(422, "invalid account id")
        return aid

    def chat_of(aid: str, cid: str):
        try:  # ownership check: another account's chat is reported exactly like a missing one
            return S().get_chat(cid, acct(aid))
        except KeyError:
            raise HTTPException(404, "chat not found")

    @app.get("/health")
    def health():
        s = S()
        return {"status": "ok", "embeddings": s.embedder.mode, "model": getattr(s.llm, "model", "fake"),
                "llm_usage": getattr(s.llm, "usage", {})}

    @app.get("/accounts")
    def accounts():
        return S().store.list_accounts()

    @app.post("/accounts")
    def create_account(a: AccountIn):
        S().store.ensure_account(acct(a.id), a.display_name)
        return {"id": a.id}

    @app.post("/ingest")
    def ingest(conv: ConversationIn):
        acct(conv.user_id)
        try:
            return S().ingest_conversation(conv.model_dump())
        except LLMError as e:
            raise HTTPException(503, f"learning failed, retry later ({e})")

    @app.get("/accounts/{aid}/memories")
    def memories(aid: str):
        return S().list_memories(acct(aid))

    @app.patch("/accounts/{aid}/memories/{mid}")
    def edit(aid: str, mid: str, e: EditIn):
        try:
            return S().edit_memory(acct(aid), mid, e.text, e.value)
        except KeyError:
            raise HTTPException(404, "memory not found")
        except ValueError as ex:
            raise HTTPException(422, str(ex))
        except PolicyUnavailable as ex:
            raise HTTPException(503, str(ex))

    @app.delete("/accounts/{aid}/memories/{mid}")
    def delete(aid: str, mid: str):
        if not S().delete_memory(acct(aid), mid):
            raise HTTPException(404, "memory not found")
        return {"deleted": mid}  # sent only after COMMIT

    @app.post("/accounts/{aid}/memories/forget-all")
    def forget_all(aid: str, c: ConfirmIn):
        if not c.confirm:
            raise HTTPException(400, "set confirm=true to delete every memory")
        return {"deleted": S().forget_all(acct(aid))}

    @app.get("/accounts/{aid}/rules")
    def rules(aid: str):
        return S().list_rules(acct(aid))

    @app.delete("/accounts/{aid}/rules/{rid}")
    def delete_rule(aid: str, rid: str):
        if not S().store.delete_rule(acct(aid), rid):
            raise HTTPException(404, "rule not found")
        return {"deleted": rid}

    @app.get("/accounts/{aid}/recall")
    def recall(aid: str, q: str, k: int = config.RECALL_K):
        return S().recall(acct(aid), q, k=k)

    @app.get("/accounts/{aid}/chats")
    def chats(aid: str):
        return S().list_chats(acct(aid))

    @app.post("/accounts/{aid}/chats")
    def new_chat(aid: str, c: ChatIn):
        return S().create_chat(acct(aid), private=c.private)

    @app.get("/accounts/{aid}/chats/{cid}")
    def get_chat(aid: str, cid: str):
        s = chat_of(aid, cid)
        return {**s.summary(), "messages": s.messages, "last_report": s.last_report}

    @app.post("/accounts/{aid}/chats/{cid}/messages")
    def send(aid: str, cid: str, m: MessageIn):
        chat_of(aid, cid)
        try:
            return S().send_message(cid, m.content, client_msg_id=m.client_msg_id, account_id=aid)
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.post("/accounts/{aid}/chats/{cid}/end")
    def end(aid: str, cid: str):
        chat_of(aid, cid)
        try:
            return S().end_chat(cid, aid)
        except LLMError as e:
            raise HTTPException(503, f"learning failed, chat kept for retry ({e})")

    @app.delete("/accounts/{aid}/chats/{cid}")
    def delete_chat(aid: str, cid: str):
        chat_of(aid, cid)
        return S().delete_chat(cid, aid)

    @app.post("/reset")
    def reset(r: ResetIn):
        """Demo only: wipe one account (or everything) including transient chats."""
        s = S()
        s.store.reset(acct(r.account_id) if r.account_id else None)
        for cid in [c for c, x in s.sessions.items() if r.account_id in (None, x.account_id)]:
            s.sessions.pop(cid)
        return {"reset": r.account_id or "all"}

    return app


app = create_app()
