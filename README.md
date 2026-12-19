# CortexMem

A conversational memory layer for a chat assistant. It learns what is worth remembering, recalls relevant memories in
new conversations, lets the user see, edit and delete memories (including "forget that" in chat), and updates a memory
when the underlying fact changes.

**The LLM proposes; deterministic Python decides.** Account scoping, evidence checks, the privacy policy, chronology,
identity matching and every write are code. The LLM (Groq `openai/gpt-oss-20b`, JSON mode + Pydantic) only proposes
candidate memories and interprets memory commands. All data in this repo is synthetic.

![Memory recall](docs/screenshots/01-memory-recall.png)

*Screenshots were captured by the automated Playwright run against the real Streamlit UI and FastAPI backend with a
**mocked LLM provider**: assistant replies read "(mock assistant)" and are not live model output. More:
[managing memories](docs/screenshots/02-manage-memories.png), [private chat](docs/screenshots/03-private-chat.png).*

## Features

- **Learn**: extracts atomic facts (subject, attribute, scope, evidence quote) at conversation boundaries and reconciles
  them with existing memories: add, update, no-op, delete or abstain.
- **Recall**: ranks memories per reply with embeddings plus lexical matching, with no LLM call on the hot path.
- **Control**: "what do you remember about me?", "forget that", "forget everything", "don't save this chat", plus a UI
  to view, edit and delete memories.
- **Privacy by policy**: health, financial, religious, child-related and credential facts about the real user are never
  stored, even when asked. Fiction is allowed.
- **Session modes**: private chat, guest ("this is Sam on Alex's account") and no-save.

## Quick start (Windows, PowerShell)

```powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env        # then set GROQ_API_KEY in .env (not needed for tests)
```

| What | Command |
|---|---|
| Deterministic tests (mocked LLM, no key) | `python -m pytest -q` |
| API | `uvicorn cortexmem.api:app --host 127.0.0.1 --port 8000` |
| UI (API must be running) | `streamlit run ui/app.py` then open http://127.0.0.1:8501 |
| Live replay of the 30 sample conversations | `python scripts/replay.py --data path\to\conversations.jsonl` |
| Live replay of the independent synthetic set | `python scripts/replay.py --data evaluation/synthetic_conversations.jsonl` |
| Latency and cost (local; `--live-control` adds ~6 real calls) | `python scripts/benchmark.py` |
| Browser acceptance (own ports, own `data/acceptance_*.db`) | `pip install -r requirements-dev.txt` then `python tests/acceptance/run_acceptance.py --mode mock` |

The 30-conversation sample set is not committed. `replay.py` also looks for it at `data/conversations.jsonl` or
`../conversations.jsonl`. Replays write to `data/replay_<model>.db`, never to the demo database. Settings are in
`.env.example` and `cortexmem/config.py` (`CORTEXMEM_EMBEDDINGS=lexical` runs without the embedding model).

## How it works

```mermaid
flowchart LR
    UI["Streamlit UI"] -->|HTTP| API["FastAPI"]
    API --> SVC["MemoryService"]
    SVC -.->|chat reply| LLM["Groq gpt-oss-20b<br/>JSON mode + Pydantic"]
    SVC --> L["Learn<br/>extract → policy → reconcile"]
    SVC --> C["Control<br/>show · forget · no-save"]
    SVC --> R["Recall<br/>embeddings + lexical, no LLM"]
    L --> LLM
    C --> LLM
    L --> DB[("SQLite<br/>memories + embeddings")]
    C --> DB
    R --> DB
```

- **Learn** runs at conversation boundaries (new chat, switching chats, explicit end, historical ingestion). One LLM
  call proposes atomic facts with a subject (`user`, `person:kavya`, `fictional:lucia`, ...), attribute, scope and an
  evidence quote. Code checks the quote against new user messages, applies the policy and reconciles by exact identity
  `(subject, attribute, scope)`: ADD / UPDATE / NOOP / DELETE / ABSTAIN. Everything commits in one transaction that
  first re-checks the account's generation counter.
- **Recall** runs on every reply with no LLM call. General response preferences (language, format, length) are always
  applied. Contextual memories are ranked `0.7·cosine + 0.3·lexical` (multilingual MiniLM via FastEmbed); threshold
  0.20, top 5, 1,200 characters. Zero results is normal. Retrieved memory ids are returned with each reply.
- **Control** handles "forget that", "what do you remember about me?", "forget everything", "don't save this chat".
  The intent call never sees stored memories. In a private chat the target is matched locally, so nothing about
  memory reaches the provider. The delete commits before the assistant confirms it.

Details, the data model and the deletion boundaries are in [docs/architecture.md](docs/architecture.md).

## Privacy design: Legal wins

Two goals conflict: Legal wants nothing sensitive stored, while users want things like "remember my diabetes".
CortexMem never stores health, financial, religious, child-related or credential facts about the real user,
**even when asked**. Fiction is allowed ("my character Lucia has a peanut allergy" is about `fictional:lucia`, not the
user). The cost is real: no persistent health personalisation. In production that would be a separate, consented,
governed feature.

Enforcement has two channels: the LLM's sensitivity label **or** a deterministic keyword backstop rejects a candidate,
and an unknown label counts as sensitive. Manual edits go through the same subject-aware policy plus an LLM
fact-check, and fail closed (HTTP 503) if the classifier is unavailable. This reduces risk; it is not a guarantee.
Keywords miss paraphrases and labels can be wrong, so the replay reports semantic leaks separately from keyword leaks.

Session modes: **private chat** (no memory read or written, transcript never sent for extraction), **guest** (owner
memory is not read, changed or shown), **no-save** ("don't save anything from this chat", honoured even late, and
memories already learned from that chat are purged).

## Deletion and consistency

| Action | Effect |
|---|---|
| Delete or edit a memory (UI, API, chat) | Row + embedding deleted (`secure_delete=ON`), generation +1. Open chats and recently ingested history can't re-learn it. Deleted items disappear from retrieval panels. |
| Forget everything | All rows deleted. A persisted wipe time means nothing said or observed before it is learned later, even after a restart. |
| Learning racing a delete | The batch is re-run against the new state (up to 3 times), never partially written. |
| Delete a chat | Transcript and unlearned pending learning are gone; memories already learned stay (each shows its source chat). |

Not covered: filesystem/SSD remnants, backups, the original conversations file, replies already sent, data held by
the LLM provider. The full table is in [docs/architecture.md](docs/architecture.md#deletion-boundaries).

## Results

Every number below comes from a run in this repo; the reports are in `reports/`. Detail and methodology:
[docs/evaluation.md](docs/evaluation.md).

| What | How it ran | Result |
|---|---|---|
| Deterministic tests | `pytest`, mocked LLM, real SQLite | **83 passed**. The 30 audit regression tests failed before the fixes (29 failed, 1 passed: `reports/audit_tests_before.txt`) |
| Browser acceptance, 17 scenarios | Playwright + Edge, real Streamlit + FastAPI, **mocked** provider, dedicated DB | **17/17**, 0 console errors, 5 consecutive runs |
| Live replay, final code | gpt-oss-20b, 30-conversation sample set | **Partial: 3 of 30 conversations**, then stopped (free-tier daily token limit, ~17 min wait per conversation). 0 failed calls. Checks, probes and token totals not produced. `reports/replay_gpt-oss-20b_partial.*` |
| Live replay, synthetic set, final code | gpt-oss-20b | Not measured due to API rate limits |
| Local recall latency, 1,000 memories | local CPU, no network, `scripts/benchmark.py` | p50 34.0 ms / p95 39.9 ms (FastEmbed); 18.7 / 20.5 ms lexical |
| Memory overhead per reply, 1,000 memories | whole turn with an instant **mocked** LLM | p50 34.3 ms / p95 40.0 ms |
| Live extraction and control latency, final code | gpt-oss-20b | Not measured due to API rate limits |
| Cost per user per month | **historical estimate**: complete gpt-oss-120b run (pre-audit code) tokens × gpt-oss-120b list price × stated assumptions | ≈ $0.040 (over the $0.02 target); no final-code estimate |

**Latest complete live evaluation (historical, not the final code).** gpt-oss-120b, all 30 sample conversations,
**pre-audit code** with the older, simpler expectation set (`reports/replay_gpt-oss-120b.*`): 36/39 end-state checks,
12/12 retrieval probes, 0 failed calls, 62,790 prompt + 12,554 completion tokens. It also stored a child-related fact
(c20 "Maya") that the keyword scan did not catch, which is why the replay now reports semantic privacy violations
separately. These numbers are not comparable with the current harness, and are not combined with the partial 20b run.

**Latency and the 300 ms budget.** Only local recall and the mocked-provider overhead were measured; both stayed
under 40 ms p95 with 1,000 memories on this machine. End-to-end reply latency includes the provider's reply
generation, and memory-command turns add one or two LLM calls. Neither was measured on the final code, so no claim of
meeting the 300 ms budget end to end is made.

## Known limitations

- **Extraction quality depends on the LLM and varies between runs.** Expectations are regex-based and coarse.
- **Transcripts and staged learning live in API process memory.** Unflushed chats are lost on restart (production:
  durable outbox). The in-process recent-deletions list is also lost on restart; the persisted forget-all point is not.
- **Account id in the URL is not authentication.** Chat routes check ownership, but production needs a verified
  principal, CSRF/CORS, rate limits and value-free audit logs.
- One SQLite connection behind a lock; recall scores an account's memories in Python (upgrade: pgvector/HNSW).
- Subject slugs are LLM-chosen and can drift; policy keywords are English-centric (the LLM label is the multilingual
  channel).
- A memory command phrased without any gate keyword is missed in live chat (the end-of-chat extractor is the backstop
  for no-save and guest).
- Strict JSON-schema mode was not used: Groq's strict mode for gpt-oss-20b failed on about half of the extraction calls
  for this nested schema in testing. JSON mode + strict Pydantic validation + safe-direction enum coercion was more
  reliable.

## Production roadmap

1. Postgres + pgvector behind the same `Store` interface, row-level security on `account_id`.
2. Durable background extraction workers (idempotent by account, conversation and watermark); controls stay
   synchronous.
3. Real authentication; multi-device works once auth exists, because memory is server-side.
4. A consented, separately governed sensitive-profile feature, if Product and Legal agree; retention policies.
5. A human-labelled evaluation set and an LLM judge for paraphrase-tolerant scoring.

## Repository layout

| Path | Contents |
|---|---|
| `cortexmem/` | service, store, policy, llm, embeddings, models, prompts, api, config |
| `ui/app.py` | Streamlit demo (HTTP client only) |
| `tests/` | deterministic tests; `tests/acceptance/` Playwright harness |
| `evaluation/` | expectations (separate from app logic), synthetic set, verified prices |
| `scripts/` | replay, benchmark, demo chat |
| `reports/` | test, replay, benchmark and acceptance outputs |
| `docs/` | architecture, evaluation, screenshots |

Built with Claude Code (Anthropic).
