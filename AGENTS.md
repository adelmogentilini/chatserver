# AGENTS.md

Guidance for AI agents working in this repo. See `CLAUDE.md` for the endpoint tables; this file covers what it doesn't. The domain language lives in `GLOSSARY-MAP.md` → `topic_server/GLOSSARY.md` + `bot_manager/GLOSSARY.md`; architectural whys in `docs/adr/`.

## What this is

V2 of the dialog hub, split into **two decoupled services** (ADR 0001), plus a static GUI (ADR 0002 = bots are internal, the Manager calls the LLM for them):

- `topic_server/` — FastAPI store for topics, transcripts, rolling summaries, context building. **No turn logic**: every `POST .../messages` is accepted unconditionally.
- `bot_manager/` — owns bots, runs the turn scheduler (Round Robin by default, pluggable via `STRATEGIES`), calls the LLM through the `BotSpeaker` seam, serves `gui/` at `/`.
- Breaking v2: the v1 `main.py`, `/myturn`, `/respond` and token auth are gone (ADR 0003: no auth — **never expose these services beyond localhost**).

## Commands

```bash
pip install -r requirements.txt

# Topic Server (port 8100)          # BOT Manager (port 8200, serves the GUI)
uvicorn topic_server.main:app --port 8100
uvicorn bot_manager.main:app --port 8200

pytest tests/ -v                                        # all tests
pytest tests/test_bot_manager.py::test_clone_group_creates_new_entities_and_empty_topic

# Regenerate the checked-in openapi snapshots after changing any endpoint
# or response model — one per component, must stay in sync with the code:
python -c "import yaml; from topic_server.main import app; open('topic_server/openapi.yaml','w',encoding='utf-8').write(yaml.dump(app.openapi(), allow_unicode=True, sort_keys=False))"
python -c "import yaml; from bot_manager.main import app; open('bot_manager/openapi.yaml','w',encoding='utf-8').write(yaml.dump(app.openapi(), allow_unicode=True, sort_keys=False))"
```

## Gotchas

- **Config is loaded at import time** in both components: `_state = init_state(load_config())` runs at module level. `load_config` resolves `snapshot_path` **relative to the component's own directory**, not the CWD (the v1 `discussione.md` CWD bug is fixed by this).
- **Tests never touch the real configs** — they build `ServerState`/`ManagerState` from `TEST_*_CONFIG` in `tests/conftest.py` and override `get_state` via `app.dependency_overrides`. `scheduler_enabled: False` keeps the background scheduler thread out of tests.
- **The Manager talks to the Topic Server only through `state.server`** (a `ServerClient`); tests swap in `FakeServer`. Same for the LLM: swap `state.speaker` with a `BotSpeaker` subclass. Never call `httpx` directly inside `ManagerState`.
- **All `ServerState`/`ManagerState` helpers that mutate state must be called while holding `state._lock`** — carried over from v1, still the only documentation of the invariant.
- **Compaction runs in a background thread** once pending messages ≥ `compaction.trigger_messages`. Tests either force it synchronously (`POST /topics/{id}/summary`) or inject `state._summarize`. The transcript is never truncated — compaction only advances `summarized_count`.
- **Caps → Idle, Resume resets**: when every bot in a group reaches `max_responses_per_bot` the topic idles; `POST /groups/{id}/resume` clears counters, failures and pauses. 3 consecutive LLM failures also auto-idle a topic (`consecutive_failures_pause`).
- **`DELETE /topics/{id}` on the Manager returns 409 while bots are attached**; the Topic Server's own `DELETE` has no such guard (it doesn't know about bots). Deleting topics is a Manager-only flow for the GUI.
- **Per-topic `turn_interval_seconds` lives in the topic record** (Topic Server); the Manager reads it via `GET /topics` and falls back to its global default.
- The Manager polls `GET /topics` every ~5s (`sync_topics`) to discover topics created elsewhere; a successful `run_turn` schedules the next one at `now + interval`.
- `config - Copia.yaml` is a stray v1 backup, not a config variant; ignore it and don't edit it.
- `discussione.md` is the frozen v1 transcript — historical only, nothing in v2 reads or writes it.
