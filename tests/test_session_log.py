"""
Session event log (§2.4 of the 2026-08-15 opportunities plan) — Test
Suite.

Covers:
  - SessionEventLog: append/read round-trip, event ordering across
    rotations, corrupt-line tolerance, sanitized ids (path traversal),
    size-cap rotation, session-count eviction, fail-open writes
  - ChatSessionStore as a derived view: write-through, replay in a
    fresh store (restart simulation), tail cap, idle TTL (memory and
    replayed entries), no-log behavior unchanged
  - AgentMessageStore as a derived view: save/load across a fresh
    store, snapshot-replace semantics on replay, clear() semantics,
    TTL expiry, resume-after-cap shape (roles/content preserved)
  - init_session_stores: env gate, singleton rewiring

All tests run OFFLINE. Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_session_log.py -v
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from model_harness.web.session_log import (
    EVENT_AGENT_MESSAGES,
    EVENT_CHAT_TURN,
    EVENT_SESSION_CLEARED,
    SessionEventLog,
    sanitize_session_id,
)
from model_harness.web.sessions import (
    AgentMessageStore,
    ChatSessionStore,
    init_session_stores,
)


# ================================================================
# sanitize_session_id
# ================================================================


class TestSanitize:
    def test_safe_ids_unchanged(self):
        assert sanitize_session_id("abc-123_XY") == "abc-123_XY"

    def test_traversal_neutralized(self):
        sid = sanitize_session_id("../../etc/passwd")
        # Unsafe chars (dots, slashes) all map to underscores.
        assert sid == "______etc_passwd"
        assert "/" not in sid and "\\" not in sid
        assert not sid.startswith(".")
        # The sanitized id can never escape the log directory.
        assert Path(sid).is_absolute() is False
        assert ".." not in sid

    def test_long_ids_hashed_deterministically(self):
        long_id = "s" * 200
        assert sanitize_session_id(long_id) == sanitize_session_id(long_id)
        assert len(sanitize_session_id(long_id)) <= 64
        # Different long ids never collide trivially.
        assert sanitize_session_id("a" * 200) != sanitize_session_id("b" * 200)

    def test_empty(self):
        assert sanitize_session_id("") == "_"
        assert sanitize_session_id(None) == "_"


# ================================================================
# SessionEventLog
# ================================================================


class TestEventLog:
    def test_append_read_round_trip(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        assert log.append("s1", EVENT_CHAT_TURN, {"user_text": "hi",
                                                  "assistant_text": "yo"})
        events = log.read("s1")
        assert len(events) == 1
        assert events[0]["type"] == EVENT_CHAT_TURN
        assert events[0]["data"]["user_text"] == "hi"
        assert "ts" in events[0]

    def test_events_stay_in_order(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        for i in range(5):
            log.append("s1", EVENT_CHAT_TURN, {"user_text": f"q{i}",
                                               "assistant_text": f"a{i}"})
        events = log.read("s1")
        assert [e["data"]["user_text"] for e in events] == [
            f"q{i}" for i in range(5)
        ]

    def test_unknown_session_reads_empty(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        assert log.read("never-seen") == []
        assert log.last_active("never-seen") == 0.0

    def test_corrupt_lines_skipped(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        log.append("s1", EVENT_CHAT_TURN, {"user_text": "a",
                                           "assistant_text": "b"})
        # Corrupt the file with junk lines around the good one.
        path = tmp_path / "sessions" / "s1.jsonl"
        text = path.read_text(encoding="utf-8")
        path.write_text(
            "not json\n" + text + "{broken\n", encoding="utf-8"
        )
        events = log.read("s1")
        assert len(events) == 1
        assert events[0]["data"]["user_text"] == "a"

    def test_rotation_preserves_order(self, tmp_path):
        log = SessionEventLog(
            tmp_path / "sessions", max_file_bytes=1, keep_rotations=2
        )
        # max_file_bytes=1 → every append rotates the previous content.
        for i in range(6):
            log.append("s1", EVENT_CHAT_TURN, {"user_text": f"q{i}",
                                               "assistant_text": ""})
        events = log.read("s1")
        # Rotations hold up to keep_rotations prior files + the active
        # one; the OLDEST events were rotated out — the surviving ones
        # must stay in order and include the newest.
        turns = [e["data"]["user_text"] for e in events]
        assert turns == sorted(turns, key=lambda t: int(t[1:]))
        assert "q5" in turns

    def test_session_cap_evicts_oldest(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions", max_sessions=2)
        log.append("a", EVENT_CHAT_TURN, {})
        log.append("b", EVENT_CHAT_TURN, {})
        # Backdate a's file so it's the eviction candidate.
        old = tmp_path / "sessions" / "a.jsonl"
        stamp = time.time() - 3600
        os.utime(old, (stamp, stamp))
        log.append("c", EVENT_CHAT_TURN, {})  # triggers cap enforcement
        assert "a" not in log.session_ids()
        assert {"b", "c"} <= set(log.session_ids())

    def test_drop_removes_everything(self, tmp_path):
        log = SessionEventLog(
            tmp_path / "sessions", max_file_bytes=1, keep_rotations=2
        )
        for _ in range(4):
            log.append("s1", EVENT_CHAT_TURN, {})
        assert log.drop("s1") is True
        assert log.read("s1") == []
        assert log.drop("s1") is False

    def test_append_fail_open_on_unwritable_dir(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        # Simulate an unwritable directory by pointing _dir at a file.
        blocker = tmp_path / "blocker"
        blocker.write_text("not a dir", encoding="utf-8")
        log._dir = blocker
        assert log.append("s1", EVENT_CHAT_TURN, {}) is False  # no raise
        assert log.read("s1") == []


# ================================================================
# ChatSessionStore as a derived view
# ================================================================


class TestChatStoreDerivation:
    def _store(self, log):
        return ChatSessionStore(event_log=log)

    def test_restart_replays_turns(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        store_a = self._store(log)
        store_a.append_turns("s1", "hello", "bonjour")
        store_a.append_turns("s1", "next", "then")

        # Fresh store, same log = process restart.
        store_b = self._store(log)
        turns = store_b.get_turns("s1")
        assert turns == [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "bonjour"},
            {"role": "user", "content": "next"},
            {"role": "assistant", "content": "then"},
        ]

    def test_tail_cap_on_replay(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        store_a = ChatSessionStore(max_turns=4, event_log=log)
        for i in range(5):
            store_a.append_turns("s1", f"q{i}", f"a{i}")
        store_b = ChatSessionStore(max_turns=4, event_log=log)
        turns = store_b.get_turns("s1")
        assert len(turns) == 4
        assert turns[0]["content"] == "q3"  # newest 4 messages

    def test_ttl_expires_replayed_sessions(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        store_a = self._store(log)
        store_a.append_turns("s1", "q", "a")
        # Backdate the log past the TTL.
        old = tmp_path / "sessions" / "s1.jsonl"
        stamp = time.time() - 7200
        os.utime(old, (stamp, stamp))
        store_b = ChatSessionStore(ttl_sec=3600, event_log=log)
        assert store_b.get_turns("s1") == []

    def test_no_log_behavior_unchanged(self):
        store = ChatSessionStore()
        store.append_turns("s1", "q", "a")
        assert store.get_turns("s1") == [
            {"role": "user", "content": "q"},
            {"role": "assistant", "content": "a"},
        ]
        assert ChatSessionStore().get_turns("s1") == []  # no replay path

    def test_replayed_then_appended_continues(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        self._store(log).append_turns("s1", "q1", "a1")
        store_b = self._store(log)
        assert store_b.get_turns("s1")[-1]["content"] == "a1"
        store_b.append_turns("s1", "q2", "a2")
        store_c = self._store(log)
        contents = [t["content"] for t in store_c.get_turns("s1")]
        assert contents == ["q1", "a1", "q2", "a2"]


# ================================================================
# AgentMessageStore as a derived view
# ================================================================


def _agent_messages() -> list[dict]:
    return [
        {"role": "user", "content": "build the cake"},
        {"role": "assistant", "content": "on it"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "call_1", "type": "function",
                "function": {"name": "write_file",
                             "arguments": '{"filepath": "cake.md"}'},
            }],
        },
        {"role": "tool", "tool_call_id": "call_1",
         "content": "wrote 120 bytes"},
    ]


class TestAgentStoreDerivation:
    def _store(self, log):
        return AgentMessageStore(event_log=log)

    def test_restart_replays_history_for_resume(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        messages = _agent_messages()
        self._store(log).save("run1", messages)

        # Fresh store = restart; resume-after-cap reads prior_messages.
        loaded = self._store(log).load("run1")
        assert loaded == messages
        # The shapes the agent loops replay verbatim survive the
        # JSONL round trip.
        assert loaded[2]["tool_calls"][0]["function"]["name"] == "write_file"
        assert loaded[3]["role"] == "tool"

    def test_snapshot_replace_semantics(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        store = self._store(log)
        store.save("run1", [{"role": "user", "content": "first"}])
        store.save("run1", [{"role": "user", "content": "second"}])
        # Newest agent_messages event wins on replay.
        loaded = self._store(log).load("run1")
        assert loaded == [{"role": "user", "content": "second"}]

    def test_clear_wins_over_snapshot_on_replay(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        store = self._store(log)
        store.save("run1", [{"role": "user", "content": "x"}])
        store.clear("run1")
        assert self._store(log).load("run1") is None

    def test_ttl_expires_replayed_history(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        self._store(log).save("run1", [{"role": "user", "content": "x"}])
        old = tmp_path / "sessions" / "run1.jsonl"
        stamp = time.time() - 7200
        os.utime(old, (stamp, stamp))
        assert AgentMessageStore(ttl_sec=3600, event_log=log).load(
            "run1"
        ) is None

    def test_no_log_behavior_unchanged(self):
        store = AgentMessageStore()
        store.save("s", [{"role": "user", "content": "x"}])
        assert store.load("s") == [{"role": "user", "content": "x"}]
        store.clear("s")
        assert AgentMessageStore().load("s") is None


# ================================================================
# init_session_stores wiring
# ================================================================


class TestInitWiring:
    def test_wires_log_by_default(self, tmp_path, monkeypatch):
        import model_harness.web.sessions as sessions_mod

        monkeypatch.delenv("SESSION_LOG_ENABLED", raising=False)
        log = init_session_stores(tmp_path)
        try:
            assert isinstance(log, SessionEventLog)
            sessions_mod.get_session_store().append_turns(
                "wired", "q", "a"
            )
            assert sessions_mod.get_agent_message_store().save(
                "wired", [{"role": "user", "content": "q"}]
            ) is None
            assert sessions_mod.get_agent_message_store().load("wired") == [
                {"role": "user", "content": "q"}
            ]
            # Log-backed: a second init (app restart) replays.
            init_session_stores(tmp_path)
            turns = sessions_mod.get_session_store().get_turns("wired")
            assert turns[-1]["content"] == "a"
        finally:
            # Restore pristine in-memory singletons for other tests.
            init_session_stores(tmp_path, enabled=False)

    def test_env_gate_disables(self, tmp_path, monkeypatch):
        import model_harness.web.sessions as sessions_mod

        monkeypatch.setenv("SESSION_LOG_ENABLED", "false")
        log = init_session_stores(tmp_path)
        try:
            assert log is None
            store = sessions_mod.get_session_store()
            assert store.event_log is None
        finally:
            monkeypatch.delenv("SESSION_LOG_ENABLED", raising=False)
            init_session_stores(tmp_path, enabled=False)


class TestSessionForking:
    def test_fork_copies_all_events(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        for i in range(3):
            log.append("s1", EVENT_CHAT_TURN,
                       {"user_text": f"q{i}", "assistant_text": f"a{i}"})
        fork_id = log.fork("s1")
        assert fork_id and fork_id.startswith("s1-fork-")
        events = log.read(fork_id)
        assert len(events) == 3
        assert events[0]["data"]["user_text"] == "q0"
        assert all(e.get("forked_from") == "s1" for e in events)
        assert len(log.read("s1")) == 3  # source untouched

    def test_fork_boundary_prefix(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        for i in range(4):
            log.append("s1", EVENT_CHAT_TURN,
                       {"user_text": f"q{i}", "assistant_text": ""})
        fork_id = log.fork("s1", boundary=2)
        assert [e["data"]["user_text"] for e in log.read(fork_id)] == [
            "q0", "q1"
        ]

    def test_fork_unknown_source_empty(self, tmp_path):
        assert SessionEventLog(tmp_path / "sessions").fork("never") == ""

    def test_fork_replays_into_fresh_store(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        ChatSessionStore(event_log=log).append_turns(
            "orig", "hello", "bonjour"
        )
        fork_id = log.fork("orig")
        turns = ChatSessionStore(event_log=log).get_turns(fork_id)
        assert turns[-1]["content"] == "bonjour"

    def test_fork_agent_history_for_retry(self, tmp_path):
        log = SessionEventLog(tmp_path / "sessions")
        AgentMessageStore(event_log=log).save(
            "run1", [{"role": "user", "content": "do the thing"}]
        )
        log.append("run1", EVENT_CHAT_TURN,
                   {"user_text": "extra", "assistant_text": ""})
        fork_id = log.fork("run1", boundary=1)  # history only, pre-extra
        loaded = AgentMessageStore(event_log=log).load(fork_id)
        assert loaded == [{"role": "user", "content": "do the thing"}]
