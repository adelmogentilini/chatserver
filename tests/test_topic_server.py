import pytest
from fastapi.testclient import TestClient

from topic_server import main as ts


@pytest.fixture
def client(server_config):
    state = ts.init_state(server_config)
    app = ts.app
    app.dependency_overrides[ts.get_state] = lambda: state
    with TestClient(app) as c:
        yield c, state
    app.dependency_overrides.clear()


def create_topic(client, description="Topic di prova", **kw):
    resp = client.post("/topics", json={"description": description, **kw})
    assert resp.status_code == 201
    return resp.json()


def test_create_list_get_topic(client):
    c, state = client
    created = create_topic(c, "Discutere di trading su EURUSD", turn_interval_seconds=30)
    assert created["message_count"] == 0
    assert created["turn_interval_seconds"] == 30

    listed = c.get("/topics").json()
    assert [t["topic_id"] for t in listed] == [created["topic_id"]]

    got = c.get(f"/topics/{created['topic_id']}").json()
    assert got["description"] == "Discutere di trading su EURUSD"


def test_topic_ids_are_unique(client):
    c, _ = client
    ids = {create_topic(c, f"t{i}")["topic_id"] for i in range(50)}
    assert len(ids) == 50


def test_post_message_accepted_unconditionally(client):
    c, _ = client
    topic = create_topic(c)
    tid = topic["topic_id"]
    # No turn check exists: any speaker may post, in any order.
    for sender in ("bot_a", "bot_b", "human_mario"):
        resp = c.post(f"/topics/{tid}/messages", json={"from": sender, "text": f"msg by {sender}"})
        assert resp.status_code == 201
    messages = c.get(f"/topics/{tid}/messages").json()
    assert [m["from"] for m in messages] == ["bot_a", "bot_b", "human_mario"]
    assert all("timestamp" in m for m in messages)


def test_post_message_unknown_topic(client):
    c, _ = client
    assert c.post("/topics/nope/messages", json={"from": "x", "text": "y"}).status_code == 404


def test_context_returns_summary_plus_last_k(client):
    c, _ = client
    tid = create_topic(c)["topic_id"]
    for i in range(5):
        c.post(f"/topics/{tid}/messages", json={"from": "bot_a", "text": f"m{i}"})
    ctx = c.get(f"/topics/{tid}/context").json()
    assert ctx["description"] == "Topic di prova"
    assert ctx["summary"] == ""  # nothing compacted yet
    # context_messages = 2 in TEST config
    assert [m["text"] for m in ctx["messages"]] == ["m3", "m4"]
    # transcript keeps everything
    assert len(c.get(f"/topics/{tid}/messages").json()) == 5


def test_force_summary_uses_injected_summarizer(client):
    c, state = client
    tid = create_topic(c)["topic_id"]
    c.post(f"/topics/{tid}/messages", json={"from": "bot_a", "text": "uno"})
    c.post(f"/topics/{tid}/messages", json={"from": "bot_b", "text": "due"})
    state._summarize = lambda existing, messages: f"SUM({existing}|{len(messages)} msgs)"
    resp = c.post(f"/topics/{tid}/summary")
    assert resp.status_code == 200
    assert resp.json()["summary"] == "SUM(|2 msgs)"
    # summarized_count advanced: new messages start after the summary
    c.post(f"/topics/{tid}/messages", json={"from": "bot_a", "text": "tre"})
    state._summarize = lambda existing, messages: f"SUM2({existing}|{len(messages)})"
    resp = c.post(f"/topics/{tid}/summary")
    assert resp.json()["summary"] == "SUM2(SUM(|2 msgs)|1)"


def test_auto_compaction_triggers_in_background(client, server_config, tmp_path):
    c, state = client
    calls = []

    def fake_summarizer(existing, messages):
        calls.append(len(messages))
        return f"auto({len(calls)})"

    state._summarize = fake_summarizer
    tid = create_topic(c)["topic_id"]
    # trigger_messages = 3
    for i in range(3):
        c.post(f"/topics/{tid}/messages", json={"from": "bot_a", "text": f"m{i}"})
    import time
    for _ in range(50):
        if calls:
            break
        time.sleep(0.05)
    assert calls, "compaction should have been triggered automatically"
    ctx = c.get(f"/topics/{tid}/context").json()
    assert ctx["summary"].startswith("auto(")


def test_snapshot_written_on_change(client, server_config):
    c, state = client
    tid = create_topic(c)["topic_id"]
    c.post(f"/topics/{tid}/messages", json={"from": "bot_a", "text": "m"})
    assert state.snapshot_path and __import__("os").path.exists(state.snapshot_path)
    # reload into a fresh state and check the transcript survived
    fresh = ts.ServerState(server_config)
    assert list(fresh.topics) == [tid]
    assert fresh.topics[tid]["messages"][0]["text"] == "m"


def test_delete_topic(client):
    c, _ = client
    tid = create_topic(c)["topic_id"]
    assert c.delete(f"/topics/{tid}").status_code == 204
    assert c.get(f"/topics/{tid}").status_code == 404
    assert c.delete(f"/topics/{tid}").status_code == 404


def test_get_and_put_config(client, server_config, tmp_path):
    c, state = client
    cfg = c.get("/config").json()
    assert cfg["compaction"]["context_messages"] == 2

    state.config_path = str(tmp_path / "topic_server.yaml")
    resp = c.put("/config", json={
        "llm": {"base_url": "http://new-llm/v1", "api_key": "sk"},
        "compaction": {"trigger_messages": 10, "context_messages": 7},
    })
    assert resp.status_code == 200
    assert resp.json()["llm"]["base_url"] == "http://new-llm/v1"
    assert state.context_messages == 7
    import yaml as yaml_mod
    on_disk = yaml_mod.safe_load(open(state.config_path, encoding="utf-8"))
    assert on_disk["compaction"]["trigger_messages"] == 10
