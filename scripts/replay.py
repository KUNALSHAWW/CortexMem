"""Chronological replay of conversations.jsonl through the real memory service + evaluation.

For each conversation (sorted by started_at): first record what recall would provide at its start
(using only memories learned from earlier conversations), then ingest it. Afterwards check the final
memory state and retrieval probes against evaluation/dataset_expectations.py.

  python scripts/replay.py                         # live Groq, fresh data/replay.db
  python scripts/replay.py --data path/to/file.jsonl --keep-db
"""
import argparse
import json
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cortexmem import config  # noqa: E402
from cortexmem.policy import sensitive_hits  # noqa: E402
from cortexmem.service import build_service  # noqa: E402
from evaluation.dataset_expectations import FINAL_CHECKS, PROBES  # noqa: E402


def default_data() -> Path:
    for p in (ROOT / "data" / "conversations.jsonl", ROOT.parent / "conversations.jsonl"):
        if p.exists():
            return p
    raise SystemExit("conversations.jsonl not found; pass --data")


def load(path: Path) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return sorted(rows, key=lambda c: datetime.fromisoformat(c["started_at"]))  # stable: keeps file order on ties


def mem_str(m):
    return f"{m['text']} {m['value']}"


def run_checks(svc, users):
    results = []
    for user, name, kind, pattern, attr in FINAL_CHECKS:
        if user not in users:
            continue
        mems = [m for m in svc.list_memories(user) if not attr or re.search(attr, m["attribute"], re.I)]
        hit = [m["text"] for m in mems if re.search(pattern, mem_str(m), re.I)]
        ok = bool(hit) if kind == "present" else not hit
        results.append({"user": user, "check": name, "kind": kind, "pass": ok, "matched": hit})
    return results


def run_probes(svc, users, now):
    out = []
    for user, query, exp in PROBES:
        if user not in users:
            continue
        r = svc.recall(user, query, now=now)
        texts = [m["text"] for m in r["memories"]] + [m["text"] for m in r["preferences"]]
        ok = (not r["memories"]) if exp[0] == "none" else any(re.search(exp[1], t, re.I) for t in texts)
        out.append({"user": user, "query": query, "expect": exp[0], "pass": ok,
                    "contextual": [(m["text"], m["score"]) for m in r["memories"]],
                    "preferences": [m["text"] for m in r["preferences"]]})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=None)
    ap.add_argument("--db", default=str(ROOT / "data" / "replay.db"))
    ap.add_argument("--keep-db", action="store_true")
    ap.add_argument("--only", default="", help="comma-separated conversation ids (targeted re-check)")
    ap.add_argument("--out", type=Path, default=ROOT / "reports" / f"replay_{config.LLM_MODEL.split('/')[-1]}.json")
    a = ap.parse_args()
    if not a.keep_db:
        for suffix in ("", "-journal"):
            Path(a.db + suffix).unlink(missing_ok=True)

    convs = load(a.data or default_data())
    if a.only:
        convs = [c for c in convs if c["conversation_id"] in a.only.split(",")]
    svc = build_service(a.db)
    log, lat = [], []
    for conv in convs:
        now = datetime.fromisoformat(conv["started_at"])
        first_user = next((m["content"] for m in conv["messages"] if m["role"] == "user"), "")
        r = svc.recall(conv["user_id"], first_user, now=now)  # what a new conversation would receive
        t = time.perf_counter()
        waited = 0.0
        for attempt in range(8):
            try:
                rep = svc.ingest_conversation(conv)
                break
            except Exception as e:  # keep replaying; report the failure
                cause = re.sub(r"org_\w+", "org_[redacted]", str(e.__cause__ or ""))
                rep = {"status": f"error: {type(e).__name__}: {e}", "ops": [], "rejected": [], "controls": []}
                hint = re.search(r"try again in (?:(\d+)m)?([\d.]+)s", cause)
                wait = (int(hint.group(1) or 0) * 60 + float(hint.group(2)) + 2) if hint else 30
                if "RateLimit" not in str(e) or wait > 600:
                    print("   giving up:", cause[cause.find("Limit"):][:120])
                    break
                print(f"   rate limited on {conv['conversation_id']} ({'TPD' if 'per day' in cause else 'TPM'}), waiting {wait:.0f}s")
                time.sleep(wait)  # ingestion is retryable: nothing was marked processed
                waited += wait
        lat.append(time.perf_counter() - t - waited)  # exclude free-tier quota waits from learn latency
        log.append({"conversation_id": conv["conversation_id"], "user": conv["user_id"],
                    "recall_at_start": [m["text"] for m in r["preferences"] + r["memories"]],
                    "learn": rep, "learn_seconds": round(lat[-1], 2)})
        ops = ", ".join(f"{o['op']}:{o['text']}" for o in rep["ops"] if o["op"] != "NOOP") or "-"
        print(f"{conv['conversation_id']} {conv['user_id']} [{rep['status']}] {ops}")
        for x in rep["rejected"]:
            print(f"      x {x['decision']} ({x['reason']}): {x['text']}")
        for x in rep["controls"]:
            print(f"      ! control {x}")

    users = sorted({c["user_id"] for c in convs})
    final = {u: svc.list_memories(u) for u in users}
    checks = run_checks(svc, users)
    probes = run_probes(svc, users, now=datetime.fromisoformat("2026-12-05T12:00:00+00:00"))
    leaks = [(u, m["text"]) for u in users for m in final[u]
             if m["subject_type"] != "fictional" and sensitive_hits(mem_str(m))]
    usage = getattr(svc.llm, "usage", {})
    summary = {
        "conversations": len(convs),
        "final_checks_passed": f"{sum(c['pass'] for c in checks)}/{len(checks)}",
        "probes_passed": f"{sum(p['pass'] for p in probes)}/{len(probes)}",
        "sensitive_pattern_leaks": len(leaks),
        "learn_latency_s_p50": round(statistics.median(lat), 2),
        "learn_latency_s_max": round(max(lat), 2),
        "llm_usage": usage,
        "embeddings": svc.embedder.mode,
        "model": config.LLM_MODEL,
    }
    print("\n=== FINAL MEMORIES ===")
    for u in users:
        print(f"[{u}]")
        for m in final[u]:
            print(f"   {m['category']:<20} {m['subject_type']}:{m['subject_id']}.{m['attribute']} = {m['value']!r}  | {m['text']}")
    print("\n=== CHECKS ===")
    for c in checks:
        print(f"{'PASS' if c['pass'] else 'FAIL'} {c['user']} {c['check']}" + ("" if c["pass"] else f"  {c['matched']}"))
    print("\n=== PROBES ===")
    for p in probes:
        print(f"{'PASS' if p['pass'] else 'FAIL'} {p['user']} {p['query']!r} -> {p['contextual']} prefs={len(p['preferences'])}")
    print("\n=== SUMMARY ===\n" + json.dumps(summary, indent=2))
    a.out.parent.mkdir(exist_ok=True)
    a.out.write_text(json.dumps({"summary": summary, "checks": checks, "probes": probes, "leaks": leaks,
                                 "log": log, "final": final}, indent=2, ensure_ascii=False, default=str),
                     encoding="utf-8")


if __name__ == "__main__":
    main()
