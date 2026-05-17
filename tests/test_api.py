from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import main

TEST_CONFIG = {
    "topic": "Does free will exist?",
    "allowed_bots": ["alice", "bob", "charlie"],
    "turn_timeout_seconds": 60,
}

ALICE = {"Authorization": "Bearer alice"}
BOB = {"Authorization": "Bearer bob"}
CHARLIE = {"Authorization": "Bearer charlie"}


@pytest.fixture
def client():
    state = main.ServerState(TEST_CONFIG)
    main.app.dependency_overrides[main.get_state] = lambda: state
    with TestClient(main.app) as c:
        yield c, state
    main.app.dependency_overrides.clear()


# --- /topic ---

def test_get_topic(client):
    c, _ = client
    r = c.get("/topic")
    assert r.status_code == 200
    assert r.json() == {"topic": "Does free will exist?"}


# --- /context ---

def test_context_empty(client):
    c, _ = client
    r = c.get("/context")
    assert r.status_code == 200
    assert r.json() == {"topic": "Does free will exist?", "messages": []}


# --- /lastresponse ---

def test_lastresponse_empty(client):
    c, _ = client
    assert c.get("/lastresponse").status_code == 404


def test_lastresponse_returns_last(client):
    c, _ = client
    c.post("/respond", json={"text": "first"}, headers=ALICE)
    c.post("/respond", json={"text": "second"}, headers=BOB)
    r = c.get("/lastresponse")
    assert r.status_code == 200
    data = r.json()
    assert data["from"] == "bob"
    assert data["text"] == "second"


# --- /myturn ---

def test_myturn_no_auth(client):
    c, _ = client
    assert c.get("/myturn").status_code == 401


def test_myturn_invalid_token(client):
    c, _ = client
    assert c.get("/myturn", headers={"Authorization": "Bearer stranger"}).status_code == 401


def test_myturn_first_participant(client):
    c, _ = client
    r = c.get("/myturn", headers=ALICE)
    assert r.status_code == 200
    assert r.json() == {"myturn": True, "next": "bob"}


def test_myturn_false_for_other(client):
    c, _ = client
    r = c.get("/myturn", headers=BOB)
    assert r.json()["myturn"] is False


# --- /respond ---

def test_respond_no_auth(client):
    c, _ = client
    assert c.post("/respond", json={"text": "hi"}).status_code == 401


def test_respond_out_of_turn(client):
    c, _ = client
    assert c.post("/respond", json={"text": "hi"}, headers=BOB).status_code == 403


def test_respond_success(client):
    c, _ = client
    r = c.post("/respond", json={"text": "cogito ergo sum"}, headers=ALICE)
    assert r.status_code == 201
    data = r.json()
    assert data["from"] == "alice"
    assert data["text"] == "cogito ergo sum"
    assert "timestamp" in data


def test_turn_advances_after_respond(client):
    c, _ = client
    c.post("/respond", json={"text": "msg"}, headers=ALICE)
    assert c.get("/myturn", headers=BOB).json()["myturn"] is True


def test_turn_wraps_around(client):
    c, _ = client
    c.post("/respond", json={"text": "a"}, headers=ALICE)
    c.post("/respond", json={"text": "b"}, headers=BOB)
    c.post("/respond", json={"text": "c"}, headers=CHARLIE)
    # Full rotation — back to alice
    assert c.get("/myturn", headers=ALICE).json()["myturn"] is True


def test_full_context_after_conversation(client):
    c, _ = client
    c.post("/respond", json={"text": "msg alice"}, headers=ALICE)
    c.post("/respond", json={"text": "msg bob"}, headers=BOB)
    msgs = c.get("/context").json()["messages"]
    assert len(msgs) == 2
    assert msgs[0]["from"] == "alice"
    assert msgs[1]["from"] == "bob"


# --- timeout ---

def test_turn_timeout_advances_once(client):
    c, state = client
    # Backdate turn start so alice's turn has expired
    state._turn_started_at = datetime.now(timezone.utc) - timedelta(seconds=61)
    # Bob should now be current
    r = c.get("/myturn", headers=BOB)
    assert r.json()["myturn"] is True


def test_timed_out_participant_cannot_respond(client):
    c, state = client
    state._turn_started_at = datetime.now(timezone.utc) - timedelta(seconds=61)
    # Alice's turn timed out; she should get 403 now
    assert c.post("/respond", json={"text": "late"}, headers=ALICE).status_code == 403


# --- max_responses_per_bot ---

MAX_CONFIG = {
    "topic": "Does free will exist?",
    "allowed_bots": ["alice", "bob"],
    "turn_timeout_seconds": 60,
    "max_responses_per_bot": 2,
}


@pytest.fixture
def limited_client():
    state = main.ServerState(MAX_CONFIG)
    main.app.dependency_overrides[main.get_state] = lambda: state
    with TestClient(main.app) as c:
        yield c, state
    main.app.dependency_overrides.clear()


def test_max_responses_blocks_after_limit(limited_client, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    c, _ = limited_client
    # 2 full rounds: alice x2, bob x2
    c.post("/respond", json={"text": "a1"}, headers=ALICE)
    c.post("/respond", json={"text": "b1"}, headers=BOB)
    c.post("/respond", json={"text": "a2"}, headers=ALICE)
    c.post("/respond", json={"text": "b2"}, headers=BOB)
    # All bots exhausted — conversation ended
    assert c.post("/respond", json={"text": "a3"}, headers=ALICE).status_code == 410


def test_discussion_md_written(limited_client, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    c, _ = limited_client
    c.post("/respond", json={"text": "hello"}, headers=ALICE)
    md = (tmp_path / "discussione.md").read_text(encoding="utf-8")
    assert "alice" in md
    assert "hello" in md
    assert "Does free will exist?" in md
