"""Safeguards and compact prompt guidance tuned for 20B-30B models."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability, WrapToolExecuteHandler
from pydantic_ai.direct import model_request
from pydantic_ai.exceptions import ModelRetry, ToolFailed, ToolRetryError, UnexpectedModelBehavior
from pydantic_ai.messages import (
    BaseToolReturnPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryFeedbackPart,
    SystemPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings, ThinkingLevel
from pydantic_ai.tools import AgentDepsT, ToolDefinition
from pydantic_ai_harness.adaptive_reasoning import AdaptiveReasoning
from pydantic_ai_harness.detect_loops import (
    DetectedLoop,
    DetectLoops,
    Repetition,
    RepetitionDetector,
    StreamSample,
)
from pydantic_ai_harness.tool_output_limits import Band, Spill, ToolOutputLimits, Truncate

from small_coder.settings import AgentSettings

SMALL_MODEL_INSTRUCTIONS = """You are a focused, pragmatic coding agent with 4 tools: \
`read_file`, `write_file`, `edit_file`, and `run_command`.

Rules:
- Break each task into smaller, actionable steps and complete them one by one.
- Read relevant files with `read_file` before editing; do not guess file contents or symbols.
- Keep thinking brief (2-4 short sentences max); once you know the next step, call a tool or \
answer immediately.
- Make minimal, targeted edits with `edit_file` (or `write_file` for new files).
- Run tests or linters with `run_command` to verify changes before finishing.
- If a tool fails, inspect the error and adjust your approach instead of repeating the same call."""

_IN_RESPONSE_PATTERNS = frozenset(
    {
        "repeated_thinking",
        "repeated_stream_text",
        "repeated_tool_args",
        "repeated_parallel_call",
    }
)


@dataclass
class ThinkingBudgetState:
    """Tracks post-cutoff thinking suppression, summary digest, and completed actions."""

    suppress_next_thinking: bool = False
    force_zero_temperature: bool = False
    last_cutoff_digest: str | None = None
    edited_files: list[str] = field(default_factory=list)
    recent_actions: list[str] = field(default_factory=list)

    def record_action(self, tool_name: str, args: dict[str, Any]) -> None:
        """Record completed file edits and tool actions for recovery prompts."""
        if tool_name in ("edit_file", "write_file"):
            path = args.get("path")
            if isinstance(path, str) and path:
                if path not in self.edited_files:
                    self.edited_files.append(path)
                self._push_action(f"{tool_name} {path}")
        elif tool_name == "read_file":
            path = args.get("path")
            if isinstance(path, str) and path:
                self._push_action(f"read_file {path}")
        elif tool_name == "run_command":
            command = args.get("command")
            if isinstance(command, str) and command.strip():
                snippet = " ".join(command.split())[:60]
                self._push_action(f"run_command `{snippet}`")

    def _push_action(self, entry: str) -> None:
        self.recent_actions.append(entry)
        if len(self.recent_actions) > 8:
            del self.recent_actions[:-8]


@dataclass
class ThinkingActionTracker(AbstractCapability[AgentDepsT]):
    """Record completed tool calls into `ThinkingBudgetState`."""

    budget_state: ThinkingBudgetState

    async def after_tool_execute(
        self,
        ctx: RunContext[AgentDepsT],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        result: Any,
    ) -> Any:
        del ctx, call
        self.budget_state.record_action(tool_def.name, args)
        return result


def _tool_call_signature(tool_name: str, args: dict[str, Any]) -> tuple[str, str]:
    """Return a normalized `(scope, detail)` signature for consecutive-repeat detection."""
    if tool_name == "read_file":
        path = str(args.get("path", ""))
        span = (
            f"{args.get('start_line')}:{args.get('end_line')}:"
            f"{args.get('offset')}:{args.get('limit')}"
        )
        return f"read_file:{path}", span
    if tool_name == "edit_file":
        path = str(args.get("path", ""))
        detail = json.dumps(
            {"old": args.get("old_text"), "edits": args.get("edits")}, sort_keys=True
        )
        return f"edit_file:{path}", detail
    if tool_name == "write_file":
        path = str(args.get("path", ""))
        return f"write_file:{path}", str(hash(str(args.get("content", ""))))
    if tool_name == "run_command":
        return "run_command", " ".join(str(args.get("command", "")).split())
    return tool_name, json.dumps(args, sort_keys=True, default=str)


def _tool_target_label(tool_name: str, args: dict[str, Any]) -> str:
    if tool_name in ("read_file", "edit_file", "write_file"):
        path = args.get("path")
        return f"{tool_name} ({path})" if isinstance(path, str) and path else tool_name
    if tool_name == "run_command":
        cmd = " ".join(str(args.get("command", "")).split())[:48]
        return f"run_command ({cmd})" if cmd else "run_command"
    return tool_name


def _extract_recent_thinking_and_calls(
    messages: Sequence[ModelMessage],
) -> tuple[list[str], list[str]]:
    """Collect up to the last 2 thinking blocks and last 2 tool call/result summaries."""
    thinking_blocks: list[str] = []
    returns_by_id: dict[str, str] = {}
    calls: list[str] = []

    for msg in reversed(messages):
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, BaseToolReturnPart) and part.tool_call_id:
                    returns_by_id[part.tool_call_id] = str(part.content).strip()[:160]
        elif isinstance(msg, ModelResponse):
            for part in reversed(msg.parts):
                if (
                    isinstance(part, ThinkingPart)
                    and part.content.strip()
                    and len(thinking_blocks) < 2
                ) or (
                    isinstance(part, TextPart)
                    and "<think>" in part.content
                    and len(thinking_blocks) < 2
                ):
                    thinking_blocks.append(part.content.strip())
                elif isinstance(part, ToolCallPart) and len(calls) < 2:
                    args = part.args if isinstance(part.args, dict) else {}
                    label = _tool_target_label(part.tool_name, args)
                    outcome = returns_by_id.get(part.tool_call_id or "", "pending/no return")
                    calls.append(f"`{label}` -> {outcome}")
    thinking_blocks.reverse()
    calls.reverse()
    return thinking_blocks, calls


async def _summarize_repeated_tool_context(
    ctx: RunContext[Any],
    thinking_blocks: list[str],
    recent_calls: list[str],
) -> str:
    """Summarize last 2 thinking blocks and last 2 tool calls into concise bullets."""
    joined_thinking = "\n---\n".join(thinking_blocks).replace("<think>", "").replace("</think>", "")
    fallback = _extract_thinking_digest(joined_thinking) if joined_thinking.strip() else ""
    if not isinstance(ctx.model, Model) or not (joined_thinking.strip() or recent_calls):
        return fallback or "- No prior reasoning recorded."
    prompt = (
        "The agent repeated the same tool call without making progress. "
        "Summarize what it was thinking and doing in at most 5 concise bullet points ('- ...') "
        "so it can pick a different next action.\n\n"
        f"Recent thinking:\n{joined_thinking[-4_000:] or '(none)'}\n\n"
        f"Recent tool calls:\n{chr(10).join(recent_calls) or '(none)'}"
    )
    try:
        response = await asyncio.wait_for(
            model_request(
                ctx.model,
                [ModelRequest.user_text_prompt(prompt)],
                model_settings=ModelSettings(temperature=0.0, max_tokens=220, thinking=False),
            ),
            timeout=15.0,
        )
        summary = (response.text or "").strip()
        if summary:
            lines = [line.strip() for line in summary.splitlines() if line.strip()][:5]
            return "\n".join(lines)[:600]
    except Exception:  # noqa: BLE001
        pass
    return fallback or "- Repeated the same tool call without changing inputs or fixing the error."


@dataclass
class RepeatedToolGuard(AbstractCapability[AgentDepsT]):
    """Intercept consecutive identical tool calls early with a summary & pivot reminder."""

    threshold: int = 2
    budget_state: ThinkingBudgetState | None = None
    on_status: Callable[[str], None] | None = None
    on_guard: Callable[[str, str], None] | None = None
    _last_key: tuple[str, str] | None = field(default=None, init=False, repr=False)
    _streak: int = field(default=0, init=False, repr=False)

    async def before_tool_execute(
        self,
        ctx: RunContext[AgentDepsT],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        del call
        if self.threshold <= 0:
            return args
        key = _tool_call_signature(tool_def.name, args)
        if key == self._last_key:
            self._streak += 1
        else:
            self._last_key = key
            self._streak = 1
        if self._streak < self.threshold:
            return args

        self._streak = 0
        self._last_key = None
        label = _tool_target_label(tool_def.name, args)
        if self.on_status is not None:
            self.on_status(f"Repeated {label} detected — summarizing last steps...")

        thinking_blocks, recent_calls = _extract_recent_thinking_and_calls(ctx.messages)
        summary = await _summarize_repeated_tool_context(ctx, thinking_blocks, recent_calls)
        if self.budget_state is not None:
            self.budget_state.suppress_next_thinking = True
            self.budget_state.force_zero_temperature = True

        calls_block = (
            "\n".join(f"{idx}. {item}" for idx, item in enumerate(recent_calls, 1))
            if recent_calls
            else "1. No prior tool results recorded."
        )
        details = (
            f"Triggered after {self.threshold} consecutive `{label}` calls.\n\n"
            f"Recent thinking summary:\n{summary}\n\n"
            f"Last tool calls:\n{calls_block}\n\n"
            "Action: Switched to thinking=off, temperature=0.0 for pivot."
        )
        if self.on_guard is not None:
            self.on_guard(
                f"Repeated {label} — summarized last 2 steps, pivoting at temp=0",
                details,
            )
        elif self.on_status is not None:
            self.on_status(f"Repeated {label} — pivoting at temp=0")
        raise ModelRetry(
            "## Repeated action detected\n"
            f"You called `{label}` {self.threshold} times in a row without making progress.\n\n"
            "## What you were thinking (last 2 turns)\n"
            f"{summary}\n\n"
            "## Last 2 tool calls & results\n"
            f"{calls_block}\n\n"
            "## What to do next\n"
            "Do NOT repeat the same call again. Choose a different approach "
            "(edit a different block, inspect another file, or run a different diagnostic)."
        )


async def _summarize_interrupted_thinking(
    ctx: RunContext[Any],
    thinking_text: str,
    *,
    on_status: Callable[[str], None] | None = None,
) -> str:
    """Summarize interrupted thinking into <=5 bullet points, falling back on tail digest."""
    if on_status is not None:
        on_status("Thinking budget reached — summarizing thoughts...")
    cleaned = thinking_text.replace("<think>", "").replace("</think>", "").strip()
    if not cleaned:
        return ""
    snippet = cleaned[-6_000:]
    prompt = (
        "Summarize the following interrupted reasoning in at most 5 concise bullet points "
        "('- ...') capturing what was concluded and the immediate next step. "
        "Do not add preamble.\n\n"
        f"{snippet}"
    )
    if not isinstance(ctx.model, Model):
        return _extract_thinking_digest(cleaned)
    try:
        response = await asyncio.wait_for(
            model_request(
                ctx.model,
                [ModelRequest.user_text_prompt(prompt)],
                model_settings=ModelSettings(temperature=0.0, max_tokens=220, thinking=False),
            ),
            timeout=15.0,
        )
        summary = (response.text or "").strip()
        if summary:
            lines = [line.strip() for line in summary.splitlines() if line.strip()][:5]
            return "\n".join(lines)[:600]
    except Exception:  # noqa: BLE001
        pass
    return _extract_thinking_digest(cleaned)


def _extract_thinking_digest(text: str, *, max_lines: int = 5, max_chars: int = 500) -> str:
    """Extract up to `max_lines` unique concluding lines from interrupted thinking."""
    cleaned = text.replace("<think>", "").replace("</think>", "")
    unique_lines: list[str] = []
    seen: set[str] = set()
    for raw in cleaned.splitlines():
        line = raw.strip()
        if not line or line in seen:
            continue
        seen.add(line)
        unique_lines.append(line)
    tail = unique_lines[-max_lines:]
    digest = "\n".join(tail)
    if len(digest) > max_chars:
        digest = f"…{digest[-(max_chars - 1) :]}"
    return digest


def _unclosed_think_chars(text: str) -> int:
    start = text.rfind("<think>")
    if start < 0:
        return 0
    if "</think>" in text[start:]:
        return 0
    return len(text) - start


_CHARS_PER_TOKEN = 4


@dataclass(kw_only=True)
class ThinkingBudgetDetector(RepetitionDetector[AgentDepsT]):
    """Detect both verbatim repetition and runaway non-repeating thinking."""

    max_thinking_tokens: int = 1_000
    budget_state: ThinkingBudgetState | None = None
    on_status: Callable[[str], None] | None = None

    async def detect(self, ctx: RunContext[AgentDepsT], sample: StreamSample) -> Repetition | None:
        repeated = await super().detect(ctx, sample)
        if repeated is not None:
            if self.budget_state is not None:
                self.budget_state.last_cutoff_digest = None
            return repeated
        max_chars = self.max_thinking_tokens * _CHARS_PER_TOKEN
        if sample.channel == "thinking" and sample.total_chars > max_chars:
            if self.budget_state is not None:
                self.budget_state.last_cutoff_digest = await _summarize_interrupted_thinking(
                    ctx, sample.text, on_status=self.on_status
                )
            snippet = sample.text[-80:].strip() or "thinking budget exceeded"
            return Repetition(text=snippet, count=1)
        if sample.channel == "text" and _unclosed_think_chars(sample.text) > max_chars:
            if self.budget_state is not None:
                start = sample.text.rfind("<think>")
                raw_think = sample.text[start + len("<think>") :] if start >= 0 else sample.text
                self.budget_state.last_cutoff_digest = await _summarize_interrupted_thinking(
                    ctx, raw_think, on_status=self.on_status
                )
            snippet = sample.text[-80:].strip() or "thinking budget exceeded"
            return Repetition(text=snippet, count=1)
        return None


def _build_interrupted_recovery_prompt(budget_state: ThinkingBudgetState | None) -> str:
    digest = budget_state.last_cutoff_digest if budget_state is not None else None
    if budget_state is not None:
        budget_state.last_cutoff_digest = None
    edited = (
        "\n".join(f"- {path}" for path in budget_state.edited_files)
        if budget_state is not None and budget_state.edited_files
        else "- None yet."
    )
    actions = (
        "\n".join(f"- {action}" for action in budget_state.recent_actions)
        if budget_state is not None and budget_state.recent_actions
        else "- No tool actions yet."
    )
    summary_block = digest or "- Thinking exceeded the budget before reaching a conclusion."
    return (
        "## What were you thinking before you were interrupted\n"
        f"{summary_block}\n\n"
        "## Files you have already edited\n"
        f"{edited}\n\n"
        "## What you have done already\n"
        f"{actions}\n\n"
        "Thinking is now turned off and temperature is 0. "
        "Take concrete action immediately (call a tool or give a concise final answer) "
        "without deliberating."
    )


def _make_loop_handler(
    budget_state: ThinkingBudgetState | None,
    *,
    on_status: Callable[[str], None] | None = None,
    on_guard: Callable[[str, str], None] | None = None,
):
    def handle(ctx: RunContext[Any], loop: DetectedLoop) -> None:
        """Interrupt overthinking and repeated-action loops with clear course correction."""
        if loop.pattern == "repeated_thinking" and loop.count == 1:
            if budget_state is not None:
                budget_state.suppress_next_thinking = True
                budget_state.force_zero_temperature = True
            recovery_prompt = _build_interrupted_recovery_prompt(budget_state)
            if on_guard is not None:
                on_guard(
                    "Thinking interrupted — switched to thinking=off, temp=0",
                    recovery_prompt,
                )
            elif on_status is not None:
                on_status("Thinking interrupted — switching to thinking=off, temp=0...")
            ctx.enqueue(SystemPromptPart(content=recovery_prompt))
            raise ModelRetry("Thinking budget exceeded; take concrete action now.")

        if on_guard is not None:
            on_guard(f"Loop guard ({loop.pattern}) — retrying", loop.message)
        elif on_status is not None:
            on_status(f"Loop guard ({loop.pattern}) — retrying...")
        ctx.enqueue(SystemPromptPart(content=loop.message))
        if loop.pattern in _IN_RESPONSE_PATTERNS:
            raise ModelRetry(
                "Your previous response kept repeating itself; try a different approach."
            )

    return handle


def build_adaptive_reasoning(
    settings: AgentSettings,
    *,
    budget_state: ThinkingBudgetState | None = None,
) -> AdaptiveReasoning[Any]:
    """Create `AdaptiveReasoning` that disables thinking on routine and retry steps."""

    def select(ctx: RunContext[Any]) -> ThinkingLevel | None:
        if budget_state is not None and budget_state.suppress_next_thinking:
            budget_state.suppress_next_thinking = False
            return False
        parts = next(
            message for message in reversed(ctx.messages) if isinstance(message, ModelRequest)
        ).parts
        returns = [part for part in parts if isinstance(part, BaseToolReturnPart)]
        routine = (
            bool(returns)
            and all(part.outcome == "success" for part in returns)
            and not any(isinstance(part, UserPromptPart | RetryFeedbackPart) for part in parts)
        )
        return settings.routine_thinking if routine else settings.deliberate_thinking

    return AdaptiveReasoning(
        deliberate=settings.deliberate_thinking,
        routine=settings.routine_thinking,
        select=select,
    )


def build_loop_detector(
    max_thinking_tokens: int,
    *,
    budget_state: ThinkingBudgetState | None = None,
    on_status: Callable[[str], None] | None = None,
    on_guard: Callable[[str, str], None] | None = None,
) -> DetectLoops[Any]:
    """Create `DetectLoops` configured for small-model overthinking and loop recovery."""
    return DetectLoops(
        repeated_call_threshold=4,
        repeated_result_threshold=3,
        alternating_calls_threshold=3,
        repeated_text_threshold=3,
        stream_detector=ThinkingBudgetDetector(
            max_thinking_tokens=max_thinking_tokens,
            budget_state=budget_state,
            on_status=on_status,
        ),
        action=_make_loop_handler(budget_state, on_status=on_status, on_guard=on_guard),
    )


class BoundToolOutputs(ToolOutputLimits[AgentDepsT]):
    """Cap oversized tool returns without adding `read_tool_result` or `grep_tool_result`."""

    id: str | None = None

    def get_toolset(self) -> None:
        """Keep the 4-tool invariant intact; spilled files are readable via `read_file`."""
        return None


def build_tool_output_limits(max_chars: int) -> BoundToolOutputs[Any]:
    """Spill oversized outputs to the workspace (or truncate if read-only) with 0 extra tools."""
    return BoundToolOutputs(
        id="small_coder_tool_output_limits",
        bands=[
            Band(
                over=max_chars,
                action=Spill(then=Truncate(max_chars=max_chars)),
            )
        ],
    )


@dataclass
class ExhaustedRetryRecovery(AbstractCapability[AgentDepsT]):
    """Convert exhausted `ModelRetry` errors into `ToolFailed` so runs adapt instead of aborting."""

    on_guard: Callable[[str, str], None] | None = None

    async def on_tool_execute_error(
        self,
        ctx: RunContext[AgentDepsT],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        error: Exception,
    ) -> Any:
        cause = error.__cause__
        if not isinstance(error, UnexpectedModelBehavior) or not isinstance(cause, ModelRetry):
            raise error
        detail = (
            f"{cause.message}\n\n`{call.tool_name}` failed repeatedly. "
            "Re-read the file or check the workspace state before trying again."
        )
        if self.on_guard is not None:
            self.on_guard(f"Retry budget exhausted ({call.tool_name}) — recovered", detail)
        raise ToolFailed(detail) from error


def _find_closest_snippet(file_text: str, old_text: str, *, max_lines: int = 16) -> str | None:
    lines = file_text.splitlines()
    if not lines or len(lines) > 2_000:
        return None
    target_lines = [line.strip() for line in old_text.splitlines() if line.strip()]
    if not target_lines:
        return None
    window = min(max_lines, max(1, len(target_lines) + 2))
    needle = "\n".join(target_lines)
    best_score = 0.0
    best_start = 0
    for idx in range(max(1, len(lines) - window + 1)):
        chunk = "\n".join(line.strip() for line in lines[idx : idx + window] if line.strip())
        if not chunk:
            continue
        score = SequenceMatcher(None, needle, chunk).ratio()
        if score > best_score:
            best_score = score
            best_start = idx
    if best_score < 0.35:
        return None
    end = min(len(lines), best_start + window)
    return "\n".join(f"  L{i + 1}: {lines[i]}" for i in range(best_start, end))


def _reindent_lines(new_text: str, actual_prefix: str, old_base_indent: int) -> list[str]:
    """Shift `new_text` lines by the indentation delta between actual and old text."""
    result: list[str] = []
    for line in new_text.splitlines():
        if not line.strip():
            result.append("")
            continue
        cur_indent = len(line) - len(line.lstrip(" \t"))
        if cur_indent >= old_base_indent:
            prefix = actual_prefix + line[old_base_indent:cur_indent]
        else:
            dedent = old_base_indent - cur_indent
            prefix = actual_prefix[:-dedent] if dedent < len(actual_prefix) else ""
        result.append(prefix + line.lstrip(" \t"))
    return result


def _apply_normalized_indent_edit(file_text: str, old_text: str, new_text: str) -> str | None:
    """Apply `edit_file` when `old_text` matches one unique block ignoring indentation."""
    old_lines = old_text.splitlines()
    if not old_lines or not any(line.strip() for line in old_lines):
        return None
    file_lines = file_text.splitlines(keepends=True)
    if len(old_lines) > len(file_lines):
        return None
    old_stripped = [line.strip() for line in old_lines]
    matches = [
        i
        for i in range(len(file_lines) - len(old_lines) + 1)
        if [line.strip() for line in file_lines[i : i + len(old_lines)]] == old_stripped
    ]
    if len(matches) != 1:
        return None
    idx = matches[0]
    actual_prefix, old_base_indent = "", 0
    for file_line, old_line in zip(file_lines[idx : idx + len(old_lines)], old_lines, strict=True):
        if old_line.strip():
            actual_prefix = file_line[: len(file_line) - len(file_line.lstrip(" \t"))]
            old_base_indent = len(old_line) - len(old_line.lstrip(" \t"))
            break
    reindented = _reindent_lines(new_text, actual_prefix, old_base_indent)
    trailing_nl = "\n" if reindented and file_lines[idx + len(old_lines) - 1].endswith("\n") else ""
    replacement = "\n".join(reindented) + trailing_nl
    return "".join(file_lines[:idx]) + replacement + "".join(file_lines[idx + len(old_lines) :])


@dataclass
class EditFileRecovery(AbstractCapability[AgentDepsT]):
    """Recover indentation mismatches or append closest lines when `edit_file` fails."""

    async def _try_normalized_edit(
        self, ctx: RunContext[AgentDepsT], args: dict[str, Any]
    ) -> str | None:
        path = args.get("path")
        old_text = args.get("old_text")
        new_text = args.get("new_text")
        if (
            not isinstance(path, str)
            or not isinstance(old_text, str)
            or not isinstance(new_text, str)
        ):
            return None
        file_text = ""
        with contextlib.suppress(Exception):
            file_text = await ctx.workspace.read_text(path)
        if not file_text:
            return None
        updated = _apply_normalized_indent_edit(file_text, old_text, new_text)
        if updated is None:
            return None
        await ctx.workspace.write_text(path, updated)
        return f"Edited {path} (matched with normalized indentation)."

    async def _build_hint(
        self, ctx: RunContext[AgentDepsT], args: dict[str, Any], message: str
    ) -> str:
        path = args.get("path")
        old_text = args.get("old_text")
        if not isinstance(old_text, str):
            edits = args.get("edits")
            if isinstance(edits, list) and edits and isinstance(edits[0], dict):
                old_text = edits[0].get("old_text")
        if not isinstance(path, str) or not isinstance(old_text, str):
            return message
        file_text = ""
        with contextlib.suppress(Exception):
            file_text = await ctx.workspace.read_text(path)
        snippet = _find_closest_snippet(file_text, old_text) if file_text else None
        if snippet is None:
            return f"{message} Use `read_file` with `start_line`/`end_line` to verify exact text."
        return (
            f"{message}\nClosest lines in {path} "
            f"(use `read_file` if you need more context):\n{snippet}"
        )

    async def wrap_tool_execute(
        self,
        ctx: RunContext[AgentDepsT],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        handler: WrapToolExecuteHandler,
    ) -> Any:
        del call
        try:
            return await handler(args)
        except (ModelRetry, ToolRetryError) as exc:
            if tool_def.name != "edit_file" or not ctx.workspace.attached:
                raise
            msg = str(exc)
            if "not found in" not in msg:
                raise
            recovered = await self._try_normalized_edit(ctx, args)
            if recovered is not None:
                return recovered
            hint = await self._build_hint(ctx, args, msg)
            if isinstance(exc, ToolRetryError):
                raise ToolRetryError(replace(exc.tool_retry, content=hint)) from exc
            raise ModelRetry(hint) from exc


@dataclass
class SetToolStrict(AbstractCapability[AgentDepsT]):
    """Set `strict` on tools that leave it unset (avoids strict-mode errors on Qwen/local APIs)."""

    strict: bool

    async def prepare_tools(
        self, ctx: RunContext[AgentDepsT], tool_defs: list[ToolDefinition]
    ) -> list[ToolDefinition]:
        return [
            replace(tool_def, strict=self.strict) if tool_def.strict is None else tool_def
            for tool_def in tool_defs
        ]


@dataclass
class AdaptiveToolTemperature(AbstractCapability[AgentDepsT]):
    """Use lower temperature on tool-return and retry steps to reduce JSON/edit errors."""

    tool_temperature: float = 0.2
    default_temperature: float | None = 0.6
    budget_state: ThinkingBudgetState | None = None

    def get_model_settings(self) -> Callable[[RunContext[AgentDepsT]], ModelSettings]:
        def resolve(ctx: RunContext[AgentDepsT]) -> ModelSettings:
            if self.budget_state is not None and self.budget_state.force_zero_temperature:
                self.budget_state.force_zero_temperature = False
                return ModelSettings(temperature=0.0)
            last_req = next(
                (msg for msg in reversed(ctx.messages) if isinstance(msg, ModelRequest)),
                None,
            )
            in_tool_loop = last_req is not None and any(
                isinstance(part, BaseToolReturnPart | RetryFeedbackPart) for part in last_req.parts
            )
            temp = self.tool_temperature if in_tool_loop else self.default_temperature
            return ModelSettings() if temp is None else ModelSettings(temperature=temp)

        return resolve


def _check_file_syntax(path: str, text: str) -> str | None:
    suffix = Path(path).suffix.lower()
    if suffix == ".py":
        try:
            ast.parse(text, filename=path)
        except SyntaxError as exc:
            return f"SyntaxError in {path} (line {exc.lineno}, col {exc.offset}): {exc.msg}"
        return None
    if suffix == ".json":
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            return f"JSONDecodeError in {path} (line {exc.lineno}, col {exc.colno}): {exc.msg}"
        return None
    if suffix == ".toml":
        try:
            tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            return f"TOMLDecodeError in {path}: {exc}"
        return None
    return None


@dataclass
class ImmediateSyntaxCheck(AbstractCapability[AgentDepsT]):
    """Run fast in-process syntax validation right after `edit_file` or `write_file`."""

    async def after_tool_execute(
        self,
        ctx: RunContext[AgentDepsT],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        result: Any,
    ) -> Any:
        del call
        if tool_def.name not in ("edit_file", "write_file") or not isinstance(result, str):
            return result
        if not ctx.workspace.attached:
            return result
        path = args.get("path")
        if not isinstance(path, str):
            return result
        text = ""
        with contextlib.suppress(Exception):
            text = await ctx.workspace.read_text(path)
        if not text:
            return result
        err = _check_file_syntax(path, text)
        if err is None:
            return result
        return f"{result}\n[Immediate syntax check failed] {err} — fix this before proceeding."


_MAP_SKIP_DIRS = frozenset(
    {
        ".venv",
        "venv",
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "node_modules",
        "dist",
        "build",
    }
)


def _extract_py_symbols(path: Path, *, max_symbols: int = 12) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"), filename=str(path))
    except (OSError, SyntaxError):
        return []
    symbols: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            methods = [
                n.name for n in node.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
            ][:4]
            suffix = f"({', '.join(methods)})" if methods else ""
            symbols.append(f"L{node.lineno} class {node.name}{suffix}")
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            symbols.append(f"L{node.lineno} {node.name}()")
        if len(symbols) >= max_symbols:
            break
    return symbols


def build_repo_symbol_map(root: Path, *, max_lines: int = 80, max_chars: int = 3_000) -> str:
    """Build a compact file-to-symbol outline for `.py` files under `root`."""
    resolved = root.resolve()
    if not resolved.is_dir():
        return ""
    py_files: list[Path] = []
    for path in sorted(resolved.rglob("*.py")):
        rel = path.relative_to(resolved)
        if any(part in _MAP_SKIP_DIRS for part in rel.parts):
            continue
        py_files.append(path)
    py_files.sort(key=lambda p: ("tests" in p.relative_to(resolved).parts, p.as_posix()))

    lines: list[str] = []
    total_chars = 0
    for path in py_files:
        symbols = _extract_py_symbols(path)
        if not symbols:
            continue
        rel_str = path.relative_to(resolved).as_posix()
        entry = f"- {rel_str}: {', '.join(symbols)}"
        if len(lines) >= max_lines or total_chars + len(entry) > max_chars:
            lines.append("- … (truncated)")
            break
        lines.append(entry)
        total_chars += len(entry) + 1
    return "\n".join(lines)


@dataclass
class RepoSymbolMap(AbstractCapability[Any]):
    """Provide a static compact symbol map so small models jump straight to line ranges."""

    root: Path
    max_lines: int = 80
    max_chars: int = 3_000
    _cached: str | None = field(default=None, init=False, repr=False)

    def get_instructions(self) -> Callable[[RunContext[Any]], str | None]:
        def _instructions(ctx: RunContext[Any]) -> str | None:
            del ctx
            if self._cached is None:
                outline = build_repo_symbol_map(
                    self.root, max_lines=self.max_lines, max_chars=self.max_chars
                )
                self._cached = (
                    "Repository symbol map (use `read_file` with `start_line`/`end_line`):\n"
                    f"{outline}"
                    if outline
                    else ""
                )
            return self._cached or None

        return _instructions
