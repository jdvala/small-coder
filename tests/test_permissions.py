"""Tests for permissions builder and terminal approval prompt."""

from __future__ import annotations

from io import StringIO

import pytest
from pydantic_ai.messages import ToolCallPart
from pydantic_ai_harness.permissions import PermissionRequest
from rich.console import Console

from small_coder.permissions import build_permissions, make_terminal_approver
from small_coder.settings import PermissionsSettings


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
