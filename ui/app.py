"""CortexMem demo UI. Talks only to the FastAPI service (no business logic here).

Run:  streamlit run ui/app.py   (API must be running: uvicorn cortexmem.api:app --host 127.0.0.1 --port 8000)
"""
import sys
from pathlib import Path

import requests
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cortexmem.config import API_URL  # noqa: E402

st.set_page_config(page_title="CortexMem", page_icon="🧠", layout="wide")
st.markdown("""<style>
  .block-container {max-width: 920px; padding-top: 2rem;}
  .cm-brand {font-size: 1.6rem; font-weight: 700; letter-spacing: -0.02em;}
  .cm-brand span {color: #8b7cf6;}
  .cm-pill {display:inline-block; padding:2px 10px; border-radius:999px; font-size:0.78rem; margin-right:6px;}
  .cm-private {background:#3b2f63; color:#d8ccff;} .cm-guest {background:#5a3a1a; color:#ffd9a8;}
  .cm-nosave {background:#1f3d36; color:#b6f0de;}
  .cm-muted {color:#8a8f98; font-size:0.85rem;}
</style>""", unsafe_allow_html=True)


# --------------------------------------------------------------------------- API client
class ApiError(Exception):
    pass


def api(method: str, path: str, timeout: float = 120, **kw):
    try:
        r = requests.request(method, f"{API_URL}{path}", timeout=timeout, **kw)
    except requests.RequestException:
        raise ApiError(f"Cannot reach the CortexMem API at {API_URL}. Is uvicorn running?")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        raise ApiError(f"{r.status_code}: {detail}")
    return r.json()


def safe(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ApiError as e:
        st.error(str(e))
        return None


ss = st.session_state
ss.setdefault("account", None)
ss.setdefault("chat_id", None)
ss.setdefault("page", "Chat")
ss.setdefault("retrieved", {})  # {chat_id: {assistant_msg_index: retrieved}}  transient, per browser session
ss.setdefault("deleted_ids", set())
ss.setdefault("flash", None)


def end_current_chat():
    """Flush learning for the open chat before switching (server also flushes on new chat / next message)."""
    if ss.chat_id:
        rep = safe(api, "POST", f"/chats/{ss.chat_id}/end")
        if rep and rep.get("ops"):
            changed = [o for o in rep["ops"] if o["op"] != "NOOP"]
            if changed:
                ss.flash = "Learned from previous chat: " + "; ".join(f"{o['op']} {o['text']}" for o in changed)


def open_chat(cid):
    if cid != ss.chat_id:
        end_current_chat()
        ss.chat_id = cid
        ss.page = "Chat"


# --------------------------------------------------------------------------- sidebar
with st.sidebar:
    st.markdown('<div class="cm-brand">Cortex<span>Mem</span></div>', unsafe_allow_html=True)
    st.caption("Conversational memory layer · demo")
    health = safe(api, "GET", "/health", timeout=10)
    if health is None:
        st.stop()

    accounts = safe(api, "GET", "/accounts") or []
    ids = [a["id"] for a in accounts]
    if ss.account not in ids:
        ss.account = ids[0] if ids else None
    if ids:
        choice = st.selectbox("Synthetic account", ids, index=ids.index(ss.account),
                              format_func=lambda i: f"{i}  ({next(a['memory_count'] for a in accounts if a['id'] == i)} memories)")
        if choice != ss.account:
            end_current_chat()
            ss.account, ss.chat_id = choice, None
            st.rerun()
    with st.popover("➕ New user", use_container_width=True):
        new_id = st.text_input("User id (letters, digits, - _)", key="new_user")
        if st.button("Create user", disabled=not new_id):
            if safe(api, "POST", "/accounts", json={"id": new_id.strip()}):
                end_current_chat()
                ss.account, ss.chat_id = new_id.strip(), None
                st.rerun()
    if not ss.account:
        st.info("Create a user to start.")
        st.stop()

    st.divider()
    private = st.toggle("🔒 Private chat", help="Private chats never read or save memory. Deleting memories still works.")
    if st.button("✏️ New chat", use_container_width=True, type="primary"):
        end_current_chat()
        with st.spinner("Saving what was learned…"):
            c = safe(api, "POST", f"/accounts/{ss.account}/chats", json={"private": private})
        if c:
            ss.chat_id, ss.page = c["id"], "Chat"
            for w in c.get("flush_warnings", []):
                st.warning(w)
            st.rerun()

    page = st.radio("View", ["Chat", "Manage Memories"], index=["Chat", "Manage Memories"].index(ss.page),
                    horizontal=True, label_visibility="collapsed")
    if page != ss.page:
        ss.page = page
        st.rerun()

    st.markdown('<div class="cm-muted">Chats (this session)</div>', unsafe_allow_html=True)
    chats = safe(api, "GET", f"/accounts/{ss.account}/chats") or []
    if not chats:
        st.caption("No chats yet.")
    for c in chats:
        cols = st.columns([5, 1])
        label = ("🔒 " if c["private"] else "") + c["title"]
        if cols[0].button(label, key=f"open_{c['id']}", use_container_width=True,
                          type="secondary" if c["id"] != ss.chat_id else "primary"):
            open_chat(c["id"])
            st.rerun()
        if cols[1].button("🗑", key=f"del_{c['id']}", help="Delete chat transcript (does not delete memories)"):
            r = safe(api, "DELETE", f"/chats/{c['id']}")
            if r:
                ss.flash = "Chat deleted." + (" Its unsaved learning was discarded." if r["discarded_pending_learning"] else
                                              " Memories already learned from it are kept (manage them separately).")
                if ss.chat_id == c["id"]:
                    ss.chat_id = None
                st.rerun()

    st.divider()
    with st.expander("Demo tools"):
        st.caption(f"Model: {health['model']} · embeddings: {health['embeddings']}")
        if st.checkbox("I understand this wipes demo data", key="reset_ok"):
            if st.button(f"Reset '{ss.account}'"):
                safe(api, "POST", "/reset", json={"account_id": ss.account})
                ss.chat_id = None
                st.rerun()
            if st.button("Reset ALL accounts"):
                safe(api, "POST", "/reset", json={})
                ss.account = ss.chat_id = None
                st.rerun()

if ss.flash:
    st.toast(ss.flash)
    ss.flash = None


# --------------------------------------------------------------------------- memory panel
def memory_panel(retrieved: dict, key: str):
    prefs, mems = retrieved.get("preferences", []), retrieved.get("memories", [])
    n = len(prefs) + len(mems)
    with st.expander(f"🧠 Memories provided to assistant ({n})", expanded=False):
        if not n:
            st.caption("No memories were provided for this reply.")
        for kind, items in (("Response preference", prefs), ("Context", mems)):
            for m in items:
                cols = st.columns([8, 1])
                gone = m["id"] in ss.deleted_ids
                score = f" · score {m['score']}" if "score" in m else ""
                cols[0].markdown(("~~" if gone else "") + m["text"] + ("~~ *(deleted)*" if gone else "")
                                 + f"  \n<span class='cm-muted'>{kind} · {m['category']} · {m['id']}{score}</span>",
                                 unsafe_allow_html=True)
                if not gone and cols[1].button("🗑", key=f"pd_{key}_{m['id']}", help="Delete this memory everywhere"):
                    if safe(api, "DELETE", f"/accounts/{ss.account}/memories/{m['id']}"):
                        ss.deleted_ids.add(m["id"])
                        st.rerun()


# --------------------------------------------------------------------------- chat page
def chat_page():
    if not ss.chat_id:
        st.markdown("## How can I help?")
        st.markdown("<div class='cm-muted'>Start a <b>New chat</b> from the sidebar. Memories learned in one chat are "
                    "used in later chats for the same user. Say <i>“forget that”</i> or <i>“what do you remember about "
                    "me?”</i> any time.</div>", unsafe_allow_html=True)
        return
    chat = safe(api, "GET", f"/chats/{ss.chat_id}")
    if chat is None:
        ss.chat_id = None
        return
    pills = ""
    if chat["private"]:
        pills += "<span class='cm-pill cm-private'>🔒 Private chat · memory off</span>"
    if chat["guest"]:
        pills += "<span class='cm-pill cm-guest'>👤 Guest session · memory off</span>"
    if chat["no_save"]:
        pills += "<span class='cm-pill cm-nosave'>⛔ Not saving this chat</span>"
    st.markdown(f"#### {chat['title']}  {pills}", unsafe_allow_html=True)

    per_chat = ss.retrieved.setdefault(ss.chat_id, {})
    for i, m in enumerate(chat["messages"]):
        with st.chat_message(m["role"]):
            st.markdown(m["content"])
            if m["role"] == "assistant" and i in per_chat:
                memory_panel(per_chat[i], f"{ss.chat_id}_{i}")

    prompt = st.chat_input("Message CortexMem…")  # returns a value once per submit: reruns don't resend
    if prompt:
        with st.chat_message("user"):
            st.markdown(prompt)
        with st.chat_message("assistant"), st.spinner("Thinking…"):
            r = safe(api, "POST", f"/chats/{ss.chat_id}/messages", json={"content": prompt})
        if r:
            per_chat[r["chat"]["message_count"] - 1] = r["retrieved"]
            for w in r.get("warnings", []):
                st.warning(w)
        st.rerun()


# --------------------------------------------------------------------------- manage memories page
def manage_page():
    st.markdown(f"## Manage memories · `{ss.account}`")
    st.markdown("<div class='cm-muted'><b>Deleting a memory</b> removes it from the database immediately (secure-delete) "
                "and it is never re-learned from conversations that were already processed. <b>Deleting a chat</b> only "
                "removes the transcript; memories learned from it stay until you delete them here.</div>",
                unsafe_allow_html=True)
    mems = safe(api, "GET", f"/accounts/{ss.account}/memories")
    if mems is None:
        return
    if not mems:
        st.info("Nothing is remembered for this user yet.")
    cats = sorted({m["category"] for m in mems})
    for cat in cats:
        st.markdown(f"#### {cat.replace('_', ' ').title()}")
        for m in [x for x in mems if x["category"] == cat]:
            with st.container(border=True):
                cols = st.columns([7, 1, 1])
                cols[0].markdown(f"**{m['text']}**  \n<span class='cm-muted'>{m['subject_type']}:{m['subject_id']} · "
                                 f"{m['attribute']} = {m['value']} · v{m['version']} · from {m['source_conversation_id']}"
                                 + (f" · until {m['valid_until']}" if m.get("valid_until") else "") + "</span>",
                                 unsafe_allow_html=True)
                editing = cols[1].toggle("Edit", key=f"ed_{m['id']}")
                if cols[2].button("🗑", key=f"md_{m['id']}", help="Delete"):
                    if safe(api, "DELETE", f"/accounts/{ss.account}/memories/{m['id']}"):
                        ss.flash = "Memory deleted."
                        st.rerun()
                if editing:
                    t = st.text_input("Text", m["text"], key=f"t_{m['id']}")
                    v = st.text_input("Value", m["value"], key=f"v_{m['id']}")
                    if st.button("Save correction", key=f"s_{m['id']}"):
                        if safe(api, "PATCH", f"/accounts/{ss.account}/memories/{m['id']}", json={"text": t, "value": v}):
                            ss.flash = "Memory updated."
                            st.rerun()

    rules = safe(api, "GET", f"/accounts/{ss.account}/rules") or []
    if rules:
        st.markdown("#### Do-not-remember rules")
        for r in rules:
            cols = st.columns([8, 1])
            cols[0].markdown(f"Never store: **{r['topic']}**")
            if cols[1].button("🗑", key=f"rd_{r['id']}"):
                safe(api, "DELETE", f"/accounts/{ss.account}/rules/{r['id']}")
                st.rerun()

    st.divider()
    with st.expander("⚠️ Forget everything"):
        st.write(f"Permanently deletes all {len(mems)} memories for `{ss.account}`. Rules are kept.")
        ok = st.checkbox("Yes, delete every memory", key="fa_ok")
        if st.button("Forget everything", type="primary", disabled=not ok):
            r = safe(api, "POST", f"/accounts/{ss.account}/memories/forget-all", json={"confirm": True})
            if r:
                ss.flash = f"Deleted {r['deleted']} memories."
                st.rerun()


if ss.page == "Chat":
    chat_page()
else:
    manage_page()
