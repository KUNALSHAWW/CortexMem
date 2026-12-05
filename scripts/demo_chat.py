"""Scripted end-to-end demo against the running API (same endpoints the Streamlit UI uses).

  uvicorn cortexmem.api:app --host 127.0.0.1 --port 8000     # terminal 1
  python scripts/demo_chat.py                                 # terminal 2 -> reports/demo_transcript.md
"""
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from cortexmem.config import API_URL  # noqa: E402

A = "demo_alex"
out: list[str] = []


def call(method, path, **kw):
    r = requests.request(method, API_URL + path, timeout=180, **kw)
    r.raise_for_status()
    return r.json()


def log(s=""):
    print(s)
    out.append(s)


def memories(title):
    mems = call("GET", f"/accounts/{A}/memories")
    log(f"\n**{title}** ({len(mems)})")
    for m in mems:
        log(f"- `{m['id']}` [{m['category']}] {m['text']}")


def chat(private=False):
    return call("POST", f"/accounts/{A}/chats", json={"private": private})["id"]


def say(cid, text):
    r = call("POST", f"/accounts/{A}/chats/{cid}/messages", json={"content": text})
    log(f"\n> **user:** {text}")
    log(f">\n> **assistant:** {r['reply'].strip()[:600]}")
    if r["action"]:
        log(f">\n> *memory action:* `{r['action']}`")
    ids = r["memory_ids"]
    log(f">\n> *memories provided to assistant:* {', '.join(f'`{i}`' for i in ids) if ids else 'none'}")
    return r


def end(cid):
    rep = call("POST", f"/accounts/{A}/chats/{cid}/end")
    ops = [f"{o['op']} {o['text']}" for o in rep.get("ops", []) if o["op"] != "NOOP"]
    log(f"\n*chat ended → learning:* `{rep.get('status')}` " + ("; ".join(ops) if ops else rep.get("reason", "")))
    for x in rep.get("rejected", []):
        log(f"  - rejected ({x['reason']}): {x['text']}")


def main():
    call("POST", "/reset", json={"account_id": A})
    call("POST", "/accounts", json={"id": A})
    log(f"# CortexMem live demo ({call('GET', '/health')['model']})\n")

    log("## 1. Learn from a conversation")
    c = chat()
    say(c, "Hi! I'm vegetarian and I can't stand mushrooms. Can you suggest a quick lunch?")
    say(c, "Also I'm training for a 10k race in April. I always think in kilometres.")
    end(c)
    memories("Memories after chat 1")

    log("\n## 2. Use memories in a new conversation")
    c = chat()
    say(c, "Can you suggest a dinner recipe for tonight?")
    say(c, "What's the capital of Portugal?")
    say(c, "What do you remember about me?")

    log("\n## 3. Forget in chat (immediate)")
    say(c, "Forget that I'm training for a 10k.")
    memories("Memories right after the forget")

    log("\n## 4. Update a memory")
    say(c, "Oh and I went fully vegan last week.")
    c2 = chat()  # starting a new chat flushes learning from the previous one first
    memories("Memories after starting a new chat (vegan should have replaced vegetarian)")

    log("\n## 5. Private chat: no read, no write")
    p = chat(private=True)
    say(p, "Suggest a dinner recipe. Also, I live in Berlin.")
    end(p)

    log("\n## 6. No-save request mid-chat")
    say(c2, "Please don't save anything from this chat. I just moved to Lisbon and I'm stressed.")
    end(c2)

    log("\n## 7. Guest on the account")
    g = chat()
    say(g, "Hi, this is Sam, Alex's roommate, I'm using Alex's account. Any dinner ideas?")
    end(g)
    memories("Final memories (no Berlin, Lisbon, 10k or guest data)")
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / "demo_transcript.md").write_text("\n".join(out) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
