import httpx
import yaml as yaml_mod
import pytest
from fastapi.testclient import TestClient

from bot_manager import main as bm


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class FakeServer:
    """In-memory stand-in for the Topic Server REST client."""

    def __init__(self):
        self.topics = {}
        self.counter = 0
        self.deleted = []

    def _new_id(self):
        self.counter += 1
        return f"topic{self.counter}"

    def list_topics(self):
        return [
            {
                "topic_id": tid,
                "description": t["description"],
                "turn_interval_seconds": t.get("turn_interval_seconds"),
                "message_count": len(t["messages"]),
            }
            for tid, t in self.topics.items()
        ]

    def get_topic(self, topic_id):
        if topic_id not in self.topics:
            raise bm.ServerError(404, "Unknown topic")
        t = self.topics[topic_id]
        return {
            "topic_id": topic_id,
            "description": t["description"],
            "turn_interval_seconds": t.get("turn_interval_seconds"),
            "message_count": len(t["messages"]),
        }

    def create_topic(self, description, turn_interval_seconds=None):
        tid = self._new_id()
        self.topics[tid] = {"description": description, "turn_interval_seconds": turn_interval_seconds, "messages": []}
        return {"topic_id": tid, "description": description, "turn_interval_seconds": turn_interval_seconds}

    def delete_topic(self, topic_id):
        if topic_id not in self.topics:
            raise bm.ServerError(404, "Unknown topic")
        self.deleted.append(topic_id)
        del self.topics[topic_id]

    def get_context(self, topic_id):
        topic = self.topics[topic_id]
        return {
            "topic_id": topic_id,
            "description": topic["description"],
            "summary": "",
            "messages": topic["messages"][-5:],
        }

    def post_message(self, topic_id, from_, text):
        msg = {"from": from_, "text": text, "timestamp": "2026-01-01T00:00:00+00:00"}
        self.topics[topic_id]["messages"].append(msg)
        return msg


class FakeSpeaker(bm.BotSpeaker):
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    def speak(self, bot, context):
        self.calls.append(bot["name"])
        if self.fail:
            raise RuntimeError("LLM down")
        return f"parola di {bot['name']}"


@pytest.fixture
def client(manager_config):
    state = bm.init_state(manager_config)
    state.server = FakeServer()
    state.speaker = FakeSpeaker()
    app = bm.app
    app.dependency_overrides[bm.get_state] = lambda: state
    with TestClient(app) as c:
        yield c, state
    app.dependency_overrides.clear()


def make_topic(state, description="Discussione", **kw):
    return state.server.create_topic(description, **kw)


def make_bot(client_state, topic_id, name="bot_scalper", **kw):
    body = {"name": name, "personality": "impaziente", "prompt": "cerca setup", "topic_id": topic_id, **kw}
    resp_body = client_state.add_bot(body)
    return resp_body


# ---------------------------------------------------------------------------
# Bots
# ---------------------------------------------------------------------------

def test_add_bot_happy_path(client):
    c, state = client
    tid = make_topic(state)["topic_id"]
    resp = c.post("/bots", json={"name": "bot_a", "personality": "p", "prompt": "q", "topic_id": tid})
    assert resp.status_code == 201
    bot = resp.json()
    assert bot["id"] and bot["topic_id"] == tid


def test_add_bot_to_unknown_topic_rejected(client):
    c, state = client
    resp = c.post("/bots", json={"name": "bot_a", "topic_id": "missing"})
    assert resp.status_code == 404


def test_bot_crud_and_patch(client):
    c, state = client
    tid = make_topic(state)["topic_id"]
    bot = make_bot(state, tid, "bot_a")
    resp = c.patch(f"/bots/{bot['id']}", json={"name": "bot_a2", "model": "gpt-x"})
    assert resp.status_code == 200
    assert resp.json()["name"] == "bot_a2"
    assert resp.json()["model"] == "gpt-x"
    assert c.delete(f"/bots/{bot['id']}").status_code == 204
    assert c.patch(f"/bots/{bot['id']}", json={"name": "x"}).status_code == 404


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------

def test_groups_view_merges_topics_and_bots(client):
    c, state = client
    tid = make_topic(state, "Trading", turn_interval_seconds=30)["topic_id"]
    make_bot(state, tid, "bot_a")
    groups = c.get("/groups").json()
    assert len(groups) == 1
    g = groups[0]
    assert g["topic_id"] == tid
    assert g["description"] == "Trading"
    assert g["turn_interval_seconds"] == 30
    assert g["status"] == "running"
    assert g["bots"][0]["name"] == "bot_a"
    assert g["next_bot"] == "bot_a"


def test_pause_and_resume_resets_counters(client):
    c, state = client
    tid = make_topic(state)["topic_id"]
    bot = make_bot(state, tid, "bot_a")
    state.pause(tid)
    assert c.get("/groups").json()[0]["status"] == "paused"
    assert state.run_turn(tid) is False  # paused: no turn
    state.resume(tid)
    g = c.get("/groups").json()[0]
    assert g["status"] == "running"
    assert g["bots"][0]["response_count"] == 0  # counters reset


def test_clone_group_creates_new_entities_and_empty_topic(client):
    c, state = client
    tid = make_topic(state, "Trading")["topic_id"]
    bot_a = make_bot(state, tid, "bot_a")
    bot_b = make_bot(state, tid, "bot_b")
    state.server.post_message(tid, "bot_a", "salve")

    resp = c.post(f"/groups/{tid}/clone")
    assert resp.status_code == 201
    out = resp.json()
    new_tid = out["topic_id"]
    assert new_tid != tid
    assert [b["name"] for b in out["bots"]] == ["bot_a", "bot_b"]
    # clones are new entities
    assert {b["id"] for b in out["bots"]}.isdisjoint({bot_a["id"], bot_b["id"]})
    # the new topic is a copy of the description, with an empty discussion
    assert state.server.topics[new_tid]["description"] == "Trading"
    assert state.server.topics[new_tid]["messages"] == []
    # original group untouched
    assert len(state.bots_for(tid)) == 2


def test_delete_topic_blocked_while_bots_attached(client):
    c, state = client
    tid = make_topic(state)["topic_id"]
    make_bot(state, tid, "bot_a")
    assert c.delete(f"/topics/{tid}").status_code == 409
    bot_id = state.bots_for(tid)[0]["id"]
    c.delete(f"/bots/{bot_id}")
    assert c.delete(f"/topics/{tid}").status_code == 204
    assert state.server.deleted == [tid]


# ---------------------------------------------------------------------------
# Turn engine
# ---------------------------------------------------------------------------

def test_run_turn_round_robin_posts_to_server(client):
    c, state = client
    tid = make_topic(state)["topic_id"]
    make_bot(state, tid, "bot_a")
    make_bot(state, tid, "bot_b")

    assert state.run_turn(tid) is True
    assert state.run_turn(tid) is True
    messages = state.server.topics[tid]["messages"]
    assert [m["from"] for m in messages] == ["bot_a", "bot_b"]
    assert state.speaker.calls == ["bot_a", "bot_b"]


def test_run_turn_uses_topic_interval_override(client):
    c, state = client
    tid = make_topic(state, turn_interval_seconds=7)["topic_id"]
    make_bot(state, tid, "bot_a")
    clock_now = 1000.0
    state._clock = lambda: clock_now
    state.runtime_for(tid)
    state.run_turn(tid)
    rt = state.runtime[tid]
    assert rt.next_due == clock_now + 7  # per-topic override, not global 90


def test_run_turn_without_bots_is_noop(client):
    c, state = client
    tid = make_topic(state)["topic_id"]
    assert state.run_turn(tid) is False


def test_caps_exhausted_topic_goes_idle(client):
    c, state = client
    tid = make_topic(state)["topic_id"]
    bot = make_bot(state, tid, "bot_a")
    rt = state.runtime_for(tid)
    rt.response_counts[bot["id"]] = state.max_responses_per_bot
    assert state.run_turn(tid) is False
    assert rt.idle_reason == "caps_exhausted"
    assert c.get("/groups").json()[0]["status"] == "idle"


def test_llm_failure_skips_turn_advances_rotation(client):
    c, state = client
    tid = make_topic(state)["topic_id"]
    make_bot(state, tid, "bot_a")
    make_bot(state, tid, "bot_b")
    state.speaker = FakeSpeaker(fail=True)
    state.run_turn(tid)
    state.run_turn(tid)
    rt = state.runtime[tid]
    assert state.server.topics[tid]["messages"] == []  # nothing posted
    assert [b["name"] for b in state.bots_for(tid)] and rt.next_bot_index == 0  # wrapped after skipping both
    assert rt.idle_reason is None  # 2 failures < pause threshold (3)
    state.run_turn(tid)
    assert rt.idle_reason and "llm_failures" in rt.idle_reason  # 3rd failure auto-idles
    rt.idle_reason = None
    rt.consecutive_failures = 1
    state.speaker = FakeSpeaker()  # recovers: a successful turn resets failures
    state.run_turn(tid)
    assert state.runtime[tid].consecutive_failures == 0


def test_scheduler_syncs_topics_from_server(client):
    c, state = client
    make_topic(state, "primo")
    make_topic(state, "secondo")
    state.sync_topics()
    assert set(state.runtime) == {t["topic_id"] for t in state.server.list_topics()}


# ---------------------------------------------------------------------------
# InternalBotSpeaker
# ---------------------------------------------------------------------------

def test_internal_speaker_sends_session_header(monkeypatch):
    """OpenCode Go requires a stable x-opencode-session per conversation:
    the speaker derives it from the topic id of the context."""
    captured = {}

    def handler(request):
        captured["headers"] = dict(request.headers)
        return httpx.Response(200, json={"choices": [{"message": {"content": " ciao "}}]})

    transport = httpx.MockTransport(handler)
    original_client = httpx.Client
    monkeypatch.setattr(
        bm.httpx, "Client",
        lambda **kw: original_client(transport=transport, **kw),
    )
    speaker = bm.InternalBotSpeaker({"base_url": "https://llm/v1", "api_key": "secret"}, "model-x")
    text = speaker.speak(
        {"name": "bot_a"},
        {"topic_id": "t1", "description": "d", "summary": "", "messages": []},
    )
    assert text == "ciao"  # content is stripped
    assert captured["headers"]["x-opencode-session"] == "dialoghub-t1"
    assert captured["headers"]["authorization"] == "Bearer secret"


# ---------------------------------------------------------------------------
# Snapshot & config
# ---------------------------------------------------------------------------

def test_snapshot_persists_bots_and_paused_flag(client, manager_config):
    c, state = client
    tid = make_topic(state)["topic_id"]
    make_bot(state, tid, "bot_a")
    state.pause(tid)

    fresh = bm.ManagerState(manager_config)
    assert [b["name"] for b in fresh.bots.values()] == ["bot_a"]
    assert fresh.runtime[tid].paused is True


def test_config_roundtrip(client, manager_config, tmp_path):
    c, state = client
    state.config_path = str(tmp_path / "bot_manager.yaml")
    resp = c.put("/config", json={
        "llm": {"base_url": "http://llm2/v1", "api_key": "k"},
        "default_model": "m2",
        "topic_server": {"base_url": "http://ts2"},
        "turn_interval_seconds": 33,
        "max_responses_per_bot": 5,
        "consecutive_failures_pause": 2,
        "turn_strategy": "round_robin",
    })
    assert resp.status_code == 200
    assert resp.json()["turn_interval_seconds"] == 33
    assert state.server.base_url == "http://ts2"
    on_disk = yaml_mod.safe_load(open(state.config_path, encoding="utf-8"))
    assert on_disk["default_model"] == "m2"


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

def test_gui_served_by_manager(client):
    c, state = client
    resp = c.get("/")
    assert resp.status_code == 200
    assert "Dialog Hub" in resp.text
