"""Latency and cost measurements. Every number is labelled with how it was obtained.

  python scripts/benchmark.py                 # local only: retrieval + per-turn overhead (mocked LLM), no API calls
  python scripts/benchmark.py --live-control  # also times real control-interpretation calls on CORTEXMEM_LLM_MODEL

Measured locally (no network): recall cold/warm p50/p95 for 20/200/1000 memories, FastEmbed and lexical modes,
and the per-turn memory overhead of send_message with an instant fake LLM (flush + gate + recall + prompt build).
Live: learning latency and token usage come from the replay report (reports/replay_<model>.json); control latency
and tokens from --live-control. Cost = measured tokens x verified list price (evaluation/pricing.py) x explicit,
changeable usage assumptions. No SLA is implied.
"""
import argparse
import json
import os
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cortexmem import config, prompts  # noqa: E402
from cortexmem.embeddings import Embedder  # noqa: E402
from cortexmem.models import ControlDecision  # noqa: E402
from cortexmem.service import MemoryService, embed_text  # noqa: E402
from cortexmem.store import Store  # noqa: E402
from evaluation.pricing import PRICES, SOURCE  # noqa: E402

TOPICS = ["running", "cooking", "novel", "bakery", "travel", "music", "garden", "coding", "finance-free", "family"]
QUERIES = ["suggest a quick dinner", "plan my long run", "help with chapter 3", "write an instagram caption",
           "what should I pack for Udaipur", "explain transactions simply", "capital of France?", "gift ideas",
           "¿qué cocino hoy?", "how do magnets work"]
CONTROL_MESSAGES = ["forget what I told you about my job search", "what do you remember about me?",
                    "please don't save anything from this chat", "hi, this is Sam, I'm using my roommate's account",
                    "forget that I'm vegetarian", "can you delete everything you know about me?"]


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def stats(xs):
    return {"p50_ms": round(statistics.median(xs), 2), "p95_ms": round(pct(xs, 95), 2), "max_ms": round(max(xs), 2),
            "n": len(xs)}


class InstantLLM:
    """Mocked provider: returns immediately, so send_message timing isolates CortexMem's own overhead."""
    model, usage = "mock", {}

    def structured(self, system, user, model, name):
        raise AssertionError("benchmark turns avoid the control gate")

    def chat(self, messages):
        return "ok"


def seed(svc: MemoryService, account: str, n: int):
    svc.store.ensure_account(account)
    rows = []
    for i in range(n):
        t = random.choice(TOPICS)
        rows.append({"category": "preference", "subject_type": "user", "subject_id": "user", "scope": t,
                     "attribute": f"{t}_fact_{i}", "value": f"value {i}", "cardinality": "multiple",
                     "text": f"User has a {t} related preference number {i}", "topics": [t, "hobby"],
                     "source_conversation_id": "bench", "source_message_index": 0,
                     "observed_at": "2026-10-01T00:00:00+00:00", "valid_until": None})
    embs = svc.embedder.embed([embed_text(r) for r in rows])
    with svc.store.tx() as c:
        for i, r in enumerate(rows):
            Store.insert_memory(c, account, r, None if embs is None else embs[i])


def bench(mode: str, sizes, reps: int) -> dict:
    t0 = time.perf_counter()
    emb = Embedder(mode, config.EMBED_MODEL)
    out = {"mode": emb.mode, "model_load_s": round(time.perf_counter() - t0, 2), "by_memory_count": {}}
    with tempfile.TemporaryDirectory() as d:
        svc = MemoryService(Store(str(Path(d) / "b.db")), llm=InstantLLM(), embedder=emb)
        for n in sizes:
            acct = f"bench{n}"
            seed(svc, acct, n)
            t = time.perf_counter()
            svc.recall(acct, "first query after start")  # cold: first query on this account after seeding
            cold = (time.perf_counter() - t) * 1000
            warm = []
            for i in range(reps):
                t = time.perf_counter()
                svc.recall(acct, QUERIES[i % len(QUERIES)])
                warm.append((time.perf_counter() - t) * 1000)
            turn, added_chars = [], []
            cid = svc.create_chat(acct)["id"]
            for i in range(min(reps, 60)):  # whole send_message with an instant LLM = memory-layer overhead per turn
                t = time.perf_counter()
                r = svc.send_message(cid, QUERIES[i % len(QUERIES)])
                turn.append((time.perf_counter() - t) * 1000)
                added_chars.append(sum(len(m["text"]) + 3 for m in r["retrieved"]["memories"] + r["retrieved"]["preferences"]))
            out["by_memory_count"][n] = {
                "recall_cold_first_query_ms": round(cold, 2), "recall_warm": stats(warm),
                "send_message_overhead_mocked_llm": stats(turn),
                "memory_chars_added_per_reply_mean": round(statistics.mean(added_chars), 1)}
        svc.store.conn.close()
    return out


def live_control(model_name: str) -> dict:
    """Times the real step-1 intent call (no memories) for typical memory commands. Costs ~6 small calls."""
    from cortexmem.llm import GroqLLM
    llm = GroqLLM(model=model_name)
    lat = []
    for msg in CONTROL_MESSAGES:
        t = time.perf_counter()
        llm.structured(prompts.CONTROL_INTENT, f"RECENT CHAT:\n(start of chat)\n\nMESSAGE:\n{msg}",
                       ControlDecision, "memory_control")
        lat.append((time.perf_counter() - t) * 1000)
    u = llm.usage
    return {"source": "live", "model": model_name, "calls": u["calls"], "latency": stats(lat),
            "tokens_per_call": {"prompt": round(u["prompt_tokens"] / u["calls"]),
                                "completion": round(u["completion_tokens"] / u["calls"])}}


def cost(a, control) -> dict:
    model = a.model
    tag = model.split("/")[-1]
    rep = ROOT / "reports" / f"replay_{tag}.json"
    if not rep.exists():
        return {"note": f"no {rep.name}; run scripts/replay.py on {model} first"}
    s = json.loads(rep.read_text(encoding="utf-8"))["summary"]
    if s.get("model") != model or not s.get("complete_run", True):
        return {"note": f"{rep.name} is not a complete run of {model}; not used"}
    pin, pout = PRICES[model]
    u, n = s["llm_usage"], s["conversations"]
    learn_in, learn_out = u["prompt_tokens"] / n, u["completion_tokens"] / n
    if control:
        c_in, c_out, c_src = control["tokens_per_call"]["prompt"], control["tokens_per_call"]["completion"], "live"
    else:
        c_in, c_out, c_src = a.control_in, a.control_out, "assumed (run --live-control to measure)"
    learn = a.convs * (learn_in * pin + learn_out * pout) / 1e6
    ctrl = a.convs * a.control_rate * a.control_calls * (c_in * pin + c_out * pout) / 1e6
    context = a.convs * a.turns * a.context_tokens * pin / 1e6  # memory text added to each reply prompt
    total = learn + ctrl + context
    return {"model": model, "price_usd_per_M": {"input": pin, "output": pout, "source": SOURCE},
            "measured_learning_tokens_per_conversation": {"prompt": round(learn_in), "completion": round(learn_out),
                                                          "source": f"{rep.name} ({n} conversations, live)"},
            "control_tokens_per_call": {"prompt": c_in, "completion": c_out, "source": c_src},
            "assumptions": {"conversations_per_user_month": a.convs, "turns_per_conversation": a.turns,
                            "memory_context_tokens_per_turn": a.context_tokens, "control_turn_rate": a.control_rate,
                            "llm_calls_per_control_turn": a.control_calls},
            "usd_per_user_month": {"learning": round(learn, 5), "controls": round(ctrl, 5),
                                   "added_reply_context": round(context, 5), "total": round(total, 5)},
            "excludes": "the assistant's own reply generation (paid with or without memory) and infrastructure",
            "storage_note": "~1.7 KB/memory incl. 384-d float32 embedding; 50 memories/user ~ 85 KB"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="20,200,1000")
    ap.add_argument("--reps", type=int, default=200)
    ap.add_argument("--model", default=config.LLM_MODEL, choices=sorted(PRICES), help="model whose replay/prices to use")
    ap.add_argument("--live-control", action="store_true", help="time real control-interpretation calls")
    ap.add_argument("--convs", type=float, default=30, help="conversations per user per month")
    ap.add_argument("--turns", type=float, default=6, help="user turns per conversation")
    ap.add_argument("--context-tokens", type=float, default=150, help="memory tokens added per reply")
    ap.add_argument("--control-rate", type=float, default=0.05, help="share of conversations with a memory command")
    ap.add_argument("--control-calls", type=float, default=2, help="LLM calls per memory command (intent + resolve)")
    ap.add_argument("--control-in", type=float, default=900)
    ap.add_argument("--control-out", type=float, default=150)
    a = ap.parse_args()
    random.seed(7)
    sizes = [int(x) for x in a.sizes.split(",")]
    control = live_control(a.model) if a.live_control else None
    res = {"retrieval_and_overhead_local": {"fastembed": bench("fastembed", sizes, a.reps),
                                            "lexical": bench("lexical", sizes, a.reps)},
           "control_interpretation": control or {"note": "not measured (pass --live-control)"},
           "cost": cost(a, control),
           "machine": {"os": os.name, "cpu_count": os.cpu_count()}}
    print(json.dumps(res, indent=2))
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / "benchmark.json").write_text(json.dumps(res, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
