"""Tests for small-model safeguards."""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator
from pathlib import Path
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

from small_coder.core.settings import AgentSettings
from small_coder.core.small_model import (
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
    detector = ThinkingBudgetDetector(max_thinking_tokens=25)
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
    detector = ThinkingBudgetDetector(max_thinking_tokens=125)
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
            and "Take concrete action immediately" in str(part.content)
            for msg in messages
            if hasattr(msg, "parts")
            for part in msg.parts
        )
        assert has_nudge
        return ModelResponse(parts=[TextPart("done")])

    agent = Agent(
        FunctionModel(model_fn),
        capabilities=[build_loop_detector(max_thinking_tokens=15)],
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
        capabilities=[build_loop_detector(max_thinking_tokens=15)],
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
    detector = ThinkingBudgetDetector(max_thinking_tokens=5)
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
    detector_cap = build_loop_detector(max_thinking_tokens=3, budget_state=budget_state)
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

    from small_coder.core.small_model import AdaptiveToolTemperature, ThinkingActionTracker

    budget_state = ThinkingBudgetState()
    statuses: list[str] = []

    def summary_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del messages, info
        return ModelResponse(
            parts=[TextPart("- Inspected tui.py\n- Edited line 42\n- Next: run make check")]
        )

    detector = ThinkingBudgetDetector(
        max_thinking_tokens=5, budget_state=budget_state, on_status=statuses.append
    )
    detector_cap = build_loop_detector(
        max_thinking_tokens=5, budget_state=budget_state, on_status=statuses.append
    )
    tracker = ThinkingActionTracker(budget_state=budget_state)
    await tracker.after_tool_execute(
        _dummy_ctx(),
        call=ToolCallPart(tool_name="edit_file", args={"path": "src/tui.py"}),
        tool_def=ToolDefinition(name="edit_file"),
        args={"path": "src/tui.py"},
        result="ok",
    )

    ctx = RunContext(
        deps=None,
        model=FunctionModel(summary_model),
        usage=RunUsage(),
        messages=[ModelRequest(parts=[UserPromptPart("hi")])],
        pending_messages=[],
    )

    thinking = "step 1 explore\nstep 2 check\nstep 3 inspect tui.py\n"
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
    assert "- Inspected tui.py" in budget_state.last_cutoff_digest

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
    assert budget_state.force_zero_temperature is True
    temp_cap = AdaptiveToolTemperature(
        tool_temperature=0.2, default_temperature=0.6, budget_state=budget_state
    )
    assert temp_cap.get_model_settings()(ctx).get("temperature") == 0.0
    assert budget_state.force_zero_temperature is False

    assert ctx.pending_messages is not None
    enqueued = [
        part.content
        for pending in ctx.pending_messages
        for msg in pending.messages
        for part in msg.parts
        if isinstance(part, SystemPromptPart)
    ]
    assert any("## What were you thinking before you were interrupted" in t for t in enqueued)
    assert any("## Files you have already edited" in t and "src/tui.py" in t for t in enqueued)
    assert any(
        "## What you have done already" in t and "edit_file src/tui.py" in t for t in enqueued
    )
    assert len(statuses) == 2


@pytest.mark.anyio
async def test_thinking_cutoff_falls_back_to_tail_digest_when_summarizer_fails() -> None:
    from pydantic_ai_harness.detect_loops import StreamSample

    def failing_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del messages, info
        raise RuntimeError("offline")

    budget_state = ThinkingBudgetState()
    detector = ThinkingBudgetDetector(max_thinking_tokens=5, budget_state=budget_state)
    ctx = RunContext(
        deps=None,
        model=FunctionModel(failing_model),
        usage=RunUsage(),
        messages=[ModelRequest(parts=[UserPromptPart("hi")])],
        pending_messages=[],
    )
    thinking = "step 1 explore\nstep 2 check\nstep 3 inspect tui.py\n"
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
    assert "step 3 inspect tui.py" in budget_state.last_cutoff_digest


@pytest.mark.anyio
async def test_edit_file_recovery_appends_closest_lines_on_mismatch(tmp_path: Path) -> None:
    from pydantic_ai import Agent
    from pydantic_ai.models.function import FunctionModel
    from pydantic_ai_harness.file_system import FileSystem

    from small_coder.core.small_model import EditFileRecovery

    target = tmp_path / "demo.py"
    target.write_text("def greet():\n    return 'hello'\n", encoding="utf-8")

    agent = Agent(
        TestModel(),
        capabilities=[
            FileSystem(tools=("read_file", "write_file", "edit_file"), working_dir=tmp_path),
            EditFileRecovery(),
        ],
    )
    step = 0

    def model_fn(messages: list[Any], info: Any) -> Any:
        from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart

        nonlocal step
        step += 1
        if step == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "edit_file",
                        {
                            "path": "demo.py",
                            "old_text": "def greet():\n    return 'world'",
                            "new_text": "def greet():\n    return 'hi'",
                        },
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("recovered")])

    with agent.override(model=FunctionModel(model_fn)):
        res = await agent.run("Update greet")

    assert res.output == "recovered"
    returns = [
        part.content
        for msg in res.all_messages()
        for part in getattr(msg, "parts", [])
        if getattr(part, "tool_name", None) == "edit_file" and hasattr(part, "content")
    ]
    assert any("Closest lines in demo.py" in str(text) for text in returns)
    assert any("L2:     return 'hello'" in str(text) for text in returns)


@pytest.mark.anyio
async def test_edit_file_recovery_applies_unique_indentation_mismatch(tmp_path: Path) -> None:
    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import FunctionModel
    from pydantic_ai_harness.file_system import FileSystem

    from small_coder.core.small_model import EditFileRecovery

    target = tmp_path / "demo.py"
    target.write_text(
        "class Greeter:\n    def greet(self):\n        return 'hello'\n",
        encoding="utf-8",
    )

    agent = Agent(
        capabilities=[
            FileSystem(tools=("read_file", "write_file", "edit_file"), working_dir=tmp_path),
            EditFileRecovery(),
        ],
    )

    async def model_fn(messages: list[Any], info: Any) -> Any:
        del info
        if len(messages) == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="edit_file",
                        args={
                            "path": "demo.py",
                            "old_text": "def greet(self):\n    return 'hello'",
                            "new_text": "def greet(self):\n    if True:\n        return 'hi'",
                        },
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("done")])

    with agent.override(model=FunctionModel(model_fn)):
        res = await agent.run("Update greet")

    assert res.output == "done"
    assert target.read_text(encoding="utf-8") == (
        "class Greeter:\n    def greet(self):\n        if True:\n            return 'hi'\n"
    )
    returns = [
        part.content
        for msg in res.all_messages()
        for part in getattr(msg, "parts", [])
        if getattr(part, "tool_name", None) == "edit_file" and hasattr(part, "content")
    ]
    assert any("normalized indentation" in str(text) for text in returns)


def test_edit_file_recovery_skips_ambiguous_normalized_matches() -> None:
    from small_coder.core.small_model import _apply_normalized_indent_edit

    text = "def a():\n    x = 1\n\ndef b():\n    x = 1\n"
    assert _apply_normalized_indent_edit(text, "x = 1", "x = 2") is None


def test_adaptive_tool_temperature_lowers_temp_on_tool_and_retry_steps() -> None:
    from pydantic_ai.messages import RetryFeedbackPart, RetryInfo, ToolReturnPart

    from small_coder.core.small_model import AdaptiveToolTemperature

    cap = AdaptiveToolTemperature(tool_temperature=0.2, default_temperature=0.6)
    resolve = cap.get_model_settings()

    user_ctx = RunContext(
        deps=None,
        model=TestModel(),
        usage=RunUsage(),
        messages=[ModelRequest(parts=[UserPromptPart("hi")])],
    )
    assert resolve(user_ctx).get("temperature") == 0.6

    tool_ctx = RunContext(
        deps=None,
        model=TestModel(),
        usage=RunUsage(),
        messages=[ModelRequest(parts=[ToolReturnPart("read_file", "ok")])],
    )
    assert resolve(tool_ctx).get("temperature") == 0.2

    retry_ctx = RunContext(
        deps=None,
        model=TestModel(),
        usage=RunUsage(),
        messages=[
            ModelRequest(
                parts=[RetryFeedbackPart("bad json", retry=RetryInfo(cause="model_retry"))]
            )
        ],
    )
    assert resolve(retry_ctx).get("temperature") == 0.2


@pytest.mark.anyio
async def test_immediate_syntax_check_flags_broken_python_and_silent_on_valid(
    tmp_path: Path,
) -> None:
    from pydantic_ai import Agent
    from pydantic_ai.models.function import FunctionModel
    from pydantic_ai_harness.file_system import FileSystem

    from small_coder.core.small_model import ImmediateSyntaxCheck

    agent = Agent(
        TestModel(),
        capabilities=[
            FileSystem(tools=("read_file", "write_file", "edit_file"), working_dir=tmp_path),
            ImmediateSyntaxCheck(),
        ],
    )
    step = 0

    def model_fn(messages: list[Any], info: Any) -> Any:
        from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart

        nonlocal step
        step += 1
        if step == 1:
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": "ok.py", "content": "x = 1\n"})]
            )
        if step == 2:
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": "bad.py", "content": "def broken(:\n"})]
            )
        return ModelResponse(parts=[TextPart("checked")])

    with agent.override(model=FunctionModel(model_fn)):
        res = await agent.run("Write files")

    assert res.output == "checked"
    returns = [
        str(part.content)
        for msg in res.all_messages()
        for part in getattr(msg, "parts", [])
        if getattr(part, "tool_name", None) == "write_file" and hasattr(part, "content")
    ]
    assert any("ok.py" in text and "syntax check failed" not in text for text in returns)
    assert any("SyntaxError in bad.py" in text for text in returns)


def test_repo_symbol_map_summarizes_symbols_and_skips_ignored(tmp_path: Path) -> None:
    from small_coder.core.small_model import RepoSymbolMap, build_repo_symbol_map

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text(
        "class Engine:\n    def run(self):\n        pass\n\ndef helper():\n    return 1\n",
        encoding="utf-8",
    )
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "ignored.py").write_text("def secret(): pass\n", encoding="utf-8")

    outline = build_repo_symbol_map(tmp_path)
    assert "src/app.py: L1 class Engine(run), L5 helper()" in outline
    assert "ignored.py" not in outline

    cap = RepoSymbolMap(root=tmp_path)
    fn = cap.get_instructions()
    ctx = RunContext(deps=None, model=TestModel(), usage=RunUsage())
    text = fn(ctx)
    assert text is not None and "Repository symbol map" in text


@pytest.mark.anyio
async def test_repeated_tool_guard_interrupts_consecutive_identical_calls() -> None:
    from pydantic_ai.messages import ThinkingPart, ToolReturnPart

    from small_coder.core.small_model import RepeatedToolGuard

    statuses: list[str] = []
    budget_state = ThinkingBudgetState()
    guard = RepeatedToolGuard(threshold=2, budget_state=budget_state, on_status=statuses.append)

    def summary_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del messages, info
        return ModelResponse(
            parts=[TextPart("- Kept re-reading a.py\n- Next: edit a.py or run pytest")]
        )

    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("Fix a.py")]),
        ModelResponse(
            parts=[
                ThinkingPart(content="First I should inspect a.py."),
                ToolCallPart(tool_name="read_file", args={"path": "a.py"}, tool_call_id="c1"),
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(tool_name="read_file", content="def f(): pass", tool_call_id="c1")
            ]
        ),
        ModelResponse(
            parts=[
                ThinkingPart(content="Let me read a.py again."),
                ToolCallPart(tool_name="read_file", args={"path": "a.py"}, tool_call_id="c2"),
            ]
        ),
    ]
    ctx = RunContext(
        deps=None, model=FunctionModel(summary_model), usage=RunUsage(), messages=messages
    )
    call = ToolCallPart(tool_name="read_file", args={"path": "a.py"}, tool_call_id="c2")
    tool_def = ToolDefinition(name="read_file")

    # First call passes through
    assert await guard.before_tool_execute(
        ctx, call=call, tool_def=tool_def, args={"path": "a.py"}
    ) == {"path": "a.py"}

    # Second consecutive identical call triggers ModelRetry with summary & status
    with pytest.raises(ModelRetry) as exc_info:
        await guard.before_tool_execute(ctx, call=call, tool_def=tool_def, args={"path": "a.py"})

    msg = exc_info.value.message
    assert "## Repeated action detected" in msg
    assert "## What you were thinking (last 2 turns)" in msg
    assert "- Kept re-reading a.py" in msg
    assert "## Last 2 tool calls & results" in msg
    assert "read_file (a.py)" in msg
    assert budget_state.suppress_next_thinking is True
    assert budget_state.force_zero_temperature is False
    assert len(statuses) == 2
    assert "Repeated read_file (a.py)" in statuses[0]

    # Immediate 3rd identical call is STILL blocked (does not reset streak to 1)
    with pytest.raises(ModelRetry):
        await guard.before_tool_execute(ctx, call=call, tool_def=tool_def, args={"path": "a.py"})


@pytest.mark.anyio
async def test_repeated_tool_guard_allows_distinct_spans_and_threshold_zero() -> None:
    from small_coder.core.small_model import RepeatedToolGuard

    ctx = _dummy_ctx()
    guard = RepeatedToolGuard(threshold=2)
    tool_def = ToolDefinition(name="read_file")
    call = ToolCallPart(tool_name="read_file", args={"path": "a.py"})

    await guard.before_tool_execute(
        ctx, call=call, tool_def=tool_def, args={"path": "a.py", "start_line": 1, "end_line": 50}
    )
    # Different line range on same file does NOT trigger repeat guard
    await guard.before_tool_execute(
        ctx, call=call, tool_def=tool_def, args={"path": "a.py", "start_line": 51, "end_line": 100}
    )

    disabled = RepeatedToolGuard(threshold=0)
    await disabled.before_tool_execute(ctx, call=call, tool_def=tool_def, args={"path": "a.py"})
    await disabled.before_tool_execute(ctx, call=call, tool_def=tool_def, args={"path": "a.py"})


@pytest.mark.anyio
async def test_exhausted_retry_recovery_emits_guard_notice() -> None:
    from pydantic_ai.exceptions import ModelRetry, UnexpectedModelBehavior

    events: list[tuple[str, str]] = []
    recovery = ExhaustedRetryRecovery(on_guard=lambda s, d: events.append((s, d)))

    ctx = _dummy_ctx()
    call = ToolCallPart(tool_name="read_file", args={"path": "a.py"}, tool_call_id="c1")
    tool_def = ToolDefinition(name="read_file")

    err = UnexpectedModelBehavior("unexpected")
    err.__cause__ = ModelRetry("retry message")

    with pytest.raises(ToolFailed):
        await recovery.on_tool_execute_error(
            ctx, call=call, tool_def=tool_def, args={"path": "a.py"}, error=err
        )

    assert len(events) == 1
    assert "Retry budget exhausted (read_file)" in events[0][0]
    assert "retry message" in events[0][1]
