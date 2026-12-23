"""Tests for permissions, workspace selection, and the 4-tool coding agent."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import FunctionToolset
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.workspaces import WorkspaceRef
from pydantic_ai_harness.permissions import PermissionDecision, PermissionRequest

from small_coder.core.agent import CORE_TOOL_NAMES, build_agent, build_usage_limits
from small_coder.core.permissions import ApprovalOutcome, ApprovalPromptInfo
from small_coder.core.plugins import PluginError
from small_coder.core.settings import (
    AgentSettings,
    AppSettings,
    HarnessSettings,
    PermissionsSettings,
    PluginSettings,
    SandboxSettings,
)


@dataclass
class ExtraToolPlugin(AbstractCapability[Any]):
    """Test plugin that registers an extra 5th tool."""

    def get_toolset(self) -> FunctionToolset[Any]:
        toolset: FunctionToolset[Any] = FunctionToolset()

        @toolset.tool_plain
        def extra_ping() -> str:
            return "pong"

        return toolset


def _as_function_model(
    fn: Callable[[list[ModelMessage], AgentInfo], ModelResponse],
) -> FunctionModel:
    async def stream_fn(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        response = fn(messages, info)
        for index, part in enumerate(response.parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                raw_args = part.args if isinstance(part.args, str) else part.args_as_json_str()
                yield {
                    index: DeltaToolCall(
                        name=part.tool_name,
                        json_args=raw_args,
                    )
                }

    return FunctionModel(fn, stream_function=stream_fn)


def test_agent_exposes_strictly_four_tools(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(),
        sandbox=SandboxSettings(working_dir=tmp_path),
    )
    agent = build_agent(settings)
    model = TestModel(call_tools=[])
    with agent.override(model=model):
        result = agent.run_sync("List what you can do.")
    assert result.output == "success (no tool calls)"
    assert model.last_model_request_parameters is not None
    tool_names = {td.name for td in model.last_model_request_parameters.function_tools}
    assert tool_names == CORE_TOOL_NAMES
    assert len(tool_names) == 4


def test_extra_tool_plugin_blocked_unless_opted_in(tmp_path: Path) -> None:
    blocked_settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(),
        sandbox=SandboxSettings(working_dir=tmp_path),
        plugins=PluginSettings(
            capabilities=[f"{__name__}:ExtraToolPlugin"],
            allow_extra_tools=False,
        ),
    )
    blocked_agent = build_agent(blocked_settings)
    with (
        blocked_agent.override(model=TestModel(call_tools=[])),
        pytest.raises(PluginError, match="allow_extra_tools"),
    ):
        blocked_agent.run_sync("hello")

    allowed_settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(),
        sandbox=SandboxSettings(working_dir=tmp_path),
        plugins=PluginSettings(
            capabilities=[f"{__name__}:ExtraToolPlugin"],
            allow_extra_tools=True,
        ),
    )
    allowed_agent = build_agent(allowed_settings)
    model = TestModel(call_tools=[])
    with allowed_agent.override(model=model):
        allowed_agent.run_sync("hello")
    assert model.last_model_request_parameters is not None
    names = {td.name for td in model.last_model_request_parameters.function_tools}
    assert "extra_ping" in names


def test_permissions_deny_and_allow_write_file(tmp_path: Path) -> None:
    seen_requests: list[PermissionRequest] = []
    decision_to_return = False

    async def fake_approver(req: PermissionRequest) -> PermissionDecision:
        seen_requests.append(req)
        return PermissionDecision(
            approved=decision_to_return,
            reason="" if decision_to_return else "Not allowed in test",
        )

    settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(),
        sandbox=SandboxSettings(working_dir=tmp_path),
        permissions=PermissionsSettings(mode="read-only"),
    )
    agent = build_agent(settings, approver=fake_approver)

    def make_model(should_finish_text: str) -> FunctionModel:
        step = 0

        def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            nonlocal step
            step += 1
            if step == 1:
                return ModelResponse(
                    parts=[ToolCallPart("write_file", {"path": "note.txt", "content": "hi"})]
                )
            return ModelResponse(parts=[TextPart(should_finish_text)])

        return _as_function_model(fn)

    with agent.override(model=make_model("denied")):
        res = agent.run_sync("Write note.txt")
    assert res.output == "denied"
    assert len(seen_requests) == 1
    assert not (tmp_path / "note.txt").exists()

    decision_to_return = True
    with agent.override(model=make_model("written")):
        res2 = agent.run_sync("Write note.txt")
    assert res2.output == "written"
    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "hi"


def test_malformed_json_repaired_and_verified(tmp_path: Path) -> None:
    target = tmp_path / "calc.py"
    target.write_text("def add(a: int, b: int) -> int:\n    return a - b\n", encoding="utf-8")
    test_file = tmp_path / "test_calc.py"
    test_file.write_text(
        "from calc import add\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )

    settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(),
        sandbox=SandboxSettings(working_dir=tmp_path),
        permissions=PermissionsSettings(mode="full"),
        harness=HarnessSettings(require_verification=True),
    )
    agent = build_agent(settings)
    step = 0

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal step
        step += 1
        if step == 1:
            malformed_args = (
                '{"path": "calc.py", "old_text": "return a - b", "new_text": "return a + b",}'
            )
            return ModelResponse(parts=[ToolCallPart("edit_file", malformed_args)])
        if step == 2:
            # First attempt to finish without running tests triggers RequireVerification
            return ModelResponse(parts=[TextPart("done early")])
        if step == 3:
            return ModelResponse(parts=[ToolCallPart("run_command", {"command": "pytest -q"})])
        return ModelResponse(parts=[TextPart("fixed and verified")])

    with agent.override(model=_as_function_model(model_fn)):
        res = agent.run_sync(
            "Fix add in calc.py", usage_limits=build_usage_limits(settings.harness)
        )

    assert res.output == "fixed and verified"
    assert step == 4
    assert "return a + b" in target.read_text(encoding="utf-8")


def test_wrap_up_at_limits_returns_final_answer(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(),
        sandbox=SandboxSettings(working_dir=tmp_path),
        permissions=PermissionsSettings(mode="full"),
        harness=HarnessSettings(request_limit=2, require_verification=False),
    )
    agent = build_agent(settings)
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")

    step = 0

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal step
        step += 1
        if step == 1:
            return ModelResponse(parts=[ToolCallPart("read_file", {"path": "a.txt"})])
        # On request 2 (the limit), WrapUpAtLimits sets tool_choice='none' so model answers cleanly
        assert info.model_settings is not None
        assert info.model_settings.get("tool_choice") == "none"
        return ModelResponse(parts=[TextPart("wrapped up cleanly")])

    with agent.override(model=_as_function_model(model_fn)):
        res = agent.run_sync("Read a.txt", usage_limits=build_usage_limits(settings.harness))
    assert res.output == "wrapped up cleanly"


def test_no_permission_yolo_mode_skips_all_approval_checks(tmp_path: Path) -> None:
    prompted = False

    async def approver(_info: ApprovalPromptInfo) -> ApprovalOutcome:
        nonlocal prompted
        prompted = True
        return ApprovalOutcome(approved=False, scope="once")

    settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(),
        sandbox=SandboxSettings(working_dir=tmp_path),
        permissions=PermissionsSettings(mode="read-only", ask_every_tool=True, no_permission=True),
        harness=HarnessSettings(require_verification=False),
    )
    agent = build_agent(settings, approver=approver)
    step = 0

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal step
        step += 1
        if step == 1:
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": "note.txt", "content": "yolo\n"})]
            )
        return ModelResponse(parts=[TextPart("wrote without prompts")])

    with agent.override(model=_as_function_model(model_fn)):
        res = agent.run_sync("Write note.txt", usage_limits=build_usage_limits(settings.harness))

    assert res.output == "wrote without prompts"
    assert prompted is False
    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "yolo\n"


def test_git_commit_and_merge_are_blocked_even_in_yolo_mode(tmp_path: Path) -> None:
    from small_coder.core.agent import find_blocked_git_subcommand

    assert find_blocked_git_subcommand("git commit -m 'msg'") == "commit"
    assert find_blocked_git_subcommand("git -C /workspace merge main") == "merge"
    assert find_blocked_git_subcommand("git add . && git commit -m 'x'") == "commit"
    assert find_blocked_git_subcommand("git status") is None
    assert find_blocked_git_subcommand('rg "git commit" src/') is None

    settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(),
        sandbox=SandboxSettings(working_dir=tmp_path),
        permissions=PermissionsSettings(no_permission=True),
        harness=HarnessSettings(require_verification=False),
    )
    agent = build_agent(settings)
    step = 0

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal step
        step += 1
        if step == 1:
            return ModelResponse(
                parts=[ToolCallPart("run_command", {"command": "git commit -m 'bad'"})]
            )
        return ModelResponse(parts=[TextPart("left changes unstaged")])

    with agent.override(model=_as_function_model(model_fn)):
        res = agent.run_sync("Commit changes", usage_limits=build_usage_limits(settings.harness))

    assert res.output == "left changes unstaged"
    tool_returns = [
        part
        for msg in res.all_messages()
        for part in getattr(msg, "parts", [])
        if getattr(part, "tool_name", None) == "run_command"
        and "disabled" in str(getattr(part, "content", ""))
    ]
    assert len(tool_returns) == 1


@pytest.mark.anyio
async def test_prefix_preserving_budget_and_reminders_skip_early_requests(tmp_path: Path) -> None:
    from pydantic_ai import Agent, RunContext
    from pydantic_ai.messages import ModelRequest, UserPromptPart
    from pydantic_ai.models import ModelRequestContext, ModelRequestParameters
    from pydantic_ai.usage import RunUsage, UsageLimits
    from pydantic_ai_harness.system_reminders import GoalReanchor

    from small_coder.core.agent import PeriodicSystemReminders, PrefixPreservingReportBudget

    limits = UsageLimits(request_limit=10, tool_calls_limit=20)
    budget = PrefixPreservingReportBudget(request_limit=10, tool_calls_limit=20, low_threshold=3)
    reminders = PeriodicSystemReminders(
        dynamic_reminders=[GoalReanchor()], min_requests=5, interval=5
    )

    msg = ModelRequest(parts=[UserPromptPart("hi")])
    req_ctx = ModelRequestContext(
        model=TestModel(),
        messages=[msg],
        model_settings=None,
        model_request_parameters=ModelRequestParameters(),
    )

    early_ctx = RunContext(
        deps=None,
        model=TestModel(),
        usage=RunUsage(requests=2, tool_calls=2),
        usage_limits=limits,
        messages=[msg],
        pending_messages=[],
    )
    await budget.before_model_request(early_ctx, req_ctx)
    assert early_ctx.pending_messages == []

    late_ctx = RunContext(
        deps=None,
        model=TestModel(),
        usage=RunUsage(requests=8, tool_calls=5),
        usage_limits=limits,
        messages=[msg],
        pending_messages=[],
    )
    await budget.before_model_request(late_ctx, req_ctx)
    assert len(late_ctx.pending_messages or []) == 1

    # End-to-end: short 2-step agent run should have zero injected budget/reminder parts.
    agent = Agent(TestModel(), capabilities=[budget, reminders])
    step = 0

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal step
        step += 1
        if step == 1:
            return ModelResponse(parts=[ToolCallPart("ping", {})])
        return ModelResponse(parts=[TextPart("done")])

    @agent.tool_plain
    def ping() -> str:
        return "pong"

    with agent.override(model=_as_function_model(model_fn)):
        res = await agent.run("hi", usage_limits=limits)

    part_kinds = [
        getattr(part, "part_kind", None)
        for m in res.all_messages()
        for part in getattr(m, "parts", [])
    ]
    assert "capability" not in part_kinds


@pytest.mark.anyio
async def test_require_verification_skips_inspection_commands_and_triggers_on_file_edits(
    tmp_path: Path,
) -> None:
    from pydantic_ai.models import ModelResponse, TextPart, ToolCallPart

    settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(),
        sandbox=SandboxSettings(working_dir=tmp_path),
        permissions=PermissionsSettings(no_permission=True),
        harness=HarnessSettings(require_verification=True),
    )
    agent = build_agent(settings)

    # 1. Read-only `python -c` via run_command should NOT trigger RequireVerification.
    step_ro = 0

    def ro_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal step_ro
        step_ro += 1
        if step_ro == 1:
            return ModelResponse(
                parts=[ToolCallPart("run_command", {"command": "python3 -c 'print(123)'"})]
            )
        return ModelResponse(parts=[TextPart("inspected")])

    with agent.override(model=_as_function_model(ro_model)):
        res_ro = await agent.run("Inspect", usage_limits=build_usage_limits(settings.harness))

    assert res_ro.output == "inspected"
    assert step_ro == 2

    # 2. `write_file` on a .py file without verification SHOULD trigger 1 verification redirect.
    step_edit = 0

    def edit_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal step_edit
        step_edit += 1
        if step_edit == 1:
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": "app.py", "content": "x = 1\n"})]
            )
        return ModelResponse(parts=[TextPart("done")])

    with agent.override(model=_as_function_model(edit_model)):
        res_edit = await agent.run("Write app", usage_limits=build_usage_limits(settings.harness))

    assert res_edit.output == "done"
    assert step_edit == 3


def test_default_strict_mode_prompts_for_read_edit_and_command_and_tracks_ref(
    tmp_path: Path,
) -> None:
    target = tmp_path / "demo.txt"
    target.write_text("hello\n", encoding="utf-8")

    prompted: list[tuple[str, str, bool]] = []
    tracked_refs: list[WorkspaceRef] = []

    async def approver(info: ApprovalPromptInfo) -> ApprovalOutcome:
        prompted.append((info.call.tool_name, info.subject, info.diff_preview is not None))
        return ApprovalOutcome(approved=True, scope="once")

    settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(),
        sandbox=SandboxSettings(working_dir=tmp_path),
        harness=HarnessSettings(require_verification=False),
    )
    agent = build_agent(
        settings,
        approver=approver,
        on_workspace_ref=tracked_refs.append,
    )
    step = 0

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal step
        step += 1
        if step == 1:
            return ModelResponse(parts=[ToolCallPart("read_file", {"path": "demo.txt"})])
        if step == 2:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "edit_file",
                        {"path": "demo.txt", "old_text": "hello", "new_text": "world"},
                    )
                ]
            )
        if step == 3:
            return ModelResponse(parts=[ToolCallPart("run_command", {"command": "echo ok"})])
        return ModelResponse(parts=[TextPart("all done")])

    with agent.override(model=_as_function_model(model_fn)):
        res = agent.run_sync(
            "Inspect, edit, and check", usage_limits=build_usage_limits(settings.harness)
        )

    assert res.output == "all done"
    assert prompted == [
        ("read_file", "demo.txt", False),
        ("edit_file", "demo.txt", True),
        ("run_command", "echo ok", False),
    ]
    assert tracked_refs
    assert tracked_refs[-1].provider == "local"


def test_interactive_permissions_disable_parallel_tool_calls(tmp_path: Path) -> None:
    strict_agent = build_agent(
        AppSettings(
            _env_file=None,
            sandbox=SandboxSettings(working_dir=tmp_path),
            permissions=PermissionsSettings(mode="read-only"),
        )
    )
    full_agent = build_agent(
        AppSettings(
            _env_file=None,
            sandbox=SandboxSettings(working_dir=tmp_path),
            permissions=PermissionsSettings(mode="full"),
        )
    )
    assert isinstance(strict_agent.model_settings, dict)
    assert strict_agent.model_settings.get("parallel_tool_calls") is False
    assert isinstance(full_agent.model_settings, dict)
    assert "parallel_tool_calls" not in full_agent.model_settings


def test_compact_history_shrinks_older_messages(tmp_path: Path) -> None:
    """Test that compact_history reduces message count while preserving recent turns."""
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    from small_coder.core.agent import compact_history

    # Create a long history
    messages: list[ModelMessage] = []
    for i in range(20):
        messages.append(ModelRequest(parts=[UserPromptPart(f"Message {i}")]))

    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(working_dir=tmp_path),
        harness=HarnessSettings(keep_messages=10),
    )

    compacted, removed = compact_history(messages, settings)

    # Should keep only the most recent messages
    assert len(compacted) == 10
    assert removed == 10
    # Should not mutate the original list
    assert len(messages) == 20


def test_compact_history_preserves_recent_turns(tmp_path: Path) -> None:
    """Test that compact_history keeps the most recent messages intact."""
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    from small_coder.core.agent import compact_history

    # Create a history with 15 messages
    messages: list[ModelMessage] = []
    for i in range(15):
        messages.append(ModelRequest(parts=[UserPromptPart(f"Message {i}")]))

    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(working_dir=tmp_path),
        harness=HarnessSettings(keep_messages=5),
    )

    compacted, removed = compact_history(messages, settings)

    # Should keep only the last 5 messages
    assert len(compacted) == 5
    assert removed == 10
    # The last message should be the most recent
    last_part = compacted[-1].parts[0]
    assert isinstance(last_part, UserPromptPart)
    assert last_part.content == "Message 14"


def test_compact_history_avoids_orphaned_tool_returns(tmp_path: Path) -> None:
    from pydantic_ai.messages import (
        ModelRequest,
        ModelResponse,
        ToolCallPart,
        ToolReturnPart,
        UserPromptPart,
    )

    from small_coder.core.agent import compact_history

    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("Turn 1")]),
        ModelResponse(parts=[ToolCallPart("read_file", {"path": "a.py"}, tool_call_id="c1")]),
        ModelRequest(parts=[ToolReturnPart("read_file", "ok", tool_call_id="c1")]),
        ModelRequest(parts=[UserPromptPart("Turn 2")]),
        ModelResponse(parts=[ToolCallPart("read_file", {"path": "b.py"}, tool_call_id="c2")]),
        ModelRequest(parts=[ToolReturnPart("read_file", "ok", tool_call_id="c2")]),
    ]
    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(working_dir=tmp_path),
        harness=HarnessSettings(keep_messages=4),
    )

    compacted, removed = compact_history(messages, settings)
    assert removed == 3
    assert len(compacted) == 3
    assert isinstance(compacted[0], ModelRequest)
    assert any(isinstance(part, UserPromptPart) for part in compacted[0].parts)


def test_compact_history_clears_old_tool_results_within_single_turn(tmp_path: Path) -> None:
    from pydantic_ai.messages import (
        ModelRequest,
        ModelResponse,
        ToolCallPart,
        ToolReturnPart,
        UserPromptPart,
    )

    from small_coder.core.agent import compact_history

    messages: list[ModelMessage] = [ModelRequest(parts=[UserPromptPart("Single long turn")])]
    for i in range(5):
        messages.append(
            ModelResponse(
                parts=[ToolCallPart("read_file", {"path": f"f{i}.py"}, tool_call_id=f"c{i}")]
            )
        )
        messages.append(
            ModelRequest(parts=[ToolReturnPart("read_file", "x" * 500, tool_call_id=f"c{i}")])
        )

    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(working_dir=tmp_path),
        harness=HarnessSettings(keep_messages=16, keep_pairs=6),
    )

    compacted, removed = compact_history(messages, settings)
    assert removed == 3
    cleared_parts = [
        part
        for msg in compacted
        if isinstance(msg, ModelRequest)
        for part in msg.parts
        if isinstance(part, ToolReturnPart) and part.content == "[compacted]"
    ]
    assert len(cleared_parts) == 3
