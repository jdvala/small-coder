"""Assemble the 4-tool coding agent from centralized settings and capabilities."""

from __future__ import annotations

from collections.abc import MutableSet
from dataclasses import dataclass
from typing import Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import (
    AbstractCapability,
    Caching,
    CompactionThreshold,
    HandleDeferredToolCalls,
    RetryOnModelErrors,
)
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import UsageLimits
from pydantic_ai_harness.adaptive_reasoning import AdaptiveReasoning
from pydantic_ai_harness.compaction import (
    ClampOversizedMessages,
    ClearToolResults,
    DeduplicateFileReads,
    SlidingWindowCompaction,
    SummarizingCompaction,
    TieredCompaction,
)
from pydantic_ai_harness.file_system import FileSystem
from pydantic_ai_harness.permissions import RememberedApproval, approval_ask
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

from small_coder.model import build_model, build_model_settings
from small_coder.permissions import Approver, build_permissions, make_terminal_approver
from small_coder.plugins import (
    PluginError,
    load_entry_points,
    resolve_capability,
    resolve_workspace,
)
from small_coder.settings import AppSettings, HarnessSettings
from small_coder.small_model import (
    SMALL_MODEL_INSTRUCTIONS,
    ExhaustedRetryRecovery,
    SetToolStrict,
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


def _build_compaction(settings: AppSettings) -> list[AbstractCapability[Any]]:
    harness = settings.harness
    window = settings.agent.context_window
    tiers: list[AbstractCapability[Any]] = []
    if harness.deduplicate_file_reads:
        tiers.append(DeduplicateFileReads(file_key=_read_file_key))
    if harness.compaction_strategy == "clear":
        tiers.append(ClearToolResults(keep_pairs=harness.keep_pairs))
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
    approver: Approver | None = None,
    remembered: MutableSet[RememberedApproval] | None = None,
) -> list[AbstractCapability[Any]]:
    """Build the ordered capability stack for the coding agent."""
    harness = settings.harness
    entry_points = load_entry_points(settings.plugins.entry_point_group)
    permissions = build_permissions(settings.permissions)
    if remembered is not None:
        permissions.remembered = remembered

    capabilities: list[AbstractCapability[Any]] = [
        resolve_workspace(settings.sandbox, entry_points),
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
        permissions,
        HandleDeferredToolCalls(approval_ask(approver or make_terminal_approver())),
    ]

    if harness.repo_context:
        capabilities.append(RepoContext(walk_up="repo_root", tools=()))
    if settings.agent.adaptive_reasoning:
        capabilities.append(
            AdaptiveReasoning(
                deliberate=settings.agent.deliberate_thinking,
                routine=settings.agent.routine_thinking,
            )
        )
    if harness.detect_loops:
        capabilities.append(build_loop_detector(settings.agent.max_thinking_chars))
    if harness.repair_tool_arguments:
        capabilities.append(RepairToolArguments())
    if harness.report_tool_errors:
        capabilities.append(ReportToolErrors())
    capabilities.append(ExhaustedRetryRecovery())
    capabilities.append(build_tool_output_limits(harness.max_command_output_chars))
    capabilities.extend(_build_compaction(settings))

    if harness.report_stale_files:
        capabilities.append(ReportStaleFiles())
    if harness.require_verification:
        capabilities.append(RequireVerification())
    if harness.report_remaining_budget:
        capabilities.append(ReportRemainingBudget())
    if harness.wrap_up_at_limits:
        capabilities.append(WrapUpAtLimits())
    if harness.goal_reanchor:
        capabilities.append(SystemReminders(dynamic_reminders=[GoalReanchor()]))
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


def build_agent(
    settings: AppSettings | None = None,
    *,
    model: Model | str | None = None,
    approver: Approver | None = None,
    remembered: MutableSet[RememberedApproval] | None = None,
) -> Agent[Any, str]:
    """Construct the configured `small-coder` Pydantic AI `Agent`."""
    resolved = settings or AppSettings()
    return Agent(
        model if model is not None else build_model(resolved.agent),
        name="small_coder",
        instructions=SMALL_MODEL_INSTRUCTIONS,
        model_settings=build_model_settings(resolved.agent),
        capabilities=build_capabilities(
            resolved,
            approver=approver,
            remembered=remembered,
        ),
    )
