# Browser acceptance run (mock)

- Provider: RuleLLM (deterministic mock)
- Browser: Microsoft Edge (Playwright channel msedge), headless
- Result: **17/17 passed**

| # | Scenario | Result | Notes |
|---|---|---|---|
| 1 | Fresh account starts empty | PASS |  |
| 2 | Learn vegetarian + cilantro, recall in a new chat | PASS |  |
| 3 | Unrelated query gets no contextual memory | PASS |  |
| 4 | Diet update replaces vegetarian with vegan | PASS |  |
| 5 | Manage Memories shows provenance | PASS |  |
| 6 | Selective forget in chat removes only the target | PASS |  |
| 7 | Ambiguous forget asks for clarification and deletes nothing | PASS |  |
| 8 | Delete from the retrieval panel and from Manage Memories | PASS |  |
| 9 | Forget-all with pending learning does not resurrect | PASS |  |
| 10 | Private chat neither reads nor writes memory | PASS |  |
| 11 | Guest session cannot read or change owner memory | PASS |  |
| 12 | Sensitive data is refused via extraction and via edit | PASS |  |
| 13 | Switching accounts isolates memories and chats | PASS |  |
| 14 | Reruns and resubmits create no duplicates | PASS |  |
| 15 | Memories survive an API restart | PASS |  |
| 16 | Provider failure is reported truthfully | PASS |  |
| 17 | Deleting a chat keeps learned memories, discards unlearned ones | PASS |  |

## Stability

The final harness was run five times in a row (fresh acceptance DB each time), 17/17 each time. This file is the
fifth run, made after the account-selector label change ("1 memory" instead of "1 memories").

While the harness was being built it found three real UI defects, all fixed in `ui/app.py`:

1. "Create user" could be disabled while the name field still had focus, so the first click was lost.
2. Success/error notices vanished on the rerun that followed an action.
3. After an API restart, an open chat that no longer existed showed a raw 404 instead of a message.

The provider is mocked (`tests/acceptance/providers.py::RuleLLM`), so these results cover the UI, API, service and
database wiring, not extraction quality. Every provider input is traced to `data/acceptance_mock.trace.jsonl`
(not committed) and checked for private-chat and guest isolation.
