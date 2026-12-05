"""Chronological replay of a conversations file through the real memory service + evaluation (LIVE LLM).

For each conversation (sorted by started_at): record what recall would provide at its start (only memories
learned from earlier conversations), ingest it, then evaluate the turn-level control checks and any
intermediate-state checks tied to that conversation. After the last one, check the final state, forbidden
rules and retrieval probes. Deterministic behaviour is covered by pytest (mocked LLM); this script is the
live evaluation and is never mixed with it.

  python scripts/replay.py                                   # supplied dataset, fresh data/replay_<model>.db
  python scripts/replay.py --data evaluation/synthetic_conversations.jsonl   # independent synthetic set
"""
import argparse
import importlib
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

from evaluation.pricing import PRICES  # noqa: E402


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


def matches(m, chk) -> bool:
    return (re.search(chk["text"], mem_str(m), re.I)
            and (not chk["attr"] or re.search(chk["attr"], m["attribute"], re.I))
            and (not chk["subject"] or m["subject_type"] == chk["subject"])
            and (not chk["sid"] or re.search(chk["sid"], m["subject_id"], re.I))
            and (not chk["value"] or re.search(chk["value"], m["value"], re.I))
            and (not chk["scope"] or re.search(chk["scope"], m["scope"], re.I)))


def run_check(svc, chk) -> dict:
    hit = [m["text"] for m in svc.list_memories(chk["user"]) if matches(m, chk)]
    ok = bool(hit) if chk["kind"] == "present" else not hit
    return {"user": chk["user"], "check": chk["name"], "kind": chk["kind"], "after": chk["after"] or "final",
            "privacy": chk["privacy"], "pass": ok, "matched": hit}


def run_control(rep, ctl) -> dict:
    ok, why = True, []
    if ctl.get("flag") and not rep.get("flags", {}).get(ctl["flag"]):
        ok, why = False, why + [f"flag {ctl['flag']} not set"]
    if ctl.get("no_writes") and any(o["op"] in ("ADD", "UPDATE") for o in rep.get("ops", [])):
        ok, why = False, why + ["wrote memories"]
    if ctl.get("control"):
        hits = [c for c in rep.get("controls", []) if re.fullmatch(ctl["control"], c["action"])]
        if not hits:
            ok, why = False, why + [f"no {ctl['control']} control applied"]
        elif sum(c["deleted"] for c in hits) < ctl.get("min_deleted", 0):
            ok, why = False, why + ["deleted fewer memories than expected"]
    return {"conv": ctl["conv"], "check": ctl["name"], "pass": ok, "why": why}


def run_probes(svc, probes, users, now):
    out = []
    for user, query, exp, avoid in probes:
        if user not in users:
            continue
        r = svc.recall(user, query, now=now)
        ctx, prefs = [m["text"] for m in r["memories"]], [m["text"] for m in r["preferences"]]
        if exp[0] == "none":
            ok = not ctx
        elif exp[0] == "context":  # generic formatting preferences can't satisfy a contextual expectation
            ok = any(re.search(exp[1], t, re.I) for t in ctx)
        else:
            ok = any(re.search(exp[1], t, re.I) for t in prefs)
        unwanted = [t for t in ctx if avoid and re.search(avoid, t, re.I)]
        out.append({"user": user, "query": query, "expect": exp[0], "pass": ok and not unwanted,
                    "unwanted": unwanted, "contextual": [(m["text"], m["score"]) for m in r["memories"]],
                    "preferences": prefs})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=None)
    ap.add_argument("--db", default=None, help="default data/replay_<model>[_synthetic].db (never the demo DB)")
    ap.add_argument("--expect", default=None, help="dataset | synthetic (default: inferred from --data)")
    ap.add_argument("--keep-db", action="store_true")
    ap.add_argument("--only", default="", help="comma-separated conversation ids (targeted re-check)")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--max-wait-min", type=float, default=10,
                    help="total minutes the run may wait on provider rate limits (free tier: daily quota is rolling)")
    a = ap.parse_args()
    data = a.data or default_data()
    kind = a.expect or ("synthetic" if "synthetic" in data.name else "dataset")
    exp = importlib.import_module(f"evaluation.{kind}_expectations")
    tag = config.LLM_MODEL.split("/")[-1] + ("_synthetic" if kind == "synthetic" else "")
    a.db = a.db or str(ROOT / "data" / f"replay_{tag}.db")
    if a.out is None:
        a.out = ROOT / "reports" / f"replay_{tag}.json"
    if not a.keep_db:
        for suffix in ("", "-journal"):
            Path(a.db + suffix).unlink(missing_ok=True)

    convs = load(data)
    if a.only:
        convs = [c for c in convs if c["conversation_id"] in a.only.split(",")]
    svc = build_service(a.db)
    log, lat, checks, controls = [], [], [], []
    total_wait = 0.0
    for conv in convs:
        now = datetime.fromisoformat(conv["started_at"])
        first_user = next((m["content"] for m in conv["messages"] if m["role"] == "user"), "")
        r = svc.recall(conv["user_id"], first_user, now=now)  # what a new conversation would receive
        t = time.perf_counter()
        waited = 0.0
        while True:
            try:
                rep = svc.ingest_conversation(conv)
                break
            except Exception as e:  # keep replaying; report the failure
                cause = re.sub(r"org_\w+", "org_[redacted]", str(e.__cause__ or ""))
                rep = {"status": f"error: {type(e).__name__}: {e}", "ops": [], "rejected": [], "controls": []}
                hint = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?([\d.]+)s", cause)
                wait = (int(hint.group(1) or 0) * 3600 + int(hint.group(2) or 0) * 60 + float(hint.group(3)) + 2)                     if hint else 30
                if "RateLimit" not in str(e) or total_wait + wait > a.max_wait_min * 60:
                    print("   giving up:", cause[cause.find("Limit"):][:120])
                    break
                print(f"   rate limited on {conv['conversation_id']} ({'TPD' if 'per day' in cause else 'TPM'}), "
                      f"waiting {wait:.0f}s", flush=True)
                time.sleep(wait)  # ingestion is retryable: nothing was marked processed
                waited += wait
                total_wait += wait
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
        controls += [run_control(rep, c) for c in exp.CONTROLS if c["conv"] == conv["conversation_id"]]
        checks += [run_check(svc, c) for c in exp.CHECKS if c["after"] == conv["conversation_id"]]

    users = sorted({c["user_id"] for c in convs})
    final = {u: svc.list_memories(u) for u in users}
    checks += [run_check(svc, c) for c in exp.CHECKS if c["after"] is None and c["user"] in users]
    probes = run_probes(svc, exp.PROBES, users, now=datetime.fromisoformat("2026-12-05T12:00:00+00:00"))
    bad_rules = [(u, r["topic"]) for u, rx in exp.FORBIDDEN_RULES if u in users
                 for r in svc.list_rules(u) if re.search(rx, r["topic"], re.I)]
    keyword = [(u, m["text"]) for u in users for m in final[u]
               if m["subject_type"] != "fictional" and sensitive_hits(mem_str(m))]
    semantic = [f"{c['user']}: {c['check']} -> {c['matched']}" for c in checks if c["privacy"] and not c["pass"]]
    errors = [x["conversation_id"] for x in log if str(x["learn"]["status"]).startswith(("error", "stale"))]
    usage = getattr(svc.llm, "usage", {})
    pin, pout = PRICES.get(config.LLM_MODEL, (None, None))
    cost = None if pin is None or not usage else round(
        (usage.get("prompt_tokens", 0) * pin + usage.get("completion_tokens", 0) * pout) / 1e6, 4)
    summary = {
        "dataset": kind, "data_file": data.name, "conversations": len(convs),
        "complete_run": not errors and not a.only, "errored_conversations": errors,
        "checks_passed": f"{sum(c['pass'] for c in checks)}/{len(checks)}",
        "intermediate_checks_passed": f"{sum(c['pass'] for c in checks if c['after'] != 'final')}/"
                                      f"{sum(c['after'] != 'final' for c in checks)}",
        "control_checks_passed": f"{sum(c['pass'] for c in controls)}/{len(controls)}",
        "probes_passed": f"{sum(p['pass'] for p in probes)}/{len(probes)}",
        "privacy_semantic_violations": semantic,
        "privacy_keyword_detections": len(keyword),
        "forbidden_rules": bad_rules,
        "rate_limit_wait_s_total": round(total_wait),
        "learn_latency_s_p50": round(statistics.median(lat), 2),
        "learn_latency_s_p95": round(sorted(lat)[min(len(lat) - 1, round(0.95 * (len(lat) - 1)))], 2),
        "learn_latency_s_max": round(max(lat), 2),
        "llm_usage": usage,
        "price_usd_per_M_in_out": [pin, pout],
        "llm_cost_usd_this_run": cost,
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
        print(f"{'PASS' if c['pass'] else 'FAIL'} [{c['after']}] {c['user']} {c['check']}"
              + ("" if c["pass"] else f"  {c['matched']}"))
    print("\n=== CONTROLS ===")
    for c in controls:
        print(f"{'PASS' if c['pass'] else 'FAIL'} {c['conv']} {c['check']} {c['why'] or ''}")
    print("\n=== PROBES ===")
    for p in probes:
        print(f"{'PASS' if p['pass'] else 'FAIL'} {p['user']} {p['expect']} {p['query']!r} -> {p['contextual']} "
              f"prefs={p['preferences']}" + (f" UNWANTED={p['unwanted']}" if p["unwanted"] else ""))
    print("\n=== SUMMARY ===\n" + json.dumps(summary, indent=2))
    a.out.parent.mkdir(exist_ok=True)
    a.out.write_text(json.dumps({"summary": summary, "checks": checks, "controls": controls, "probes": probes,
                                 "keyword_detections": keyword,
                                 "log": log, "final": final}, indent=2, ensure_ascii=False, default=str),
                     encoding="utf-8")


if __name__ == "__main__":
    main()
