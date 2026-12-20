# Two-process split over REST

V1 was a single-file FastAPI server mixing turn management with topic storage. V2 splits it into two independently running services — the **Topic Server** (topics, transcripts, context building) and the **BOT Manager** (bots, turn scheduling, LLM calls) — as two uvicorn processes in one repo, communicating only over REST. Turn control exists *only* in the Manager; the Topic Server's dialog APIs accept messages unconditionally.

## Considered Options

- One process, two routers with a Python-level interface: rejected — the decoupling seam would be cosmetic.
- Three processes with a frontend build step (Vite/React): rejected — overkill for a static, dependency-free GUI served by the Manager.

## Consequences

- The Topic Server is usable standalone: anything on the machine can post messages to it. By design (see ADR 0003).
- Each component is independently restartable; its state survives via its own JSON snapshot.
