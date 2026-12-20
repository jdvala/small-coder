"""Safeguards and compact prompt guidance tuned for 20B-30B models."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import ModelRetry, ToolFailed, UnexpectedModelBehavior
from pydantic_ai.messages import SystemPromptPart, ToolCallPart
from pydantic_ai.tools import AgentDepsT, ToolDefinition
from pydantic_ai_harness.detect_loops import (
    DetectedLoop,
    DetectLoops,
    Repetition,
    RepetitionDetector,
    StreamSample,
)
from pydantic_ai_harness.tool_output_limits import Band, Spill, ToolOutputLimits, Truncate

SMALL_MODEL_INSTRUCTIONS = """You are a focused, pragmatic coding agent with 4 tools: \
`read_file`, `write_file`, `edit_file`, and `run_command`.

Rules:
- Read relevant files with `read_file` before editing; do not guess file contents or symbols.
- Keep reasoning short and concrete. Once you know the next step, call a tool immediately.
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


@dataclass(kw_only=True)
class ThinkingBudgetDetector(RepetitionDetector[AgentDepsT]):
    """Detect both verbatim repetition and runaway non-repeating thinking."""

    max_thinking_chars: int = 6_000

    async def detect(self, ctx: RunContext[AgentDepsT], sample: StreamSample) -> Repetition | None:
        repeated = await super().detect(ctx, sample)
        if repeated is not None:
            return repeated
        if sample.channel == "thinking" and sample.total_chars > self.max_thinking_chars:
            snippet = sample.text[-80:].strip() or "thinking budget exceeded"
            return Repetition(text=snippet, count=1)
        return None


def _handle_small_model_loop(ctx: RunContext[Any], loop: DetectedLoop) -> None:
    """Interrupt overthinking and repeated-action loops with clear course correction."""
    if loop.pattern == "repeated_thinking" and loop.count == 1:
        ctx.enqueue(
            SystemPromptPart(
                content=(
                    "You spent too long thinking without acting. Stop deliberating and "
                    "immediately call a tool or give a concise final answer."
                )
            )
        )
        raise ModelRetry("Thinking budget exceeded; take concrete action now.")

    ctx.enqueue(SystemPromptPart(content=loop.message))
    if loop.pattern in _IN_RESPONSE_PATTERNS:
        raise ModelRetry("Your previous response kept repeating itself; try a different approach.")


def build_loop_detector(max_thinking_chars: int) -> DetectLoops[Any]:
    """Create `DetectLoops` configured for small-model overthinking and loop recovery."""
    return DetectLoops(
        repeated_call_threshold=4,
        repeated_result_threshold=3,
        alternating_calls_threshold=3,
        repeated_text_threshold=3,
        stream_detector=ThinkingBudgetDetector(max_thinking_chars=max_thinking_chars),
        action=_handle_small_model_loop,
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
        raise ToolFailed(
            f"{cause.message}\n\n`{call.tool_name}` failed repeatedly. "
            "Re-read the file or check the workspace state before trying again."
        ) from error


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
