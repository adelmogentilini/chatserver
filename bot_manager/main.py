from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
import httpx
import json
import logging
import os
import threading
import time
import uuid
import yaml
from datetime import datetime, timezone

log = logging.getLogger("bot_manager")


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


# ---------------------------------------------------------------------------
# Topic Server client
# ---------------------------------------------------------------------------

class ServerClient:
    """Thin REST client for the Topic Server. Swap it wholesale in tests."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def _request(self, method: str, path: str, **kw) -> httpx.Response:
        resp = httpx.request(method, self.base_url + path, timeout=60, **kw)
        if resp.status_code >= 400:
            detail = None
            try:
                detail = resp.json().get("detail")
            except Exception:  # noqa: BLE001
                pass
            status = resp.status_code
            raise ServerError(status, detail or resp.text)
        return resp

    def list_topics(self) -> list[dict]:
        return self._request("GET", "/topics").json()

    def get_topic(self, topic_id: str) -> dict:
        return self._request("GET", f"/topics/{topic_id}").json()

    def create_topic(self, description: str, turn_interval_seconds: int | None = None) -> dict:
        body = {"description": description}
        if turn_interval_seconds is not None:
            body["turn_interval_seconds"] = turn_interval_seconds
        return self._request("POST", "/topics", json=body).json()

    def delete_topic(self, topic_id: str) -> None:
        self._request("DELETE", f"/topics/{topic_id}")

    def get_context(self, topic_id: str) -> dict:
        return self._request("GET", f"/topics/{topic_id}/context").json()

    def post_message(self, topic_id: str, from_: str, text: str) -> dict:
        return self._request(
            "POST", f"/topics/{topic_id}/messages", json={"from": from_, "text": text}
        ).json()


class ServerError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ---------------------------------------------------------------------------
# Bot speaker seam (ADR 0002: bots are internal; external bots plug in here)
# ---------------------------------------------------------------------------

class BotSpeaker:
    """Produces what a bot says, given its context. Adapter seam for future
    external-bot APIs: add a new implementation, register it, nothing else
    changes."""

    def speak(self, bot: dict, context: dict) -> str:  # pragma: no cover - interface
        raise NotImplementedError


class InternalBotSpeaker(BotSpeaker):
    """Calls the OpenAI-compatible LLM on the bot's behalf."""

    def __init__(self, llm_cfg: dict, default_model: str) -> None:
        self.llm_cfg = llm_cfg
        self.default_model = default_model

    def speak(self, bot: dict, context: dict) -> str:
        base_url = bot.get("server") or self.llm_cfg.get("base_url")
        model = bot.get("model") or self.default_model
        system = f"{bot.get('personality') or ''}\n\n{bot.get('prompt') or ''}".strip()
        user = self._render_context(bot, context)
        with httpx.Client(timeout=120) as client:
            resp = client.post(
                base_url.rstrip("/") + "/chat/completions",
                json={"model": model, "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ]},
                headers=self._headers(context, self.llm_cfg.get("api_key")),
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"].strip()

    @staticmethod
    def _render_context(bot: dict, context: dict) -> str:
        lines = [f"Topic: {context['description']}"]
        if context.get("summary"):
            lines.append(f"\nSummary of the discussion so far:\n{context['summary']}")
        lines.append("\nRecent messages:")
        for msg in context.get("messages", []):
            lines.append(f"{msg['from']}: {msg['text']}")
        lines.append(
            f"\nYou are {bot['name']}. Write your next contribution, in the same "
            "language as the discussion. Reply with the message text only."
        )
        return "\n".join(lines)


    @staticmethod
    def _headers(context: dict, api_key: str | None) -> dict:
        """Request headers. OpenCode Go requires a stable x-opencode-session
        per conversation (topic) — without it the endpoint answers
        400 MissingSessionID. Other OpenAI-compatible servers ignore it."""
        headers = {"User-Agent": "dialog-hub/2.0"}
        if context.get("topic_id"):
            headers["x-opencode-session"] = f"dialoghub-{context['topic_id']}"
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers


# ---------------------------------------------------------------------------
# Turn strategies (pluggable)
# ---------------------------------------------------------------------------

class TurnStrategy:
    name = "base"

    def next_index(self, current: int, count: int) -> int:  # pragma: no cover
        raise NotImplementedError


class RoundRobin(TurnStrategy):
    name = "round_robin"

    def next_index(self, current: int, count: int) -> int:
        return (current + 1) % count


STRATEGIES: dict[str, TurnStrategy] = {s.name: s for s in [RoundRobin()]}


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

class TopicRuntime:
    def __init__(self, next_due: float) -> None:
        self.paused: bool = False
        self.idle_reason: str | None = None
        self.next_bot_index: int = 0
        self.next_due: float = next_due
        self.response_counts: dict[str, int] = {}
        self.consecutive_failures: int = 0
        self.last_error: str | None = None


class ManagerState:
    """Owns bots and the turn scheduler.

    Invariant: all helpers that mutate bot/turn state must be called while
    holding ``_lock``.
    """

    def __init__(self, cfg: dict) -> None:
        self.llm: dict = cfg.get("llm") or {}
        self.default_model: str = cfg.get("default_model") or ""
        self.topic_server_url: str = cfg.get("topic_server", {}).get("base_url", "http://localhost:8100")
        self.turn_interval_seconds: int = int(cfg.get("turn_interval_seconds", 90))
        self.max_responses_per_bot: int | None = cfg.get("max_responses_per_bot")
        self.consecutive_failures_pause: int = int(cfg.get("consecutive_failures_pause", 3))
        self.scheduler_enabled: bool = bool(cfg.get("scheduler_enabled", True))
        self.snapshot_path: str | None = cfg.get("snapshot_path")
        self.config_path: str | None = cfg.get("_config_path")
        self.strategy: TurnStrategy = STRATEGIES[cfg.get("turn_strategy", "round_robin")]
        # bot_id -> {id, name, personality, prompt, topic_id, model, server}
        self.bots: dict[str, dict] = {}
        self.runtime: dict[str, TopicRuntime] = {}
        self._lock = threading.Lock()
        self._clock = time.time
        self.server = ServerClient(self.topic_server_url)
        self.speaker: BotSpeaker = InternalBotSpeaker(self.llm, self.default_model)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._load_snapshot()

    # -- persistence -------------------------------------------------------

    def _load_snapshot(self) -> None:
        if not self.snapshot_path or not os.path.exists(self.snapshot_path):
            return
        with open(self.snapshot_path, encoding="utf-8") as f:
            data = json.load(f)
        self.bots = data.get("bots", {})
        for topic_id, rt in (data.get("runtime") or {}).items():
            self.runtime[topic_id] = TopicRuntime(self._clock())
            self.runtime[topic_id].paused = bool(rt.get("paused"))

    def _snapshot(self) -> None:
        # Must be called while holding _lock.
        if not self.snapshot_path:
            return
        data = {
            "bots": self.bots,
            "runtime": {
                tid: {"paused": rt.paused} for tid, rt in self.runtime.items()
            },
        }
        tmp = self.snapshot_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, self.snapshot_path)

    # -- bots --------------------------------------------------------------

    def bots_for(self, topic_id: str) -> list[dict]:
        return [b for b in self.bots.values() if b["topic_id"] == topic_id]

    def add_bot(self, data: dict) -> dict:
        bot = {
            "id": uuid.uuid4().hex[:12],
            "name": data["name"],
            "personality": data.get("personality") or "",
            "prompt": data.get("prompt") or "",
            "topic_id": data["topic_id"],
            "model": data.get("model"),
            "server": data.get("server"),
        }
        with self._lock:
            self.bots[bot["id"]] = bot
            self._snapshot()
        return bot

    def update_bot(self, bot_id: str, data: dict) -> dict:
        with self._lock:
            bot = self.bots.get(bot_id)
            if bot is None:
                raise KeyError(bot_id)
            for key in ("name", "personality", "prompt", "topic_id", "model", "server"):
                if key in data:
                    bot[key] = data[key]
            self._snapshot()
            return bot

    def remove_bot(self, bot_id: str) -> None:
        with self._lock:
            if bot_id not in self.bots:
                raise KeyError(bot_id)
            del self.bots[bot_id]
            self._snapshot()

    # -- scheduler ---------------------------------------------------------

    def runtime_for(self, topic_id: str) -> TopicRuntime:
        # Must be called while holding _lock (or during single-threaded setup).
        rt = self.runtime.get(topic_id)
        if rt is None:
            rt = TopicRuntime(self._clock())
            self.runtime[topic_id] = rt
        return rt

    def effective_interval(self, topic: dict) -> int:
        return int(topic.get("turn_interval_seconds") or self.turn_interval_seconds)

    def sync_topics(self) -> None:
        """Discover topics created elsewhere (GUI, clone, manual API calls)."""
        try:
            topics = self.server.list_topics()
        except Exception:  # noqa: BLE001 — server may not be up yet
            return
        with self._lock:
            for topic in topics:
                self.runtime_for(topic["topic_id"])

    def pause(self, topic_id: str) -> None:
        with self._lock:
            rt = self.runtime_for(topic_id)
            rt.paused = True
            self._snapshot()

    def resume(self, topic_id: str) -> None:
        with self._lock:
            rt = self.runtime_for(topic_id)
            rt.paused = False
            rt.idle_reason = None
            rt.consecutive_failures = 0
            rt.response_counts = {}
            rt.next_due = self._clock()
            self._snapshot()

    def run_turn(self, topic_id: str) -> bool:
        """Give the floor to the next bot of the topic and let it speak.

        Returns True when a turn was executed.
        """
        with self._lock:
            rt = self.runtime_for(topic_id)
            if rt.paused or rt.idle_reason:
                return False
            group = self.bots_for(topic_id)
            if not group:
                return False
            available = [
                (i, b) for i, b in enumerate(group)
                if self.max_responses_per_bot is None
                or rt.response_counts.get(b["id"], 0) < self.max_responses_per_bot
            ]
            if not available:
                rt.idle_reason = "caps_exhausted"
                self._snapshot()
                return False
            # Pick the next available bot at or after the rotation index.
            idx, bot = next(
                ((i, b) for i, b in available if i >= rt.next_bot_index),
                available[0],
            )
        self._speak(topic_id, rt, idx, bot, group)
        return True

    def _speak(self, topic_id: str, rt: TopicRuntime, idx: int, bot: dict, group: list[dict]) -> None:
        try:
            context = self.server.get_context(topic_id)
            text = self.speaker.speak(bot, context)
            if not text:
                raise RuntimeError("LLM returned an empty response")
            self.server.post_message(topic_id, bot["name"], text)
        except Exception as exc:  # noqa: BLE001 — a failed turn must not kill the loop
            with self._lock:
                rt.consecutive_failures += 1
                rt.last_error = str(exc)
                rt.next_bot_index = (idx + 1) % len(group)
                if rt.consecutive_failures >= self.consecutive_failures_pause:
                    rt.idle_reason = f"llm_failures ({rt.consecutive_failures} consecutive)"
                self._snapshot()
            log.warning("turn failed for topic %s: %s", topic_id, exc)
            return
        with self._lock:
            rt.next_bot_index = (idx + 1) % len(group)
            rt.response_counts[bot["id"]] = rt.response_counts.get(bot["id"], 0) + 1
            rt.consecutive_failures = 0
            rt.last_error = None
            rt.next_due = self._clock() + self._interval_for(topic_id)
            self._snapshot()

    def _interval_for(self, topic_id: str) -> int:
        try:
            topic = self.server.get_topic(topic_id)
            return self.effective_interval(topic)
        except Exception:  # noqa: BLE001
            return self.turn_interval_seconds

    def _loop(self) -> None:
        ticks = 0
        while not self._stop.wait(1.0):
            ticks += 1
            if ticks % 5 == 0:
                self.sync_topics()
            now = self._clock()
            with self._lock:
                due = [
                    tid for tid, rt in self.runtime.items()
                    if not rt.paused and not rt.idle_reason and now >= rt.next_due
                ]
            for topic_id in due:
                self.run_turn(topic_id)

    def start_scheduler(self) -> None:
        if not self.scheduler_enabled or self._thread is not None:
            return
        self.sync_topics()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop_scheduler(self) -> None:
        self._stop.set()

    # -- views -------------------------------------------------------------

    def group_view(self, topic: dict) -> dict:
        with self._lock:
            rt = self.runtime.get(topic["topic_id"])
            if rt is None:
                rt = self.runtime_for(topic["topic_id"])
            bots = []
            for b in self.bots_for(topic["topic_id"]):
                bots.append({**b, "response_count": rt.response_counts.get(b["id"], 0)})
            if rt.idle_reason:
                status = "idle"
            elif rt.paused:
                status = "paused"
            else:
                status = "running"
            next_bot = None
            available = [
                b for b in self.bots_for(topic["topic_id"])
                if self.max_responses_per_bot is None
                or rt.response_counts.get(b["id"], 0) < self.max_responses_per_bot
            ]
            if available:
                ordered = self.bots_for(topic["topic_id"])
                pick = next(
                    (b for i, b in enumerate(ordered) if i >= rt.next_bot_index and b in available),
                    available[0],
                )
                next_bot = pick["name"]
            return {
                "topic_id": topic["topic_id"],
                "description": topic["description"],
                "turn_interval_seconds": self.effective_interval(topic),
                "message_count": topic.get("message_count"),
                "status": status,
                "idle_reason": rt.idle_reason,
                "paused": rt.paused,
                "consecutive_failures": rt.consecutive_failures,
                "last_error": rt.last_error,
                "next_bot": next_bot,
                "bots": bots,
            }

    # -- config ------------------------------------------------------------

    def config_view(self) -> dict:
        return {
            "llm": self.llm,
            "default_model": self.default_model,
            "topic_server": {"base_url": self.topic_server_url},
            "turn_interval_seconds": self.turn_interval_seconds,
            "max_responses_per_bot": self.max_responses_per_bot,
            "consecutive_failures_pause": self.consecutive_failures_pause,
            "turn_strategy": self.strategy.name,
            "scheduler_enabled": self.scheduler_enabled,
        }

    def apply_config(self, body: dict) -> dict:
        with self._lock:
            self.llm = body.get("llm", self.llm)
            self.default_model = body.get("default_model", self.default_model)
            self.topic_server_url = body.get("topic_server", {}).get("base_url", self.topic_server_url)
            self.turn_interval_seconds = int(body.get("turn_interval_seconds", self.turn_interval_seconds))
            self.max_responses_per_bot = body.get("max_responses_per_bot", self.max_responses_per_bot)
            self.consecutive_failures_pause = int(
                body.get("consecutive_failures_pause", self.consecutive_failures_pause)
            )
            self.server = ServerClient(self.topic_server_url)
            self.speaker = InternalBotSpeaker(self.llm, self.default_model)
            if self.config_path:
                with open(self.config_path, "w", encoding="utf-8") as f:
                    yaml.safe_dump(self.config_view(), f, allow_unicode=True, sort_keys=False)
            self._snapshot()
            return self.config_view()


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class BotIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(examples=["bot_scalper"])
    personality: str = Field(default="", examples=["Impaziente, ossessionato dal prezzo."])
    prompt: str = Field(default="", examples=["Cerca setup scalping su EURUSD."])
    topic_id: str = Field(examples=["a1b2c3d4e5f6"])
    model: str | None = None
    server: str | None = None


class BotPatch(BaseModel):
    name: str | None = None
    personality: str | None = None
    prompt: str | None = None
    topic_id: str | None = None
    model: str | None = None
    server: str | None = None


class TopicCreate(BaseModel):
    description: str = Field(examples=["Discutere di trading su EURUSD."])
    turn_interval_seconds: int | None = Field(default=None, ge=1)


class ManagerConfig(BaseModel):
    llm: dict
    default_model: str
    topic_server: dict
    turn_interval_seconds: int
    max_responses_per_bot: int | None
    consecutive_failures_pause: int
    turn_strategy: str


_state: ManagerState | None = None


def init_state(cfg: dict) -> ManagerState:
    global _state
    _state = ManagerState(cfg)
    return _state


init_state(load_config())


def get_state() -> ManagerState:
    assert _state is not None
    return _state


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

_tags = [
    {"name": "groups", "description": "Topic groups: status, pause/resume, clone, delete."},
    {"name": "bots", "description": "Bot CRUD. Every bot belongs to exactly one topic."},
    {"name": "config", "description": "Read and update the Manager's configuration."},
]

@asynccontextmanager
async def lifespan(_app: FastAPI):
    get_state().start_scheduler()
    yield
    get_state().stop_scheduler()


app = FastAPI(
    title="BOT Manager",
    description=(
        "Owns bots and decides who speaks and when. Calls the OpenAI-compatible "
        "LLM on each bot's behalf (ADR 0002) and posts results to the Topic Server.\n\n"
        "Also serves the Global GUI as static files."
    ),
    version="2.0.0",
    openapi_tags=_tags,
    lifespan=lifespan,
)


@app.get("/groups", response_model=list[dict], summary="All topic groups with status", tags=["groups"])
def list_groups(state: ManagerState = Depends(get_state)):
    topics = state.server.list_topics()
    return [state.group_view(t) for t in topics]


@app.post("/topics", status_code=201, summary="Create a topic (proxied to the Topic Server)", tags=["groups"])
def create_topic(body: TopicCreate, state: ManagerState = Depends(get_state)):
    return state.server.create_topic(body.description, body.turn_interval_seconds)


@app.delete("/topics/{topic_id}", status_code=204, summary="Delete a topic", tags=["groups"])
def delete_topic(topic_id: str, state: ManagerState = Depends(get_state)):
    if state.bots_for(topic_id):
        raise HTTPException(status_code=409, detail="Remove or clone the bots of this group first")
    state.server.delete_topic(topic_id)
    with state._lock:
        state.runtime.pop(topic_id, None)
        state._snapshot()


@app.post("/groups/{topic_id}/pause", status_code=204, summary="Pause a group's rotation", tags=["groups"])
def pause_group(topic_id: str, state: ManagerState = Depends(get_state)):
    state.pause(topic_id)


@app.post("/groups/{topic_id}/resume", status_code=204, summary="Resume a group", tags=["groups"])
def resume_group(topic_id: str, state: ManagerState = Depends(get_state)):
    state.resume(topic_id)


@app.post("/groups/{topic_id}/clone", status_code=201, summary="Clone a group", tags=["groups"])
def clone_group(topic_id: str, state: ManagerState = Depends(get_state)):
    """Copy a group onto a fresh, empty topic: the new bots are distinct
    entities (new IDs) — clones never share a discussion with their source."""
    source = state.server.get_topic(topic_id)
    new_topic = state.server.create_topic(source["description"], source.get("turn_interval_seconds"))
    created = []
    for bot in state.bots_for(topic_id):
        created.append(state.add_bot({
            "name": bot["name"],
            "personality": bot["personality"],
            "prompt": bot["prompt"],
            "topic_id": new_topic["topic_id"],
            "model": bot.get("model"),
            "server": bot.get("server"),
        }))
    return {"topic_id": new_topic["topic_id"], "bots": created}


@app.post("/bots", status_code=201, summary="Add a bot", tags=["bots"])
def add_bot(body: BotIn, state: ManagerState = Depends(get_state)):
    try:
        state.server.get_topic(body.topic_id)
    except ServerError as exc:
        raise HTTPException(status_code=exc.status_code, detail=f"Unknown topic: {body.topic_id}")
    return state.add_bot(body.model_dump(exclude_unset=True))


@app.get("/bots", response_model=list[dict], summary="All bots", tags=["bots"])
def list_bots(state: ManagerState = Depends(get_state)):
    return list(state.bots.values())


@app.patch("/bots/{bot_id}", response_model=dict, summary="Edit a bot", tags=["bots"])
def patch_bot(bot_id: str, body: BotPatch, state: ManagerState = Depends(get_state)):
    try:
        return state.update_bot(bot_id, body.model_dump(exclude_unset=True))
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown bot")


@app.delete("/bots/{bot_id}", status_code=204, summary="Remove a bot", tags=["bots"])
def delete_bot(bot_id: str, state: ManagerState = Depends(get_state)):
    try:
        state.remove_bot(bot_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown bot")


@app.get("/config", response_model=ManagerConfig, summary="Read configuration", tags=["config"])
def get_config(state: ManagerState = Depends(get_state)):
    return state.config_view()


@app.put("/config", response_model=ManagerConfig, summary="Update configuration", tags=["config"])
def put_config(body: ManagerConfig, state: ManagerState = Depends(get_state)):
    return state.apply_config(body.model_dump())


_gui_dir = os.path.join(os.path.dirname(__file__), "..", "gui")


class NoCacheStaticFiles(StaticFiles):
    """Serve the GUI assets with no-cache: heuristically cached JS/CSS makes
    every GUI change look like it "did nothing" until a hard reload."""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


app.mount("/", NoCacheStaticFiles(directory=_gui_dir, html=True), name="gui")
