"""Tests for the small-coder CLI, stream display, and REPL commands."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from io import StringIO
from pathlib import Path

import pytest
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaThinkingPart, FunctionModel
from pydantic_ai.usage import RunUsage
from pydantic_ai_harness.file_system import (
    FileChangeRequestedEvent,
    FileEditedEvent,
    FileWrittenEvent,
)
from pydantic_ai_harness.shell import CommandFinishedEvent, CommandOutputEvent
from rich.console import Console

from small_coder import __version__
from small_coder.cli import (
    _make_sandbox_status_printer,
    apply_cli_overrides,
    build_parser,
    handle_slash_command,
    main,
    run_repl,
    run_turn,
)
from small_coder.core.agent import build_agent, build_usage_limits
from small_coder.core.permissions import ApprovalPromptInfo
from small_coder.core.settings import AgentSettings, AppSettings, SandboxSettings
from small_coder.ui.display import (
    DisplayController,
    StreamDisplay,
    TurnTranscriptState,
    format_usage_summary,
    render_approval_card,
    render_diffs_summary,
    render_expanded_output,
    render_unified_diff,
)


def test_cli_flags_override_settings(tmp_path: Path) -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "--model",
            "openrouter:qwen/qwen3-30b",
            "--sandbox",
            "apple-container",
            "--mode",
            "read-only",
            "--working-dir",
            str(tmp_path),
            "--allow-extra-tools",
            "--no-thinking",
            "--no-permission",
            "Fix",
            "tests",
        ]
    )
    updated = apply_cli_overrides(AppSettings(_env_file=None), args)
    assert args.prompt == ["Fix", "tests"]
    assert updated.agent.model == "openrouter:qwen/qwen3-30b"
    assert updated.agent.adaptive_reasoning is False
    assert updated.agent.thinking is False
    assert updated.sandbox.backend == "apple-container"
    assert updated.sandbox.working_dir == tmp_path
    assert updated.permissions.mode == "read-only"
    assert updated.permissions.no_permission is True
    assert updated.plugins.allow_extra_tools is True


def test_main_version_and_print_config(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--version"]) == 0
    assert __version__ in capsys.readouterr().out

    assert main(["--print-config"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["agent"]["model"] == "ollama:qwen4"
    assert parsed["sandbox"]["backend"] == "local"


@pytest.mark.anyio
async def test_run_turn_streams_output_without_duplication(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(),
        sandbox=SandboxSettings(working_dir=tmp_path),
    )
    agent = build_agent(settings)
    long_lines = "\n".join(f"Line {i}: details" for i in range(60))

    async def stream_fn(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaThinkingPart]]:
        yield {0: DeltaThinkingPart(content="checking")}
        yield long_lines

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(long_lines)])

    buf = StringIO()
    console = Console(file=buf, force_terminal=False, no_color=True)
    history: list[ModelMessage] = []

    with agent.override(model=FunctionModel(model_fn, stream_function=stream_fn)):
        output, updated_history = await run_turn(
            agent,
            "Check tests",
            message_history=history,
            usage_limits=build_usage_limits(settings.harness),
            console=console,
        )

    assert output == long_lines
    assert len(updated_history) >= 2
    rendered = buf.getvalue()
    assert rendered.count("Line 0: details") == 1
    assert rendered.count("Line 59: details") == 1
    assert "...thinking" in rendered
    assert "req" in rendered


def test_stream_display_handles_thinking_text_rejection_and_tools() -> None:
    buf = StringIO()
    console = Console(file=buf, force_terminal=True, width=100, no_color=True)
    display = StreamDisplay(console)

    display.on_thinking("step 1")
    display.on_rejected()
    display.on_thinking("step 2")
    display.on_text("Hello world")
    display.on_tool_call(ToolCallPart("read_file", {"path": "foo.py"}))
    display.finish()

    out = buf.getvalue()
    assert "retrying" in out.lower()
    assert "Thought (6 chars)" in out
    assert out.count("Hello world") == 1
    assert "read_file" in out


def test_format_usage_summary_includes_reasoning_and_speed() -> None:
    usage = RunUsage(input_tokens=100, output_tokens=50, output_reasoning_tokens=20, requests=1)
    summary = format_usage_summary(usage, 2.0)
    assert "100 in" in summary
    assert "50 out" in summary
    assert "20 reasoning" in summary
    assert "1 req" in summary
    assert "25.0 tok/s" in summary

    large = format_usage_summary(
        RunUsage(
            input_tokens=23_200,
            cache_read_tokens=18_000,
            output_tokens=1_500,
            output_reasoning_tokens=2_000,
        ),
        10.0,
    )
    assert "5.2k in" in large
    assert "18k cached" in large
    assert "1.5k out" in large
    assert "2k reasoning" in large


def test_slash_commands_handle_tools_settings_usage_permissions_and_clear() -> None:
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, no_color=True)
    settings = AppSettings(_env_file=None)
    history: list[ModelMessage] = []
    usage = RunUsage(input_tokens=10, output_tokens=5, requests=1)

    handled, should_exit, settings = handle_slash_command("/tools", settings, history, console)
    assert handled and not should_exit
    assert "read_file" in buf.getvalue()
    assert "run_command" in buf.getvalue()

    handled, should_exit, settings = handle_slash_command(
        "/usage", settings, history, console, session_usage=usage
    )
    assert handled and not should_exit
    assert "10 in" in buf.getvalue()

    handled, should_exit, settings = handle_slash_command(
        "/permissions read-only", settings, history, console
    )
    assert handled and not should_exit
    assert settings.permissions.mode == "read-only"

    handled, should_exit, settings = handle_slash_command("/settings", settings, history, console)
    assert handled and not should_exit
    assert "ollama:qwen4" in buf.getvalue()

    handled, should_exit, settings = handle_slash_command("/exit", settings, history, console)
    assert handled and should_exit

    handled, should_exit, settings = handle_slash_command(
        "/exit --no-sync", settings, history, console
    )
    assert handled and should_exit

    handled, should_exit, settings = handle_slash_command("/exit!", settings, history, console)
    assert handled and should_exit


@pytest.mark.anyio
async def test_run_repl_headless_multiturn_and_error_recovery(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(base_url="http://127.0.0.1:9999/v1"),
        sandbox=SandboxSettings(working_dir=tmp_path),
    )
    agent = build_agent(settings)
    calls = 0

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            return ModelResponse(parts=[TextPart("First reply")])
        raise ModelAPIError(model_name="qwen4", message="Connection refused")

    async def stream_fn(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        nonlocal calls
        calls += 1
        if calls == 1:
            yield "First reply"
            return
        raise ModelAPIError(model_name="qwen4", message="Connection refused")

    inputs = iter(["hello", "fail now", "/usage", "/exit"])

    async def fake_prompt() -> str:
        return next(inputs)

    buf = StringIO()
    console = Console(file=buf, force_terminal=False, no_color=True)
    with agent.override(model=FunctionModel(model_fn, stream_function=stream_fn)):
        await run_repl(
            settings,
            console=console,
            agent=agent,
            prompt_fn=fake_prompt,
            sessions_dir=tmp_path / "sessions",
        )

    out = buf.getvalue()
    assert "First reply" in out
    assert "Connection refused" in out
    assert "127.0.0.1:9999/v1" in out
    assert "Session usage:" in out


def test_main_missing_config_returns_nonzero(tmp_path: Path) -> None:
    missing = tmp_path / "missing.toml"
    assert main(["--config", str(missing), "hi"]) == 1


def test_render_unified_diff_bounds_lines_and_handles_brackets() -> None:
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=100, no_color=True)
    diff = "\n".join(
        [
            "--- a/app.py",
            "+++ b/app.py",
            "@@ -1,2 +1,2 @@",
            "-items[0] = 'old'",
            "+items[0] = 'new'",
            "+extra_1",
            "+extra_2",
        ]
    )
    render_unified_diff(diff, console, max_lines=5)
    out = buf.getvalue()
    assert "--- a/app.py" in out
    assert "+items[0] = 'new'" in out
    assert "(+2 more lines)" in out


def test_render_approval_card_shows_person_only_and_diff() -> None:
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=100, no_color=True)
    info = ApprovalPromptInfo(
        call=ToolCallPart("write_file", {"path": ".env", "content": "KEY=1\n"}),
        action="write",
        subject=".env",
        reason="Protected path",
        person_only=True,
        diff_preview="--- /dev/null\n+++ b/.env\n@@ -0,0 +1 @@\n+KEY=1",
    )
    render_approval_card(info, console)
    out = buf.getvalue()
    assert "PERSON ONLY" in out
    assert "Protected path" in out
    assert "+KEY=1" in out


def test_stream_display_captures_diffs_commands_and_tool_outputs() -> None:
    buf = StringIO()
    console = Console(file=buf, force_terminal=True, width=100, no_color=True)
    transcript = TurnTranscriptState()
    display = StreamDisplay(console, transcript=transcript)
    controller = DisplayController(current=display)

    display.on_thinking("planning")
    controller.pause_for_prompt()
    assert "Thought (8 chars)" in buf.getvalue()

    display.on_tool_call(ToolCallPart("edit_file", {"path": "foo.py"}, tool_call_id="e1"))
    display.on_file_edited(
        FileEditedEvent(
            tool_call_id="e1",
            path="foo.py",
            root_dir="/tmp",
            content_hash="abc",
            diff="--- a/foo.py\n+++ b/foo.py\n@@ -1 +1 @@\n-old\n+new",
            truncated=False,
        )
    )
    display.on_tool_result(ToolReturnPart("edit_file", "Edited foo.py.", tool_call_id="e1"))

    display.on_tool_call(ToolCallPart("write_file", {"path": "bar.py"}, tool_call_id="w1"))
    display.on_file_change_requested(
        FileChangeRequestedEvent(
            tool_call_id="w1",
            path="bar.py",
            root_dir="/tmp",
            operation="write",
            diff="--- /dev/null\n+++ b/bar.py\n@@ -0,0 +1 @@\n+print(1)",
            truncated=False,
        )
    )
    display.on_file_written(
        FileWrittenEvent(tool_call_id="w1", path="bar.py", root_dir="/tmp", content_hash="def")
    )
    display.on_tool_result(
        ToolReturnPart("write_file", "Wrote 8 chars to bar.py.", tool_call_id="w1")
    )

    display.on_tool_call(ToolCallPart("run_command", {"command": "pytest -q"}, tool_call_id="r1"))
    display.on_tool_result(ToolReturnPart("run_command", "[stdout]\n2 passed\n", tool_call_id="r1"))

    display.on_tool_call(ToolCallPart("shell", {"command": "ls"}, tool_call_id="s1"))
    display.on_command_output(CommandOutputEvent(tool_call_id="s1", text="a.py\nb.py\n"))
    display.on_command_finished(
        CommandFinishedEvent(
            tool_call_id="s1",
            pid=123,
            output_path="/tmp/out",
            status_path="/tmp/status",
            exit_code=0,
            truncated=False,
            line_count=2,
        )
    )
    display.on_tool_result(ToolReturnPart("shell", "a.py\nb.py\n", tool_call_id="s1"))
    display.finish()

    out = buf.getvalue()
    assert "+new" in out
    assert "+print(1)" in out
    assert "  ✓" in out
    assert "exit 0" not in out
    assert "Ctrl+O to expand" not in out
    assert len(transcript.diffs) == 2
    latest = transcript.latest_output()
    assert latest is not None
    assert "a.py" in latest.content

    expand_buf = StringIO()
    expand_console = Console(file=expand_buf, force_terminal=False, width=100, no_color=True)
    render_expanded_output(latest, expand_console)
    render_diffs_summary(transcript.diffs, expand_console)
    expanded = expand_buf.getvalue()
    assert "b.py" in expanded

    display.on_tool_call(ToolCallPart("shell", {"command": "false"}, tool_call_id="s2"))
    display.on_command_output(CommandOutputEvent(tool_call_id="s2", text="err 1\nerr 2\n"))
    display.on_command_finished(
        CommandFinishedEvent(
            tool_call_id="s2",
            pid=124,
            output_path="/tmp/out2",
            status_path="/tmp/status2",
            exit_code=1,
            truncated=False,
            line_count=2,
        )
    )
    err_out = buf.getvalue()
    assert "exit 1" in err_out
    assert "err 2" in err_out
    assert "bar.py" in expanded


def test_make_sandbox_status_printer_prints_escaped_message() -> None:
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, no_color=True)

    on_status = _make_sandbox_status_printer(console)
    on_status("starting [bold]sandbox[/bold]")

    out = buf.getvalue()
    # Brackets are escaped so they render literally instead of as markup.
    assert "• starting [bold]sandbox[/bold]" in out
    assert "[dim]" not in out


@pytest.mark.anyio
async def test_run_repl_forwards_on_sandbox_status_to_build_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(working_dir=tmp_path),
    )
    captured: list[object] = []

    def fake_build_agent(*args: object, **kwargs: object) -> object:
        captured.append(kwargs.get("on_sandbox_status"))
        return object()

    import small_coder.cli as cli_module

    inputs = iter(["/exit"])

    async def fake_prompt() -> str:
        return next(inputs)

    buf = StringIO()
    console = Console(file=buf, force_terminal=False, no_color=True)
    monkeypatch.setattr(cli_module, "build_agent", fake_build_agent)
    await cli_module.run_repl(settings, console=console, prompt_fn=fake_prompt)

    assert len(captured) == 1
    on_status = captured[0]
    assert callable(on_status)


@pytest.mark.anyio
async def test_run_cli_forwards_on_sandbox_status_to_build_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[object] = []

    def fake_build_agent(*args: object, **kwargs: object) -> object:
        captured.append(kwargs.get("on_sandbox_status"))
        return object()

    import small_coder.cli as cli_module

    async def fake_run_turn(*args: object, **kwargs: object) -> tuple[str, list[object]]:
        return "", []

    async def fake_cleanup(*args: object, **kwargs: object) -> None:
        return None

    args = cli_module.build_parser().parse_args(["hello"])
    args.config = None
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, no_color=True)
    monkeypatch.setattr(cli_module, "build_agent", fake_build_agent)
    monkeypatch.setattr(cli_module, "run_turn", fake_run_turn)
    monkeypatch.setattr(cli_module, "_cleanup_sandbox_ref", fake_cleanup)
    await cli_module._run_cli(args, console)

    assert len(captured) == 1
    on_status = captured[0]
    assert callable(on_status)


def test_cli_parser_and_configure_logging(tmp_path: Path) -> None:
    import logging

    from small_coder.cli import _configure_logging, build_parser

    log_path = tmp_path / "logs" / "debug.log"
    args = build_parser().parse_args(["--log-file", str(log_path), "--debug", "hello"])
    assert args.log_file == log_path
    assert args.debug is True

    root = logging.getLogger()
    before = len(root.handlers)
    _configure_logging(args)
    try:
        assert root.level == logging.DEBUG
        assert len(root.handlers) == before + 1
        assert log_path.exists()
    finally:
        for handler in root.handlers[before:]:
            handler.close()
            root.removeHandler(handler)


def test_cli_format_turn_error_includes_sandbox_hint() -> None:
    from small_coder.cli import _format_turn_error

    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(backend="docker", image="small-coder-sandbox:latest"),
    )
    result = _format_turn_error(Exception("unable to find image"), settings)
    assert "Run 'small-coder --build-sandbox'" in result
    assert "make sandbox-image" in result
