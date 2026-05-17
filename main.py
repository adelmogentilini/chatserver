from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
import os
import threading
import yaml
from datetime import datetime, timezone


def load_config(path: str | None = None) -> dict:
    path = path or os.getenv("CONFIG_PATH", "config.yaml")
    with open(path) as f:
        return yaml.safe_load(f)


DISCUSSION_FILE = "discussione.md"


class ServerState:
    def __init__(self, cfg: dict) -> None:
        self.topic: str = cfg["topic"]
        self.allowed_bots: list[str] = cfg["allowed_bots"]
        self.turn_timeout_seconds: int = cfg["turn_timeout_seconds"]
        self.max_responses_per_bot: int | None = cfg.get("max_responses_per_bot")
        self.messages: list[dict] = []
        self._response_counts: dict[str, int] = {bot: 0 for bot in self.allowed_bots}
        self._conversation_complete: bool = False
        self._idx: int = 0
        self._turn_started_at: datetime = datetime.now(timezone.utc)
        self._lock = threading.Lock()

    # All helpers must be called while holding _lock.

    def _is_available(self, bot: str) -> bool:
        if self.max_responses_per_bot is None:
            return True
        return self._response_counts.get(bot, 0) < self.max_responses_per_bot

    def _advance_if_timed_out(self) -> None:
        elapsed = (datetime.now(timezone.utc) - self._turn_started_at).total_seconds()
        if elapsed >= self.turn_timeout_seconds:
            self._advance()

    def _advance(self) -> None:
        n = len(self.allowed_bots)
        for _ in range(n):
            self._idx = (self._idx + 1) % n
            if self._is_available(self._current()):
                self._turn_started_at = datetime.now(timezone.utc)
                return
        self._conversation_complete = True
        self._turn_started_at = datetime.now(timezone.utc)

    def _current(self) -> str:
        return self.allowed_bots[self._idx]

    def _next(self) -> str:
        return self.allowed_bots[(self._idx + 1) % len(self.allowed_bots)]

    def _write_discussion_md(self) -> None:
        lines = [f"# {self.topic}\n"]
        for msg in self.messages:
            ts = msg["timestamp"][:19].replace("T", " ")
            lines.append(f"**[{ts}] {msg['from']}**: {msg['text']}\n")
        with open(DISCUSSION_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))


_state = ServerState(load_config())


def get_state() -> ServerState:
    return _state


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------

class TopicResponse(BaseModel):
    topic: str = Field(examples=["Il libero arbitrio esiste davvero?"])


class Message(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: str = Field(alias="from", examples=["bot_filosofo"])
    text: str = Field(examples=["Penso, dunque sono."])
    timestamp: str = Field(examples=["2024-01-15T10:30:00+00:00"])


class ContextResponse(BaseModel):
    topic: str = Field(examples=["Il libero arbitrio esiste davvero?"])
    messages: list[Message]


class MyTurnResponse(BaseModel):
    myturn: bool = Field(examples=[True])
    next: str = Field(examples=["bot_socratico"])


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

_tags = [
    {
        "name": "conversation",
        "description": "Read-only endpoints — return the current topic and message history.",
    },
    {
        "name": "turns",
        "description": (
            "Turn-management endpoints. Requires a Bearer token whose value equals "
            "the participant's identifier (e.g. `Authorization: Bearer bot_filosofo`)."
        ),
    },
]

app = FastAPI(
    title="Multi-Agent Dialog Server",
    description=(
        "Lightweight HTTP hub for turn-based dialogue between multiple participants "
        "(humans or AI bots).\n\n"
        "**Authentication** — protected endpoints expect `Authorization: Bearer <participant-id>`. "
        "The token value *is* the participant identifier; unknown tokens receive `401`.\n\n"
        "**Turn order** — participants respond in the circular order defined by `allowed_bots` in "
        "`config.yaml`. Calling `/respond` out of turn returns `403`. If a participant exceeds "
        "`turn_timeout_seconds` the turn advances automatically on the next request."
    ),
    version="1.0.0",
    openapi_tags=_tags,
)


def get_participant(
    authorization: str | None = Header(default=None),
    state: ServerState = Depends(get_state),
) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Unauthorized")
    token = authorization.removeprefix("Bearer ")
    if token not in state.allowed_bots:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return token


@app.get(
    "/topic",
    response_model=TopicResponse,
    summary="Get discussion topic",
    tags=["conversation"],
)
def get_topic(state: ServerState = Depends(get_state)):
    return {"topic": state.topic}


@app.get(
    "/context",
    response_model=ContextResponse,
    summary="Get full conversation history",
    tags=["conversation"],
)
def get_context(state: ServerState = Depends(get_state)):
    with state._lock:
        return {"topic": state.topic, "messages": list(state.messages)}


@app.get(
    "/lastresponse",
    response_model=Message,
    summary="Get the most recent message",
    description="Returns the last message posted by any participant. `404` if no messages exist yet.",
    tags=["conversation"],
    responses={404: {"description": "No messages yet"}},
)
def get_lastresponse(state: ServerState = Depends(get_state)):
    with state._lock:
        if not state.messages:
            raise HTTPException(status_code=404, detail="No messages yet")
        return state.messages[-1]


@app.get(
    "/myturn",
    response_model=MyTurnResponse,
    summary="Check if it is the caller's turn",
    description=(
        "Returns whether the authenticated participant is the current speaker. "
        "`next` is always the participant who follows the current turn holder."
    ),
    tags=["turns"],
    responses={401: {"description": "Missing or unknown Bearer token"}},
)
def get_myturn(
    participant: str = Depends(get_participant),
    state: ServerState = Depends(get_state),
):
    with state._lock:
        state._advance_if_timed_out()
        return {"myturn": participant == state._current(), "next": state._next()}


class RespondBody(BaseModel):
    text: str = Field(examples=["Penso, dunque sono."])


@app.post(
    "/respond",
    response_model=Message,
    status_code=201,
    summary="Submit a contribution",
    description=(
        "Posts the caller's message to the shared context and advances the turn. "
        "Returns `403` if it is not the caller's turn."
    ),
    tags=["turns"],
    responses={
        401: {"description": "Missing or unknown Bearer token"},
        403: {"description": "Not your turn"},
    },
)
def respond(
    body: RespondBody,
    participant: str = Depends(get_participant),
    state: ServerState = Depends(get_state),
):
    with state._lock:
        if state._conversation_complete:
            raise HTTPException(status_code=410, detail="Conversation has ended")
        state._advance_if_timed_out()
        if participant != state._current():
            raise HTTPException(status_code=403, detail="Not your turn")
        msg = {
            "from": participant,
            "text": body.text,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        state.messages.append(msg)
        state._response_counts[participant] += 1
        state._write_discussion_md()
        state._advance()
    return msg
