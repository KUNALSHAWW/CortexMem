"""Recall latency (cold/warm p50/p95) and a transparent cost model. No LLM calls.

  python scripts/benchmark.py
Cost inputs come from the measured token usage in reports/replay_report.json (run scripts/replay.py first);
prices and usage assumptions are CLI flags so they can be checked and changed.
"""
import argparse
import json
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cortexmem import config  # noqa: E402
from cortexmem.embeddings import Embedder  # noqa: E402
from cortexmem.service import MemoryService, embed_text  # noqa: E402
from cortexmem.store import Store  # noqa: E402

TOPICS = ["running", "cooking", "novel", "bakery", "travel", "music", "garden", "coding", "finance-free", "family"]
QUERIES = ["suggest a quick dinner", "plan my long run", "help with chapter 3", "write an instagram caption",
           "what should I pack for Udaipur", "explain transactions simply", "capital of France?", "gift ideas",
           "¿qué cocino hoy?", "how do magnets work"]


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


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
    load_s = time.perf_counter() - t0
    out = {"mode": emb.mode, "model_load_s": round(load_s, 2), "by_memory_count": {}}
    with tempfile.TemporaryDirectory() as d:
        svc = MemoryService(Store(str(Path(d) / "b.db")), llm=None, embedder=emb)
        for n in sizes:
            acct = f"bench{n}"
            seed(svc, acct, n)
            t = time.perf_counter()
            svc.recall(acct, "first query after start")
            cold_ms = (time.perf_counter() - t) * 1000
            lat = []
            for i in range(reps):
                t = time.perf_counter()
                svc.recall(acct, QUERIES[i % len(QUERIES)])
                lat.append((time.perf_counter() - t) * 1000)
            out["by_memory_count"][n] = {"first_query_ms": round(cold_ms, 1), "p50_ms": round(statistics.median(lat), 1),
                                         "p95_ms": round(pct(lat, 95), 1), "max_ms": round(max(lat), 1)}
        svc.store.conn.close()
    return out


def cost(a) -> dict:
    rep = ROOT / "reports" / f"replay_{a.report_model}.json"
    if not rep.exists():
        return {"note": "run scripts/replay.py first for measured token usage"}
    s = json.loads(rep.read_text(encoding="utf-8"))["summary"]
    u, n = s["llm_usage"], s["conversations"]
    pin, pout = u["prompt_tokens"] / n, u["completion_tokens"] / n
    learn = a.convs * (pin * a.price_in + pout * a.price_out) / 1e6
    control = a.convs * a.control_rate * (a.control_in * a.price_in + a.control_out * a.price_out) / 1e6
    context = a.convs * a.turns * a.context_tokens * a.price_in / 1e6  # memory text added to each reply prompt
    total = learn + control + context
    return {"measured_tokens_per_conversation": {"prompt": round(pin), "completion": round(pout)},
            "assumptions": {"conversations_per_user_month": a.convs, "turns_per_conversation": a.turns,
                            "memory_context_tokens_per_turn": a.context_tokens, "control_turn_rate": a.control_rate,
                            "price_per_M_in": a.price_in, "price_per_M_out": a.price_out},
            "usd_per_user_month": {"learning": round(learn, 5), "controls": round(control, 5),
                                   "added_reply_context": round(context, 5), "total": round(total, 5)},
            "usd_per_month_at_1M_users": round(total * 1e6), "target_per_user": 0.02,
            "storage_note": "~1.7 KB/memory incl. 384-d float32 embedding; 50 memories/user ~ 85 KB"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="20,200,1000")
    ap.add_argument("--reps", type=int, default=200)
    ap.add_argument("--convs", type=float, default=30, help="conversations per user per month")
    ap.add_argument("--turns", type=float, default=6, help="user turns per conversation")
    ap.add_argument("--context-tokens", type=float, default=150, help="memory tokens added per reply")
    ap.add_argument("--control-rate", type=float, default=0.05, help="share of conversations with a memory command")
    ap.add_argument("--control-in", type=float, default=900)
    ap.add_argument("--control-out", type=float, default=150)
    ap.add_argument("--price-in", type=float, default=0.075, help="USD per 1M input tokens (verify current Groq price)")
    ap.add_argument("--report-model", default="gpt-oss-120b", help="which replay report to read token usage from")
    ap.add_argument("--price-out", type=float, default=0.30, help="USD per 1M output tokens (verify current Groq price)")
    a = ap.parse_args()
    random.seed(7)
    sizes = [int(x) for x in a.sizes.split(",")]
    res = {"fastembed": bench("fastembed", sizes, a.reps), "lexical": bench("lexical", sizes, a.reps), "cost": cost(a)}
    print(json.dumps(res, indent=2))
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / "benchmark.json").write_text(json.dumps(res, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
