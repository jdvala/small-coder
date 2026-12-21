"""Tests for the Harbor / Terminal-Bench agent adapter."""

from __future__ import annotations

import json
import subprocess
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from evals.harbor_agent import SmallCoderHarborAgent


@dataclass
class _ExecResult:
    return_code: int
    stdout: str
    stderr: str


class _FakeHarborEnv:
    """In-directory fake Harbor environment executing commands inside `root`."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.commands: list[str] = []

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
    ) -> _ExecResult:
        del env, timeout_sec
        self.commands.append(command)
        run_cwd = Path(cwd) if cwd and Path(cwd).exists() else self.root
        proc = subprocess.run(
            ["sh", "-c", command],
            cwd=run_cwd,
            capture_output=True,
            text=True,
            check=False,
        )
        return _ExecResult(
            return_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
        )


def _streaming_model(fn: Any) -> FunctionModel:
    async def stream_fn(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        response = fn(messages, info)
        for index, part in enumerate(response.parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                yield {
                    index: DeltaToolCall(
                        name=part.tool_name,
                        json_args=json.dumps(part.args),
                        tool_call_id=part.tool_call_id,
                    )
                }

    return FunctionModel(fn, stream_function=stream_fn)


@pytest.mark.anyio
async def test_harbor_agent_reads_edits_and_runs_commands_in_environment(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_text("def greet():\n    return 'old'\n", encoding="utf-8")

    env = _FakeHarborEnv(tmp_path)
    step = 0

    def model_fn(messages: list[Any], info: Any) -> ModelResponse:
        nonlocal step
        del messages, info
        step += 1
        if step == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "edit_file",
                        {
                            "path": "app.py",
                            "old_text": "return 'old'",
                            "new_text": "return 'new'",
                        },
                    )
                ]
            )
        if step == 2:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "run_command", {"command": "python3 -c 'import app; print(app.greet())'"}
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("Updated app.py and verified.")])

    @dataclass
    class _Ctx:
        n_input_tokens: int = 0
        n_output_tokens: int = 0

    ctx = _Ctx()
    logs_dir = tmp_path / "agent_logs"
    agent = SmallCoderHarborAgent(logs_dir=logs_dir, model=_streaming_model(model_fn))
    await agent.setup(env)
    await agent.run("Update greet() to return 'new'", env, ctx)

    assert target.read_text(encoding="utf-8") == "def greet():\n    return 'new'\n"
    assert any("edit_file" not in cmd and "python3 -c" in cmd for cmd in env.commands)
    log_text = (logs_dir / "small_coder.log").read_text(encoding="utf-8")
    assert "CALL edit_file" in log_text
    assert "DONE run_command" in log_text
