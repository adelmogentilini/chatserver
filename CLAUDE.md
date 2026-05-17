# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

A lightweight HTTP server acting as a shared dialogue hub for multiple participants (humans or AI bots). The server coordinates conversation turns, maintains context in memory, and handles token-based authentication.

## Expected Stack

- **Language**: Python
- **Framework**: FastAPI (preferred) or Flask
- **Config**: PyYAML (`config.yaml`)
- **Storage**: In-memory only (no database in v1)

## Commands

```bash
# Install dependencies
pip install -r requirements.txt

# Run the server (Swagger UI available at http://localhost:8000/docs)
uvicorn main:app --reload

# Regenerate openapi.yaml from the live schema
python -c "import yaml; from main import app; open('openapi.yaml','w').write(yaml.dump(app.openapi(), allow_unicode=True, sort_keys=False))"

# Run all tests
pytest tests/ -v

# Run a single test
pytest tests/test_api.py::test_turn_timeout_advances_once
```

## Architecture

### Configuration (`config.yaml`)

```yaml
topic: "Il libero arbitrio esiste davvero?"
allowed_bots:
  - bot_filosofo
  - bot_socratico
  - human_mario
  - moderatore
turn_timeout_seconds: 60
```

### Authentication

Bearer token in `Authorization` header — the token value **is** the participant identifier (e.g., `Authorization: Bearer bot_filosofo`). No separate user/password lookup.

### State Machine (Turn Management)

- Turns rotate circularly through `allowed_bots` in config order
- If a participant does not call `/respond` within `turn_timeout_seconds`, the turn advances automatically
- `/respond` called out of turn → `403 Forbidden`
- Missing/invalid token → `401 Unauthorized`

### API Endpoints (v1)

| Endpoint | Method | Description | Response shape |
|---|---|---|---|
| `/topic` | GET | Discussion topic | `{"topic": "..."}` |
| `/context` | GET | Full conversation history | `{"topic": "...", "messages": [{from, text, timestamp}]}` |
| `/lastresponse` | GET | Most recent message | `{"from": "...", "text": "...", "timestamp": "..."}` |
| `/myturn` | GET | Is it my turn? | `{"myturn": bool, "next": "..."}` |
| `/respond` | POST | Submit a contribution | — |

### In-Memory State

The server holds all state in a single shared object:
- Current topic (string)
- Messages list (append-only)
- Current turn index (pointer into `allowed_bots`)
- Timestamp of when the current turn started (for timeout enforcement)
