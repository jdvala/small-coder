"""Tests for the small-coder CLI, stream display, and REPL commands."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from io import StringIO
from pathlib import Path

import pytest
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaThinkingPart, FunctionModel
from pydantic_ai.usage import RunUsage
from rich.console import Console

from small_coder import __version__
from small_coder.agent import build_agent, build_usage_limits
from small_coder.cli import (
    apply_cli_overrides,
    build_parser,
    handle_slash_command,
    main,
    run_repl,
    run_turn,
)
from small_coder.display import StreamDisplay, format_usage_summary
from small_coder.settings import AgentSettings, AppSettings, SandboxSettings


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
        await run_repl(settings, console=console, agent=agent, prompt_fn=fake_prompt)

    out = buf.getvalue()
    assert "First reply" in out
    assert "Connection refused" in out
    assert "127.0.0.1:9999/v1" in out
    assert "Session usage:" in out


def test_main_missing_config_returns_nonzero(tmp_path: Path) -> None:
    missing = tmp_path / "missing.toml"
    assert main(["--config", str(missing), "hi"]) == 1
