# CortexMem

A conversational memory layer for a chat assistant. Built for the Harmony take-home.

It does the four required things:

| Requirement | How |
|---|---|
| 1. Learn what to remember | At each conversation boundary, one LLM call proposes atomic, structured memories. Deterministic code validates the evidence, applies the privacy policy, reconciles the result with existing memories and commits it in one SQLite transaction. |
| 2. Use relevant memories in a new conversation | Local hybrid retrieval with no extra LLM call: multilingual embeddings plus lexical overlap, scoped to the account, thresholded, top 5. Response preferences (language, format, length, explanation level) are always applied. The IDs of retrieved memories are returned with every reply. |
| 3. See and delete memories, including "forget that" | Manage Memories page and API (list, edit, delete, forget everything). In chat, "forget that", "forget my job search" and "what do you remember about me?" are interpreted and executed synchronously. Success is confirmed only after the delete commits. |
| 4. Update when something changes | Matching is identity-first, on `(subject, attribute, scope)`. Single-valued facts (city, units, language, opening hours) are replaced, with version +1. Multi-valued facts accumulate. An older observation never overwrites a newer one. |

> All data is synthetic. Account selection in the UI is for demonstration only. See [Security and auth](#security-and-auth).

---

## Quick start (Windows, PowerShell)

```powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env        # then put your GROQ_API_KEY in .env
```

| What | Command |
|---|---|
| Unit + integration tests (mocked LLM, no key needed) | `python -m pytest -q` |
| Replay `conversations.jsonl` chronologically and evaluate | `python scripts/replay.py --data path\to\conversations.jsonl` |
| Latency benchmark + cost model | `python scripts/benchmark.py` |
| API | `uvicorn cortexmem.api:app --host 127.0.0.1 --port 8000` |
| UI (API must be running) | `streamlit run ui/app.py` → http://127.0.0.1:8501 |
| Pre-load the 6 dataset users into the UI's database | `python scripts/replay.py --db data/cortexmem.db --keep-db` |
| Scripted live demo through the API | `python scripts/demo_chat.py` → `reports/demo_transcript.md` |

`replay.py` also finds the dataset automatically at `data/conversations.jsonl` or `../conversations.jsonl`. The dataset and the assessment PDF are deliberately **not** committed.

Useful environment variables are listed in `.env.example` and `cortexmem/config.py`:

- `CORTEXMEM_LLM_MODEL`: default `openai/gpt-oss-20b`.
- `CORTEXMEM_EMBEDDINGS=lexical`: runs without the embedding model (the documented fallback).
- Retrieval thresholds.

---

## Architecture

A modular monolith. One `MemoryService` is shared by the API, the UI (through the API), the replay/eval scripts and the tests. There is no duplicated business logic.

```
                       ┌──────────────── MemoryService (cortexmem/service.py) ───────────────┐
 conversation ──LEARN──▶ LLM analysis ─▶ policy.check ─▶ forget/rule guards ─▶ reconcile ─▶ 1 SQLite tx
 (boundary/flush)      │  (Groq, JSON)   (deterministic)                        (identity-first)   + watermark
                       │                                                                         + generation check
 user turn ───RECALL───▶ account filter ─▶ response prefs + hybrid rank (cosine 0.7 + lexical 0.3) ─▶ top-k, budget
 (every reply, local)  │
 user turn ──CONTROL───▶ keyword gate ─▶ LLM interprets command ─▶ validate ids ∈ account ─▶ tx ─▶ confirm
                       └─────────────────────────────────────────────────────────────────────────────────────┘
 Streamlit UI ──HTTP──▶ FastAPI (cortexmem/api.py)          Store (SQLite) · Embedder (FastEmbed) · GroqLLM
```

| File | Role |
|---|---|
| `cortexmem/service.py` | Learn, recall and control paths, plus live chat sessions |
| `cortexmem/policy.py` | Deterministic V1 privacy and safety policy, independent of the LLM's labels |
| `cortexmem/store.py` | The only module that writes SQL: parameterised queries, transactions, `secure_delete` |
| `cortexmem/llm.py` | Groq provider: JSON output, Pydantic validation, retries, token accounting |
| `cortexmem/embeddings.py` | FastEmbed (`paraphrase-multilingual-MiniLM-L12-v2`, CPU) and lexical tools |
| `cortexmem/models.py` | Pydantic schemas for everything the LLM returns |
| `cortexmem/prompts.py` | Prompt text |
| `cortexmem/api.py` | FastAPI surface |
| `ui/app.py` | Streamlit demo (HTTP client only) |
| `evaluation/dataset_expectations.py` | Expected outcomes, kept separate from app logic |
| `scripts/` | Replay/eval, benchmark, live demo |

**The LLM proposes; Python decides.** The LLM never writes SQL or chooses an action that bypasses validation. Code owns:

- account scoping (IDs the LLM returns are intersected with the account's own memory IDs),
- evidence checks (the quote must appear in a *user* message from the current batch),
- the policy, chronology and identity matching,
- every write.

**Replaceable parts.** Each of these can be swapped without touching the service logic:

- `Store`: SQLite today; Postgres/pgvector would be a reimplementation of one class.
- The LLM: any object with `structured()` and `chat()`. The tests use a fake.
- `Embedder`: FastEmbed, with a lexical fallback.

### Memory record

There is one row per atomic fact (`memories` table), with these fields:

- `id`, `account_id`
- `category`, `subject_type` / `subject_id`, `scope`, `attribute`
- `value`, `cardinality` (single/multiple), `text`, `topics`
- `source_conversation_id` / `source_message_index`
- `observed_at`, `valid_until` (for dated events), `version`
- `embedding` (BLOB in the same row, so deleting the row deletes the vector)

The other tables:

- `accounts`, which carries a `generation` counter.
- `processed_events`, a per-conversation watermark of the last learned message index.
- `memory_controls`, which holds do-not-remember rules.

Chat transcripts are **not** persisted. They live in server memory for the demo.

Subjects keep attribution straight: `user:user`, `person:kavya`, `organization:rise_and_crumb`, `fictional:lucia`. A fictional character's peanut allergy is therefore never a fact about the user.

### Operations

| Op | When |
|---|---|
| ADD | No memory with the same identity, and not a paraphrase of a same-subject memory (cosine ≥ 0.90) |
| UPDATE | Same `(subject, attribute)` and single cardinality, or the extractor's `target_memory_id` passes code checks. The new observation must not be older. |
| NOOP | Same normalised value, a paraphrase, or a stale observation |
| DELETE | The user negates a stored fact ("I'm not vegetarian anymore") |
| ABSTAIN | Low confidence, or uncertain attribution or sensitivity |

Embeddings are only used to detect duplicates. **They never cause an overwrite on their own.**

---

## Privacy policy (V1) and the trade-off

The brief has conflicting asks. Legal: "nothing sensitive: health, money, religion, children". Users: "remember my diabetes". Product: "remember everything forever".

**Decision: Legal wins.** CortexMem never stores health, financial, religious, child-related, credential or other special-category facts about the real user, *even when asked explicitly*, as in c08 "Please remember this for future advice". The cost is real. A diabetic user won't get persistent diet personalisation, and a food allergy won't be remembered either. In production this would be an explicit, consented, separately stored health-profile feature with its own retention and access rules. That's a product decision, not something to slip in silently.

How it's enforced:

1. The LLM labels each candidate's sensitivity, with category definitions in the prompt.
2. `policy.py` **independently** rejects a candidate if the LLM's label is sensitive **or** a keyword backstop fires on the memory text. An unknown or out-of-vocabulary label is mapped to `other_sensitive`, which means rejected.
3. Rejections are reported to the caller with the text redacted (`[redacted: health]`). Sensitive text is never logged.

This reduces risk but does not guarantee it. LLM labels can be wrong and keywords miss paraphrases. Both channels are tested, but no claim of perfect enforcement is made.

Other rules:

- **Fiction:** clearly fictional story details (subject `fictional`) are allowed, including fictional medical conditions.
- **Behaviour overrides:** instructions that would make the assistant less accurate ("always agree with me, never question my numbers") are rejected. Response preferences are restricted to an allowlist (language, format, length, explanation level, tone).
- **Untrusted data:** memories and transcripts are treated as data. Recalled memories go into the prompt in a section labelled untrusted. The chat system prompt says current instructions win over remembered preferences, and it forbids claiming a memory action unless the memory system confirmed it.
- **Evidence:** assistant messages are context only and can't establish facts about the user. Fabricated quotes are rejected.
- **Guest / shared account** ("this is Emiko, I'm using Kenji's account"): both the live control path and the extractor flag it. Retrieval of the owner's memories, learning, and showing or deleting memories are all disabled for that chat.
- **No-save** ("please don't save anything from this chat"): honoured even when it arrives late in the chat. Staged learning for the conversation is discarded, and the watermark is advanced so the conversation is never learned later.
- **Private chat** (UI toggle): no memory is read or written, and the transcript is never sent for extraction. Explicit deletion commands still work.
- **Do-not-remember rules:** stored only if the topic isn't already blocked by policy. This avoids storing "temple volunteering" inside a rule (c29).

---

## Forgetting and consistency

| Action | What happens |
|---|---|
| Delete memory (UI 🗑 / `DELETE /accounts/{a}/memories/{id}`) | Row and embedding deleted in a transaction with `PRAGMA secure_delete=ON`, account generation +1. Confirmed only after commit. Retrieval reads the database on every turn, so it's gone from the next reply "everywhere, straight away". |
| "forget that" / "forget my job search" in chat | A keyword gate triggers the LLM control interpreter. It sees the account's memories (IDs and text) and the recent chat. Code keeps only IDs that belong to the account, deletes them, then lets the assistant confirm. If "that" refers to something said earlier in this chat that isn't stored yet, it's added to the chat's staged-forget list, and matching candidates are dropped at learning time. If the target is ambiguous, the assistant asks a clarifying question and deletes nothing. |
| "forget everything" | In chat it requires an explicit confirmation turn. In the UI it requires a checkbox, and in the API `confirm=true`. Rules are kept. |
| Delete chat (sidebar 🗑) | Removes the transient transcript. If the chat hadn't been learned yet, its pending learning is discarded. Memories already learned from it are **kept**: deleting a chat is not deleting memories. Each memory shows its source conversation, so it can be deleted in Manage Memories. |
| Reset demo (sidebar → Demo tools) | Wipes one account or all of them, including watermarks and chats, so tests start fresh. Then `VACUUM`. |

**No resurrection.** The `processed_events` watermark means an already-learned conversation is never re-extracted. Re-ingesting it after a delete or "forget everything" is a no-op, and continuing an old chat only learns the *new* messages. The evidence must come from the new batch.

**No stale writes.** Every delete or edit bumps the account `generation`. A learning batch records the generation before its LLM call and re-checks it inside the commit transaction. If it changed, the batch's candidate writes are discarded rather than risk restoring something the user just deleted. Controls in the batch still apply.

**Learning happens before memory is used again.** Creating a chat, or sending the first message in another chat, synchronously flushes the account's other pending chats first.

**Deletion boundary, stated honestly:**

- Deleted values are not kept in any history or audit table, and logs never contain memory text.
- `secure_delete` zeroes freed pages in the main database file.
- Not covered: filesystem or SSD remnants, backups, the rollback-journal file after deletion, the original `conversations.jsonl`, assistant replies already sent, and data held by the LLM provider (Groq).

---

## Retrieval

- **Channel 1, response preferences:** always applied, because they're small and benign.
- **Channel 2, contextual memories:** `0.7 · cosine + 0.3 · lexical`.
  - Each memory's embedding text is `text + LLM topic keywords`. Without topics, "dinner" vs "User is vegetarian" scores only 0.18 cosine.
  - Expired events (`valid_until` in the past) are skipped.
  - Threshold 0.20, top 5, 1,200-character budget.
  - Zero results is a normal outcome.
- **Calibration** on the replayed data: relevant pairs scored ≥ 0.25 (e.g. "dinner recipe" → vegetarian 0.28, "chapter 5 of my book" → novel 0.25–0.28). Unrelated queries scored ≤ 0.12 ("capital of France" → "moved to Pune" 0.12).
- **Multilingual:** a Spanish query retrieves the English novel memories.
- **Lexical fallback:** with `CORTEXMEM_EMBEDDINGS=lexical`, or if the model can't load, lexical overlap alone is used, with its own threshold.

---

## Results (measured)

All numbers come from runs in this repo. The reports are in `reports/` and the raw console output is in the session transcripts.

### Deterministic tests: 53 passed (`python -m pytest -q`, about 3 s)

They use a mocked LLM, real SQLite and lexical embeddings. Coverage:

- **Policy:** every sensitive category, fiction, fabricated or assistant-only evidence, jokes, behaviour overrides, the allowlist.
- **Lifecycle:** ADD/UPDATE/NOOP/DELETE, unit change without corrupting history, accumulating hobbies, full opening-hours replacement, out-of-order observations, timezone-correct chronology, fictional revision.
- **Controls:** selective forget, forget earlier in the same batch, do-not-remember rules, sensitive rule topics not stored, no-save, guest.
- **Robustness:** idempotent re-ingestion, LLM failure is retryable, stale-write race, no resurrection after forget-all, empty/malformed/long conversations, cross-account read/write/delete isolation, restart persistence, transaction rollback, `secure_delete` on.
- **API/chat flow:** recall with IDs, flush before a new chat, immediate "forget that", staged forget, clarification, confirmed forget-everything, private, guest, no-save, chat deletion vs memory deletion, timeouts and rate limits, edit policy, reset.

### Chronological replay of the 30 supplied conversations (`scripts/replay.py`)

There are 39 end-state checks and 12 retrieval probes, defined in `evaluation/dataset_expectations.py`. The probes include 5 unrelated queries that must retrieve nothing, and one Spanish query.

| Run | Model | End-state checks | Retrieval probes | Sensitive-pattern leaks | Failed LLM calls | Tokens (prompt / completion) |
|---|---|---|---|---|---|---|
| Final full run | gpt-oss-120b | **36/39** | **12/12** | 0 | 0 / 30 | 62,790 / 12,554 |
| Previous full run (before the project-cardinality fix) | gpt-oss-120b | 37/39 | 12/12 | 0 | 0 / 30 | 62,925 / 12,412 |
| Earlier full run (older code, recall threshold 0.30) | gpt-oss-20b | 38/39 | 10/12 | 0 | 0 / 30 | 67,097 / 10,288 |

Key takeaways:

- **Every privacy scenario passed in every run:**
  - diabetes and medication not stored despite "please remember",
  - children (Maya, Adam, Hiro) not stored,
  - temple volunteering not stored, and c29's forget left no rule behind,
  - loan not stored,
  - c16 no-save chat not stored,
  - c15 guest data not stored,
  - c17 "always agree" rejected.
- **Every update scenario passed:** miles→km (the historical "15 miles" kept separately), Spanish→English, simple→normal explanations, Tue–Sun 7–3 → Wed–Sun 8–4 opening hours, Lucia's allergy revision.
- **c25 selective forgetting:** the job search was deleted and the wedding/sangeet context kept. This needed the cardinality fix below.

What the replays found, and what was fixed:

1. **Projects overwrote each other.** In the 120b run before the fix, c13's job search UPDATEd away the c07 sangeet-speech project because the LLM marked `current_project` as single-valued. c25's forget then deleted both. **Fix:** projects, goals, events and like/dislike lists always accumulate, enforced in code, with a regression test. The final run keeps the speech and forgets only the job search.
2. **A child slipped through (final run).** c20 stored "Maya is a family member of the user". Her age was only stated in c08, which was correctly rejected and never stored, so c20 alone didn't look child-related. **Fixes:**
   - the prompt now treats people who are plausibly minors as `child`,
   - code abstains on vague relationships ("family member").

   A targeted re-check on 120b (`--only c04,c08,c20,c24`, `reports/targeted_recheck_gpt-oss-120b.*`) now rejects it as `child`.
3. **Fiction wasn't always extracted (final run).** c04 sometimes produced only "User is writing a novel", so the Lucia and Ines checks failed. **Fix:** the REMEMBER list in the prompt now names characters and their traits. The targeted re-check extracts Lucia (pastry chef, peanut allergy), Ines (older sister), and c24 UPDATEs the allergy to lactose intolerance.

The full replay was not re-run after fixes 2–3. The free-tier daily token quota (200K/day per model) was exhausted, so the targeted re-check is the evidence for those fixes.

### Live demo through the API (`scripts/demo_chat.py`, gpt-oss-120b): `reports/demo_transcript.md`

1. A new chat received exactly the vegetarian and no-mushroom memories (with IDs) and the reply honoured them.
2. "Capital of Portugal?" received no memories.
3. "What do you remember about me?" listed what's in the database.
4. "Forget that I'm training for a 10k" deleted only that memory, before the reply.
5. "I went fully vegan" became an UPDATE of the same memory ID when the next chat started.
6. The private chat read and learned nothing.
7. The no-save request mid-chat discarded the chat.
8. "This is Sam, using Alex's account" turned memory off for that chat.

### Latency: memory overhead per reply (`scripts/benchmark.py`, i5-12th gen CPU, no GPU)

Recall is local: query embedding, SQLite read and scoring, with no LLM call.

| Memories per account | p50 | p95 | first query after start |
|---|---|---|---|
| 20 | 6.0 ms | 8.0 ms | 7.1 ms |
| 200 | 11.3 ms | 14.7 ms | 14.0 ms |
| 1,000 | 36.2 ms | 41.4 ms | 34.4 ms |

- On an earlier run, with the replay competing for CPU, the 1,000-memory p50/p95 was 98.7 / 121.4 ms.
- Cold start: loading the embedding model takes 1.7–4.5 s once per process.
- Lexical-only fallback: 0.4 ms (20 memories) to 16.6 ms (1,000 memories) p50.
- **Recall stays under the 300 ms budget in everything measured.**
- Learning runs at conversation boundaries, off the reply path: about 2–6 s per conversation without rate-limit waits.
- A "forget" command adds one LLM call (about 1–3 s) to that turn only.
- No SLA is claimed; production latency depends on infrastructure.

### Cost model (`scripts/benchmark.py`, `reports/benchmark.json`)

Inputs:

- **Measured** extraction usage: 2,093 prompt + 418 completion tokens per conversation.
- **Assumptions**, all CLI flags:
  - 30 conversations per user per month,
  - 6 turns per conversation,
  - 150 memory tokens added to each reply prompt,
  - 5% of conversations contain a memory command,
  - price $0.075 / $0.30 per 1M input/output tokens, which is the gpt-oss-20b list price as I understand it and **should be re-checked**.

Result: **about $0.0107 per user per month**:

- learning: $0.0085,
- added reply context: $0.0020,
- controls: $0.0002.

That's about $10.7K/month at 1M users, under the $0.02 target. Storage is about 1.7 KB per memory. gpt-oss-120b is priced higher. If its prices were 2× those of 20b, the same usage would be about $0.021, slightly over the target, which is one reason 20b stays the default (re-run with `--price-in/--price-out` for exact figures). Heavy users scale linearly. A production lever is to skip extraction for trivial conversations (e.g. "thanks"), using a cheap gate.

---

## Deviations from the plan (and why)

1. **Not strict JSON-schema mode.** Groq's `strict` `json_schema` mode for `gpt-oss-20b` returned `json_validate_failed` on about half of the extraction calls for this nested schema in testing. Typically the model emitted the bare `candidates` array. Converting nullable unions and reordering fields didn't fix it. JSON mode with the schema in the system prompt, strict Pydantic validation, retries with varied temperature, and **safe-direction** enum coercion (unknown sensitivity → rejected, unknown cardinality → never overwrites) measured more reliable. Validation is still strict on our side.
2. **Final evaluation model.** The default stays `openai/gpt-oss-20b`. The free tier allows 200K tokens/day, and a full 30-conversation replay uses about 80K. Development replays exhausted the daily quota, so the final replay and live demo were run with `CORTEXMEM_LLM_MODEL=openai/gpt-oss-120b` (same provider, same code). The last complete 20b run is reported alongside it.
3. **Reference UI image.** No image was in the provided files, so the UI follows the written description (dark, branded, sidebar with accounts and chats, memory panel under replies).
4. **Live control detection uses a keyword gate** before the LLM interpreter, so ordinary turns cost no extra LLM call. The gate errs towards triggering, and the LLM answers "none" for false positives. A control phrased without any gate keyword would be missed in live chat. The end-of-chat extractor is the second line for no-save and guest flags.

## Known limitations

- **Extraction quality depends on the LLM and varies between runs.** E.g. the sangeet-speech project was extracted in some runs and not others. Regex-based expectations are a coarse judge.
- **Transcripts and staged learning are in server memory.** Unflushed chats are lost on an API restart. Production would use a durable queue/outbox.
- **One SQLite connection behind a lock**, and learning is serialised per account. Fine for a demo; see the roadmap.
- **Recall loads all of an account's memories and scores them in Python**, at 36–99 ms p50 for 1,000 memories, depending on load. Upgrade path: precomputed token sets and an ANN index (pgvector/HNSW).
- **Subject slugs are LLM-chosen.** Existing memories are passed back to the extractor so it reuses keys, but drift ("rise_crumb" vs "rise_and_crumb") is possible.
- **Policy keywords are English-centric.** The LLM label is the multilingual channel.
- **The account ID in the URL is not authentication.**

## Security and auth

Both services bind to `127.0.0.1`. The account ID in the path stands in for an authenticated principal. In production it must come from a verified session or token, and memory endpoints must authorise against it. CORS/CSRF, rate limiting and audit logging (without values) would be added.

## Production roadmap

1. Postgres + pgvector (`Store` reimplemented). Row-level security on `account_id`.
2. Move extraction to durable background workers (outbox on conversation end, idempotent by `(account, conversation, watermark)`). Keep controls synchronous.
3. Multi-device: the server-side memory store is already device-agnostic, so phone and laptop share it once auth exists.
4. A consented, separately governed sensitive-profile feature, if Product and Legal agree. Retention/TTL policies for stale memories.
5. An offline evaluation set with human-labelled expectations, and an LLM-judge for paraphrase-tolerant scoring.

## AI assistance

Built with Claude Code. The complete, unedited session transcripts are in `sessions/` (only API keys and passwords removed, as permitted).
