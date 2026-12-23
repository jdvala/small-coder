"""Tests for the sessions persistence module."""

from __future__ import annotations

import time
from pathlib import Path

from pydantic_ai.messages import ModelMessage, ModelRequest, UserPromptPart

from small_coder.core.sessions import (
    SessionMeta,
    delete_session,
    latest_session_id,
    list_sessions,
    load_latest_session,
    load_session,
    new_session_id,
    save_session,
)


def _history() -> list[ModelMessage]:
    return [ModelRequest(parts=[UserPromptPart(content="hello")])]


def test_save_and_load_roundtrip(tmp_path: Path) -> None:
    path = save_session(
        "s1",
        _history(),
        working_dir="/tmp",
        model="test-model",
        sessions_dir=tmp_path,
    )
    assert path.is_file()

    record = load_session("s1", sessions_dir=tmp_path)
    assert record is not None
    assert record.session_id == "s1"
    assert len(record.history) == 1
    assert record.meta.model == "test-model"
    assert record.meta.working_dir == "/tmp"


def test_load_missing_session_returns_none(tmp_path: Path) -> None:
    assert load_session("nope", sessions_dir=tmp_path) is None


def test_list_sessions_sorted_by_updated_at(tmp_path: Path) -> None:
    save_session("old", _history(), working_dir="/tmp", model="m", sessions_dir=tmp_path)
    time.sleep(0.01)
    save_session("new", _history(), working_dir="/tmp", model="m", sessions_dir=tmp_path)

    records = list_sessions(sessions_dir=tmp_path)
    assert [r.session_id for r in records] == ["new", "old"]

    limited = list_sessions(sessions_dir=tmp_path, limit=1)
    assert [r.session_id for r in limited] == ["new"]


def test_latest_session_id(tmp_path: Path) -> None:
    assert latest_session_id(sessions_dir=tmp_path) is None

    save_session("a", _history(), working_dir="/tmp", model="m", sessions_dir=tmp_path)
    time.sleep(0.01)
    save_session("b", _history(), working_dir="/tmp", model="m", sessions_dir=tmp_path)

    assert latest_session_id(sessions_dir=tmp_path) == "b"


def test_load_latest_session(tmp_path: Path) -> None:
    save_session("a", _history(), working_dir="/tmp", model="m", sessions_dir=tmp_path)
    record = load_latest_session(sessions_dir=tmp_path)
    assert record is not None
    assert record.session_id == "a"

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    assert load_latest_session(sessions_dir=empty_dir) is None


def test_delete_session(tmp_path: Path) -> None:
    save_session("a", _history(), working_dir="/tmp", model="m", sessions_dir=tmp_path)
    assert delete_session("a", sessions_dir=tmp_path) is True
    assert delete_session("a", sessions_dir=tmp_path) is False
    assert load_session("a", sessions_dir=tmp_path) is None


def test_list_sessions_ignores_invalid_files(tmp_path: Path) -> None:
    (tmp_path / "not-json.json").write_text("{oops", encoding="utf-8")
    save_session("a", _history(), working_dir="/tmp", model="m", sessions_dir=tmp_path)

    records = list_sessions(sessions_dir=tmp_path)
    assert [r.session_id for r in records] == ["a"]


def test_new_session_id_is_unique() -> None:
    ids = {new_session_id() for _ in range(5)}
    assert len(ids) == 5


def test_session_meta_defaults() -> None:
    meta = SessionMeta(session_id="s", updated_at=0.0, working_dir="/w", model="m")
    assert meta.session_usage.requests == 0
    assert meta.workspace_ref is None
