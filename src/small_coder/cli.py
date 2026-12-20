"""Interactive and single-shot terminal CLI for small-coder."""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import AsyncIterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
from prompt_toolkit import PromptSession
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from pydantic_ai import Agent, AgentStreamEvent, RunContext
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelMessage,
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
from pydantic_ai.usage import RunUsage, UsageLimits
from pydantic_ai_harness.permissions import RememberedApproval
from rich import box
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.spinner import Spinner
from rich.text import Text

from small_coder.agent import CORE_TOOL_NAMES, build_agent, build_usage_limits
from small_coder.permissions import Approver, make_terminal_approver
from small_coder.plugins import PluginError
from small_coder.settings import AppSettings, load_settings

HELP_TEXT = """Commands:
  /tools                       Show active core tools
  /settings                    Show current configuration summary
  /permissions <mode>          Switch permission mode (full | auto | read-only)
  /clear                       Reset conversation history
  /help                        Show this help
  /exit                        Exit small-coder"""

SLASH_COMMANDS = ["/help", "/tools", "/settings", "/permissions", "/clear", "/exit"]


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="small-coder",
        description="Minimal 4-tool coding harness tuned for 20B-30B models.",
    )
    parser.add_argument(
        "prompt",
        nargs="*",
        help="Optional single-shot prompt. Omit to start an interactive session.",
    )
    parser.add_argument("--model", help="Override model (e.g. ollama:qwen4, openrouter:...).")
    parser.add_argument("--base-url", help="Override OpenAI-compatible/Ollama base URL.")
    parser.add_argument(
        "--sandbox",
        help="Workspace backend (local, apple-container, docker, boxlite, smol, or module:Class).",
    )
    parser.add_argument(
        "--mode",
        choices=("full", "auto", "read-only"),
        help="Permission mode.",
    )
    parser.add_argument("--working-dir", type=Path, help="Project working directory.")
    parser.add_argument("--config", type=Path, help="Path to a TOML settings file.")
    parser.add_argument(
        "--allow-extra-tools",
        action="store_true",
        help="Allow plugin capabilities that add tools beyond the 4-tool core.",
    )
    parser.add_argument(
        "--no-thinking",
        action="store_true",
        help="Disable thinking and adaptive reasoning for fastest responses.",
    )
    return parser


def apply_cli_overrides(settings: AppSettings, args: argparse.Namespace) -> AppSettings:
    """Return a copy of `settings` updated with any explicit CLI flags."""
    agent_updates: dict[str, Any] = {}
    sandbox_updates: dict[str, Any] = {}
    perm_updates: dict[str, Any] = {}
    plugin_updates: dict[str, Any] = {}

    if args.model:
        agent_updates["model"] = args.model
    if args.base_url:
        agent_updates["base_url"] = args.base_url
    if args.no_thinking:
        agent_updates["adaptive_reasoning"] = False
        agent_updates["thinking"] = False
    if args.sandbox:
        sandbox_updates["backend"] = args.sandbox
    if args.working_dir is not None:
        sandbox_updates["working_dir"] = args.working_dir
    if args.mode:
        perm_updates["mode"] = args.mode
    if args.allow_extra_tools:
        plugin_updates["allow_extra_tools"] = True

    return settings.model_copy(
        update={
            "agent": settings.agent.model_copy(update=agent_updates),
            "sandbox": settings.sandbox.model_copy(update=sandbox_updates),
            "permissions": settings.permissions.model_copy(update=perm_updates),
            "plugins": settings.plugins.model_copy(update=plugin_updates),
        }
    )


def _format_tool_args(part: ToolCallPart) -> str:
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
class _RichStreamDisplay:
    """Manages Rich Live thinking spinner and Markdown response blocks per graph node."""

    console: Console
    _thinking_chars: int = 0
    _thinking_tail: str = ""
    _thinking_live: Live | None = None
    _text_parts: list[str] = field(default_factory=list)
    _text_live: Live | None = None

    def on_thinking(self, delta: str) -> None:
        self._thinking_chars += len(delta)
        self._thinking_tail = (self._thinking_tail + delta)[-80:]
        snippet = " ".join(self._thinking_tail.split())
        if len(snippet) > 48:
            snippet = f"...{snippet[-45:]}"
        label = Text(f" Thinking ({self._thinking_chars} chars)", style="dim")
        if snippet:
            label.append(f"  {snippet}", style="dim italic")
        renderable = Spinner("dots", text=label, style="cyan")
        if self._thinking_live is None:
            self._thinking_live = Live(
                renderable,
                console=self.console,
                transient=True,
                refresh_per_second=10,
            )
            self._thinking_live.start()
        else:
            self._thinking_live.update(renderable)

    def _stop_thinking(self, *, announce: bool = True) -> None:
        if self._thinking_live is not None:
            self._thinking_live.stop()
            self._thinking_live = None
        if announce and self._thinking_chars > 0:
            self.console.print(f"[dim]• Thought ({self._thinking_chars} chars)[/dim]")
        self._thinking_chars = 0
        self._thinking_tail = ""

    def on_text(self, delta: str) -> None:
        self._stop_thinking(announce=True)
        self._text_parts.append(delta)
        rendered = Markdown("".join(self._text_parts))
        if self._text_live is None:
            self._text_live = Live(
                rendered,
                console=self.console,
                transient=False,
                refresh_per_second=12,
                vertical_overflow="visible",
            )
            self._text_live.start()
        else:
            self._text_live.update(rendered)

    def _stop_text(self) -> None:
        if self._text_live is not None:
            self._text_live.update(Markdown("".join(self._text_parts)), refresh=True)
            self._text_live.stop()
            self._text_live = None
        self._text_parts.clear()

    def on_rejected(self) -> None:
        self._stop_thinking(announce=False)
        if self._text_live is not None:
            self._text_live.update(Text(""))
            self._text_live.stop()
            self._text_live = None
        self._text_parts.clear()
        self.console.print("[yellow]↻ Guard triggered — retrying...[/yellow]")

    def on_tool_call(self, part: ToolCallPart) -> None:
        self._stop_thinking(announce=True)
        self._stop_text()
        args_text = escape(_format_tool_args(part))
        self.console.print(f"[bold yellow]▶ {part.tool_name}[/bold yellow] [dim]{args_text}[/dim]")

    def on_tool_result(self, part: ToolReturnPart) -> None:
        self._stop_thinking(announce=True)
        self._stop_text()
        if part.outcome == "success":
            self.console.print(f"  [green]✓[/green] [dim]{part.tool_name}[/dim]")
        else:
            self.console.print(f"  [red]✗[/red] [dim]{part.tool_name} ({part.outcome})[/dim]")

    def finish(self) -> None:
        self._stop_thinking(announce=True)
        self._stop_text()


@dataclass
class _PlainStreamDisplay:
    """Deterministic non-TTY fallback display for pipes and tests."""

    console: Console
    _saw_thinking: bool = False
    _saw_text: bool = False

    def on_thinking(self, delta: str) -> None:
        _ = delta
        if not self._saw_thinking:
            self._saw_thinking = True
            self.console.print("[dim]...thinking[/dim]")

    def on_text(self, delta: str) -> None:
        self._saw_text = True
        self.console.file.write(delta)
        self.console.file.flush()

    def on_rejected(self) -> None:
        self._saw_thinking = False
        if self._saw_text:
            self.console.print()
            self._saw_text = False
        self.console.print("[yellow]↻ Guard triggered — retrying...[/yellow]")

    def on_tool_call(self, part: ToolCallPart) -> None:
        if self._saw_text:
            self.console.print()
            self._saw_text = False
        args_text = escape(_format_tool_args(part))
        self.console.print(f"[yellow]> {part.tool_name}[/yellow] [dim]{args_text}[/dim]")

    def on_tool_result(self, part: ToolReturnPart) -> None:
        ok = part.outcome == "success"
        marker = "[green]ok[/green]" if ok else f"[red]{part.outcome}[/red]"
        self.console.print(f"  {marker} [dim]{part.tool_name}[/dim]")

    def finish(self) -> None:
        if self._saw_text:
            self.console.print()


def make_event_stream_handler(console: Console) -> Any:
    """Build an `event_stream_handler` adapting cleanly to TTY vs plain output."""

    async def handle_events(ctx: RunContext[Any], events: AsyncIterable[AgentStreamEvent]) -> None:
        _ = ctx
        display: _RichStreamDisplay | _PlainStreamDisplay = (
            _RichStreamDisplay(console) if console.is_terminal else _PlainStreamDisplay(console)
        )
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


async def run_turn(
    agent: Agent[Any, str],
    prompt: str,
    *,
    message_history: list[ModelMessage],
    usage_limits: UsageLimits,
    console: Console,
) -> tuple[str, list[ModelMessage]]:
    """Run one prompt turn and return `(output_text, updated_history)`."""
    started = time.perf_counter()
    result = await agent.run(
        prompt,
        message_history=message_history or None,
        usage_limits=usage_limits,
        event_stream_handler=make_event_stream_handler(console),
    )
    elapsed = time.perf_counter() - started
    console.print(f"[dim]── {format_usage_summary(result.usage, elapsed)} ──[/dim]")
    return result.output, list(result.all_messages())


def handle_slash_command(
    line: str,
    settings: AppSettings,
    history: list[ModelMessage],
    console: Console,
) -> tuple[bool, bool, AppSettings]:
    """Process REPL slash commands.

    Returns:
        Tuple `(handled, should_exit, updated_settings)`.
    """
    stripped = line.strip()
    if not stripped.startswith("/"):
        return False, False, settings

    parts = stripped.split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("/exit", "/quit"):
        return True, True, settings
    if cmd == "/help":
        console.print(HELP_TEXT)
        return True, False, settings
    if cmd == "/clear":
        history.clear()
        console.print("[dim]History cleared.[/dim]")
        return True, False, settings
    if cmd == "/tools":
        for name in sorted(CORE_TOOL_NAMES):
            console.print(f"- {name}")
        if settings.plugins.allow_extra_tools and settings.plugins.capabilities:
            console.print("[dim](plus plugin tools enabled)[/dim]")
        return True, False, settings
    if cmd == "/settings":
        console.print(
            f"model={settings.agent.model}  sandbox={settings.sandbox.backend}  "
            f"permissions={settings.permissions.mode}  "
            f"context_window={settings.agent.context_window}"
        )
        return True, False, settings
    if cmd == "/permissions":
        if arg not in ("full", "auto", "read-only"):
            console.print("[red]Usage: /permissions <full|auto|read-only>[/red]")
            return True, False, settings
        updated = settings.model_copy(
            update={"permissions": settings.permissions.model_copy(update={"mode": arg})}
        )
        console.print(f"[dim]Permission mode set to {arg}.[/dim]")
        return True, False, updated

    console.print(f"[red]Unknown command {cmd!r}. Type /help for commands.[/red]")
    return True, False, settings


def _build_prompt_session() -> PromptSession[str]:
    history_path = Path.home() / ".config" / "small-coder" / "history.txt"
    history_path.parent.mkdir(parents=True, exist_ok=True)

    kb = KeyBindings()

    @kb.add("escape", "enter")
    @kb.add("c-j")
    def _insert_newline(event: KeyPressEvent) -> None:
        event.current_buffer.insert_text("\n")

    return PromptSession(
        history=FileHistory(str(history_path)),
        completer=WordCompleter(SLASH_COMMANDS, sentence=True),
        key_bindings=kb,
        prompt_continuation="  ",
    )


def _print_banner(settings: AppSettings, console: Console) -> None:
    body = (
        f"[bold cyan]small-coder[/bold cyan]  [dim]4 tools · 20B–30B harness[/dim]\n"
        f"[dim]model:[/dim] {escape(settings.agent.model)}   "
        f"[dim]sandbox:[/dim] {escape(settings.sandbox.backend)}   "
        f"[dim]mode:[/dim] {settings.permissions.mode}\n"
        f"[dim]dir:[/dim]   {escape(str(settings.sandbox.working_dir))}\n"
        f"[dim]Enter submit · Esc+Enter newline · /help commands · Ctrl+D exit[/dim]"
    )
    console.print(Panel(body, box=box.ROUNDED, border_style="dim cyan", padding=(0, 1)))


async def _read_prompt(session: PromptSession[str] | None) -> str:
    if session is None:
        return await anyio.to_thread.run_sync(input, "\n> ")
    return await session.prompt_async(HTML("\n<ansicyan><b>❯ </b></ansicyan>"))


async def run_repl(
    settings: AppSettings,
    *,
    console: Console,
    approver: Approver | None = None,
) -> None:
    """Run an interactive multi-turn terminal coding session."""
    remembered: set[RememberedApproval] = set()
    resolved_approver = approver or make_terminal_approver(console)
    agent = build_agent(settings, approver=resolved_approver, remembered=remembered)
    limits = build_usage_limits(settings.harness)
    history: list[ModelMessage] = []
    session = _build_prompt_session() if sys.stdin.isatty() and sys.stdout.isatty() else None

    _print_banner(settings, console)

    while True:
        try:
            line = await _read_prompt(session)
        except (EOFError, KeyboardInterrupt):
            console.print()
            break

        text = line.strip()
        if not text:
            continue

        handled, should_exit, updated = handle_slash_command(text, settings, history, console)
        if handled:
            if should_exit:
                break
            if updated is not settings:
                settings = updated
                agent = build_agent(settings, approver=resolved_approver, remembered=remembered)
            continue

        console.print()
        try:
            _, history = await run_turn(
                agent,
                text,
                message_history=history,
                usage_limits=limits,
                console=console,
            )
        except KeyboardInterrupt:
            console.print("\n[yellow]Interrupted current turn.[/yellow]")


async def _run_cli(args: argparse.Namespace, console: Console) -> int:
    settings = apply_cli_overrides(load_settings(config_file=args.config), args)
    if args.prompt:
        prompt = " ".join(args.prompt)
        agent = build_agent(settings, approver=make_terminal_approver(console))
        await run_turn(
            agent,
            prompt,
            message_history=[],
            usage_limits=build_usage_limits(settings.harness),
            console=console,
        )
        return 0

    await run_repl(settings, console=console)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for `small-coder`."""
    console = Console()
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        return anyio.run(_run_cli, args, console)
    except (FileNotFoundError, PluginError) as exc:
        console.print(f"[red]Error:[/red] {exc}")
        return 1
    except KeyboardInterrupt:
        console.print()
        return 130


if __name__ == "__main__":
    sys.exit(main())
