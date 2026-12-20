"""Permission rules and interactive terminal approval prompts."""

from __future__ import annotations

import sys
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal

import anyio
from pydantic_ai_harness.permissions import (
    PermissionDecision,
    PermissionRequest,
    Permissions,
    parse_permission_rules,
)
from rich.console import Console
from rich.panel import Panel

from small_coder.settings import PermissionsSettings

Approver = Callable[[PermissionRequest], Awaitable[PermissionDecision]]


def build_permissions(settings: PermissionsSettings) -> Permissions[Any]:
    """Build `Permissions` capability from `PermissionsSettings`."""
    raw_rules: dict[Literal["allow", "ask", "deny"], Sequence[str]] = {}
    if settings.allow:
        raw_rules["allow"] = settings.allow
    if settings.ask:
        raw_rules["ask"] = settings.ask
    if settings.deny:
        raw_rules["deny"] = settings.deny
    rules = parse_permission_rules(raw_rules) if raw_rules else ()
    return Permissions(
        settings.mode,
        rules=rules,
        protected_paths=settings.protected_paths,
        protected_commands=settings.protected_commands,
    )


def make_terminal_approver(console: Console | None = None) -> Approver:
    """Create an async terminal prompt handler for `approval_ask`."""
    out = console or Console()

    async def approve(request: PermissionRequest) -> PermissionDecision:
        if not sys.stdin.isatty():
            return PermissionDecision(
                approved=False,
                reason="Non-interactive terminal; approval denied.",
            )

        out.print()
        out.print(
            Panel(
                f"[bold]{request.reason}[/bold]\n[cyan]{request.subject}[/cyan]",
                title=f"Permission Required ({request.action})",
                border_style="yellow",
            )
        )

        def _ask() -> str:
            try:
                return input("Allow? [y]es / [a]lways (session) / [N]o: ").strip().lower()
            except EOFError:
                return "n"

        answer = await anyio.to_thread.run_sync(_ask)
        if answer in ("y", "yes"):
            return PermissionDecision(approved=True)
        if answer in ("a", "always"):
            return PermissionDecision(approved=True, remember=True)
        return PermissionDecision(approved=False, reason="Denied by user.")

    return approve
