"""Interactive and single-shot terminal CLI for small-coder."""

from __future__ import annotations

import argparse
import sys
from collections.abc import AsyncIterable, Sequence
from pathlib import Path
from typing import Any

import anyio
from pydantic_ai import Agent, AgentStreamEvent, RunContext
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelMessage,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
    ToolCallPart,
)
from pydantic_ai.usage import UsageLimits
from pydantic_ai_harness.permissions import RememberedApproval
from rich.console import Console
from rich.markup import escape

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


def make_event_stream_handler(console: Console) -> Any:
    """Build an `event_stream_handler` that streams text and tool activity concisely."""

    async def handle_events(ctx: RunContext[Any], events: AsyncIterable[AgentStreamEvent]) -> None:
        saw_thinking = False
        saw_text = False

        async for event in events:
            if isinstance(event, PartStartEvent):
                if isinstance(event.part, ThinkingPart) and not saw_thinking:
                    saw_thinking = True
                    console.print("[dim]...thinking[/dim]")
                elif isinstance(event.part, TextPart) and event.part.content:
                    saw_text = True
                    console.file.write(event.part.content)
                    console.file.flush()
            elif isinstance(event, PartDeltaEvent):
                if isinstance(event.delta, ThinkingPartDelta) and not saw_thinking:
                    saw_thinking = True
                    console.print("[dim]...thinking[/dim]")
                elif isinstance(event.delta, TextPartDelta) and event.delta.content_delta:
                    saw_text = True
                    console.file.write(event.delta.content_delta)
                    console.file.flush()
            elif isinstance(event, FunctionToolCallEvent):
                if saw_text:
                    console.print()
                    saw_text = False
                args_text = escape(_format_tool_args(event.part))
                console.print(f"[yellow]> {event.part.tool_name}[/yellow] [dim]{args_text}[/dim]")
            elif isinstance(event, FunctionToolResultEvent):
                ok = event.part.outcome == "success"
                marker = "[green]ok[/green]" if ok else f"[red]{event.part.outcome}[/red]"
                console.print(f"  {marker} [dim]{event.part.tool_name}[/dim]")

        if saw_text:
            console.print()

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
    result = await agent.run(
        prompt,
        message_history=message_history or None,
        usage_limits=usage_limits,
        event_stream_handler=make_event_stream_handler(console),
    )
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

    console.print(
        f"[bold]small-coder[/bold] [dim](model={settings.agent.model}, "
        f"sandbox={settings.sandbox.backend}, mode={settings.permissions.mode})[/dim]"
    )
    console.print("[dim]Type a prompt, or /help for commands.[/dim]")

    while True:
        try:
            line = await anyio.to_thread.run_sync(input, "\n> ")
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

        _, history = await run_turn(
            agent,
            text,
            message_history=history,
            usage_limits=limits,
            console=console,
        )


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
