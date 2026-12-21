"""Persist and restore conversation sessions under ~/.config/small-coder/sessions."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter
from pydantic_ai.usage import RunUsage


@dataclass(slots=True)
class SessionMeta:
    """Metadata stored alongside a session's message history."""

    session_id: str
    updated_at: float
    working_dir: str
    model: str
    session_usage: RunUsage = field(default_factory=RunUsage)
    workspace_ref: dict[str, str] | None = None


@dataclass(slots=True)
class SessionRecord:
    """One persisted session: metadata plus the full message history."""

    meta: SessionMeta
    history: list[ModelMessage]

    @property
    def session_id(self) -> str:
        return self.meta.session_id


def default_sessions_dir() -> Path:
    """Return the directory where session JSON files are stored."""
    return Path.home() / ".config" / "small-coder" / "sessions"


def new_session_id() -> str:
    """Generate a fresh, collision-resistant session id."""
    return f"{time.time_ns():013x}-{uuid.uuid4().hex[:8]}"


def _session_path(session_id: str, sessions_dir: Path | None) -> Path:
    base = sessions_dir if sessions_dir is not None else default_sessions_dir()
    return base / f"{session_id}.json"


def _usage_from_dict(data: dict[str, Any]) -> RunUsage:
    names = {f.name for f in fields(RunUsage)}
    return RunUsage(**{k: v for k, v in data.items() if k in names})


def _usage_to_dict(usage: RunUsage) -> dict[str, int]:
    return {f.name: getattr(usage, f.name) for f in fields(RunUsage)}


def _meta_from_raw(raw: dict[str, Any], fallback_id: str) -> SessionMeta:
    """Rebuild session metadata from a persisted payload."""
    stored = raw.get("meta")
    if not isinstance(stored, dict):
        stored = raw
    try:
        updated_at = float(stored.get("updated_at") or 0.0)
    except (TypeError, ValueError):
        updated_at = 0.0
    return SessionMeta(
        session_id=str(stored.get("session_id") or fallback_id),
        updated_at=updated_at,
        working_dir=str(stored.get("working_dir") or ""),
        model=str(stored.get("model") or ""),
        session_usage=_usage_from_dict(raw.get("session_usage") or {}),
        workspace_ref=stored.get("workspace_ref"),
    )


def save_session(
    session_id: str,
    history: list[ModelMessage],
    *,
    working_dir: Path | str,
    model: str,
    session_usage: RunUsage | None = None,
    workspace_ref: dict[str, str] | None = None,
    sessions_dir: Path | None = None,
) -> Path:
    """Serialize session history to disk, returning the written path."""
    path = _session_path(session_id, sessions_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = SessionMeta(
        session_id=session_id,
        updated_at=time.time(),
        working_dir=str(working_dir),
        model=model,
        session_usage=session_usage or RunUsage(),
        workspace_ref=workspace_ref,
    )
    payload = {
        "meta": {
            "session_id": meta.session_id,
            "updated_at": meta.updated_at,
            "working_dir": meta.working_dir,
            "model": meta.model,
            "workspace_ref": meta.workspace_ref,
        },
        "session_usage": _usage_to_dict(meta.session_usage),
        "messages": ModelMessagesTypeAdapter.dump_python(list(history), mode="json"),
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def load_session(session_id: str, *, sessions_dir: Path | None = None) -> SessionRecord | None:
    """Load one session by id, or return None when it does not exist."""
    path = _session_path(session_id, sessions_dir)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    messages = raw.get("messages")
    if messages is None:
        return None
    try:
        history = list(ModelMessagesTypeAdapter.validate_python(messages))
    except (ValueError, TypeError):
        return None
    return SessionRecord(meta=_meta_from_raw(raw, session_id), history=history)


def _iter_session_files(sessions_dir: Path) -> list[Path]:
    if not sessions_dir.is_dir():
        return []
    return sorted(p for p in sessions_dir.glob("*.json") if p.is_file())


def delete_session(session_id: str, *, sessions_dir: Path | None = None) -> bool:
    """Delete the session file for `session_id`; return whether it existed."""
    path = _session_path(session_id, sessions_dir)
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def list_sessions(
    *, sessions_dir: Path | None = None, limit: int | None = None
) -> list[SessionMeta]:
    """List saved session metadata, newest first."""
    base = sessions_dir if sessions_dir is not None else default_sessions_dir()
    sessions: list[SessionMeta] = []
    for path in _iter_session_files(base):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if raw.get("messages") is None:
            continue
        sessions.append(_meta_from_raw(raw, path.stem))
    sessions.sort(key=lambda m: m.updated_at, reverse=True)
    if limit is not None:
        return sessions[:limit]
    return sessions


def load_latest_session(*, sessions_dir: Path | None = None) -> SessionRecord | None:
    """Load the most recently updated session, or None when none exists."""
    base = sessions_dir if sessions_dir is not None else default_sessions_dir()
    for path in _iter_session_files(base):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        messages = raw.get("messages")
        if messages is None:
            continue
        try:
            history = list(ModelMessagesTypeAdapter.validate_python(messages))
        except (ValueError, TypeError):
            continue
        return SessionRecord(meta=_meta_from_raw(raw, path.stem), history=history)
    return None


def latest_session_id(*, sessions_dir: Path | None = None) -> str | None:
    """Return the id of the most recently updated session, if any."""
    base = sessions_dir if sessions_dir is not None else default_sessions_dir()
    newest: SessionMeta | None = None
    for path in _iter_session_files(base):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if raw.get("messages") is None:
            continue
        candidate = _meta_from_raw(raw, path.stem)
        if newest is None or candidate.updated_at > newest.updated_at:
            newest = candidate
    return newest.session_id if newest is not None else None
