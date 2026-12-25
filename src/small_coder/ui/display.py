"""Flicker-free terminal streaming display, unified diffs, and transcript history."""

from __future__ import annotations

import re
from collections.abc import AsyncIterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic_ai import AgentStreamEvent, RunContext
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelResponseRejectedEvent,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.usage import RunUsage
from pydantic_ai_harness.file_system import (
    FileChangeRequestedEvent,
    FileEditedEvent,
    FileWrittenEvent,
)
from pydantic_ai_harness.shell import CommandFinishedEvent, CommandOutputEvent
from rich.console import Console, Group
from rich.live import Live
from rich.markup import escape
from rich.panel import Panel
from rich.spinner import Spinner
from rich.text import Text

from small_coder.core.permissions import ApprovalPromptInfo
from small_coder.ui.markdown import parse_inline_markdown

_MAX_HISTORY_RECORDS = 30
_EXIT_CODE_RE = re.compile(r"\[exit code:\s*(-?\d+)\]\s*$")


@dataclass(frozen=True, slots=True)
class ToolOutputRecord:
    """Captured output from one tool or command execution for expansion via Ctrl+O / /expand."""

    tool_name: str
    title: str
    content: str
    exit_code: int | None = None
    line_count: int = 0


@dataclass(frozen=True, slots=True)
class DiffRecord:
    """Captured unified diff from a file write or edit."""

    path: str
    diff: str
    truncated: bool = False


@dataclass
class TurnTranscriptState:
    """Rolling session transcript of tool outputs and diffs for `/expand`, `/diffs`, and Ctrl+O."""

    tool_outputs: list[ToolOutputRecord] = field(default_factory=list)
    diffs: list[DiffRecord] = field(default_factory=list)
    last_thinking: str = ""
    active_tool: str | None = None

    def record_diff(self, path: str, diff: str, *, truncated: bool = False) -> None:
        if not diff.strip():
            return
        self.diffs.append(DiffRecord(path=path, diff=diff, truncated=truncated))
        if len(self.diffs) > _MAX_HISTORY_RECORDS:
            del self.diffs[:-_MAX_HISTORY_RECORDS]

    def record_tool_output(
        self,
        tool_name: str,
        title: str,
        content: str,
        *,
        exit_code: int | None = None,
    ) -> ToolOutputRecord:
        lines = len(content.splitlines()) if content else 0
        record = ToolOutputRecord(
            tool_name=tool_name,
            title=title,
            content=content,
            exit_code=exit_code,
            line_count=lines,
        )
        self.tool_outputs.append(record)
        if len(self.tool_outputs) > _MAX_HISTORY_RECORDS:
            del self.tool_outputs[:-_MAX_HISTORY_RECORDS]
        return record

    def latest_output(self) -> ToolOutputRecord | None:
        return self.tool_outputs[-1] if self.tool_outputs else None

    def clear(self) -> None:
        self.tool_outputs.clear()
        self.diffs.clear()
        self.last_thinking = ""
        self.active_tool = None


@dataclass
class DisplayController:
    """Coordinate pausing transient stream spinners before interactive prompts."""

    current: StreamDisplay | None = None

    def pause_for_prompt(self) -> None:
        if self.current is not None:
            self.current.pause_for_prompt()


def format_tool_args(part: ToolCallPart) -> str:
    """Format tool call arguments as a single bounded summary."""
    try:
        args = part.args_as_dict()
    except (ValueError, TypeError):
        args = {}

    if part.tool_name == "read_file" and isinstance(path := args.get("path"), str):
        offset = args.get("offset")
        limit = args.get("limit")
        if isinstance(offset, int) and isinstance(limit, int):
            return f"{path} ({offset}..{offset + limit - 1})"
        if isinstance(offset, int):
            return f"{path} ({offset}..)"
        return path

    if part.tool_name in ("edit_file", "write_file") and isinstance(path := args.get("path"), str):
        return path

    if part.tool_name == "run_command" and isinstance(cmd := args.get("command"), str):
        compact_cmd = " ".join(cmd.split())
        return compact_cmd if len(compact_cmd) <= 84 else f"{compact_cmd[:81]}..."

    raw = part.args if isinstance(part.args, str) else part.args_as_json_str()
    compact = " ".join(raw.split())
    return compact if len(compact) <= 90 else f"{compact[:87]}..."


def format_token_count(tokens: int) -> str:
    """Format a token count concisely, using `k` units for 1,000+ tokens."""
    if tokens < 1_000:
        return str(tokens)
    if tokens < 100_000:
        return f"{tokens / 1_000:.1f}".removesuffix(".0") + "k"
    return f"{round(tokens / 1_000)}k"


def format_usage_summary(usage: RunUsage, elapsed_s: float) -> str:
    """Render a compact single-line token, request, and timing summary."""
    uncached_in = max(0, usage.input_tokens - usage.cache_read_tokens)
    parts = [
        f"{format_token_count(uncached_in)} in",
        f"{format_token_count(usage.output_tokens)} out",
    ]
    if usage.cache_read_tokens:
        parts.append(f"{format_token_count(usage.cache_read_tokens)} cached")
    if usage.output_reasoning_tokens:
        parts.append(f"{format_token_count(usage.output_reasoning_tokens)} reasoning")
    if usage.tool_calls:
        parts.append(f"{usage.tool_calls} tools")
    parts.append(f"{usage.requests} req")
    if elapsed_s > 0:
        speed = f" ({usage.output_tokens / elapsed_s:.1f} tok/s)" if usage.output_tokens else ""
        parts.append(f"{elapsed_s:.1f}s{speed}")
    return " · ".join(parts)


def _diff_renderables(diff_text: str, *, max_lines: int = 40) -> list[Text]:
    lines = diff_text.splitlines()
    shown = lines[:max_lines]
    items: list[Text] = []
    for line in shown:
        if line.startswith(("+++ ", "--- ")):
            style = "bold"
        elif line.startswith("@@ "):
            style = "cyan"
        elif line.startswith("+"):
            style = "green"
        elif line.startswith("-"):
            style = "red"
        else:
            style = "dim"
        items.append(Text(line, style=style, overflow="fold"))
    if len(lines) > max_lines:
        items.append(Text(f"... (+{len(lines) - max_lines} more lines)", style="dim italic"))
    return items


def render_unified_diff(diff_text: str, console: Console, *, max_lines: int = 40) -> None:
    """Render a syntax-colored unified diff bounded to `max_lines`."""
    if not diff_text.strip():
        return
    for line in _diff_renderables(diff_text, max_lines=max_lines):
        console.print(line, highlight=False)


def render_approval_card(request: ApprovalPromptInfo, console: Console) -> None:
    """Render a clean Rich approval panel with diff preview when available."""
    items: list[Any] = [Text(request.reason, style="bold")]
    items.append(Text(request.subject, style="cyan", overflow="fold"))
    if request.person_only:
        items.append(
            Text(
                "PERSON ONLY: protected path/rule — session grants are disabled.",
                style="bold red",
            )
        )
    if request.diff_preview:
        items.append(Text(""))
        items.extend(_diff_renderables(request.diff_preview, max_lines=30))

    badge = "PERSON ONLY" if request.person_only else request.action
    border = "red" if request.person_only else "yellow"
    console.print()
    console.print(
        Panel(
            Group(*items),
            title=f"Permission Required · {request.call.tool_name} ({badge})",
            border_style=border,
        )
    )


def render_expanded_output(record: ToolOutputRecord, console: Console) -> None:
    """Render the full captured tool/command output inside a Rich panel."""
    subtitle = f"exit {record.exit_code}" if record.exit_code is not None else None
    header = record.title if not subtitle else f"{record.title} ({subtitle})"
    content = record.content.rstrip("\n") or "(empty output)"
    console.print(
        Panel(
            Text(content, overflow="fold"),
            title=escape(header),
            border_style="cyan",
        )
    )


def render_diffs_summary(diffs: Sequence[DiffRecord], console: Console) -> None:
    """Render all recorded diffs from the current session."""
    if not diffs:
        console.print("[dim]No file diffs recorded in this session yet.[/dim]", highlight=False)
        return
    for record in diffs:
        console.print(f"\n[bold cyan]{escape(record.path)}[/bold cyan]", highlight=False)
        render_unified_diff(record.diff, console, max_lines=60)


def _extract_exit_code(tool_name: str, outcome: str, content: str) -> int | None:
    if tool_name != "run_command":
        return None
    if (match := _EXIT_CODE_RE.search(content)) is not None:
        return int(match.group(1))
    return 0 if outcome == "success" else 1


@dataclass
class StreamDisplay:
    """Flicker-free stream display using a 1-line transient spinner for thinking
    and direct forward streaming for response text.
    """

    console: Console
    transcript: TurnTranscriptState | None = None
    _thinking_chars: int = 0
    _thinking_tail: str = ""
    _thinking_live: Live | None = None
    _announced_plain_thinking: bool = False
    _saw_text: bool = False
    _ended_with_newline: bool = True
    _call_titles: dict[str, str] = field(default_factory=dict)
    _pending_write_diffs: dict[str, tuple[str, str, bool]] = field(default_factory=dict)
    _command_buffers: dict[str, list[str]] = field(default_factory=dict)
    _reported_commands: set[str] = field(default_factory=set)

    def on_thinking(self, delta: str) -> None:
        self._thinking_chars += len(delta)
        if self.transcript is not None:
            self.transcript.last_thinking = (self.transcript.last_thinking + delta)[-400:]
        if not self.console.is_terminal:
            if not self._announced_plain_thinking:
                self._announced_plain_thinking = True
                self.console.print("[dim]...thinking[/dim]", highlight=False)
            return

        self._thinking_tail = (self._thinking_tail + delta)[-80:]
        max_snippet = max(12, self.console.width - 36)
        snippet = " ".join(self._thinking_tail.split())
        if len(snippet) > max_snippet:
            snippet = f"...{snippet[-(max_snippet - 3) :]}"

        label = Text(f" Thinking ({self._thinking_chars} chars)", style="dim")
        if snippet:
            label.append(f"  {snippet}", style="dim italic")
        renderable = Spinner("dots", text=label, style="cyan")
        if self._thinking_live is None:
            self._thinking_live = Live(
                renderable,
                console=self.console,
                transient=True,
                refresh_per_second=8,
            )
            self._thinking_live.start()
        else:
            self._thinking_live.update(renderable)

    def _stop_thinking(self, *, announce: bool = True) -> None:
        if self._thinking_live is not None:
            self._thinking_live.stop()
            self._thinking_live = None
        if announce and self.console.is_terminal and self._thinking_chars > 0:
            self.console.print(
                f"[dim]• Thought ({self._thinking_chars} chars)[/dim]", highlight=False
            )
        self._thinking_chars = 0
        self._thinking_tail = ""
        self._announced_plain_thinking = False

    def _ensure_newline(self) -> None:
        if self._saw_text and not self._ended_with_newline:
            self.console.print()
            self._ended_with_newline = True
        self._saw_text = False

    def pause_for_prompt(self) -> None:
        """Stop transient thinking spinners cleanly before printing an interactive prompt."""
        self._stop_thinking(announce=True)
        self._ensure_newline()

    def on_text(self, delta: str) -> None:
        self._stop_thinking(announce=True)
        self._saw_text = True
        self._ended_with_newline = delta.endswith("\n")
        self._render_text_with_markdown(delta)

    def _render_text_with_markdown(self, text: str) -> None:
        """Render text with markdown formatting using Rich."""
        spans = parse_inline_markdown(text)

        for span in spans:
            if span.kind == "text":
                self.console.file.write(span.text)
            elif span.kind == "code":
                self.console.file.write(f"\x1b[1m{span.text}\x1b[0m")
            elif span.kind == "bold":
                self.console.file.write(f"\x1b[1m{span.text}\x1b[0m")
            elif span.kind == "strike":
                self.console.file.write(f"\x1b[9m{span.text}\x1b[0m")
            elif span.kind == "link":
                if span.link_url:
                    self.console.file.write(f"\x1b]8;;{span.link_url}\x07{span.text}\x1b]8;;\x07")
                else:
                    self.console.file.write(span.text)
            elif span.kind == "em":
                self.console.file.write(f"\x1b[3m{span.text}\x1b[0m")

        self.console.file.flush()

    def on_rejected(self) -> None:
        self._stop_thinking(announce=False)
        self._ensure_newline()
        self.console.print("[yellow]↻ Guard triggered — retrying...[/yellow]", highlight=False)

    def on_tool_call(self, part: ToolCallPart) -> None:
        self._stop_thinking(announce=True)
        self._ensure_newline()
        summary = format_tool_args(part)
        title = f"{part.tool_name} {summary}".strip()
        self._call_titles[part.tool_call_id] = title
        if self.transcript is not None:
            self.transcript.active_tool = title
        args_text = escape(summary)
        if self.console.is_terminal:
            self.console.print(
                f"[bold yellow]▶ {part.tool_name}[/bold yellow] [dim]{args_text}[/dim]",
                highlight=False,
            )
        else:
            self.console.print(
                f"[yellow]> {part.tool_name}[/yellow] [dim]{args_text}[/dim]", highlight=False
            )

    def on_file_change_requested(self, event: FileChangeRequestedEvent) -> None:
        if event.operation == "write" and event.diff and event.tool_call_id:
            self._pending_write_diffs[event.tool_call_id] = (
                event.path,
                event.diff,
                event.truncated,
            )

    def on_file_edited(self, event: FileEditedEvent) -> None:
        self._stop_thinking(announce=True)
        self._ensure_newline()
        if event.tool_call_id:
            self._pending_write_diffs.pop(event.tool_call_id, None)
        if self.transcript is not None:
            self.transcript.record_diff(event.path, event.diff, truncated=event.truncated)
        render_unified_diff(event.diff, self.console)

    def on_file_written(self, event: FileWrittenEvent) -> None:
        if isinstance(event, FileEditedEvent):
            self.on_file_edited(event)
            return
        if not event.tool_call_id:
            return
        pending = self._pending_write_diffs.pop(event.tool_call_id, None)
        if pending is None:
            return
        path, diff, truncated = pending
        self._stop_thinking(announce=True)
        self._ensure_newline()
        if self.transcript is not None:
            self.transcript.record_diff(path, diff, truncated=truncated)
        render_unified_diff(diff, self.console)

    def on_command_output(self, event: CommandOutputEvent) -> None:
        if event.tool_call_id and event.text:
            self._command_buffers.setdefault(event.tool_call_id, []).append(event.text)

    def on_command_finished(self, event: CommandFinishedEvent) -> None:
        self._stop_thinking(announce=True)
        self._ensure_newline()
        call_id = event.tool_call_id or ""
        chunks = self._command_buffers.pop(call_id, [])
        content = "".join(chunks)
        title = self._call_titles.get(call_id, "shell")
        if self.transcript is not None and content:
            self.transcript.record_tool_output(
                event.tool_name or "shell",
                title,
                content,
                exit_code=event.exit_code,
            )
            self._reported_commands.add(call_id)
        ok = event.exit_code in (None, 0)
        if ok:
            mark = "[green]✓[/green]" if self.console.is_terminal else "[green]ok[/green]"
            self.console.print(f"  {mark}", highlight=False)
            return
        mark = "[red]✗[/red]" if self.console.is_terminal else "[red]error[/red]"
        code_label = "?" if event.exit_code is None else str(event.exit_code)
        self.console.print(f"  {mark} [red]exit {code_label}[/red]", highlight=False)
        self._print_error_tail(content)

    def _print_error_tail(self, text: str, max_lines: int = 4) -> None:
        tail = [line for line in text.rstrip("\n").splitlines() if line.strip()][-max_lines:]
        for line in tail:
            self.console.print(f"    [dim]│[/dim] {escape(line)}", highlight=False)

    def on_tool_result(self, part: ToolReturnPart) -> None:
        self._stop_thinking(announce=True)
        self._ensure_newline()
        if self.transcript is not None:
            self.transcript.active_tool = None

        text = part.model_response_str(wrap_if_error=False)
        exit_code = _extract_exit_code(part.tool_name, part.outcome, text)
        title = self._call_titles.get(part.tool_call_id, part.tool_name)
        already_reported = part.tool_call_id in self._reported_commands

        if self.transcript is not None and text and not already_reported:
            self.transcript.record_tool_output(
                part.tool_name,
                title,
                text,
                exit_code=exit_code,
            )

        if already_reported:
            return

        self._print_tool_result_line(part, text=text, exit_code=exit_code)

    def _print_tool_result_line(
        self, part: ToolReturnPart, *, text: str, exit_code: int | None
    ) -> None:
        if part.outcome != "success":
            mark = "[red]✗[/red]" if self.console.is_terminal else f"[red]{part.outcome}[/red]"
            self.console.print(
                f"  {mark} [red]{part.tool_name} ({part.outcome})[/red]", highlight=False
            )
            self._print_error_tail(text)
            return

        if exit_code is not None and exit_code != 0:
            mark = "[red]✗[/red]" if self.console.is_terminal else "[red]error[/red]"
            self.console.print(f"  {mark} [red]exit {exit_code}[/red]", highlight=False)
            self._print_error_tail(text)
            return

        mark = "[green]✓[/green]" if self.console.is_terminal else "[green]ok[/green]"
        self.console.print(f"  {mark}", highlight=False)

    def finish(self) -> None:
        self._stop_thinking(announce=True)
        self._ensure_newline()


def _dispatch_stream_event(display: StreamDisplay, event: AgentStreamEvent) -> None:
    if isinstance(event, PartStartEvent):
        if isinstance(event.part, ThinkingPart):
            display.on_thinking(event.part.content)
        elif isinstance(event.part, TextPart) and event.part.content:
            display.on_text(event.part.content)
    elif isinstance(event, PartDeltaEvent):
        if isinstance(event.delta, ThinkingPartDelta):
            display.on_thinking(event.delta.content_delta or "")
        elif isinstance(event.delta, TextPartDelta) and event.delta.content_delta:
            display.on_text(event.delta.content_delta)
    elif isinstance(event, ModelResponseRejectedEvent):
        display.on_rejected()
    elif isinstance(event, FunctionToolCallEvent):
        display.on_tool_call(event.part)
    elif isinstance(event, FileChangeRequestedEvent):
        display.on_file_change_requested(event)
    elif isinstance(event, FileEditedEvent):
        display.on_file_edited(event)
    elif isinstance(event, FileWrittenEvent):
        display.on_file_written(event)
    elif isinstance(event, CommandOutputEvent):
        display.on_command_output(event)
    elif isinstance(event, CommandFinishedEvent):
        display.on_command_finished(event)
    elif isinstance(event, FunctionToolResultEvent):
        display.on_tool_result(event.part)


def make_event_stream_handler(
    console: Console,
    *,
    transcript: TurnTranscriptState | None = None,
    controller: DisplayController | None = None,
) -> Any:
    """Build a flicker-free `event_stream_handler` for `Agent.run()`."""

    async def handle_events(ctx: RunContext[Any], events: AsyncIterable[AgentStreamEvent]) -> None:
        _ = ctx
        display = StreamDisplay(console, transcript=transcript)
        if controller is not None:
            controller.current = display
        try:
            async for event in events:
                _dispatch_stream_event(display, event)
        finally:
            display.finish()
            if controller is not None and controller.current is display:
                controller.current = None

    return handle_events
