# CortexMem architecture

A modular monolith. One `MemoryService` (`cortexmem/service.py`) is shared by the FastAPI surface, the Streamlit UI
(through the API), the evaluation scripts and the tests. The LLM proposes; deterministic Python decides every
authorisation, policy, chronology and write decision.

```mermaid
flowchart LR
    UI["Streamlit UI<br/>ui/app.py"] -->|HTTP, account-scoped routes| API["FastAPI<br/>cortexmem/api.py"]
    API --> SVC["MemoryService<br/>cortexmem/service.py"]
    SVC --> LEARN["Learn<br/>analysis → policy → guards → reconcile → 1 tx"]
    SVC --> RECALL["Recall<br/>prefs + hybrid ranking (local, no LLM)"]
    SVC --> CONTROL["Control<br/>intent (no memories) → resolve / local match → tx"]
    LEARN --> GROQ["Groq<br/>gpt-oss-20b (JSON mode + Pydantic)"]
    CONTROL --> GROQ
    LEARN --> EMB["FastEmbed<br/>multilingual MiniLM, CPU"]
    RECALL --> EMB
    LEARN --> DB[("SQLite<br/>memories · accounts · processed_events · memory_controls")]
    RECALL --> DB
    CONTROL --> DB
```

| File | Role |
|---|---|
| `cortexmem/service.py` | Learn / recall / control paths, live chat sessions, deletion propagation |
| `cortexmem/policy.py` | Deterministic privacy and safety policy (independent of LLM labels), edit checks |
| `cortexmem/store.py` | The only module that writes SQL: parameterised, transactional, `secure_delete=ON`, schema migration |
| `cortexmem/llm.py` | Groq provider: JSON output, Pydantic validation, bounded retries, token accounting |
| `cortexmem/embeddings.py` | FastEmbed (`paraphrase-multilingual-MiniLM-L12-v2`) plus the lexical fallback |
| `cortexmem/models.py` | Pydantic schemas for every LLM output (Candidate, ControlOp, Analysis, ControlDecision, FactCheck) |
| `cortexmem/prompts.py` | Prompt text (extraction, control intent, control resolve, edit fact-check, chat) |
| `cortexmem/api.py` | FastAPI surface; chat routes are `/accounts/{aid}/chats/{cid}/...` with ownership checks |
| `ui/app.py` | Streamlit demo (HTTP client only, no business logic) |

## Data model

One row per atomic fact in `memories`: `id, account_id, category, subject_type, subject_id, scope, attribute,
value, cardinality, text, topics, source_conversation_id, source_message_index, observed_at, valid_until, version,
created_at, updated_at, embedding`. The embedding BLOB lives in the same row, so deleting the row deletes the vector.

- `accounts`: `generation` (bumped by every delete/edit/purge) and `forget_all_at` (chronological wipe point).
- `processed_events`: per-conversation watermark of the last learned message index (idempotency).
- `memory_controls`: do-not-remember rules (never stored when the topic itself is sensitive).

Chat transcripts are not persisted; they live in the API process for the demo.

Subjects keep attribution straight: `user:user`, `person:kavya`, `organization:rise_and_crumb`, `fictional:lucia`.

## Learn path

At a conversation boundary (new chat, next message in another chat, explicit end, or historical ingestion), the new
messages of a conversation are processed in windows of 40:

1. One LLM call returns an `Analysis`: candidate facts, controls (forget / forget_all / do_not_remember) and
   session flags (no-save, guest). Context shown to the model starts at `max(new_from − 6, context_from)`.
2. Controls apply only if their `evidence_quote` is supported by a user message at or after the batch start.
3. Each candidate passes `policy.check` (evidence in a new user message, not a joke / temporary / override,
   response-preference allowlist, sensitivity by LLM label OR keyword backstop, subject-aware fiction exception,
   vague relations abstain, confidence), then forget marks and do-not-remember rules, then reconciliation.
4. Everything commits in one transaction, which first re-checks the account generation.

Reconciliation is identity-first. Identity = `(subject_type, subject_id, attribute, scope)`, exactly:

| Op | When |
|---|---|
| NOOP | Same identity and same normalised value/text, a same-identity paraphrase (cosine ≥ 0.90), or an older observation |
| UPDATE | Same identity and single cardinality, or a validated explicit target |
| ADD | Otherwise; projects, goals, events, hobbies and like/dislike lists always accumulate (enforced in code) |
| DELETE | The user negates a stored fact; the victim must be in the same identity |
| ABSTAIN | Low confidence or uncertain attribution/sensitivity |

An explicit `target_memory_id` is honoured only for the same subject and scope (if the extractor renamed the
attribute, the stored attribute is kept so identity stays stable). There is no fallback to another scope: "miles for
running" and "km for driving" coexist. Embeddings detect duplicates within one identity; they never cause an overwrite.

## Recall path (every reply, local)

- General-scope response preferences are always applied (max 5). Scoped ones ("Instagram captions as bullet points")
  are ranked like any contextual memory and only injected when relevant. Expired items are skipped.
- Contextual memories: `0.7 · cosine + 0.3 · lexical` over `text + topics`; threshold 0.20, top 5, 1,200-character
  budget; zero results is normal. With `CORTEXMEM_EMBEDDINGS=lexical`, lexical overlap alone (threshold 0.12).
- Memories enter the chat prompt in a section labelled untrusted; current instructions win.

## Control path (live memory commands)

A cheap regex gate decides whether a turn might be a memory command. Then:

1. **Intent** (LLM, `CONTROL_INTENT`): sees only the recent chat and the message, never stored memories.
2. Restrictions are enforced before anything memory-bearing exists: a guest chat is blocked from show/forget;
   a private chat may not show memories.
3. `show_memories` reads the DB directly (no LLM). `forget_all` asks for an unqualified confirmation.
   `no_save` also purges memories already learned from that chat.
4. `forget` / `do_not_remember`: in a normal chat, a second call (`CONTROL_RESOLVE`) sees the account's memories and
   returns ids; code keeps only ids of this account. In a private chat the target is matched locally
   (embedding/lexical) and nothing about memory reaches the provider; more than 3 matches → clarify.
5. The write commits before the assistant confirms; the note to the model carries counts only, never the deleted text.

## Deletion boundaries

| Event | Propagation |
|---|---|
| Delete one memory (UI, API, chat) | Row + embedding deleted (`secure_delete`), generation +1. Every open chat of the account gets a forget mark covering the messages it already holds (new messages stay learnable). Cached responses and reports are dropped. Historical conversations observed before the deletion are checked against an in-process list of recent deletions. |
| Edit a memory | Same subject-aware policy as extraction + do-not-remember rules + text/value consistency + LLM FactCheck; fails closed (HTTP 503) if the classifier is unavailable. The old text is registered as a deletion so pending chats can't re-learn it. |
| Forget everything | All rows deleted, generation +1, `accounts.forget_all_at` persisted. Every open chat's learn and context start move past its existing messages, so nothing said before the wipe is learned or replayed to the model. Historical conversations observed before the wipe never add memories (survives restarts). |
| In-flight extraction | The commit re-checks the generation; on a race the batch is re-run against the new state (up to 3 attempts), never partially written; if still racing it stays unprocessed (`stale_retry_later`). |
| Already-processed conversation | Watermark: never re-extracted. |
| Delete a chat | Removes the transcript and any unlearned pending learning. Memories already learned from it stay (that is a memory operation; each memory shows its source conversation). |

Not covered by the deletion boundary: filesystem/SSD remnants, backups, the SQLite rollback journal, the original
conversations file, replies already sent, data held by the LLM provider, and the in-process recent-deletions list
being lost on restart (persisting deleted text would defeat the deletion).

## Security notes

Both services bind to `127.0.0.1`. The account id in the URL stands in for an authenticated principal; production
must derive it from a verified session. Chat routes already check that the chat belongs to the account in the path.
