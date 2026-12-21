"""Tests for small-model safeguards."""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator
from typing import Any

import pytest
from pydantic_ai import Agent, AgentStreamEvent, RunContext
from pydantic_ai.exceptions import ModelRetry, ToolFailed, UnexpectedModelBehavior
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    SystemPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaThinkingPart, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import RunUsage
from pydantic_ai_harness.detect_loops import DetectedLoop, StreamSample

from small_coder.settings import AgentSettings
from small_coder.small_model import (
    BoundToolOutputs,
    ExhaustedRetryRecovery,
    SetToolStrict,
    ThinkingBudgetDetector,
    ThinkingBudgetState,
    build_adaptive_reasoning,
    build_loop_detector,
    build_tool_output_limits,
)


def _dummy_ctx() -> RunContext[Any]:
    return RunContext(deps=None, model=TestModel(), usage=RunUsage())


@pytest.mark.anyio
async def test_thinking_budget_detector_flags_non_repeating_overthinking() -> None:
    detector = ThinkingBudgetDetector(max_thinking_chars=100)
    sample = StreamSample(
        channel="thinking",
        text="Step 1: analyze module structure carefully. " * 4,
        total_chars=150,
        new_chars=50,
        tool_name=None,
    )
    result = await detector.detect(_dummy_ctx(), sample)
    assert result is not None
    assert result.count == 1


@pytest.mark.anyio
async def test_thinking_budget_detector_allows_short_thinking() -> None:
    detector = ThinkingBudgetDetector(max_thinking_chars=500)
    sample = StreamSample(
        channel="thinking",
        text="I will read src/main.py first.",
        total_chars=30,
        new_chars=30,
        tool_name=None,
    )
    assert await detector.detect(_dummy_ctx(), sample) is None


def test_loop_detector_interrupts_overthinking_and_retries() -> None:
    attempts = 0

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return ModelResponse(
                parts=[
                    ThinkingPart(content="A" * 40 + "B" * 40 + "C" * 40),
                    TextPart("thinking..."),
                ]
            )
        has_nudge = any(
            isinstance(part, (SystemPromptPart, UserPromptPart))
            and "Stop deliberating" in str(part.content)
            for msg in messages
            if hasattr(msg, "parts")
            for part in msg.parts
        )
        assert has_nudge
        return ModelResponse(parts=[TextPart("done")])

    agent = Agent(
        FunctionModel(model_fn),
        capabilities=[build_loop_detector(max_thinking_chars=60)],
    )
    result = agent.run_sync("Fix the bug")
    assert result.output == "done"
    assert attempts == 2


@pytest.mark.anyio
async def test_loop_detector_interrupts_streaming_overthinking() -> None:
    attempts = 0

    async def stream_fn(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaThinkingPart]]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            for _ in range(10):
                yield {0: DeltaThinkingPart(content="Deliberating endlessly without acting. ")}
            return
        yield "done"

    async def drain_events(ctx: RunContext[Any], events: AsyncIterable[AgentStreamEvent]) -> None:
        async for _ in events:
            pass

    agent = Agent(
        FunctionModel(stream_function=stream_fn),
        capabilities=[build_loop_detector(max_thinking_chars=60)],
    )
    result = await agent.run("Fix the bug", event_stream_handler=drain_events)
    assert result.output == "done"
    assert attempts == 2


def test_bound_tool_outputs_exposes_no_tools() -> None:
    cap = build_tool_output_limits(max_chars=500)
    assert isinstance(cap, BoundToolOutputs)
    assert cap.get_toolset() is None


@pytest.mark.anyio
async def test_exhausted_retry_recovery_converts_to_tool_failed() -> None:
    recovery = ExhaustedRetryRecovery()
    retry = ModelRetry("old_text not found")
    err = UnexpectedModelBehavior("Exceeded retries")
    err.__cause__ = retry

    with pytest.raises(ToolFailed, match="old_text not found"):
        await recovery.on_tool_execute_error(
            _dummy_ctx(),
            call=ToolCallPart("edit_file", "{}"),
            tool_def=ToolDefinition(name="edit_file", description="edit"),
            args={},
            error=err,
        )


@pytest.mark.anyio
async def test_set_tool_strict_updates_unset_tools_only() -> None:
    cap = SetToolStrict(strict=False)
    tools = [
        ToolDefinition(name="a", description="a", strict=None),
        ToolDefinition(name="b", description="b", strict=True),
    ]
    updated = await cap.prepare_tools(_dummy_ctx(), tools)
    assert updated[0].strict is False
    assert updated[1].strict is True


@pytest.mark.anyio
async def test_thinking_budget_detector_catches_unclosed_think_tags_in_text() -> None:
    detector = ThinkingBudgetDetector(max_thinking_chars=20)
    ctx = RunContext(
        deps=None,
        model=TestModel(),
        usage=RunUsage(),
        messages=[ModelRequest(parts=[UserPromptPart("hi")])],
        pending_messages=[],
    )

    closed = StreamSample(
        channel="text",
        text="<think>short</think> answer",
        new_chars=27,
        total_chars=27,
        tool_name=None,
    )
    assert await detector.detect(ctx, closed) is None

    unclosed = StreamSample(
        channel="text",
        text="<think>" + ("reasoning " * 4),
        new_chars=47,
        total_chars=47,
        tool_name=None,
    )
    rep = await detector.detect(ctx, unclosed)
    assert rep is not None
    assert rep.count == 1


@pytest.mark.anyio
async def test_overthinking_retry_forces_thinking_false_on_next_request() -> None:
    budget_state = ThinkingBudgetState()
    detector_cap = build_loop_detector(max_thinking_chars=10, budget_state=budget_state)
    adaptive_cap = build_adaptive_reasoning(
        AgentSettings(deliberate_thinking="low", routine_thinking=False),
        budget_state=budget_state,
    )
    ctx = RunContext(
        deps=None,
        model=TestModel(),
        usage=RunUsage(),
        messages=[ModelRequest(parts=[UserPromptPart("hi")])],
        pending_messages=[],
    )
    assert detector_cap.action is not None and not isinstance(detector_cap.action, str)
    with pytest.raises(ModelRetry):
        detector_cap.action(
            ctx,
            DetectedLoop(
                pattern="repeated_thinking",
                tool_names=(),
                count=1,
                window=1,
                fingerprints=(),
                message="stop",
            ),
        )
    assert budget_state.suppress_next_thinking is True
    assert adaptive_cap.select is not None
    assert adaptive_cap.select(ctx) is False
    assert budget_state.suppress_next_thinking is False


@pytest.mark.anyio
async def test_thinking_cutoff_digest_carries_five_concluding_lines_to_retry() -> None:
    from pydantic_ai.messages import SystemPromptPart
    from pydantic_ai_harness.detect_loops import StreamSample

    budget_state = ThinkingBudgetState()
    detector = ThinkingBudgetDetector(max_thinking_chars=20, budget_state=budget_state)
    detector_cap = build_loop_detector(max_thinking_chars=20, budget_state=budget_state)
    ctx = RunContext(
        deps=None,
        model=TestModel(),
        usage=RunUsage(),
        messages=[ModelRequest(parts=[UserPromptPart("hi")])],
        pending_messages=[],
    )

    thinking = "\n".join(
        [
            "step 1 explore",
            "step 2 check",
            "step 3 inspect tui.py",
            "step 3 inspect tui.py",  # duplicate line should be deduplicated
            "step 5 edit line 42",
            "step 6 run make check",
            "step 7 verify output",
        ]
    )
    rep = await detector.detect(
        ctx,
        StreamSample(
            channel="thinking",
            tool_name=None,
            text=thinking,
            new_chars=len(thinking),
            total_chars=len(thinking),
        ),
    )
    assert rep is not None
    assert budget_state.last_cutoff_digest is not None
    assert budget_state.last_cutoff_digest.splitlines() == [
        "step 2 check",
        "step 3 inspect tui.py",
        "step 5 edit line 42",
        "step 6 run make check",
        "step 7 verify output",
    ]

    assert detector_cap.action is not None and not isinstance(detector_cap.action, str)
    with pytest.raises(ModelRetry):
        detector_cap.action(
            ctx,
            DetectedLoop(
                pattern="repeated_thinking",
                tool_names=(),
                count=1,
                window=1,
                fingerprints=(),
                message="stop",
            ),
        )
    assert budget_state.last_cutoff_digest is None
    assert ctx.pending_messages is not None
    enqueued = [
        part.content
        for pending in ctx.pending_messages
        for msg in pending.messages
        for part in msg.parts
        if isinstance(part, SystemPromptPart)
    ]
    assert any("Concluding notes before cutoff:" in text for text in enqueued)
    assert any("step 7 verify output" in text for text in enqueued)
