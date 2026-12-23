"""Tests for live JSONL tracing and read-only Unix socket inspection."""

from __future__ import annotations

import json
import tempfile
from io import StringIO
from pathlib import Path

import pytest
from prompt_toolkit.history import InMemoryHistory
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.usage import RequestUsage
from rich.console import Console

from small_coder.cli import _run_cli, build_parser
from small_coder.core.diagnostics import (
    LiveInspectServer,
    TraceRecorder,
    query_live_instance,
    read_recent_trace,
    summarize_history,
)
from small_coder.core.settings import AppSettings, SandboxSettings
from small_coder.ui.tui import FullScreenTUI


def test_trace_recorder_writes_and_reads_jsonl(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    recorder = TraceRecorder.for_pid(run_dir, pid=4242)
    recorder.record("turn_start", prompt="fix bug")
    recorder.record("tool_call", tool="read_file", path="app.py")

    events = read_recent_trace(run_dir / "latest.jsonl", limit=10)
    assert len(events) == 2
    assert events[0]["kind"] == "turn_start"
    assert events[1]["tool"] == "read_file"


def test_summarize_history_captures_usage_and_parts() -> None:
    messages = [
        ModelRequest(parts=[UserPromptPart("hello")]),
        ModelResponse(
            parts=[ToolCallPart("read_file", {"path": "a.py"}, tool_call_id="c1"), TextPart("ok")],
            usage=RequestUsage(input_tokens=1500, output_tokens=80),
        ),
    ]
    summary = summarize_history(messages)
    assert len(summary) == 2
    assert summary[0]["role"] == "request"
    assert summary[1]["usage"] == {"input_tokens": 1500, "output_tokens": 80}


@pytest.mark.anyio
async def test_live_inspect_server_and_tui_snapshot(tmp_path: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="sc-", dir="/tmp") as short_dir:
        run_dir = Path(short_dir)
        settings = AppSettings(
            _env_file=None,
            sandbox=SandboxSettings(backend="local", working_dir=tmp_path),
        )
        tui = FullScreenTUI(
            settings,
            history=InMemoryHistory(),
            sessions_dir=tmp_path / "sessions",
            run_dir=run_dir,
        )
        tui._trace.record("turn_start", prompt="check status")
        tui.transcript.add_notice("Working", tone="info")

        direct_full = tui.inspect_snapshot("all")
        assert direct_full["state"]["live"] is True
        assert direct_full["state"]["model"] == settings.agent.model
        assert len(direct_full["transcript"]) >= 1
        assert direct_full["trace"][-1]["kind"] == "turn_start"

        direct_state = tui.inspect_snapshot("state")
        assert "state" in direct_state and "transcript" not in direct_state

        sock_path = run_dir / "test.sock"
        server = LiveInspectServer(sock_path, tui.inspect_snapshot, run_dir=run_dir)
        await server.start()
        try:
            full = await query_live_instance(sock_path, section="all")
            if full is not None:
                assert full["state"]["model"] == settings.agent.model
                state_only = await query_live_instance(run_dir / "latest.sock", section="state")
                assert state_only is not None
                assert "state" in state_only and "transcript" not in state_only
        finally:
            await server.stop()

        assert not sock_path.exists()
        assert await query_live_instance(sock_path) is None


@pytest.mark.anyio
async def test_cli_inspect_falls_back_to_trace_when_no_socket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_query(*args: object, **kwargs: object) -> None:
        del args, kwargs
        return None

    monkeypatch.setattr("small_coder.core.diagnostics.query_live_instance", fake_query)
    monkeypatch.setattr(
        "small_coder.core.diagnostics.read_recent_trace",
        lambda limit=40: [{"kind": "turn_end", "context_tokens": 1200}],
    )
    args = build_parser().parse_args(["--inspect", "state"])
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, no_color=True)
    code = await _run_cli(args, console)
    assert code == 0
    payload = json.loads(buf.getvalue())
    assert payload["live"] is False
    assert payload["trace"][0]["kind"] == "turn_end"
