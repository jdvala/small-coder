"""Assemble the 4-tool coding agent from centralized settings and capabilities."""

from __future__ import annotations

import re
import shlex
from collections.abc import Awaitable, Callable, Mapping, MutableSet
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.capabilities import (
    AbstractCapability,
    Caching,
    CompactionThreshold,
    HandleDeferredToolCalls,
    RetryOnModelErrors,
)
from pydantic_ai.messages import (
    BaseToolReturnPart,
    ModelMessage,
    ModelRequest,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models import Model, ModelRequestContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import UsageLimits
from pydantic_ai.workspaces import WorkspaceRef
from pydantic_ai_harness.compaction import (
    ClampOversizedMessages,
    ClearToolResults,
    DeduplicateFileReads,
    SlidingWindowCompaction,
    SummarizingCompaction,
    TieredCompaction,
)
from pydantic_ai_harness.file_system import FileSystem
from pydantic_ai_harness.permissions import PermissionRule, RememberedApproval
from pydantic_ai_harness.repair_tool_arguments import RepairToolArguments
from pydantic_ai_harness.repo_context import RepoContext
from pydantic_ai_harness.report_remaining_budget import ReportRemainingBudget
from pydantic_ai_harness.report_stale_files import ReportStaleFiles
from pydantic_ai_harness.report_tool_errors import ReportToolErrors
from pydantic_ai_harness.require_verification import RequireVerification
from pydantic_ai_harness.shell import Shell
from pydantic_ai_harness.system_reminders import GoalReanchor, SystemReminders
from pydantic_ai_harness.tool_budgets import ToolBudgets
from pydantic_ai_harness.wrap_up_at_limits import WrapUpAtLimits

from small_coder.core.model import build_model, build_model_settings
from small_coder.core.permissions import (
    AnyApprover,
    PermissionSessionState,
    RequireToolApproval,
    build_permissions,
    make_deferred_approval_handler,
    make_terminal_approver,
)
from small_coder.core.plugins import (
    PluginError,
    SyncProjectCapability,
    destroy_workspace_ref,
    load_entry_points,
    needs_project_sync,
    resolve_capability,
    resolve_workspace,
    sync_back_workspace_ref,
)
from small_coder.core.settings import AppSettings, HarnessSettings, SandboxSettings
from small_coder.core.small_model import (
    SMALL_MODEL_INSTRUCTIONS,
    AdaptiveToolTemperature,
    EditFileRecovery,
    ExhaustedRetryRecovery,
    ImmediateSyntaxCheck,
    RepeatedToolGuard,
    RepoSymbolMap,
    SetToolStrict,
    ThinkingActionTracker,
    ThinkingBudgetState,
    build_adaptive_reasoning,
    build_loop_detector,
    build_tool_output_limits,
)

CORE_TOOL_NAMES: frozenset[str] = frozenset({"read_file", "write_file", "edit_file", "run_command"})


def _read_file_key(call: ToolCallPart) -> str | None:
    if call.tool_name != "read_file":
        return None
    args = call.args_as_dict()
    path = args.get("path")
    if not isinstance(path, str):
        return None
    return f"{path}:{args.get('offset', 1)}:{args.get('limit', '')}"


@dataclass
class EnforceCoreTools(AbstractCapability[Any]):
    """Enforce that plugins do not add tools beyond the 4-tool core unless opted in."""

    allowed_tools: frozenset[str] = CORE_TOOL_NAMES

    async def prepare_tools(
        self, ctx: RunContext[Any], tool_defs: list[ToolDefinition]
    ) -> list[ToolDefinition]:
        extra = sorted({td.name for td in tool_defs} - self.allowed_tools)
        if extra:
            raise PluginError(f"Extra tools {extra} require `plugins.allow_extra_tools=True`.")
        return tool_defs


_SHELL_SPLIT_RE = re.compile(r"(?:&&|\|\||[;\n|])")
_GIT_VALUE_FLAGS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
_BLOCKED_GIT_SUBCOMMANDS = frozenset({"commit", "merge"})


def _git_subcommand(tokens: list[str]) -> str | None:
    idx = 0
    while idx < len(tokens) and (tokens[idx] == "env" or "=" in tokens[idx]):
        idx += 1
    if idx >= len(tokens) or Path(tokens[idx]).name != "git":
        return None
    idx += 1
    while idx < len(tokens):
        tok = tokens[idx]
        if tok in _GIT_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return tok
    return None


def find_blocked_git_subcommand(command: str) -> str | None:
    """Return blocked git subcommand (`commit` or `merge`) if invoked by `command`."""
    for segment in _SHELL_SPLIT_RE.split(command):
        stripped = segment.strip()
        if not stripped:
            continue
        try:
            tokens = shlex.split(stripped)
        except ValueError:
            tokens = stripped.split()
        sub = _git_subcommand(tokens)
        if sub in _BLOCKED_GIT_SUBCOMMANDS:
            return sub
    return None


@dataclass
class PrefixPreservingReportBudget(ReportRemainingBudget[Any]):
    """Emit remaining-budget reminders only when requests or tool calls run low."""

    request_limit: int = 40
    tool_calls_limit: int = 80
    low_threshold: int = 5

    async def before_model_request(
        self,
        ctx: RunContext[Any],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        rem_reqs = self.request_limit - ctx.usage.requests
        rem_tools = self.tool_calls_limit - ctx.usage.tool_calls
        if rem_reqs > self.low_threshold and rem_tools > self.low_threshold:
            return request_context
        return await super().before_model_request(ctx, request_context)


@dataclass
class PeriodicSystemReminders(SystemReminders[Any]):
    """Skip goal-reanchor reminders on short runs to preserve local KV/prefix cache."""

    min_requests: int = 5
    interval: int = 5

    async def before_model_request(
        self,
        ctx: RunContext[Any],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        req_num = ctx.usage.requests
        if req_num < self.min_requests or req_num % self.interval != 0:
            return request_context
        return await super().before_model_request(ctx, request_context)


@dataclass
class BlockGitCommitAndMerge(AbstractCapability[Any]):
    """Prevent `run_command` from executing `git commit` or `git merge`."""

    async def before_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        del ctx, call
        if tool_def.name != "run_command":
            return args
        command = args.get("command")
        if not isinstance(command, str):
            return args
        blocked = find_blocked_git_subcommand(command)
        if blocked is not None:
            raise ModelRetry(
                f"`git {blocked}` is disabled in this harness. "
                "Leave your changes in the working tree for the user to commit/merge."
            )
        return args


@dataclass
class TrackWorkspaceRef(AbstractCapability[Any]):
    """Report the run's active `WorkspaceRef` back to the host session."""

    on_ref: Callable[[WorkspaceRef], None]
    _last_ref: WorkspaceRef | None = field(default=None, init=False, repr=False)

    def _record(self, ctx: RunContext[Any]) -> None:
        if not ctx.workspace.attached:
            return
        ref = ctx.workspace.ref
        if ref is not None and ref != self._last_ref:
            self._last_ref = ref
            self.on_ref(ref)

    async def before_run(self, ctx: RunContext[Any]) -> None:
        self._record(ctx)

    async def before_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        self._record(ctx)
        return args

    async def after_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        result: Any,
    ) -> Any:
        self._record(ctx)
        return result

    async def after_run(self, ctx: RunContext[Any], *, result: Any) -> Any:
        self._record(ctx)
        return result


def _resolve_sandbox_capability(
    settings: AppSettings | SandboxSettings,
    entry_points: Mapping[str, Any] | None = None,
) -> tuple[SandboxSettings, AbstractCapability[Any]]:
    if isinstance(settings, AppSettings):
        sandbox = settings.sandbox
        ep = (
            entry_points
            if entry_points is not None
            else load_entry_points(settings.plugins.entry_point_group)
        )
    else:
        sandbox = settings
        ep = entry_points if entry_points is not None else {}
    return sandbox, resolve_workspace(sandbox, ep)


def build_workspace_ref_destroyer(
    settings: AppSettings | SandboxSettings,
    entry_points: Mapping[str, Any] | None = None,
) -> Callable[[WorkspaceRef | None], Awaitable[bool]]:
    """Build an async cleanup callback that destroys a workspace ref when supported."""
    _, workspace_cap = _resolve_sandbox_capability(settings, entry_points)

    async def destroy(ref: WorkspaceRef | None) -> bool:
        return await destroy_workspace_ref(workspace_cap, ref)

    return destroy


def build_workspace_ref_syncer(
    settings: AppSettings | SandboxSettings,
    entry_points: Mapping[str, Any] | None = None,
) -> Callable[[WorkspaceRef | None], Awaitable[list[str]]]:
    """Build an async callback that copies modified sandbox files back to the host."""
    sandbox, workspace_cap = _resolve_sandbox_capability(settings, entry_points)
    if not needs_project_sync(sandbox):

        async def _noop(ref: WorkspaceRef | None) -> list[str]:
            del ref
            return []

        return _noop

    async def sync(ref: WorkspaceRef | None) -> list[str]:
        return await sync_back_workspace_ref(workspace_cap, ref, sandbox.working_dir)

    return sync


def _build_compaction(settings: AppSettings) -> list[AbstractCapability[Any]]:
    harness = settings.harness
    window = settings.agent.context_window
    tiers: list[AbstractCapability[Any]] = []
    if harness.deduplicate_file_reads:
        tiers.append(DeduplicateFileReads(file_key=_read_file_key))
    if harness.compaction_strategy == "clear":
        tiers.append(ClearToolResults(keep_pairs=harness.keep_pairs))
        tiers.append(SlidingWindowCompaction(keep_messages=harness.keep_messages))
    elif harness.compaction_strategy == "sliding_window":
        tiers.append(SlidingWindowCompaction(keep_messages=harness.keep_messages))
    else:
        tiers.append(
            ClearToolResults(keep_pairs=harness.keep_pairs),
        )
        tiers.append(SummarizingCompaction(keep_messages=harness.keep_messages))

    capabilities: list[AbstractCapability[Any]] = [
        CompactionThreshold(fraction=harness.compact_at_fraction, context_window=window),
        TieredCompaction(
            tiers=tiers,
            target_fraction=harness.compact_target_fraction,
            context_window=window,
        ),
    ]
    if harness.clamp_oversized_messages:
        capabilities.append(ClampOversizedMessages(max_part_chars=harness.max_read_chars))
    return capabilities


def build_capabilities(
    settings: AppSettings,
    *,
    approver: AnyApprover | None = None,
    remembered: MutableSet[RememberedApproval] | None = None,
    permission_state: PermissionSessionState | None = None,
    on_workspace_ref: Callable[[WorkspaceRef], None] | None = None,
    on_sandbox_status: Callable[[str], None] | None = None,
    on_status: Callable[[str], None] | None = None,
    on_guard: Callable[[str, str], None] | None = None,
    synced_refs: MutableSet[str] | None = None,
) -> list[AbstractCapability[Any]]:
    """Build the ordered capability stack for the coding agent."""
    harness = settings.harness
    entry_points = load_entry_points(settings.plugins.entry_point_group)
    state = permission_state if permission_state is not None else PermissionSessionState()
    permissions = build_permissions(settings.permissions)
    if remembered is not None:
        permissions.remembered = remembered
    else:
        permissions.remembered = state.remembered_targets

    if settings.permissions.mode != "full":
        permissions.rules = [
            *permissions.rules,
            PermissionRule(
                "allow",
                tools=lambda _ctx, td: td.name in state.allowed_tools,
            ),
        ]

    preview_dir = settings.sandbox.working_dir if settings.sandbox.backend == "local" else None
    deferred_handler = make_deferred_approval_handler(
        approver or make_terminal_approver(),
        state=state,
        working_dir=preview_dir,
    )

    capabilities: list[AbstractCapability[Any]] = [
        resolve_workspace(settings.sandbox, entry_points),
    ]
    if needs_project_sync(settings.sandbox):
        capabilities.append(
            SyncProjectCapability(
                host_dir=settings.sandbox.working_dir,
                allow_internet_access=settings.sandbox.allow_internet_access,
                on_status=on_sandbox_status,
                synced_refs=synced_refs if synced_refs is not None else set(),
            )
        )
    capabilities.extend(
        [
            FileSystem(
                tools=("read_file", "write_file", "edit_file"),
                content_hashes=False,
                max_read_lines=harness.max_read_lines,
                max_read_chars=harness.max_read_chars,
                max_line_chars=1_000,
                max_retries=5,
            ),
            Shell(
                tools=("run_command",),
                denied_commands=[],
                default_timeout=harness.command_timeout,
                max_output_chars=harness.max_command_output_chars,
                persist_cwd=harness.persist_cwd,
            ),
            BlockGitCommitAndMerge(),
        ]
    )
    if not settings.permissions.no_permission:
        capabilities.extend(
            [
                permissions,
                RequireToolApproval(
                    settings=settings.permissions,
                    session_state=state,
                    remembered=permissions.remembered,
                ),
                HandleDeferredToolCalls(deferred_handler),
            ]
        )
    if on_workspace_ref is not None:
        capabilities.append(TrackWorkspaceRef(on_ref=on_workspace_ref))

    if harness.repo_context:
        capabilities.append(RepoContext(walk_up="repo_root", tools=()))
        capabilities.append(RepoSymbolMap(root=settings.sandbox.working_dir))
    budget_state = ThinkingBudgetState()
    effective_status = on_status if on_status is not None else on_sandbox_status
    capabilities.append(ThinkingActionTracker(budget_state=budget_state))
    if settings.agent.adaptive_reasoning:
        capabilities.append(build_adaptive_reasoning(settings.agent, budget_state=budget_state))
    if settings.agent.tool_temperature is not None:
        capabilities.append(
            AdaptiveToolTemperature(
                tool_temperature=settings.agent.tool_temperature,
                default_temperature=settings.agent.temperature,
                budget_state=budget_state,
            )
        )
    if harness.detect_loops:
        capabilities.append(
            build_loop_detector(
                settings.agent.max_thinking_tokens,
                budget_state=budget_state,
                on_status=effective_status,
                on_guard=on_guard,
            )
        )
    if harness.repeated_tool_threshold > 0:
        capabilities.append(
            RepeatedToolGuard(
                threshold=harness.repeated_tool_threshold,
                budget_state=budget_state,
                on_status=effective_status,
                on_guard=on_guard,
            )
        )
    if harness.repair_tool_arguments:
        capabilities.append(RepairToolArguments())
    if harness.report_tool_errors:
        capabilities.append(ReportToolErrors())
    capabilities.append(EditFileRecovery())
    capabilities.append(ImmediateSyntaxCheck())
    capabilities.append(ExhaustedRetryRecovery(on_guard=on_guard))
    capabilities.append(build_tool_output_limits(harness.max_command_output_chars))
    capabilities.extend(_build_compaction(settings))

    if harness.report_stale_files:
        capabilities.append(ReportStaleFiles())
    if harness.require_verification:
        capabilities.append(RequireVerification(edit_commands=(), max_attempts=1))
    if harness.report_remaining_budget:
        capabilities.append(
            PrefixPreservingReportBudget(
                request_limit=harness.request_limit,
                tool_calls_limit=harness.tool_calls_limit,
            )
        )
    if harness.wrap_up_at_limits:
        capabilities.append(WrapUpAtLimits())
    if harness.goal_reanchor:
        capabilities.append(PeriodicSystemReminders(dynamic_reminders=[GoalReanchor()]))
    if harness.tool_budget_total is not None:
        capabilities.append(ToolBudgets(total=harness.tool_budget_total))
    if harness.retry_on_model_errors:
        capabilities.append(RetryOnModelErrors())
    if harness.caching:
        capabilities.append(Caching())

    for plugin_spec in settings.plugins.capabilities:
        capabilities.append(resolve_capability(plugin_spec, entry_points))

    if settings.agent.tool_strict is not None:
        capabilities.append(SetToolStrict(strict=settings.agent.tool_strict))
    if not settings.plugins.allow_extra_tools:
        capabilities.append(EnforceCoreTools())

    return capabilities


def build_usage_limits(settings: HarnessSettings) -> UsageLimits:
    """Build run-level `UsageLimits` from `HarnessSettings`."""
    return UsageLimits(
        request_limit=settings.request_limit,
        tool_calls_limit=settings.tool_calls_limit,
    )


def default_agent_retries(settings: AppSettings) -> int:
    """Return output retry budget, giving loop/thinking recovery ample headroom."""
    return 10 if settings.harness.detect_loops else 2


def _clear_old_tool_results(
    messages: list[ModelMessage], keep_recent: int
) -> tuple[list[ModelMessage], int]:
    """Replace older `BaseToolReturnPart` payloads with `[compacted]`."""
    positions: list[tuple[int, int]] = [
        (msg_idx, part_idx)
        for msg_idx, msg in enumerate(messages)
        if isinstance(msg, ModelRequest)
        for part_idx, part in enumerate(msg.parts)
        if isinstance(part, BaseToolReturnPart) and len(str(part.content)) > 120
    ]
    if len(positions) <= keep_recent:
        return list(messages), 0
    to_clear = set(positions[: len(positions) - keep_recent])
    cleared = 0
    updated: list[ModelMessage] = []
    for msg_idx, msg in enumerate(messages):
        if not isinstance(msg, ModelRequest):
            updated.append(msg)
            continue
        new_parts = list(msg.parts)
        changed = False
        for part_idx, part in enumerate(new_parts):
            if (msg_idx, part_idx) in to_clear and isinstance(part, BaseToolReturnPart):
                new_parts[part_idx] = replace(part, content="[compacted]")
                cleared += 1
                changed = True
        updated.append(replace(msg, parts=new_parts) if changed else msg)
    return updated, cleared


def compact_history(
    messages: list[ModelMessage],
    settings: AppSettings,
) -> tuple[list[ModelMessage], int]:
    """Compact older tool results and message turns without breaking tool-call pairs."""
    keep_messages = settings.harness.keep_messages
    keep_pairs = settings.harness.keep_pairs
    working = list(messages)
    removed = 0

    if len(working) > keep_messages:
        cut = len(working) - keep_messages
        while cut < len(working):
            msg = working[cut]
            if isinstance(msg, ModelRequest) and any(
                isinstance(part, UserPromptPart) for part in msg.parts
            ):
                break
            cut += 1
        if 0 < cut < len(working):
            removed += cut
            working = working[cut:]

    working, cleared = _clear_old_tool_results(working, keep_pairs)
    if removed == 0 and cleared == 0 and keep_pairs > 2:
        working, cleared = _clear_old_tool_results(working, 2)
    return working, removed + cleared


def build_agent(
    settings: AppSettings | None = None,
    *,
    model: Model | str | None = None,
    approver: AnyApprover | None = None,
    remembered: MutableSet[RememberedApproval] | None = None,
    permission_state: PermissionSessionState | None = None,
    on_workspace_ref: Callable[[WorkspaceRef], None] | None = None,
    on_sandbox_status: Callable[[str], None] | None = None,
    on_status: Callable[[str], None] | None = None,
    on_guard: Callable[[str, str], None] | None = None,
    synced_refs: MutableSet[str] | None = None,
) -> Agent[Any, str]:
    """Construct the configured `small-coder` Pydantic AI `Agent`."""
    resolved = settings or AppSettings()
    model_settings = build_model_settings(resolved.agent)
    if resolved.permissions.mode != "full" and not resolved.permissions.no_permission:
        model_settings["parallel_tool_calls"] = False
    return Agent(
        model if model is not None else build_model(resolved.agent),
        name="small_coder",
        instructions=SMALL_MODEL_INSTRUCTIONS,
        model_settings=model_settings,
        retries=default_agent_retries(resolved),
        capabilities=build_capabilities(
            resolved,
            approver=approver,
            remembered=remembered,
            permission_state=permission_state,
            on_workspace_ref=on_workspace_ref,
            on_sandbox_status=on_sandbox_status,
            on_status=on_status,
            on_guard=on_guard,
            synced_refs=synced_refs,
        ),
    )
