"""Flicker-free terminal streaming display for thinking, text, and tool calls."""

from __future__ import annotations

from collections.abc import AsyncIterable
from dataclasses import dataclass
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
from rich.console import Console
from rich.live import Live
from rich.markup import escape
from rich.spinner import Spinner
from rich.text import Text


def format_tool_args(part: ToolCallPart) -> str:
    """Format tool call arguments as a single bounded line."""
    raw = part.args if isinstance(part.args, str) else part.args_as_json_str()
    compact = " ".join(raw.split())
    return compact if len(compact) <= 90 else f"{compact[:87]}..."


def format_usage_summary(usage: RunUsage, elapsed_s: float) -> str:
    """Render a compact single-line token, request, and timing summary."""
    parts = [f"{usage.input_tokens} in", f"{usage.output_tokens} out"]
    if usage.output_reasoning_tokens:
        parts.append(f"{usage.output_reasoning_tokens} reasoning")
    if usage.tool_calls:
        parts.append(f"{usage.tool_calls} tools")
    parts.append(f"{usage.requests} req")
    if elapsed_s > 0:
        speed = f" ({usage.output_tokens / elapsed_s:.1f} tok/s)" if usage.output_tokens else ""
        parts.append(f"{elapsed_s:.1f}s{speed}")
    return " · ".join(parts)


@dataclass
class StreamDisplay:
    """Flicker-free stream display using a 1-line transient spinner for thinking
    and direct forward streaming for response text.
    """

    console: Console
    _thinking_chars: int = 0
    _thinking_tail: str = ""
    _thinking_live: Live | None = None
    _announced_plain_thinking: bool = False
    _saw_text: bool = False
    _ended_with_newline: bool = True

    def on_thinking(self, delta: str) -> None:
        self._thinking_chars += len(delta)
        if not self.console.is_terminal:
            if not self._announced_plain_thinking:
                self._announced_plain_thinking = True
                self.console.print("[dim]...thinking[/dim]")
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
            self.console.print(f"[dim]• Thought ({self._thinking_chars} chars)[/dim]")
        self._thinking_chars = 0
        self._thinking_tail = ""
        self._announced_plain_thinking = False

    def _ensure_newline(self) -> None:
        if self._saw_text and not self._ended_with_newline:
            self.console.print()
            self._ended_with_newline = True
        self._saw_text = False

    def on_text(self, delta: str) -> None:
        self._stop_thinking(announce=True)
        self._saw_text = True
        self._ended_with_newline = delta.endswith("\n")
        self.console.file.write(delta)
        self.console.file.flush()

    def on_rejected(self) -> None:
        self._stop_thinking(announce=False)
        self._ensure_newline()
        self.console.print("[yellow]↻ Guard triggered — retrying...[/yellow]")

    def on_tool_call(self, part: ToolCallPart) -> None:
        self._stop_thinking(announce=True)
        self._ensure_newline()
        args_text = escape(format_tool_args(part))
        if self.console.is_terminal:
            self.console.print(
                f"[bold yellow]▶ {part.tool_name}[/bold yellow] [dim]{args_text}[/dim]"
            )
        else:
            self.console.print(f"[yellow]> {part.tool_name}[/yellow] [dim]{args_text}[/dim]")

    def on_tool_result(self, part: ToolReturnPart) -> None:
        self._stop_thinking(announce=True)
        self._ensure_newline()
        if self.console.is_terminal:
            if part.outcome == "success":
                self.console.print(f"  [green]✓[/green] [dim]{part.tool_name}[/dim]")
            else:
                self.console.print(f"  [red]✗[/red] [dim]{part.tool_name} ({part.outcome})[/dim]")
        else:
            ok = part.outcome == "success"
            marker = "[green]ok[/green]" if ok else f"[red]{part.outcome}[/red]"
            self.console.print(f"  {marker} [dim]{part.tool_name}[/dim]")

    def finish(self) -> None:
        self._stop_thinking(announce=True)
        self._ensure_newline()


def make_event_stream_handler(console: Console) -> Any:
    """Build a flicker-free `event_stream_handler` for `Agent.run()`."""

    async def handle_events(ctx: RunContext[Any], events: AsyncIterable[AgentStreamEvent]) -> None:
        _ = ctx
        display = StreamDisplay(console)
        try:
            async for event in events:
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
                elif isinstance(event, FunctionToolResultEvent):
                    display.on_tool_result(event.part)
        finally:
            display.finish()

    return handle_events
