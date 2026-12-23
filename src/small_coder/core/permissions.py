"""Permission rules, per-tool approval capability, and terminal approval prompts."""

from __future__ import annotations

import difflib
import json
import sys
from collections.abc import Awaitable, Callable, Mapping, MutableSet, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import anyio
from pydantic import BaseModel, ValidationError
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import ApprovalRequired
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.tools import (
    DeferredToolApprovalResult,
    DeferredToolRequests,
    DeferredToolResults,
    ToolApproved,
    ToolDefinition,
    ToolDenied,
    matches_tool_selector,
)
from pydantic_ai_harness.permissions import (
    PermissionAction,
    PermissionDecision,
    PermissionRequest,
    PermissionRule,
    Permissions,
    RememberedApproval,
    approval_metadata,
    denial_message,
    parse_permission_rules,
    permission_requests,
    person_only_request,
)
from pydantic_ai_harness.permissions._rules import decide
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel

from small_coder.core.settings import PermissionsSettings

ApprovalScope = Literal["once", "target", "tool"]

_APPROVAL_META_KEY = "small_coder_approval"
_MAX_PREVIEW_FILE_BYTES = 200_000


@dataclass(frozen=True, kw_only=True)
class ApprovalOutcome:
    """User decision returned by an interactive approval prompt."""

    approved: bool
    scope: ApprovalScope = "once"
    reason: str | None = None


@dataclass(frozen=True, kw_only=True)
class ApprovalPromptInfo(PermissionRequest):
    """Structured permission request carrying an optional pre-execution diff preview."""

    diff_preview: str | None = None


Approver = Callable[[PermissionRequest], Awaitable[PermissionDecision]]
PromptApprover = Callable[[ApprovalPromptInfo], Awaitable[ApprovalOutcome]]
AnyApprover = Approver | PromptApprover


@dataclass
class PermissionSessionState:
    """Per-session approval cache shared across `Permissions` and `RequireToolApproval`."""

    remembered_targets: set[RememberedApproval] = field(default_factory=set)
    allowed_exact_calls: set[tuple[str, str]] = field(default_factory=set)
    allowed_tools: set[str] = field(default_factory=set)


class ToolApprovalMetadata(BaseModel):
    """Metadata attached to `ApprovalRequired` raised by `RequireToolApproval`."""

    tool_name: str
    action: PermissionAction
    subject: str
    reason: str
    person_only: bool = False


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


def _safe_call_args(
    call: ToolCallPart, args_override: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    if args_override is not None:
        return dict(args_override)
    try:
        return call.args_as_dict()
    except (ValueError, TypeError):
        return {}


def tool_approval_subject(call: ToolCallPart, args: Mapping[str, Any] | None = None) -> str:
    """Return a stable target/subject identifier for a tool call."""
    data = _safe_call_args(call, args)
    command = data.get("command")
    if isinstance(command, str) and command.strip():
        return command
    path = data.get("path")
    if isinstance(path, str) and path.strip():
        return path
    return f"{call.tool_name}({json.dumps(data, sort_keys=True, default=str)})"


def _read_local_file_text(working_dir: Path | None, rel_path: str) -> str | None:
    if working_dir is None:
        return None
    try:
        root = working_dir.resolve()
        candidate = (root / rel_path).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            return None
        if candidate.stat().st_size > _MAX_PREVIEW_FILE_BYTES:
            return None
        return candidate.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _extract_replacements(args: Mapping[str, Any]) -> list[tuple[str, str]]:
    raw_list = args.get("replacements")
    if not isinstance(raw_list, list):
        old = args.get("old_text")
        new = args.get("new_text")
        return [(old, new)] if isinstance(old, str) and isinstance(new, str) else []

    pairs: list[tuple[str, str]] = []
    for item in raw_list:
        if not isinstance(item, Mapping):
            continue
        old = item.get("old_text")
        new = item.get("new_text")
        if isinstance(old, str) and isinstance(new, str):
            pairs.append((old, new))
    return pairs


def _format_unified_diff(old_text: str, new_text: str, *, fromfile: str, tofile: str) -> str | None:
    lines = list(
        difflib.unified_diff(
            old_text.splitlines(),
            new_text.splitlines(),
            fromfile=fromfile,
            tofile=tofile,
            lineterm="",
        )
    )
    return "\n".join(lines) if lines else None


def _build_edit_diff(path: str, args: Mapping[str, Any], working_dir: Path | None) -> str | None:
    pairs = _extract_replacements(args)
    if not pairs:
        return None
    local_text = _read_local_file_text(working_dir, path)
    if local_text is not None:
        updated = local_text
        matched_all = True
        for old_text, new_text in pairs:
            if updated.count(old_text) != 1:
                matched_all = False
                break
            updated = updated.replace(old_text, new_text, 1)
        if matched_all:
            return _format_unified_diff(
                local_text, updated, fromfile=f"a/{path}", tofile=f"b/{path}"
            )

    chunks = [
        diff
        for old_text, new_text in pairs
        if (
            diff := _format_unified_diff(
                old_text, new_text, fromfile=f"a/{path}", tofile=f"b/{path}"
            )
        )
    ]
    return "\n".join(chunks) if chunks else None


def _build_write_diff(path: str, content: str, working_dir: Path | None) -> str | None:
    existing = _read_local_file_text(working_dir, path)
    if existing is not None:
        return _format_unified_diff(existing, content, fromfile=f"a/{path}", tofile=f"b/{path}")
    return _format_unified_diff("", content, fromfile="/dev/null", tofile=f"b/{path}")


def build_chunked_diff(call: ToolCallPart, *, max_lines: int = 80) -> tuple[str, bool] | None:
    """Build a bounded hunk-level diff from tool arguments when full-file diffing is skipped."""
    args = _safe_call_args(call)
    path = args.get("path")
    if not isinstance(path, str) or not path:
        return None
    lines: list[str] = []
    if call.tool_name == "edit_file":
        for old_text, new_text in _extract_replacements(args):
            chunk = _format_unified_diff(
                old_text, new_text, fromfile=f"a/{path}", tofile=f"b/{path}"
            )
            if chunk:
                lines.extend(chunk.splitlines())
    elif call.tool_name == "write_file":
        content = args.get("content")
        if isinstance(content, str):
            body = content.splitlines()
            chunk = _format_unified_diff(
                "", "\n".join(body[:max_lines]), fromfile="/dev/null", tofile=f"b/{path}"
            )
            if chunk:
                lines.extend(chunk.splitlines())
            if len(body) > max_lines:
                return "\n".join(lines), True
    if not lines:
        return None
    if len(lines) > max_lines:
        return "\n".join(lines[:max_lines]), True
    return "\n".join(lines), False


def build_approval_preview(
    call: ToolCallPart,
    working_dir: Path | None = None,
    *,
    args_override: Mapping[str, Any] | None = None,
) -> tuple[str, str | None]:
    """Return `(subject, unified_diff_preview)` for an approval prompt."""
    args = _safe_call_args(call, args_override)
    subject = tool_approval_subject(call, args)
    path = args.get("path")
    if not isinstance(path, str):
        return subject, None
    if call.tool_name == "edit_file":
        return subject, _build_edit_diff(path, args, working_dir)
    if call.tool_name == "write_file" and isinstance(args.get("content"), str):
        return subject, _build_write_diff(path, args["content"], working_dir)
    return subject, None


def _shell_command_arg(tool_def: ToolDefinition) -> str | None:
    meta = tool_def.metadata or {}
    name = meta.get("code_arg_name")
    return name if meta.get("code_arg_language") == "shell" and isinstance(name, str) else None


def _infer_action(tool_def: ToolDefinition) -> PermissionAction:
    if _shell_command_arg(tool_def) is not None:
        return "command"
    if tool_def.name in ("write_file", "edit_file", "create_directory"):
        return "write"
    return "tool"


def _format_read_reason(subject: str, args: Mapping[str, Any]) -> str:
    offset = args.get("offset")
    limit = args.get("limit")
    if isinstance(offset, int) and isinstance(limit, int):
        return f"Strict mode asks before reading {subject} (lines {offset}..{offset + limit - 1})."
    if isinstance(offset, int):
        return f"Strict mode asks before reading {subject} (from line {offset})."
    if isinstance(limit, int):
        return f"Strict mode asks before reading {subject} (limit {limit} lines)."
    return f"Strict mode asks before reading {subject}."


@dataclass
class RequireToolApproval(AbstractCapability[Any]):
    """Gate all unprompted tool calls (e.g. `read_file` and plugin tools) in strict mode."""

    settings: PermissionsSettings
    session_state: PermissionSessionState = field(default_factory=PermissionSessionState)
    remembered: MutableSet[RememberedApproval] | None = None
    _allow_rules: tuple[PermissionRule[Any], ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._allow_rules = (
            tuple(parse_permission_rules({"allow": self.settings.allow}))
            if self.settings.allow
            else ()
        )

    async def _matches_allow_rule(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: Mapping[str, Any],
    ) -> bool:
        if not self._allow_rules:
            return False
        applying = [
            rule
            for rule in self._allow_rules
            if await matches_tool_selector(rule.tools, ctx, tool_def)
        ]
        if not applying:
            return False
        cmd_arg = _shell_command_arg(tool_def)
        cmd_val = args.get(cmd_arg) if cmd_arg is not None else None
        command = cmd_val if isinstance(cmd_val, str) else None
        props = tool_def.parameters_json_schema.get("properties")
        prop_names = props if isinstance(props, Mapping) else {}
        matched = decide(
            applying,
            command=command,
            command_arg=cmd_arg,
            args=args,
            posix=ctx.workspace.platform != "windows",
            sent=_safe_call_args(call),
            takes=lambda _rule, name: name in prop_names,
        )
        return matched is not None and matched.verdict == "allow"

    async def before_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        if self.settings.mode == "full" or not self.settings.ask_every_tool:
            return args
        if ctx.tool_call_approved:
            return args
        if call.tool_name in self.session_state.allowed_tools:
            return args

        subject = tool_approval_subject(call, args)
        if (call.tool_name, subject) in self.session_state.allowed_exact_calls:
            return args

        remembered_set = (
            self.remembered
            if self.remembered is not None
            else self.session_state.remembered_targets
        )
        if RememberedApproval(ctx.conversation_id, call.tool_name, subject) in remembered_set:
            return args
        if await self._matches_allow_rule(ctx, call=call, tool_def=tool_def, args=args):
            return args

        reason = (
            _format_read_reason(subject, args)
            if call.tool_name == "read_file"
            else f"Strict mode asks before running {call.tool_name}."
        )
        meta = ToolApprovalMetadata(
            tool_name=call.tool_name,
            action=_infer_action(tool_def),
            subject=subject,
            reason=reason,
            person_only=False,
        )
        raise ApprovalRequired(metadata={_APPROVAL_META_KEY: meta.model_dump()})


def _parse_tool_approval_meta(raw_meta: object) -> ToolApprovalMetadata | None:
    if not isinstance(raw_meta, Mapping):
        return None
    payload = raw_meta.get(_APPROVAL_META_KEY)
    if payload is None:
        return None
    try:
        return ToolApprovalMetadata.model_validate(payload)
    except ValidationError:
        return None


def _build_prompt_info(
    call: ToolCallPart,
    requests: DeferredToolRequests,
    perm_by_id: Mapping[str, PermissionRequest],
    working_dir: Path | None,
) -> ApprovalPromptInfo:
    validated = requests.validated_args.get(call.tool_call_id)
    _, diff_preview = build_approval_preview(call, working_dir=working_dir, args_override=validated)

    if (perm_req := perm_by_id.get(call.tool_call_id)) is not None:
        return ApprovalPromptInfo(
            call=call,
            action=perm_req.action,
            subject=perm_req.subject,
            reason=perm_req.reason,
            person_only=perm_req.person_only,
            protected_matches=perm_req.protected_matches,
            diff_preview=diff_preview,
        )

    raw_meta = requests.metadata.get(call.tool_call_id)
    if (tool_meta := _parse_tool_approval_meta(raw_meta)) is not None:
        return ApprovalPromptInfo(
            call=call,
            action=tool_meta.action,
            subject=tool_meta.subject,
            reason=tool_meta.reason,
            person_only=tool_meta.person_only,
            diff_preview=diff_preview,
        )

    subject, _ = build_approval_preview(call, working_dir=working_dir, args_override=validated)
    reason_val = raw_meta.get("reason") if isinstance(raw_meta, Mapping) else None
    reason = str(reason_val) if reason_val else f"Approval required for {call.tool_name}."
    return ApprovalPromptInfo(
        call=call,
        action="tool",
        subject=subject,
        reason=reason,
        person_only=person_only_request(raw_meta),
        diff_preview=diff_preview,
    )


async def _invoke_approver(approver: AnyApprover, info: ApprovalPromptInfo) -> ApprovalOutcome:
    decision = await approver(info)
    if isinstance(decision, ApprovalOutcome):
        return decision
    return ApprovalOutcome(
        approved=decision.approved,
        scope="target" if decision.remember else "once",
        reason=decision.reason,
    )


def _record_session_grant(
    state: PermissionSessionState | None,
    conversation_id: str | None,
    tool_name: str,
    subject: str,
    scope: ApprovalScope,
) -> None:
    if state is None:
        return
    if scope == "target":
        state.allowed_exact_calls.add((tool_name, subject))
        state.remembered_targets.add(RememberedApproval(conversation_id, tool_name, subject))
    elif scope == "tool":
        state.allowed_tools.add(tool_name)


def _batch_grant_scope(
    state: PermissionSessionState | None,
    conversation_id: str | None,
    call: ToolCallPart,
    info: ApprovalPromptInfo,
) -> ApprovalScope | None:
    if state is None or info.person_only:
        return None
    if call.tool_name in state.allowed_tools:
        return "tool"
    if (
        RememberedApproval(conversation_id, call.tool_name, info.subject)
        in state.remembered_targets
    ):
        return "target"
    return None


def make_deferred_approval_handler(
    approver: AnyApprover,
    *,
    state: PermissionSessionState | None = None,
    working_dir: Path | None = None,
) -> Callable[[RunContext[Any], DeferredToolRequests, str], Awaitable[DeferredToolResults]]:
    """Create a `HandleDeferredToolCalls` handler unifying `Permissions` and plain approvals."""

    async def handle(
        ctx: RunContext[Any], requests: DeferredToolRequests, _token: str
    ) -> DeferredToolResults:
        if not requests.approvals:
            return requests.build_results()

        perm_by_id = {req.call.tool_call_id: req for req in permission_requests(requests)}
        approvals: dict[str, bool | DeferredToolApprovalResult] = {}
        metadata: dict[str, dict[str, Any]] = {}

        for call in requests.approvals:
            info = _build_prompt_info(call, requests, perm_by_id, working_dir)
            batch_scope = _batch_grant_scope(state, ctx.conversation_id, call, info)
            if batch_scope is not None:
                approvals[call.tool_call_id] = ToolApproved()
                metadata[call.tool_call_id] = approval_metadata(
                    "person", remember=(batch_scope == "target")
                )
                continue

            outcome = await _invoke_approver(approver, info)
            if not outcome.approved:
                approvals[call.tool_call_id] = ToolDenied(
                    denial_message(info, reason=outcome.reason)
                )
                continue

            effective_scope: ApprovalScope = "once" if info.person_only else outcome.scope
            if not info.person_only:
                _record_session_grant(
                    state, ctx.conversation_id, call.tool_name, info.subject, effective_scope
                )

            approvals[call.tool_call_id] = ToolApproved()
            metadata[call.tool_call_id] = approval_metadata(
                "person", remember=(effective_scope == "target")
            )

        return DeferredToolResults(approvals=approvals, metadata=metadata)

    return handle


def make_terminal_approver(console: Console | None = None) -> Approver:
    """Create an async terminal prompt handler for approval requests."""
    out = console or Console()

    async def approve(request: PermissionRequest) -> PermissionDecision:
        if not sys.stdin.isatty():
            return PermissionDecision(
                approved=False,
                reason="Non-interactive terminal; approval denied.",
            )

        out.print()
        body = f"[bold]{escape(request.reason)}[/bold]\n[cyan]{escape(request.subject)}[/cyan]"
        if isinstance(request, ApprovalPromptInfo) and request.diff_preview:
            body = f"{body}\n\n{escape(request.diff_preview)}"
        out.print(
            Panel(
                body,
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
        if answer in ("a", "always", "s") and not request.person_only:
            return PermissionDecision(approved=True, remember=True)
        if answer in ("a", "always", "s") and request.person_only:
            out.print(
                "[yellow]Protected change: approved once (session remember disabled).[/yellow]"
            )
            return PermissionDecision(approved=True, remember=False)
        return PermissionDecision(approved=False, reason="Denied by user.")

    return approve
