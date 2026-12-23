"""Live JSONL trace recorder and read-only Unix socket inspection for running sessions."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse


def default_run_dir() -> Path:
    """Return the user-private runtime directory for live traces and inspect sockets."""
    return Path.home() / ".config" / "small-coder" / "run"


def ensure_run_dir(run_dir: Path | None = None) -> Path | None:
    """Create `run_dir` with `0700` permissions if needed; return `None` if unwritable."""
    target = run_dir or default_run_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(target, 0o700)
    except OSError:
        return None
    return target


def _update_latest_link(link_path: Path, target: Path) -> None:
    with contextlib.suppress(OSError):
        if link_path.is_symlink() or link_path.exists():
            link_path.unlink()
        link_path.symlink_to(target.name)


@dataclass
class TraceRecorder:
    """Append-only JSONL event logger flushed immediately for live tailing."""

    path: Path | None

    @classmethod
    def for_pid(cls, run_dir: Path | None = None, *, pid: int | None = None) -> TraceRecorder:
        base = ensure_run_dir(run_dir)
        if base is None:
            return cls(path=None)
        proc_id = os.getpid() if pid is None else pid
        trace_path = base / f"trace-{proc_id}.jsonl"
        _update_latest_link(base / "latest.jsonl", trace_path)
        return cls(path=trace_path)

    def record(self, kind: str, **fields: Any) -> None:
        """Append one JSONL event with timestamp and flush immediately."""
        if self.path is None:
            return
        payload = {"ts": round(time.time(), 3), "kind": kind, **fields}
        line = json.dumps(payload, default=str)
        with contextlib.suppress(OSError), self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()


def summarize_history(messages: Sequence[ModelMessage], *, limit: int = 20) -> list[dict[str, Any]]:
    """Summarize recent `ModelMessage` entries without dumping huge raw payloads."""
    tail = messages[-limit:]
    items: list[dict[str, Any]] = []
    start_idx = max(0, len(messages) - len(tail))
    for offset, msg in enumerate(tail):
        idx = start_idx + offset
        parts_info: list[dict[str, Any]] = []
        for part in getattr(msg, "parts", ()):
            kind = getattr(part, "part_kind", type(part).__name__)
            info: dict[str, Any] = {"kind": kind}
            if hasattr(part, "tool_name") and part.tool_name:
                info["tool"] = part.tool_name
            content = getattr(part, "content", None)
            if content is not None:
                text = str(content)
                info["chars"] = len(text)
                info["preview"] = text[:120]
            parts_info.append(info)
        entry: dict[str, Any] = {
            "index": idx,
            "role": "request" if isinstance(msg, ModelRequest) else "response",
            "parts": parts_info,
        }
        if isinstance(msg, ModelResponse):
            usage = getattr(msg, "usage", None)
            if usage is not None:
                entry["usage"] = {
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                }
        items.append(entry)
    return items


class LiveInspectServer:
    """Read-only Unix domain socket exposing live TUI state as JSON."""

    def __init__(
        self,
        socket_path: Path,
        snapshot_fn: Callable[[str], dict[str, Any]],
        *,
        run_dir: Path | None = None,
    ) -> None:
        self.socket_path = socket_path
        self._snapshot_fn = snapshot_fn
        self._run_dir = run_dir or socket_path.parent
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        if ensure_run_dir(self._run_dir) is None:
            return
        with contextlib.suppress(OSError):
            if self.socket_path.exists():
                self.socket_path.unlink()
        try:
            self._server = await asyncio.start_unix_server(
                self._handle_client, path=str(self.socket_path)
            )
        except OSError:
            self._server = None
            return
        with contextlib.suppress(OSError):
            os.chmod(self.socket_path, 0o600)
        _update_latest_link(self._run_dir / "latest.sock", self.socket_path)

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=2.0)
            section = raw.decode("utf-8", errors="replace").strip() or "all"
            payload = self._snapshot_fn(section)
            writer.write((json.dumps(payload, default=str) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception as exc:  # noqa: BLE001
            with contextlib.suppress(Exception):
                writer.write((json.dumps({"error": str(exc)}) + "\n").encode("utf-8"))
                await writer.drain()
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None
        with contextlib.suppress(OSError):
            if self.socket_path.exists():
                self.socket_path.unlink()
        latest = self._run_dir / "latest.sock"
        with contextlib.suppress(OSError):
            if latest.is_symlink() and latest.readlink().name == self.socket_path.name:
                latest.unlink()


def read_recent_trace(trace_path: Path | None = None, *, limit: int = 40) -> list[dict[str, Any]]:
    """Read the last `limit` parsed events from a JSONL trace file."""
    target = trace_path or (default_run_dir() / "latest.jsonl")
    if not target.exists():
        return []
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    events: list[dict[str, Any]] = []
    for line in lines:
        if not line.strip():
            continue
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                events.append(parsed)
    return events


async def query_live_instance(
    socket_path: Path | None = None,
    *,
    section: str = "all",
    timeout_s: float = 2.0,
) -> dict[str, Any] | None:
    """Query a running `small-coder` Unix socket; return `None` if unavailable."""
    target = socket_path or (default_run_dir() / "latest.sock")
    if not target.exists():
        return None
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(str(target)), timeout=timeout_s
        )
    except OSError:
        return None
    try:
        writer.write(f"{section}\n".encode())
        await writer.drain()
        raw = await asyncio.wait_for(reader.readline(), timeout=timeout_s)
        if not raw:
            return None
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
        return parsed if isinstance(parsed, dict) else None
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
