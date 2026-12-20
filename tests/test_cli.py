"""Tests for the small-coder CLI and REPL commands."""

from __future__ import annotations

from collections.abc import AsyncIterator
from io import StringIO
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, DeltaThinkingPart, FunctionModel
from rich.console import Console

from small_coder.agent import build_agent, build_usage_limits
from small_coder.cli import (
    apply_cli_overrides,
    build_parser,
    handle_slash_command,
    main,
    run_turn,
)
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


@pytest.mark.anyio
async def test_run_turn_streams_output_and_updates_history(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(),
        sandbox=SandboxSettings(working_dir=tmp_path),
    )
    agent = build_agent(settings)

    async def stream_fn(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaThinkingPart]]:
        yield {0: DeltaThinkingPart(content="checking")}
        yield "All tests pass."

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("All tests pass.")])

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

    assert output == "All tests pass."
    assert len(updated_history) >= 2
    rendered = buf.getvalue()
    assert "...thinking" in rendered
    assert "All tests pass." in rendered


def test_slash_commands_handle_tools_settings_permissions_and_clear() -> None:
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, no_color=True)
    settings = AppSettings(_env_file=None)
    history: list[ModelMessage] = []

    handled, should_exit, settings = handle_slash_command("/tools", settings, history, console)
    assert handled and not should_exit
    assert "read_file" in buf.getvalue()
    assert "run_command" in buf.getvalue()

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


def test_main_missing_config_returns_nonzero(tmp_path: Path) -> None:
    missing = tmp_path / "missing.toml"
    assert main(["--config", str(missing), "hi"]) == 1
