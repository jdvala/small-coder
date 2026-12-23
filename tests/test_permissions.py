"""Tests for permissions builder and terminal approval prompt."""

from __future__ import annotations

from collections.abc import AsyncIterator
from io import StringIO
from pathlib import Path

import pytest
from pydantic_ai import Agent, RunContext
from pydantic_ai.exceptions import ApprovalRequired
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.tools import DeferredToolRequests, ToolApproved, ToolDefinition, ToolDenied
from pydantic_ai.usage import RunUsage
from pydantic_ai_harness.permissions import PermissionRequest
from rich.console import Console

from small_coder.core.agent import build_agent
from small_coder.core.permissions import (
    ApprovalOutcome,
    ApprovalPromptInfo,
    PermissionSessionState,
    RequireToolApproval,
    build_approval_preview,
    build_permissions,
    make_deferred_approval_handler,
    make_terminal_approver,
)
from small_coder.core.settings import (
    AgentSettings,
    AppSettings,
    PermissionsSettings,
    SandboxSettings,
)


def _sample_request() -> PermissionRequest:
    return PermissionRequest(
        call=ToolCallPart("run_command", {"command": "rm -rf tmp"}),
        action="command",
        subject="rm -rf tmp",
        reason="Auto mode asks about forced delete",
        person_only=False,
    )


def test_build_permissions_parses_allow_ask_deny_rules() -> None:
    perms = build_permissions(
        PermissionsSettings(
            mode="read-only",
            allow=["Bash(pytest:*)"],
            ask=["write_file(docs/*)"],
            deny=["Bash(rm -rf)"],
        )
    )
    assert perms.mode == "read-only"
    assert len(perms.rules) == 3


@pytest.mark.anyio
async def test_terminal_approver_denies_non_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    approver = make_terminal_approver(Console(file=StringIO()))
    decision = await approver(_sample_request())
    assert decision.approved is False
    assert decision.reason is not None
    assert "Non-interactive" in decision.reason


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("answer", "expected_approved", "expected_remember"),
    [
        ("y", True, False),
        ("yes", True, False),
        ("a", True, True),
        ("always", True, True),
        ("n", False, False),
        ("", False, False),
    ],
)
async def test_terminal_approver_handles_tty_answers(
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    expected_approved: bool,
    expected_remember: bool,
) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: answer)
    buf = StringIO()
    approver = make_terminal_approver(Console(file=buf, force_terminal=False, no_color=True))
    decision = await approver(_sample_request())
    assert decision.approved is expected_approved
    assert decision.remember is expected_remember


@pytest.mark.anyio
async def test_terminal_approver_handles_eof(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)

    def _raise_eof(_prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", _raise_eof)
    approver = make_terminal_approver(Console(file=StringIO()))
    decision = await approver(_sample_request())
    assert decision.approved is False


@pytest.mark.anyio
async def test_require_tool_approval_gates_reads_and_honors_allow_rules(tmp_path: Path) -> None:
    cap = RequireToolApproval(
        settings=PermissionsSettings(
            mode="read-only",
            ask_every_tool=True,
            allow=["read_file(docs/*)"],
        )
    )
    agent = Agent(TestModel(call_tools=[]))
    ctx = RunContext(deps=None, model=TestModel(), usage=RunUsage())
    tool_def = ToolDefinition(name="read_file", description="read")
    _ = agent

    allowed_args = await cap.before_tool_execute(
        ctx,
        call=ToolCallPart("read_file", {"path": "docs/guide.md"}),
        tool_def=tool_def,
        args={"path": "docs/guide.md"},
    )
    assert allowed_args == {"path": "docs/guide.md"}

    with pytest.raises(ApprovalRequired):
        await cap.before_tool_execute(
            ctx,
            call=ToolCallPart("read_file", {"path": "src/main.py"}),
            tool_def=tool_def,
            args={"path": "src/main.py"},
        )


@pytest.mark.anyio
async def test_require_tool_approval_skipped_in_full_or_non_strict_mode() -> None:
    ctx = RunContext(deps=None, model=TestModel(), usage=RunUsage())
    tool_def = ToolDefinition(name="read_file", description="read")
    call = ToolCallPart("read_file", {"path": "src/main.py"})

    for settings in (
        PermissionsSettings(mode="full", ask_every_tool=True),
        PermissionsSettings(mode="read-only", ask_every_tool=False),
    ):
        cap = RequireToolApproval(settings=settings)
        res = await cap.before_tool_execute(
            ctx, call=call, tool_def=tool_def, args={"path": "src/main.py"}
        )
        assert res == {"path": "src/main.py"}


@pytest.mark.anyio
async def test_deferred_handler_scopes_and_person_only_safety(tmp_path: Path) -> None:
    state = PermissionSessionState()
    seen: list[ApprovalPromptInfo] = []
    outcomes: list[ApprovalOutcome] = [
        ApprovalOutcome(approved=True, scope="once"),
        ApprovalOutcome(approved=True, scope="target"),
        ApprovalOutcome(approved=True, scope="tool"),
        ApprovalOutcome(approved=False, reason="Use read-only check instead"),
        ApprovalOutcome(approved=True, scope="tool"),
    ]

    async def fake_approver(info: ApprovalPromptInfo) -> ApprovalOutcome:
        seen.append(info)
        return outcomes.pop(0)

    handler = make_deferred_approval_handler(fake_approver, state=state, working_dir=tmp_path)
    ctx = RunContext(deps=None, model=TestModel(), usage=RunUsage())

    # 1. Plain read_file once
    req1 = DeferredToolRequests(
        approvals=[ToolCallPart("read_file", {"path": "a.py"}, tool_call_id="c1")],
        metadata={
            "c1": {
                "small_coder_approval": {
                    "tool_name": "read_file",
                    "action": "tool",
                    "subject": "a.py",
                    "reason": "Strict mode",
                }
            }
        },
    )
    res1 = await handler(ctx, req1, "tok")
    assert isinstance(res1.approvals["c1"], ToolApproved)
    assert state.allowed_exact_calls == set()
    assert state.allowed_tools == set()

    # 2. Same target ('s')
    req2 = DeferredToolRequests(
        approvals=[ToolCallPart("read_file", {"path": "a.py"}, tool_call_id="c2")]
    )
    res2 = await handler(ctx, req2, "tok")
    assert isinstance(res2.approvals["c2"], ToolApproved)
    assert ("read_file", "a.py") in state.allowed_exact_calls

    # 3. Tool session ('t')
    req3 = DeferredToolRequests(
        approvals=[ToolCallPart("read_file", {"path": "b.py"}, tool_call_id="c3")]
    )
    res3 = await handler(ctx, req3, "tok")
    assert isinstance(res3.approvals["c3"], ToolApproved)
    assert "read_file" in state.allowed_tools

    # 4. Deny with reason ('d')
    req4 = DeferredToolRequests(
        approvals=[ToolCallPart("run_command", {"command": "ls"}, tool_call_id="c4")],
        metadata={
            "c4": {
                "permissions": {
                    "action": "command",
                    "subject": "ls",
                    "reason": "Read-only mode",
                }
            }
        },
    )
    res4 = await handler(ctx, req4, "tok")
    denied = res4.approvals["c4"]
    assert isinstance(denied, ToolDenied)
    assert "Use read-only check instead" in denied.message

    # 5. Protected person_only call ignores tool-wide and remember grants
    req5 = DeferredToolRequests(
        approvals=[
            ToolCallPart("write_file", {"path": ".env", "content": "X=1"}, tool_call_id="c5")
        ],
        metadata={
            "c5": {
                "permissions": {
                    "action": "write",
                    "subject": ".env",
                    "reason": "Protected path",
                    "person_only": True,
                }
            }
        },
    )
    res5 = await handler(ctx, req5, "tok")
    assert isinstance(res5.approvals["c5"], ToolApproved)
    assert "write_file" not in state.allowed_tools
    assert res5.metadata["c5"]["approval"]["remember"] is False
    assert seen[-1].person_only is True
    assert seen[-1].diff_preview is not None


def test_build_approval_preview_for_edit_write_and_command(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_text("x = 1\ny = 2\n", encoding="utf-8")

    edit_call = ToolCallPart(
        "edit_file", {"path": "app.py", "old_text": "x = 1", "new_text": "x = 42"}
    )
    subj, diff = build_approval_preview(edit_call, working_dir=tmp_path)
    assert subj == "app.py"
    assert diff is not None
    assert "-x = 1" in diff
    assert "+x = 42" in diff

    # Fallback when working_dir is None
    subj2, diff2 = build_approval_preview(edit_call, working_dir=None)
    assert subj2 == "app.py"
    assert diff2 is not None and "+x = 42" in diff2

    write_call = ToolCallPart("write_file", {"path": "new.py", "content": "print('hi')\n"})
    w_subj, w_diff = build_approval_preview(write_call, working_dir=tmp_path)
    assert w_subj == "new.py"
    assert w_diff is not None and "+print('hi')" in w_diff

    cmd_call = ToolCallPart("run_command", {"command": "pytest -q"})
    c_subj, c_diff = build_approval_preview(cmd_call, working_dir=tmp_path)
    assert c_subj == "pytest -q"
    assert c_diff is None


def test_strict_mode_blocks_protected_path_even_after_tool_session_grant(tmp_path: Path) -> None:
    (tmp_path / "ok.txt").write_text("ok", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")

    prompts: list[str] = []

    async def approver(info: ApprovalPromptInfo) -> ApprovalOutcome:
        prompts.append(f"{info.call.tool_name}:{info.subject}:person_only={info.person_only}")
        return ApprovalOutcome(approved=True, scope="tool")

    settings = AppSettings(
        _env_file=None,
        agent=AgentSettings(),
        sandbox=SandboxSettings(working_dir=tmp_path),
        permissions=PermissionsSettings(mode="read-only", ask_every_tool=True),
        harness=AppSettings(_env_file=None).harness.model_copy(
            update={"require_verification": False}
        ),
    )
    agent = build_agent(settings, approver=approver)
    step = 0

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal step
        step += 1
        if step == 1:
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": "a.txt", "content": "1"})]
            )
        if step == 2:
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": "b.txt", "content": "2"})]
            )
        if step == 3:
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": ".env", "content": "SECRET=2"})]
            )
        return ModelResponse(parts=[TextPart("done")])

    async def stream_fn(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        response = model_fn(messages, info)
        for index, part in enumerate(response.parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                yield {index: DeltaToolCall(name=part.tool_name, json_args=part.args_as_json_str())}

    with agent.override(model=FunctionModel(model_fn, stream_function=stream_fn)):
        res = agent.run_sync("Write files")

    assert res.output == "done"
    # a.txt asked (granted tool session), b.txt skipped, .env STILL asked as person_only!
    assert prompts == [
        "write_file:a.txt:person_only=False",
        "write_file:.env:person_only=True",
    ]


@pytest.mark.anyio
async def test_deferred_handler_reuses_tool_grant_within_same_batch(tmp_path: Path) -> None:
    state = PermissionSessionState()
    seen: list[str] = []

    async def approver(info: ApprovalPromptInfo) -> ApprovalOutcome:
        seen.append(f"{info.call.tool_name}:{info.subject}")
        return ApprovalOutcome(approved=True, scope="tool")

    handler = make_deferred_approval_handler(approver, state=state, working_dir=tmp_path)
    ctx = RunContext(deps=None, model=TestModel(), usage=RunUsage())
    c1 = ToolCallPart("read_file", {"path": "a.txt"}, tool_call_id="c1")
    c2 = ToolCallPart("read_file", {"path": "b.txt"}, tool_call_id="c2")
    req = DeferredToolRequests(approvals=[c1, c2])

    res = await handler(ctx, req, "tok")
    assert seen == ["read_file:a.txt"]
    assert isinstance(res.approvals["c1"], ToolApproved)
    assert isinstance(res.approvals["c2"], ToolApproved)
