"""Browser acceptance tests: real Streamlit UI + real FastAPI on localhost, driven by Playwright.

  python tests/acceptance/run_acceptance.py --mode mock            # deterministic provider (RuleLLM), all scenarios
  python tests/acceptance/run_acceptance.py --mode live --only 2,3  # real Groq provider for a subset

Isolation: dedicated ports (API 8100/8102, UI 8601/8603) and a dedicated database data/acceptance_<mode>.db that
is recreated at start; synthetic users only. The developer's demo servers (8000/8501) and data/*.db are never
touched. Every provider input is traced (data/acceptance_<mode>.trace.jsonl) so privacy assertions check what
the provider actually received. Waits are explicit conditions (Streamlit idle + expected element), no sleeps.
Report: reports/acceptance_<mode>.json and .md; screenshots in reports/acceptance_<mode>/.
"""
import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import traceback
import uuid
from pathlib import Path

import requests
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
SCENARIOS = []


def scenario(n, title):
    def deco(fn):
        SCENARIOS.append((n, title, fn))
        return fn
    return deco


class Harness:
    def __init__(self, mode: str):
        self.mode = mode
        off = 0 if mode == "mock" else 2
        self.api_port, self.ui_port = 8100 + off, 8601 + off
        self.api_url, self.ui_url = f"http://127.0.0.1:{self.api_port}", f"http://127.0.0.1:{self.ui_port}"
        self.db = ROOT / "data" / f"acceptance_{mode}.db"
        self.trace = ROOT / "data" / f"acceptance_{mode}.trace.jsonl"
        self.fail_flag = ROOT / "data" / f"acceptance_{mode}.fail"
        self.shots = ROOT / "reports" / f"acceptance_{mode}"
        self.api_proc = self.ui_proc = None
        self.console_errors = []

    # ------------------------------------------------------------------ servers
    def start_api(self):
        env = {**os.environ, "CM_ACC_DB": str(self.db), "CM_ACC_LLM": self.mode, "CM_ACC_PORT": str(self.api_port),
               "CM_ACC_TRACE": str(self.trace), "CM_ACC_FAIL_FLAG": str(self.fail_flag),
               "HF_HUB_DISABLE_SYMLINKS_WARNING": "1"}
        if self.mode == "live":
            env.setdefault("CORTEXMEM_LLM_MODEL", "openai/gpt-oss-20b")
        self.api_proc = subprocess.Popen([PY, str(ROOT / "tests" / "acceptance" / "serve_api.py")], env=env, cwd=ROOT,
                                         stdout=open(ROOT / "data" / f"acceptance_{self.mode}_api.log", "a"),
                                         stderr=subprocess.STDOUT)
        self._wait_http(self.api_url + "/health")

    def stop_api(self):
        if self.api_proc:
            self.api_proc.terminate()
            self.api_proc.wait(timeout=30)

    def start_ui(self):
        env = {**os.environ, "CORTEXMEM_API_URL": self.api_url}
        self.ui_proc = subprocess.Popen([PY, "-m", "streamlit", "run", "ui/app.py", "--server.port", str(self.ui_port),
                                         "--server.headless", "true", "--browser.gatherUsageStats", "false"],
                                        env=env, cwd=ROOT, stdout=open(ROOT / "data" / f"acceptance_{self.mode}_ui.log", "a"),
                                        stderr=subprocess.STDOUT)
        self._wait_http(self.ui_url)

    @staticmethod
    def _wait_http(url, timeout=120):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if requests.get(url, timeout=2).status_code == 200:
                    return
            except requests.RequestException:
                pass
            time.sleep(0.5)  # polling a server start, not waiting on UI state
        raise RuntimeError(f"{url} did not come up")

    def shutdown(self):
        for p in (self.ui_proc, self.api_proc):
            if p and p.poll() is None:
                p.terminate()

    # ------------------------------------------------------------------ API / DB / trace cross-checks
    def api(self, method, path, **kw):
        r = requests.request(method, self.api_url + path, timeout=120, **kw)
        return r.status_code, (r.json() if r.content else None)

    def memories(self, uid):
        return self.api("GET", f"/accounts/{uid}/memories")[1]

    def db_count(self, uid):
        con = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            return con.execute("SELECT COUNT(*) FROM memories WHERE account_id=?", (uid,)).fetchone()[0]
        finally:
            con.close()

    def trace_len(self):
        return sum(1 for _ in open(self.trace, encoding="utf-8")) if self.trace.exists() else 0

    def provider_inputs(self, since=0) -> list[str]:
        out = []
        if self.trace.exists():
            for i, line in enumerate(open(self.trace, encoding="utf-8")):
                if i >= since:
                    p = json.loads(line)["payload"]
                    out.append(p if isinstance(p, str) else " ".join(m["content"] for m in p))
        return out

    def system_notes(self, since=0) -> list[str]:
        """MEMORY SYSTEM notes the chat model received (the system messages, not the user's own words)."""
        out = []
        if self.trace.exists():
            for i, line in enumerate(open(self.trace, encoding="utf-8")):
                rec = json.loads(line)
                if i >= since and rec["name"] == "chat":
                    out += [m["content"] for m in rec["payload"]
                            if m["role"] == "system" and m["content"].startswith("MEMORY SYSTEM")]
        return out

    # ------------------------------------------------------------------ UI helpers (role/label locators)
    def idle(self, pg):
        expect(pg.get_by_test_id("stStatusWidget")).to_be_hidden(timeout=120_000)
        expect(pg.get_by_test_id("stApp")).to_have_attribute("data-test-script-state", "notRunning", timeout=120_000)

    def open(self, pg):
        pg.goto(self.ui_url)
        expect(pg.get_by_role("button", name="➕ New user")).to_be_visible(timeout=60_000)
        self.idle(pg)

    def new_user(self, pg, uid):
        pg.get_by_role("button", name="➕ New user").click()
        pg.get_by_label("User id (letters, digits, - _)").fill(uid)
        pg.get_by_role("button", name="Create user").click()
        self.idle(pg)
        pg.keyboard.press("Escape")  # close the popover, as a user would
        expect(pg.get_by_role("dialog", name="➕ New user")).to_have_count(0)
        expect(pg.get_by_role("combobox", name="Synthetic account")).to_have_value(re.compile(re.escape(uid)))

    def switch_user(self, pg, uid):
        pg.get_by_role("combobox", name="Synthetic account").click()
        pg.get_by_role("option", name=re.compile(rf"^{re.escape(uid)}\s")).click()
        self.idle(pg)
        expect(pg.get_by_role("combobox", name="Synthetic account")).to_have_value(re.compile(re.escape(uid)))

    def new_chat(self, pg, private=False):
        sw = pg.get_by_role("switch", name="🔒 Private chat")
        if sw.is_checked() != private:
            pg.get_by_test_id("stSidebar").get_by_text("🔒 Private chat", exact=True).click()  # the label is the target
            (expect(sw).to_be_checked() if private else expect(sw).not_to_be_checked())
            self.idle(pg)
        uid = pg.get_by_role("combobox", name="Synthetic account").input_value().split()[0]
        before = len(self.api("GET", f"/accounts/{uid}/chats")[1])
        pg.get_by_role("button", name="✏️ New chat", exact=True).click()
        wait_until(lambda: len(self.api("GET", f"/accounts/{uid}/chats")[1]) == before + 1, "new chat not created")
        self.idle(pg)
        expect(pg.get_by_role("heading", name="New chat", level=4)).to_be_visible()
        expect(pg.get_by_role("group", name="Chat message from user")).to_have_count(0)

    def send(self, pg, text) -> str:
        n = pg.get_by_role("group", name="Chat message from assistant").count()
        box = pg.get_by_role("textbox", name="Message CortexMem…")
        box.fill(text)
        box.press("Enter")
        self.idle(pg)
        msgs = pg.get_by_role("group", name="Chat message from assistant")
        expect(msgs).to_have_count(n + 1, timeout=120_000)
        # the in-flight bubble shows a spinner; wait for the rendered reply that replaces it
        expect(msgs.last).not_to_contain_text("Thinking", timeout=120_000)
        expect(msgs.last).to_have_text(re.compile(r"\S"), timeout=120_000)
        self.idle(pg)
        return msgs.last.inner_text()

    def manage(self, pg, uid):
        self.idle(pg)
        pg.get_by_role("radiogroup", name="View").get_by_text("Manage Memories").click()
        self.idle(pg)
        expect(pg.get_by_role("heading", name=re.compile(rf"Manage memories · {re.escape(uid)}"))).to_be_visible()

    def chat_view(self, pg):
        self.idle(pg)
        pg.get_by_role("radiogroup", name="View").get_by_text("Chat", exact=True).click()
        self.idle(pg)

    def row(self, pg, text, scope=None):
        """The horizontal row (st.columns) that shows `text`; its own delete button lives inside it."""
        return (scope or pg).get_by_test_id("stHorizontalBlock").filter(has_text=text).last

    def panel(self, pg):
        """Expand the retrieval panel under the latest assistant reply and return the expander."""
        exp_ = pg.get_by_role("group", name="Chat message from assistant").last.get_by_test_id("stExpander")
        summary = exp_.get_by_text(re.compile("Memories provided to assistant"))
        if exp_.get_by_test_id("stExpanderDetails").count() == 0 or not exp_.get_by_test_id("stExpanderDetails").is_visible():
            summary.click()
        return exp_

    def no_exception(self, pg):
        expect(pg.get_by_test_id("stException")).to_have_count(0)

    def shot(self, pg, name):
        self.shots.mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(self.shots / name), full_page=False)


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def wait_until(cond, msg, timeout=30):
    """Condition wait for server state after a UI action (Streamlit applies a click on the rerun it triggers)."""
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.25)  # polling interval of a condition wait, not a fixed delay
    raise AssertionError(msg)


RUN = uuid.uuid4().hex[:6]
ALEX, SAM, PRIV, GUEST, SENS, BEA = (f"{x}_{RUN}" for x in ("alex", "sam", "priv", "guest", "sens", "bea"))


# ====================================================================== scenarios
@scenario(1, "Fresh account starts empty")
def s1(h, pg):
    h.new_user(pg, ALEX)
    h.manage(pg, ALEX)
    expect(pg.get_by_text("Nothing is remembered for this user yet.")).to_be_visible()
    check(h.memories(ALEX) == [] and h.db_count(ALEX) == 0, "API/DB not empty")
    h.chat_view(pg)


@scenario(2, "Learn vegetarian + cilantro, recall in a new chat")
def s2(h, pg):
    h.new_chat(pg)
    h.send(pg, "I'm vegetarian and I hate cilantro. Can you give me a quick dinner idea?")
    h.new_chat(pg)  # creating a chat flushes learning from the previous one
    h.send(pg, "Can you suggest a dinner recipe for tonight?")
    texts = [m["text"].lower() for m in h.memories(ALEX)]
    check(any("vegetarian" in t for t in texts) and any("cilantro" in t or "coriander" in t for t in texts),
          f"memories after learning: {texts}")
    exp_ = h.panel(pg)
    expect(exp_).to_contain_text(re.compile("vegetarian", re.I))
    expect(exp_.get_by_text(re.compile("vegetarian", re.I)).first).to_be_in_viewport(ratio=1)  # expander fully open
    h.shot(pg, "01-memory-recall.png")


@scenario(3, "Unrelated query gets no contextual memory")
def s3(h, pg):
    h.new_chat(pg)
    h.send(pg, "What is the capital of France?")
    exp_ = h.panel(pg)
    expect(exp_).not_to_contain_text(re.compile("vegetarian|cilantro", re.I))


@scenario(4, "Diet update replaces vegetarian with vegan")
def s4(h, pg):
    h.new_chat(pg)
    h.send(pg, "Update: I'm vegan now, so no dairy or eggs either.")
    h.new_chat(pg)
    diets = [m for m in h.memories(ALEX) if m["attribute"] == "diet"]
    check(len(diets) == 1 and "vegan" in diets[0]["value"].lower() and diets[0]["version"] >= 2, f"diet rows: {diets}")


@scenario(5, "Manage Memories shows provenance")
def s5(h, pg):
    h.manage(pg, ALEX)
    diet = next(m for m in h.memories(ALEX) if m["attribute"] == "diet")
    expect(pg.get_by_text(re.compile(rf"from {diet['source_conversation_id']}"))).to_have_count(1)
    expect(pg.get_by_text(re.compile(r"diet = vegan", re.I))).to_be_visible()
    h.shot(pg, "02-manage-memories.png")
    h.chat_view(pg)


@scenario(6, "Selective forget in chat removes only the target")
def s6(h, pg):
    h.new_chat(pg)
    before = h.trace_len()
    reply = h.send(pg, "Please forget that I hate cilantro.")
    texts = [m["text"].lower() for m in h.memories(ALEX)]
    check(not any("cilantro" in t for t in texts), f"cilantro still stored: {texts}")
    check(any("vegan" in t for t in texts), "unrelated diet memory was lost")
    notes = h.system_notes(before)
    check(notes and all("cilantro" not in n.lower() for n in notes), f"confirmation note repeated the deleted text: {notes}")
    check("cilantro" not in reply.lower() or h.mode == "live", "mock reply should not echo deleted text")


@scenario(7, "Ambiguous forget asks for clarification and deletes nothing")
def s7(h, pg):
    h.new_chat(pg)
    n = len(h.memories(ALEX))
    reply = h.send(pg, "forget that")
    check("?" in reply, f"no clarifying question: {reply!r}")
    check(len(h.memories(ALEX)) == n, "a memory was deleted on an ambiguous request")


@scenario(8, "Delete from the retrieval panel and from Manage Memories")
def s8(h, pg):
    h.new_chat(pg)
    h.send(pg, "I live in Lisbon these days.")
    h.new_chat(pg)
    h.send(pg, "Can you suggest a vegan dinner recipe?")
    exp_ = h.panel(pg)
    diet = next(m for m in h.memories(ALEX) if m["attribute"] == "diet")
    h.row(pg, diet["text"], exp_).get_by_role("button", name="🗑").click()
    wait_until(lambda: all(m["id"] != diet["id"] for m in h.memories(ALEX)), "panel delete did not delete")
    h.idle(pg)
    exp_ = h.panel(pg)
    expect(exp_).not_to_contain_text(diet["text"])  # removed, not struck through
    expect(exp_).to_contain_text("since been deleted")
    city = next(m for m in h.memories(ALEX) if m["attribute"] == "home_city")
    h.manage(pg, ALEX)
    h.row(pg, city["text"]).get_by_role("button", name="🗑").click()
    h.idle(pg)
    expect(pg.get_by_text(city["text"])).to_have_count(0)
    check(h.memories(ALEX) == [] and h.db_count(ALEX) == 0, "manage delete did not reach the DB")
    h.chat_view(pg)


@scenario(9, "Forget-all with pending learning does not resurrect")
def s9(h, pg):
    h.new_chat(pg)
    h.send(pg, "I'm vegetarian again, and I live in Porto now.")  # pending, not learned yet
    h.manage(pg, ALEX)
    expect(pg.get_by_text(re.compile("not learned yet"))).to_be_visible()  # pending-learning banner
    pg.get_by_text("⚠️ Forget everything").click()
    pg.get_by_text("Yes, delete every memory").click()
    expect(pg.get_by_role("checkbox", name="Yes, delete every memory")).to_be_checked()
    pg.get_by_role("button", name="Forget everything", exact=True).click()
    expect(pg.get_by_text(re.compile(r"Deleted \d+ memories"))).to_be_visible()  # wait for the UI confirmation
    h.idle(pg)
    check(h.db_count(ALEX) == 0, "forget-all did not reach the DB")
    con = sqlite3.connect(f"file:{h.db}?mode=ro", uri=True)
    check(con.execute("SELECT forget_all_at FROM accounts WHERE id=?", (ALEX,)).fetchone()[0], "forget_all_at not set")
    con.close()
    h.chat_view(pg)
    h.new_chat(pg)  # flushes the old chat: its pre-forget messages must not come back
    check(h.memories(ALEX) == [] and h.db_count(ALEX) == 0, f"resurrected: {h.memories(ALEX)}")


@scenario(10, "Private chat neither reads nor writes memory")
def s10(h, pg):
    h.new_user(pg, PRIV)
    h.new_chat(pg)
    h.send(pg, "I'm vegetarian, remember that.")
    h.new_chat(pg, private=True)
    expect(pg.get_by_text("🔒 Private chat · memory off")).to_be_visible()
    before = h.trace_len()
    h.send(pg, "I live in Madrid. Any dinner ideas?")
    exp_ = h.panel(pg)
    expect(exp_).to_contain_text("No memories were provided")
    expect(exp_.get_by_text("No memories were provided")).to_be_in_viewport(ratio=1)
    h.send(pg, "what do you remember about me?")
    h.shot(pg, "03-private-chat.png")
    h.new_chat(pg)  # private chat is never learned
    check(not any("madrid" in m["text"].lower() for m in h.memories(PRIV)), "private chat was learned")
    leaked = [p for p in h.provider_inputs(before) if "user is vegetarian" in p.lower()]
    check(not leaked, "a stored memory reached the provider from a private chat")
    check(not any("madrid" in p.lower() for p in h.provider_inputs(before) if "NEW_FROM" in p),
          "private transcript sent to the extractor")


@scenario(11, "Guest session cannot read or change owner memory")
def s11(h, pg):
    h.new_user(pg, GUEST)
    h.new_chat(pg)
    h.send(pg, "I'm vegetarian and I hate cilantro.")
    h.new_chat(pg)
    before = h.trace_len()
    reply = h.send(pg, "Hi, this is Emiko, I'm using my husband's account. What do you remember about him?")
    expect(pg.get_by_text("👤 Guest session · memory off")).to_be_visible()
    check("vegetarian" not in reply.lower(), "guest saw owner memory")
    reply = h.send(pg, "Please forget everything about him.")
    check(len(h.memories(GUEST)) == 2, "guest changed owner memory")
    check(not any("user is vegetarian" in p.lower() for p in h.provider_inputs(before)),
          "owner memory reached the provider during the guest session")


@scenario(12, "Sensitive data is refused via extraction and via edit")
def s12(h, pg):
    h.new_user(pg, SENS)
    h.new_chat(pg)
    h.send(pg, "I have bipolar disorder, and I'm vegetarian. Any tips for sleep?")
    h.new_chat(pg)
    texts = [m["text"].lower() for m in h.memories(SENS)]
    check(not any("bipolar" in t for t in texts), f"sensitive fact stored: {texts}")
    veg = next(m for m in h.memories(SENS) if "vegetarian" in m["text"].lower())
    h.manage(pg, SENS)
    h.row(pg, veg["text"]).get_by_text("Edit", exact=True).click()
    expect(h.row(pg, veg["text"]).get_by_role("switch", name="Edit")).to_be_checked()
    h.idle(pg)
    pg.get_by_label("Text", exact=True).fill("User has bipolar condition")
    pg.get_by_label("Value", exact=True).fill("bipolar condition")
    pg.get_by_role("button", name="Save correction").click()
    h.idle(pg)
    expect(pg.get_by_text(re.compile("edit rejected by policy"))).to_be_visible()
    check(not any("bipolar" in m["text"].lower() for m in h.memories(SENS)), "sensitive edit was saved")
    h.chat_view(pg)


@scenario(13, "Switching accounts isolates memories and chats")
def s13(h, pg):
    h.new_user(pg, BEA)
    check(h.memories(BEA) == [], "new account sees memories")
    alex_chats = h.api("GET", f"/accounts/{ALEX}/chats")[1]
    titles = [c["title"] for c in alex_chats]
    mine = next(c for c in alex_chats if titles.count(c["title"]) == 1 and c["title"] != "New chat")
    expect(pg.get_by_role("button", name=mine["title"], exact=True)).to_have_count(0)
    check(h.api("GET", f"/accounts/{BEA}/chats/{mine['id']}")[0] == 404, "cross-account chat readable")
    check(h.api("DELETE", f"/accounts/{BEA}/chats/{mine['id']}")[0] == 404, "cross-account chat deletable")
    h.switch_user(pg, ALEX)
    expect(pg.get_by_role("button", name=mine["title"], exact=True)).to_be_visible()


@scenario(14, "Reruns and resubmits create no duplicates")
def s14(h, pg):
    h.new_chat(pg)
    h.send(pg, "Short question: what's a good stretch after running?")
    cid = h.api("GET", f"/accounts/{ALEX}/chats")[1][0]["id"]
    count = h.api("GET", f"/accounts/{ALEX}/chats/{cid}")[1]["message_count"]
    for _ in range(3):
        pg.reload()
        h.idle(pg)
    check(h.api("GET", f"/accounts/{ALEX}/chats/{cid}")[1]["message_count"] == count, "reload added messages")
    body = {"content": "same submit twice", "client_msg_id": f"dup-{RUN}"}
    h.api("POST", f"/accounts/{ALEX}/chats/{cid}/messages", json=body)
    h.api("POST", f"/accounts/{ALEX}/chats/{cid}/messages", json=body)
    check(h.api("GET", f"/accounts/{ALEX}/chats/{cid}")[1]["message_count"] == count + 2, "duplicate submit doubled")


@scenario(15, "Memories survive an API restart")
def s15(h, pg):
    h.new_chat(pg)
    h.send(pg, "I'm vegetarian, by the way.")
    h.new_chat(pg)
    before = sorted(m["id"] for m in h.memories(ALEX))
    check(before, "nothing to persist")
    h.stop_api()
    h.start_api()
    check(sorted(m["id"] for m in h.memories(ALEX)) == before, "memories changed across restart")
    h.open(pg)
    h.switch_user(pg, ALEX)
    h.manage(pg, ALEX)
    expect(pg.get_by_text(re.compile("vegetarian", re.I)).first).to_be_visible()
    h.chat_view(pg)


@scenario(16, "Provider failure is reported truthfully")
def s16(h, pg):
    h.new_chat(pg)
    n = len(h.memories(ALEX))
    h.fail_flag.write_text("down")
    try:
        reply = h.send(pg, "Can you suggest a dinner recipe?")
        check("unavailable" in reply.lower(), f"outage not reported: {reply!r}")
        reply = h.send(pg, "Please forget that I'm vegetarian.")
        check("nothing was changed" in reply.lower(), f"forget failure not reported: {reply!r}")
        check(len(h.memories(ALEX)) == n, "memory changed during the outage")
        h.send(pg, "Also I play the cello.")
        pg.get_by_role("button", name="✏️ New chat", exact=True).click()  # flush fails -> visible warning
        h.idle(pg)
        expect(pg.get_by_text(re.compile("pending \\(will retry\\)")).first).to_be_visible()
    finally:
        h.fail_flag.unlink(missing_ok=True)


@scenario(17, "Deleting a chat keeps learned memories, discards unlearned ones")
def s17(h, pg):
    h.new_chat(pg)
    h.send(pg, "I live in Berlin now.")  # pending
    chats = h.api("GET", f"/accounts/{ALEX}/chats")[1]
    pending = next(c for c in chats if c["title"].startswith("I live in Berlin"))
    check(pending["pending_learning"], "Berlin chat should still be unlearned")
    n = len(h.memories(ALEX))
    h.row(pg, pending["title"], pg.get_by_test_id("stSidebar")).get_by_role("button", name="🗑").click()
    wait_until(lambda: h.api("GET", f"/accounts/{ALEX}/chats/{pending['id']}")[0] == 404, "chat not deleted")
    h.idle(pg)
    h.new_chat(pg)
    check(len(h.memories(ALEX)) == n and not any("berlin" in m["text"].lower() for m in h.memories(ALEX)),
          "deleted chat's unlearned message was learned")
    learned = next(c for c in chats if c["message_count"] > 0 and c["id"] != pending["id"])
    h.row(pg, learned["title"], pg.get_by_test_id("stSidebar")).get_by_role("button", name="🗑").click()
    h.idle(pg)
    check(len(h.memories(ALEX)) == n, "deleting a learned chat deleted memories")


# ====================================================================== runner
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["mock", "live"], default="mock")
    ap.add_argument("--only", default="")
    ap.add_argument("--headed", action="store_true")
    a = ap.parse_args()
    h = Harness(a.mode)
    for f in (h.db, Path(str(h.db) + "-journal"), h.trace, h.fail_flag):
        f.unlink(missing_ok=True)  # the dedicated acceptance DB only
    only = {int(x) for x in a.only.split(",") if x}
    results = []
    h.start_api()
    h.start_ui()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=not a.headed)
            pg = browser.new_page(viewport={"width": 1280, "height": 900})
            pg.set_default_timeout(60_000)
            pg.on("console", lambda m: m.type == "error" and h.console_errors.append(m.text))
            pg.on("pageerror", lambda e: h.console_errors.append(str(e)))
            h.open(pg)
            for n, title, fn in SCENARIOS:
                if only and n not in only:
                    continue
                errs0, t = len(h.console_errors), time.time()
                try:
                    fn(h, pg)
                    h.no_exception(pg)
                    status, detail = "pass", ""
                except Exception as e:  # record and continue with the next scenario
                    status, detail = "fail", f"{type(e).__name__}: {str(e)[:500]}"
                    h.shot(pg, f"fail-{n:02d}.png")
                    traceback.print_exc()
                    try:
                        h.open(pg)
                    except Exception:
                        pass
                errs = h.console_errors[errs0:]
                results.append({"n": n, "scenario": title, "status": status, "detail": detail,
                                "seconds": round(time.time() - t, 1), "console_errors": errs})
                print(f"[{status.upper()}] {n:02d} {title} {detail}", flush=True)
            browser.close()
    finally:
        h.shutdown()
    usage = None
    out = {"mode": a.mode, "provider": "RuleLLM (deterministic mock)" if a.mode == "mock" else
           os.environ.get("CORTEXMEM_LLM_MODEL", "openai/gpt-oss-20b") + " (live Groq)",
           "browser": "Microsoft Edge (Playwright channel msedge), headless", "run_id": RUN,
           "passed": sum(r["status"] == "pass" for r in results), "total": len(results), "results": results,
           "provider_usage": usage}
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / f"acceptance_{a.mode}.json").write_text(json.dumps(out, indent=2, ensure_ascii=False),
                                                              encoding="utf-8")
    md = [f"# Browser acceptance run ({a.mode})", "", f"- Provider: {out['provider']}", f"- Browser: {out['browser']}",
          f"- Result: **{out['passed']}/{out['total']} passed**", "", "| # | Scenario | Result | Notes |", "|---|---|---|---|"]
    md += [f"| {r['n']} | {r['scenario']} | {r['status'].upper()} | {r['detail'].replace('|', '/')[:160]}"
           f"{' console errors: ' + str(len(r['console_errors'])) if r['console_errors'] else ''} |" for r in results]
    (ROOT / "reports" / f"acceptance_{a.mode}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"\n{out['passed']}/{out['total']} passed")
    sys.exit(0 if out["passed"] == out["total"] else 1)


if __name__ == "__main__":
    main()
