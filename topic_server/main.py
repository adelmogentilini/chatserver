from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field
import httpx
import json
import logging
import os
import threading
import uuid
import yaml
from datetime import datetime, timezone

log = logging.getLogger("topic_server")


def load_config(path: str | None = None) -> dict:
    path = path or os.getenv("CONFIG_PATH") or os.path.join(os.path.dirname(__file__), "config.yaml")
    path = os.path.abspath(path)
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    base = os.path.dirname(path)
    if cfg.get("snapshot_path"):
        cfg["snapshot_path"] = os.path.join(base, cfg["snapshot_path"])
    cfg["_config_path"] = path
    return cfg


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_topic_id() -> str:
    return uuid.uuid4().hex[:12]


class ServerState:
    """Holds every topic, its transcript and its rolling summary.

    Invariant: all helpers that mutate state must be called while holding
    ``_lock`` — the same rule the v1 server documented.
    """

    def __init__(self, cfg: dict) -> None:
        self.llm: dict = cfg.get("llm") or {}
        compaction = cfg.get("compaction") or {}
        self.trigger_messages: int = int(compaction.get("trigger_messages", 20))
        self.context_messages: int = int(compaction.get("context_messages", 5))
        self.snapshot_path: str | None = cfg.get("snapshot_path")
        self.config_path: str | None = cfg.get("_config_path")
        # topic_id -> {topic_id, description, turn_interval_seconds, created_at,
        #              messages: [{from, text, timestamp}], summary, summarized_count}
        self.topics: dict[str, dict] = {}
        self._summarizing: set[str] = set()
        self._lock = threading.Lock()
        # Injectable for tests: (existing_summary, new_messages) -> summary
        self._summarize = self._openai_summarize
        self._load_snapshot()

    # -- persistence -------------------------------------------------------

    def _load_snapshot(self) -> None:
        if not self.snapshot_path or not os.path.exists(self.snapshot_path):
            return
        with open(self.snapshot_path, encoding="utf-8") as f:
            data = json.load(f)
        self.topics = data.get("topics", {})

    def _snapshot(self) -> None:
        # Must be called while holding _lock.
        if not self.snapshot_path:
            return
        tmp = self.snapshot_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"topics": self.topics}, f, ensure_ascii=False)
        os.replace(tmp, self.snapshot_path)

    # -- compaction --------------------------------------------------------

    def _maybe_compact(self, topic_id: str) -> None:
        # Must be called while holding _lock.
        topic = self.topics[topic_id]
        pending = len(topic["messages"]) - topic["summarized_count"]
        if pending < self.trigger_messages or topic_id in self._summarizing:
            return
        self._summarizing.add(topic_id)
        threading.Thread(target=self._run_compaction, args=(topic_id,), daemon=True).start()

    def _run_compaction(self, topic_id: str) -> None:
        try:
            self.compact(topic_id)
        except Exception:  # noqa: BLE001 — keep the server alive on LLM errors
            log.exception("compaction failed for topic %s", topic_id)
        finally:
            with self._lock:
                self._summarizing.discard(topic_id)

    def compact(self, topic_id: str) -> str:
        """Refresh the rolling summary with every message not yet summarized."""
        with self._lock:
            topic = self.topics[topic_id]
            new_messages = topic["messages"][topic["summarized_count"]:]
            summary = self._summarize(topic["summary"], new_messages)
            topic["summary"] = summary
            topic["summarized_count"] = len(topic["messages"])
            self._snapshot()
        return summary

    def _openai_summarize(self, existing_summary: str, messages: list[dict]) -> str:
        transcript = "\n".join(f"{m['from']}: {m['text']}" for m in messages)
        instruction = (
            "Summarize the discussion below. Reply in the same language as the "
            "discussion. Keep the participants' key positions, decisions taken "
            "and open questions.\n"
        )
        if existing_summary:
            instruction += f"\nExisting summary (extend it, do not restart from scratch):\n{existing_summary}\n"
        instruction += f"\nDiscussion:\n{transcript}"
        body = {
            "messages": [{"role": "user", "content": instruction}],
        }
        with httpx.Client(timeout=60) as client:
            resp = client.post(
                self.llm["base_url"].rstrip("/") + "/chat/completions",
                json=body,
                headers=_auth_headers(self.llm.get("api_key")),
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"].strip()


def _auth_headers(api_key: str | None) -> dict:
    if not api_key:
        return {}
    return {"Authorization": f"Bearer {api_key}"}


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------

class TopicCreate(BaseModel):
    description: str = Field(examples=["Discutere di trading su EURUSD."])
    turn_interval_seconds: int | None = Field(
        default=None, ge=1, examples=[90],
        description="Optional per-topic override of the BOT Manager's global turn interval.",
    )


class TopicOut(BaseModel):
    topic_id: str = Field(examples=["a1b2c3d4e5f6"])
    description: str
    turn_interval_seconds: int | None
    message_count: int
    summary: str
    summarized_count: int
    created_at: str


class Message(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: str = Field(alias="from", examples=["bot_scalper"])
    text: str = Field(examples=["Vedo un pattern di revisione al rialzo."])
    timestamp: str


class MessageIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: str = Field(alias="from", examples=["bot_scalper"])
    text: str = Field(min_length=1, examples=["Vedo un pattern di revisione al rialzo."])


class ContextOut(BaseModel):
    topic_id: str
    description: str
    summary: str
    messages: list[Message]


class ServiceConfig(BaseModel):
    llm: dict
    compaction: dict


_state: ServerState | None = None


def init_state(cfg: dict) -> ServerState:
    global _state
    _state = ServerState(cfg)
    return _state


init_state(load_config())


def get_state() -> ServerState:
    assert _state is not None
    return _state


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

_tags = [
    {"name": "topics", "description": "Create, list, inspect and delete topics."},
    {
        "name": "dialog",
        "description": (
            "Append messages and read transcripts/contexts. Messages are accepted "
            "unconditionally: turn control lives in the BOT Manager, not here."
        ),
    },
    {"name": "config", "description": "Read and update this service's configuration."},
]

app = FastAPI(
    title="Topic Server",
    description=(
        "Multi-topic dialog store for bot discussions.\n\n"
        "Owns topics, transcripts, rolling summaries and the context each speaker "
        "should see. It never decides who speaks or when — that is the BOT Manager's job."
    ),
    version="2.0.0",
    openapi_tags=_tags,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.post("/topics", response_model=TopicOut, status_code=201, summary="Create a topic", tags=["topics"])
def create_topic(body: TopicCreate, state: ServerState = Depends(get_state)):
    topic = {
        "topic_id": new_topic_id(),
        "description": body.description,
        "turn_interval_seconds": body.turn_interval_seconds,
        "created_at": utc_now(),
        "messages": [],
        "summary": "",
        "summarized_count": 0,
    }
    with state._lock:
        state.topics[topic["topic_id"]] = topic
        state._snapshot()
    return _topic_out(topic)


@app.get("/topics", response_model=list[TopicOut], summary="List all topics", tags=["topics"])
def list_topics(state: ServerState = Depends(get_state)):
    with state._lock:
        return [_topic_out(t) for t in state.topics.values()]


@app.get("/topics/{topic_id}", response_model=TopicOut, summary="Topic details", tags=["topics"])
def get_topic(topic_id: str, state: ServerState = Depends(get_state)):
    with state._lock:
        topic = state.topics.get(topic_id)
        if topic is None:
            raise HTTPException(status_code=404, detail="Unknown topic")
        return _topic_out(topic)


@app.delete("/topics/{topic_id}", status_code=204, summary="Delete a topic", tags=["topics"])
def delete_topic(topic_id: str, state: ServerState = Depends(get_state)):
    with state._lock:
        if topic_id not in state.topics:
            raise HTTPException(status_code=404, detail="Unknown topic")
        del state.topics[topic_id]
        state._snapshot()


@app.get("/topics/{topic_id}/messages", response_model=list[Message], summary="Full transcript", tags=["dialog"])
def get_messages(topic_id: str, state: ServerState = Depends(get_state)):
    with state._lock:
        topic = state.topics.get(topic_id)
        if topic is None:
            raise HTTPException(status_code=404, detail="Unknown topic")
        return list(topic["messages"])


@app.post(
    "/topics/{topic_id}/messages",
    response_model=Message,
    status_code=201,
    summary="Append a message",
    description="Accepted unconditionally — no turn check. May trigger background compaction.",
    tags=["dialog"],
)
def post_message(topic_id: str, body: MessageIn, state: ServerState = Depends(get_state)):
    with state._lock:
        topic = state.topics.get(topic_id)
        if topic is None:
            raise HTTPException(status_code=404, detail="Unknown topic")
        msg = {"from": body.from_, "text": body.text, "timestamp": utc_now()}
        topic["messages"].append(msg)
        state._snapshot()
        state._maybe_compact(topic_id)
    return msg


@app.get(
    "/topics/{topic_id}/context",
    response_model=ContextOut,
    summary="Context for the next speaker",
    description="The rolling summary plus the most recent messages of the topic.",
    tags=["dialog"],
)
def get_context(topic_id: str, state: ServerState = Depends(get_state)):
    with state._lock:
        topic = state.topics.get(topic_id)
        if topic is None:
            raise HTTPException(status_code=404, detail="Unknown topic")
        return {
            "topic_id": topic_id,
            "description": topic["description"],
            "summary": topic["summary"],
            "messages": topic["messages"][-state.context_messages:],
        }


@app.post(
    "/topics/{topic_id}/summary",
    response_model=ContextOut,
    summary="Force compaction now",
    description="Synchronously refreshes the rolling summary with every pending message.",
    tags=["dialog"],
)
def force_summary(topic_id: str, state: ServerState = Depends(get_state)):
    with state._lock:
        if topic_id not in state.topics:
            raise HTTPException(status_code=404, detail="Unknown topic")
    state.compact(topic_id)
    return get_context(topic_id, state)


@app.get("/config", response_model=ServiceConfig, summary="Read configuration", tags=["config"])
def get_config(state: ServerState = Depends(get_state)):
    return {
        "llm": state.llm,
        "compaction": {
            "trigger_messages": state.trigger_messages,
            "context_messages": state.context_messages,
        },
    }


@app.put("/config", response_model=ServiceConfig, summary="Update configuration", tags=["config"])
def put_config(body: ServiceConfig, state: ServerState = Depends(get_state)):
    with state._lock:
        state.llm = body.llm
        state.trigger_messages = int(body.compaction.get("trigger_messages", state.trigger_messages))
        state.context_messages = int(body.compaction.get("context_messages", state.context_messages))
        if state.config_path:
            with open(state.config_path, "w", encoding="utf-8") as f:
                yaml.safe_dump(
                    {
                        "llm": state.llm,
                        "compaction": {
                            "trigger_messages": state.trigger_messages,
                            "context_messages": state.context_messages,
                        },
                        "snapshot_path": "topic_server_state.json",
                    },
                    f,
                    allow_unicode=True,
                    sort_keys=False,
                )
    return get_config(state)


def _topic_out(topic: dict) -> dict:
    return {
        "topic_id": topic["topic_id"],
        "description": topic["description"],
        "turn_interval_seconds": topic["turn_interval_seconds"],
        "message_count": len(topic["messages"]),
        "summary": topic["summary"],
        "summarized_count": topic["summarized_count"],
        "created_at": topic["created_at"],
    }
