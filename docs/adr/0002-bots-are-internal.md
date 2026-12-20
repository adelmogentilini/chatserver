# Bots are internal

V1 bots were external processes that authenticated with a Bearer token and polled `/myturn`/`/respond`. V2 has no external bot protocol: the **BOT Manager** calls the OpenAI-compatible LLM on each bot's behalf, composing the request from the bot's personality + prompt + the topic's context, and posts the result to the Topic Server. Per-bot `model`/`server` overrides only make sense under this model.

## Considered Options

- Keeping external bot participants (v1 style): rejected — per-bot model/server configuration and scheduler-driven turns would be meaningless.
- A hybrid protocol: rejected for v2 for simplicity, but kept within reach.

## Consequences

- The Manager keeps a `BotSpeaker` adapter seam: an internal-LLM implementation now, so a future "external bot with an API" can be added as another adapter without touching the scheduler.
- The v1 endpoints `/myturn` and `/respond` are removed; v2 is a breaking release and the v1 tests are rewritten.
