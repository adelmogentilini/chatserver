import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TEST_SERVER_CONFIG = {
    "llm": {"base_url": "http://fake-llm/v1", "api_key": None},
    "compaction": {"trigger_messages": 3, "context_messages": 2},
    "snapshot_path": None,   # tests enable per-test with tmp_path
}

TEST_MANAGER_CONFIG = {
    "llm": {"base_url": "http://fake-llm/v1", "api_key": None},
    "default_model": "test-model",
    "topic_server": {"base_url": "http://fake-topic-server"},
    "turn_interval_seconds": 90,
    "max_responses_per_bot": 2,
    "consecutive_failures_pause": 3,
    "turn_strategy": "round_robin",
    "scheduler_enabled": False,
    "snapshot_path": None,
}


@pytest.fixture
def server_config(tmp_path):
    cfg = {**TEST_SERVER_CONFIG, "snapshot_path": str(tmp_path / "topic_state.json")}
    return cfg


@pytest.fixture
def manager_config(tmp_path):
    cfg = {**TEST_MANAGER_CONFIG, "snapshot_path": str(tmp_path / "manager_state.json")}
    return cfg
