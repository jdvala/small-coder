"""Safeguards and compact prompt guidance tuned for 20B-30B models."""

from __future__ import annotations

import ast
import contextlib
import json
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability, WrapToolExecuteHandler
from pydantic_ai.exceptions import ModelRetry, ToolFailed, ToolRetryError, UnexpectedModelBehavior
from pydantic_ai.messages import (
    BaseToolReturnPart,
    ModelRequest,
    RetryFeedbackPart,
    SystemPromptPart,
    ToolCallPart,
    UserPromptPart,
)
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
    """Tracks post-cutoff thinking suppression and concluding digest across retries."""

    suppress_next_thinking: bool = False
    last_cutoff_digest: str | None = None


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

    async def detect(self, ctx: RunContext[AgentDepsT], sample: StreamSample) -> Repetition | None:
        repeated = await super().detect(ctx, sample)
        if repeated is not None:
            if self.budget_state is not None:
                self.budget_state.last_cutoff_digest = None
            return repeated
        max_chars = self.max_thinking_tokens * _CHARS_PER_TOKEN
        if sample.channel == "thinking" and sample.total_chars > max_chars:
            if self.budget_state is not None:
                self.budget_state.last_cutoff_digest = _extract_thinking_digest(sample.text)
            snippet = sample.text[-80:].strip() or "thinking budget exceeded"
            return Repetition(text=snippet, count=1)
        if sample.channel == "text" and _unclosed_think_chars(sample.text) > max_chars:
            if self.budget_state is not None:
                start = sample.text.rfind("<think>")
                raw_think = sample.text[start + len("<think>") :] if start >= 0 else sample.text
                self.budget_state.last_cutoff_digest = _extract_thinking_digest(raw_think)
            snippet = sample.text[-80:].strip() or "thinking budget exceeded"
            return Repetition(text=snippet, count=1)
        return None


def _make_loop_handler(budget_state: ThinkingBudgetState | None):
    def handle(ctx: RunContext[Any], loop: DetectedLoop) -> None:
        """Interrupt overthinking and repeated-action loops with clear course correction."""
        if loop.pattern == "repeated_thinking" and loop.count == 1:
            digest: str | None = None
            if budget_state is not None:
                budget_state.suppress_next_thinking = True
                digest = budget_state.last_cutoff_digest
                budget_state.last_cutoff_digest = None
            if digest:
                prompt = (
                    "Your previous thinking hit the budget limit. Concluding notes before cutoff:\n"
                    f"{digest}\n\n"
                    "Stop deliberating and immediately call a tool or give a concise final answer."
                )
            else:
                prompt = (
                    "You spent too long thinking without acting. Stop deliberating and "
                    "immediately call a tool or give a concise final answer."
                )
            ctx.enqueue(SystemPromptPart(content=prompt))
            raise ModelRetry("Thinking budget exceeded; take concrete action now.")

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
        ),
        action=_make_loop_handler(budget_state),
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

    def get_model_settings(self) -> Callable[[RunContext[AgentDepsT]], ModelSettings]:
        def resolve(ctx: RunContext[AgentDepsT]) -> ModelSettings:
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
