"""Tests for the lightweight local eval suite runner."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from evals.runner import run_eval_task
from evals.tasks import EVAL_TASKS
from small_coder.core.settings import AppSettings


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
async def test_eval_runner_executes_task_and_verifies_pytest() -> None:
    task = next(item for item in EVAL_TASKS if item.name == "bugfix_off_by_one")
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
                            "path": "paginator.py",
                            "old_text": "    start = page * page_size",
                            "new_text": "    start = max(0, page - 1) * page_size",
                        },
                    )
                ]
            )
        if step == 2:
            return ModelResponse(parts=[ToolCallPart("run_command", {"command": "pytest -q"})])
        return ModelResponse(parts=[TextPart("Fixed off-by-one pagination.")])

    result = await run_eval_task(task, AppSettings(), model=_streaming_model(model_fn))

    assert result.passed is True
    assert result.name == "bugfix_off_by_one"
    assert result.tool_calls == 2
    assert result.edit_retries == 0
    assert result.error is None


@pytest.mark.anyio
async def test_eval_runner_reports_failure_when_tests_still_fail() -> None:
    task = next(item for item in EVAL_TASKS if item.name == "bugfix_off_by_one")

    def model_fn(messages: list[Any], info: Any) -> ModelResponse:
        del messages, info
        return ModelResponse(parts=[TextPart("Did nothing.")])

    result = await run_eval_task(task, AppSettings(), model=_streaming_model(model_fn))

    assert result.passed is False
    assert result.tool_calls == 0
    assert result.error is not None
