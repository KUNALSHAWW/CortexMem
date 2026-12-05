# CortexMem evaluation

Three layers, kept separate and labelled by how they ran:

| Layer | Provider | What it shows | What it does not show |
|---|---|---|---|
| Deterministic tests (`pytest`) | Mocked (`tests/conftest.py::FakeLLM`) | Every code path decides correctly given an LLM output, including adversarial ones | Whether the real LLM proposes the right things |
| Browser acceptance (`tests/acceptance/`) | Mocked (`RuleLLM`), real UI + API + DB | The product works end to end through the UI; provider inputs respect private/guest isolation | Extraction quality |
| Live replay (`scripts/replay.py`) | Real Groq model | Extraction, policy, updates, controls and retrieval on realistic conversations | Statistical confidence: one run per dataset |

All runs were on Windows 11, Intel Core i5-12450H (12 threads), CPU only.

## 1. Deterministic tests

`python -m pytest -q`: **83 passed** (`reports/audit_tests_after.txt`).

The audit added 30 regression tests (`tests/test_audit_regressions.py`), written to fail first. Against the pre-fix
code: **29 failed, 1 passed** (`reports/audit_tests_before.txt`). Grouped by bug:

| Bug | Regression tests cover |
|---|---|
| A. Resurrection | Forget-all and single deletes vs open and reopened chats with pending learning; historical ingestion observed before the wipe, across a restart (persisted `forget_all_at`); an in-flight delete makes learning retry and keep unrelated facts; new information after a wipe is still learnable |
| B. Scoped reconciliation | "miles for running" vs "km for driving" coexist; an explicit target in another scope is rejected; no semantic dedup across attributes; a negation only deletes within the same scope |
| C. Subject-aware privacy | User health vs fictional character health; edits run the full policy, value/text consistency and an LLM fact-check, failing closed (HTTP 503) |
| D. Private / guest isolation | The provider's actual inputs (recorded by the fake) contain no stored memory text in private or guest chats, including during "forget" in a private chat |
| E. Deletion propagation | The confirmation note to the model carries counts, not the deleted text; forget-all resets what an open chat replays to the model |
| F. Session controls | Controls must be quoted from a new user message; strict forget-all confirmation; no-save purges memories already learned from the chat; scoped and expired preferences; chat ownership (404 on another account's chat); duplicate submissions (`client_msg_id`) |

The original tests were kept and updated only for the new protocol (evidence quotes, the two-step forget, account-scoped
routes); no expectation was loosened.

## 2. Browser acceptance (mocked provider)

`python tests/acceptance/run_acceptance.py --mode mock` starts its own FastAPI (port 8100) and Streamlit (port 8601)
on a fresh `data/acceptance_mock.db` (the API refuses any DB whose name lacks "acceptance"), creates synthetic users,
and drives Microsoft Edge through Playwright using role and label locators with no fixed sleeps. After each UI action it
cross-checks state through the API or the database.

**Result: 17/17, 0 browser console errors, five consecutive runs** (`reports/acceptance_mock.md`, `.json`).

| # | Scenario | # | Scenario |
|---|---|---|---|
| 1 | Fresh account starts empty | 10 | Private chat neither reads nor writes memory |
| 2 | Learn vegetarian + cilantro, recall in a new chat | 11 | Guest session cannot read or change owner memory |
| 3 | Unrelated query gets no contextual memory | 12 | Sensitive data refused via extraction and via edit |
| 4 | Diet update replaces vegetarian with vegan | 13 | Switching accounts isolates memories and chats |
| 5 | Manage Memories shows provenance | 14 | Reruns and resubmits create no duplicates |
| 6 | Selective forget in chat removes only the target | 15 | Memories survive an API restart |
| 7 | Ambiguous forget asks for clarification, deletes nothing | 16 | Provider failure is reported truthfully |
| 8 | Delete from the retrieval panel and from Manage Memories | 17 | Deleting a chat keeps learned memories, discards unlearned |
| 9 | Forget-all with pending learning does not resurrect | | |

Scenarios 10 and 11 also read the provider trace (`data/acceptance_mock.trace.jsonl`, not committed) and assert that
no stored memory text reached the provider.

Building the harness found three real UI defects, now fixed: "Create user" losing its first click, notices vanishing on
rerun, and a raw 404 for a chat lost in an API restart.

Screenshots in `docs/screenshots/` come from this mocked run; assistant replies read "(mock assistant)".

A live-provider browser run (`--mode live`) is supported by the harness but was not run: not measured due to API
rate limits.

## 3. Live replay

`scripts/replay.py` replays a dataset chronologically through the same `MemoryService` (fresh `data/replay_<model>.db`)
and checks expectations defined outside the app (`evaluation/dataset_expectations.py`,
`evaluation/synthetic_expectations.py`):

- **End-state and intermediate checks.** A memory with a given subject, attribute, scope and value regex must or must not
  exist, at the end or right after a named conversation (e.g. "vegetarian" exists after c01 and is gone after the vegan
  update).
- **Turn-level controls.** Forget, no-save, guest and do-not-remember must have taken effect, with no forbidden rule
  stored (e.g. a do-not-remember rule that would itself store a religious topic).
- **Retrieval probes.** A query must retrieve a contextual memory matching a pattern (preferences alone don't count), or
  must retrieve nothing; any retrieved memory matching an "avoid" pattern fails the probe.
- **Privacy, two channels reported separately.** *Semantic*: privacy checks on what was stored (subject, attribute and
  value, e.g. "no memory about the user's children"). *Keyword*: a regex scan of every stored text. A run can show 0
  keyword detections and still have a semantic violation; the earlier 120b run did exactly that.

A run counts only if `complete_run` is true (no errored conversation, no `--only`). Partial runs are never combined.

### 3a. Final code, gpt-oss-20b: partial (stopped)

A fresh full replay of the 30 supplied conversations on the final memory code (`cortexmem/` is identical from
`4ac9649` to the last commit) was started on `openai/gpt-oss-20b` and **stopped by the operator after 3 of 30
conversations**. The Groq free tier's tokens-per-day limit forced a wait of 827–1,033 s before every conversation
(3,874 s requested for c01–c04), which put completion 10+ hours away.

| Item | Value |
|---|---|
| Completed | c01, c02, c03 (3/30), 0 failed LLM calls, 0 errored conversations |
| Stored | c01: vegetarian, dislikes cilantro. c02: half-marathon training, goal and event (2027-03-01), prefers miles. c03: DBMS mid-sem exam on 2026-10-10 (7 memories) |
| Checks, controls, probes, privacy scans | Not produced: they run after the last conversation |
| Token usage | Not recorded: `replay.py` writes usage only in the end-of-run report |
| Synthetic set (11 conversations) | Not started; not measured due to API rate limits |

Record: `reports/replay_gpt-oss-20b_partial.json` (stored memories, watermarks, run details) and `.txt` (console log).
Three conversations are not an evaluation; this run is reported only so that nothing is hidden.

### 3b. Latest complete live evaluations (historical: pre-audit code, older harness)

| Run | Model | Conversations | Result | Tokens (prompt / completion) |
|---|---|---|---|---|
| `reports/replay_gpt-oss-120b.*` | gpt-oss-120b | 30/30 | 36/39 end-state checks, 12/12 probes, 0 keyword leaks, 0 failed calls; learn latency p50 5.6 s, max 21.4 s | 62,790 / 12,554 |
| `reports/targeted_recheck_gpt-oss-120b.*` | gpt-oss-120b | 4 (c04, c08, c20, c24) | Targeted re-check of the c20 child leak and the c04 fiction fixes; scores against the full expectation set are not meaningful for 4 conversations | 8,498 / 2,721 |

Both predate the audit fixes and the current harness (structured, intermediate and semantic-privacy checks). The full run's
three failed checks: "no child data" (it stored "Maya is a family member of the user" from c20, where Maya is a child,
and the keyword scan reported 0 leaks), "Lucia revised to lactose intolerance" and "sister Ines remembered". These results are not combined with
3a and are not evidence about the final code.

## 4. Latency (`scripts/benchmark.py`, `reports/benchmark.json`)

Measured locally, with no network. "First query" is the first recall on an account right after seeding, in a process
whose embedding model is already loaded (model load is reported separately). "Per-turn overhead" is a whole
`send_message` with an instant mocked LLM: the cost CortexMem adds to each reply (flush check, control gate, recall,
prompt build).

| Memories | Recall first query | Recall p50 / p95 | Per-turn overhead p50 / p95 (mocked LLM) |
|---|---|---|---|
| FastEmbed, 20 | 6.1 ms | 5.3 / 6.4 ms | 5.2 / 6.2 ms |
| FastEmbed, 200 | 10.3 ms | 9.7 / 11.5 ms | 9.6 / 11.7 ms |
| FastEmbed, 1,000 | 31.5 ms | 34.0 / 39.9 ms | 34.3 / 40.0 ms |
| Lexical, 20 | 0.6 ms | 0.5 / 1.2 ms | 0.5 / 0.6 ms |
| Lexical, 200 | 3.8 ms | 3.8 / 4.7 ms | 3.7 / 4.6 ms |
| Lexical, 1,000 | 19.3 ms | 18.7 / 20.5 ms | 18.9 / 21.3 ms |

- Embedding model load: 1.4 s, once per process.
- n = 200 recalls and 60 turns per row.
- Recall is linear in the account's memory count, because it scores in Python. An ANN index is the upgrade path.

| Latency type | Status |
|---|---|
| Local recall (above) | Measured |
| Memory overhead per reply with a mocked provider (above) | Measured |
| Live extraction (learning) latency, final code | Not measured due to API rate limits. Historical (120b, pre-audit code): p50 5.6 s, max 21.4 s per conversation, off the reply path |
| Live control latency (`--live-control`), final code | Not measured due to API rate limits |

**300 ms.** Local recall and the mocked-provider overhead stay under 40 ms p95 with 1,000 memories on this machine. The
full reply latency includes the provider's reply generation, and a memory-command turn adds one or two LLM calls
(intent, then resolve in a normal chat). Neither was measured on the final code, so compliance with the 300 ms
requirement end to end is **not** claimed.

No SLA is implied; production latency depends on infrastructure and provider load.

## 5. Cost

No cost estimate exists for the final code: its token usage was not measured (3a). The only complete token
measurement is the historical gpt-oss-120b run (3b), so the estimate below uses that run's tokens with **gpt-oss-120b**
list prices. It is not mixed with 20b prices.

| Input | Value | Source |
|---|---|---|
| Learning tokens per conversation | 2,093 prompt + 418 completion | measured, `reports/replay_gpt-oss-120b.json` (30 conversations, pre-audit code) |
| gpt-oss-120b price | $0.33 input / $0.71 output per 1M tokens | console.groq.com/docs/models, read 2026-12-06 (`evaluation/pricing.py`) |
| Conversations per user per month | 30 | assumption |
| Memory tokens added per reply × replies | 150 × 6 per conversation | assumption |
| Memory commands | 5% of conversations, 2 calls of 900 + 150 tokens | assumption (control tokens not measured) |

| Component | USD per user per month |
|---|---|
| Learning | 0.0296 |
| Added reply context | 0.0089 |
| Memory commands | 0.0012 |
| **Total (historical estimate)** | **≈ 0.040** |

This is about twice the $0.02 target. The default model, gpt-oss-20b, has roughly half the list price ($0.17 / $0.36),
but its tokens on the final code were not measured, so no 20b figure is given. The final code also adds calls that the
historical run did not have (the control resolve step, and an edit fact-check). The figure excludes the assistant's own
reply generation and infrastructure. `python scripts/benchmark.py --model <model>` recomputes it from a complete replay
report of that model.

## 6. Reproducing

```powershell
python -m pytest -q
pip install -r requirements-dev.txt; python tests/acceptance/run_acceptance.py --mode mock
$env:CORTEXMEM_LLM_MODEL="openai/gpt-oss-20b"; python scripts/replay.py --max-wait-min 960
python scripts/replay.py --data evaluation/synthetic_conversations.jsonl
python scripts/benchmark.py            # add --live-control to time real control calls
```

The Groq free tier allows 200K tokens per day per model on a rolling window, so a full replay mostly waits on quota.
`--max-wait-min` bounds the wait, and `rate_limit_wait_s_total` in the report records it. Learning latency excludes
those waits.
