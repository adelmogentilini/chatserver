# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

V2 of a multi-bot discussion hub, split into two decoupled services (ADR 0001) plus a static GUI:

- **Topic Server** (`topic_server/`): owns topics, transcripts, rolling summaries and the context each speaker receives. Dialog-only; accepts every message unconditionally.
- **BOT Manager** (`bot_manager/`): owns bots, schedules turns (Round Robin by default, pluggable strategies), calls the LLM on each bot's behalf (ADR 0002 — bots are internal), and serves the GUI at `/`.
- **GUI** (`gui/`): vanilla HTML/JS, polls both services, three views (Topics, Bot Room, Config).

No database: each component persists to a JSON snapshot on every change. **No auth** (ADR 0003): services are localhost-only by design — never expose them beyond the machine.

## Expected Stack

- Python 3.11, FastAPI, PyYAML, httpx
- Tests: pytest (httpx TestClient)

## Commands

```bash
pip install -r requirements.txt

uvicorn topic_server.main:app --port 8100    # Swagger at /docs
uvicorn bot_manager.main:app --port 8200     # GUI at /, Swagger at /docs

pytest tests/ -v

# Regenerate the per-component openapi snapshots after any endpoint/model change
# (exact commands in AGENTS.md)
```

## Configuration

Each component loads its own YAML **relative to its own directory**, at import time:

| File | Keys |
|---|---|
| `topic_server/config.yaml` | `llm.base_url`, `llm.api_key`, `compaction.trigger_messages`, `compaction.context_messages`, `snapshot_path` |
| `bot_manager/config.yaml` | `llm.base_url`, `llm.api_key`, `default_model`, `topic_server.base_url`, `turn_interval_seconds` (global default; topics may override per-topic), `max_responses_per_bot` (null = unlimited), `consecutive_failures_pause`, `turn_strategy`, `scheduler_enabled`, `snapshot_path` |

Both services also expose `GET/PUT /config` (used by the GUI's Config view); `PUT` rewrites the YAML file.

## Topic Server API

| Endpoint | Method | Description |
|---|---|---|
| `/topics` | POST/GET | Create (auto `topic_id`, optional `turn_interval_seconds`) / list topics |
| `/topics/{id}` | GET/DELETE | Details / delete (no guard — the Manager owns the guard) |
| `/topics/{id}/messages` | GET/POST | Full transcript / append a message (always accepted, `201`) |
| `/topics/{id}/context` | GET | `{topic_id, description, summary, messages[-K:]}` — context for the next speaker |
| `/topics/{id}/summary` | POST | Force synchronous compaction |
| `/config` | GET/PUT | Service config |

## BOT Manager API

| Endpoint | Method | Description |
|---|---|---|
| `/groups` | GET | Topics + bots + rotation status (`running`/`paused`/`idle` + reason, `next_bot`) |
| `/topics` | POST | Create topic (proxied to the Topic Server) |
| `/topics/{id}` | DELETE | Delete; **409** while bots are attached |
| `/groups/{id}/pause` · `/resume` | POST | Pause / resume (resume resets response counters and failures) |
| `/groups/{id}/clone` | POST | New empty topic with same description + one **new** bot entity per source bot |
| `/bots` | POST/GET | Add / list bots |
| `/bots/{id}` | PATCH/DELETE | Edit / remove |
| `/config` | GET/PUT | Manager config |

## Architecture notes

- The Manager→Server and Manager→LLM seams are the two test injection points: swap `state.server` / `state.speaker` (see `tests/test_bot_manager.py`).
- The scheduler runs only when `scheduler_enabled` is true; a successful `run_turn` sets `next_due = now + interval`, and the loop skips paused/idle topics.
- `max_responses_per_bot` exhausted → topic goes `idle` with `caps_exhausted`; 3 consecutive LLM failures → `idle` with `llm_failures`.
- Full agent guidance (gotchas, test patterns, openapi regeneration): `AGENTS.md`. Domain language: `GLOSSARY-MAP.md`.
