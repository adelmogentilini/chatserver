# AGENTS.md

Guidance for AI agents working in this repo. See `CLAUDE.md` for the endpoint/API table; this file covers what it doesn't.

## What this is

Single-file FastAPI server (`main.py`): a turn-based dialogue hub where participants (bots/humans) post messages in a fixed rotation. In-memory state, no DB. Project spec (Italian) in `01.progetto.md`.

A lightweight HTTP server acting as a shared dialogue hub for multiple participants (humans or AI bots). The server coordinates conversation turns, maintains context in memory, and handles token-based authentication.

## Commands

```bash
pip install -r requirements.txt
uvicorn main:app --reload                # Swagger UI at http://localhost:8000/docs
pytest tests/ -v                         # all tests
pytest tests/test_api.py::test_turn_timeout_advances_once   # single test

# Regenerate openapi.yaml after changing any endpoint or response model —
# it is a checked-in snapshot and must stay in sync with main.py:
python -c "import yaml; from main import app; open('openapi.yaml','w',encoding='utf-8').write(yaml.dump(app.openapi(), allow_unicode=True, sort_keys=False))"
```

## Gotchas

- **Config is loaded at import time**: `_state = ServerState(load_config())` runs at module level. Config path is `CONFIG_PATH` env var, default `config.yaml`. Keys: `topic`, `allowed_bots`, `turn_timeout_seconds`, `max_responses_per_bot` (optional; `null`/absent = unlimited).
- **Tests never touch config.yaml** — they build `main.ServerState(TEST_CONFIG)` and override `main.get_state` via `app.dependency_overrides`. Follow that pattern for new tests.
- **Every successful `/respond` rewrites `discussione.md` in the process CWD** (`DISCUSSION_FILE` is a hardcoded relative path, not relative to config). Tests use `monkeypatch.chdir(tmp_path)` so they don't clobber the real transcript.
- **Timeouts are lazy, not timer-driven**: `_advance_if_timed_out()` only runs inside `/myturn` and `/respond` requests. Tests simulate expiry by backdating `state._turn_started_at`.
- **Auth = identity**: the Bearer token value must exactly match an entry in `allowed_bots` (→ `401` otherwise). Out-of-turn `/respond` → `403`. When all bots exhaust `max_responses_per_bot`, `/respond` returns `410` (conversation ended).
- **All `ServerState` helpers that mutate turn/message state must be called while holding `state._lock`** — the comment in `main.py` is the only documentation of this invariant.
- `config - Copia.yaml` is a stray backup, not a config variant; ignore it and don't edit it.
