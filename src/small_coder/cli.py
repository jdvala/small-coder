"""Interactive and single-shot terminal CLI for small-coder."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import anyio
from prompt_toolkit import PromptSession
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelAPIError, UsageLimitExceeded, UserError
from pydantic_ai.messages import ModelMessage
from pydantic_ai.usage import RunUsage, UsageLimits
from pydantic_ai.workspaces import WorkspaceRef
from pydantic_ai_harness.permissions import RememberedApproval
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel

from small_coder import __version__
from small_coder.core import sessions as sessions_store
from small_coder.core.agent import (
    CORE_TOOL_NAMES,
    build_agent,
    build_usage_limits,
    build_workspace_ref_destroyer,
    build_workspace_ref_syncer,
)
from small_coder.core.permissions import Approver, make_terminal_approver
from small_coder.core.plugins import PluginError, format_sync_back_summary, needs_project_sync
from small_coder.core.settings import AppSettings, load_settings
from small_coder.sandbox import build_sandbox_image, format_sandbox_error
from small_coder.ui.display import format_usage_summary, make_event_stream_handler
from small_coder.ui.tui import run_fullscreen_repl, should_use_fullscreen

HELP_TEXT = """Commands:
  /tools                       Show active core tools
  /settings                    Show current configuration summary
  /usage                       Show cumulative session token usage
  /permissions <mode>          Switch permission mode (full | auto | read-only)
  /sync-back                   Copy changed files from sandbox to host
  /compact                     Compact conversation history now
  /clear                       Reset conversation history
  /new                         Wipe context and start a fresh session
  /resume [id]                  Restore a saved session or the latest one
  /sessions                    List saved sessions
  /help                        Show this help
  /exit [--no-sync]            Exit small-coder (--no-sync skips sandbox sync-back)"""

SLASH_COMMANDS = [
    "/help",
    "/tools",
    "/settings",
    "/usage",
    "/permissions",
    "/sync-back",
    "/compact",
    "/clear",
    "/new",
    "/resume",
    "/sessions",
    "/exit",
]

PromptReader = Callable[[], Awaitable[str]]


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
    parser.add_argument("--version", action="store_true", help="Print version and exit.")
    parser.add_argument(
        "--print-config",
        action="store_true",
        help="Print resolved settings as JSON and exit.",
    )
    parser.add_argument(
        "--build-sandbox",
        action="store_true",
        help="Build the dedicated polyglot (Python/Rust/Go) sandbox image and exit.",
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
    parser.add_argument(
        "--no-permission",
        action="store_true",
        help="YOLO mode: skip all permission checks and approval prompts.",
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
    parser.add_argument(
        "--resume",
        nargs="?",
        const="",
        default=None,
        metavar="SESSION_ID",
        help="Resume from a saved session (or the latest when no id is given).",
    )
    parser.add_argument(
        "--continue",
        dest="resume",
        action="store_const",
        const="",
        default=None,
        help="Alias for --resume (latest session when no id is given).",
    )
    parser.add_argument(
        "--sessions-dir",
        type=Path,
        default=None,
        help="Directory for saved session files (default: ~/.config/small-coder/sessions).",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        metavar="PATH",
        help="Write debug logs (container and model errors) to PATH.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging to --log-file (or stderr when omitted).",
    )
    parser.add_argument(
        "--theme",
        choices=("dark", "light", "high-contrast"),
        default="dark",
        help="TUI color theme preset (default: dark).",
    )
    parser.add_argument(
        "--inspect",
        nargs="?",
        const="all",
        default=None,
        choices=("all", "state", "transcript", "history", "trace"),
        help="Inspect a running session (or latest trace) as JSON and exit.",
    )
    return parser


def _configure_logging(args: argparse.Namespace) -> None:
    """Configure Python logging for container and model diagnostics."""
    import logging

    debug = bool(getattr(args, "debug", False))
    log_file: Path | None = getattr(args, "log_file", None)
    if log_file is None and not debug:
        return
    level = logging.DEBUG if debug else logging.WARNING
    root = logging.getLogger()
    root.setLevel(level)
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = logging.FileHandler(log_file, encoding="utf-8")
        handler.setLevel(level)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)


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
    if args.no_permission:
        perm_updates["no_permission"] = True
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


async def run_turn(
    agent: Agent[Any, str],
    prompt: str,
    *,
    message_history: list[ModelMessage],
    usage_limits: UsageLimits,
    console: Console,
    session_usage: RunUsage | None = None,
    workspace: WorkspaceRef | None = None,
) -> tuple[str, list[ModelMessage]]:
    """Run one prompt turn and return `(output_text, updated_history)`."""
    started = time.perf_counter()
    result = await agent.run(
        prompt,
        message_history=message_history or None,
        usage_limits=usage_limits,
        event_stream_handler=make_event_stream_handler(console),
        workspace=workspace,
    )
    elapsed = time.perf_counter() - started
    if session_usage is not None:
        session_usage.incr(result.usage)
    console.print(f"[dim]── {format_usage_summary(result.usage, elapsed)} ──[/dim]")
    return result.output, list(result.all_messages())


def handle_slash_command(
    line: str,
    settings: AppSettings,
    history: list[ModelMessage],
    console: Console,
    *,
    session_usage: RunUsage | None = None,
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

    if cmd in ("/exit", "/quit", "/exit!"):
        return True, True, settings
    if cmd == "/help":
        console.print(HELP_TEXT)
        return True, False, settings
    if cmd == "/clear":
        history.clear()
        console.print("[dim]History cleared.[/dim]")
        return True, False, settings
    if cmd == "/usage":
        summary = format_usage_summary(session_usage or RunUsage(), 0.0)
        console.print(f"[dim]Session usage: {summary}[/dim]")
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
    if cmd == "/compact":
        from small_coder.core.agent import compact_history

        compacted, removed = compact_history(history, settings)
        if removed == 0:
            console.print("[dim]Nothing to compact.[/dim]")
        else:
            history.clear()
            history.extend(compacted)
            console.print(f"[dim]Compacted {removed} message(s).[/dim]")
        return True, False, settings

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


def _make_default_prompt_reader() -> PromptReader:
    if sys.stdin.isatty() and sys.stdout.isatty():
        session = _build_prompt_session()

        async def read_tty() -> str:
            return await session.prompt_async(HTML("\n<ansicyan><b>❯ </b></ansicyan>"))

        return read_tty

    async def read_plain() -> str:
        return await anyio.to_thread.run_sync(input, "\n> ")

    return read_plain


def _make_sandbox_status_printer(console: Console) -> Callable[[str], None]:
    """Return a callback that prints sandbox status updates cleanly."""

    def on_status(message: str) -> None:
        console.print(f"[dim]• {escape(message)}[/dim]")

    return on_status


def _print_banner(settings: AppSettings, console: Console) -> None:
    body = (
        f"[bold cyan]small-coder[/bold cyan] "
        f"[dim]v{__version__} · 4 tools · 20B–30B harness[/dim]\n"
        f"[dim]model:[/dim] {escape(settings.agent.model)}   "
        f"[dim]sandbox:[/dim] {escape(settings.sandbox.backend)}   "
        f"[dim]mode:[/dim] {settings.permissions.mode}\n"
        f"[dim]dir:[/dim]   {escape(str(settings.sandbox.working_dir))}\n"
        f"[dim]Enter submit · Esc+Enter newline · /help commands · Ctrl+D exit[/dim]"
    )
    console.print(Panel(body, box=box.ROUNDED, border_style="dim cyan", padding=(0, 1)))


def _format_turn_error(exc: Exception, settings: AppSettings) -> str:
    msg = f"{type(exc).__name__}: {exc}"
    if isinstance(exc, ModelAPIError) and (
        settings.agent.base_url or settings.agent.model.startswith("ollama:")
    ):
        endpoint = settings.agent.base_url or "http://localhost:11434/v1"
        return f"{msg}\nHint: check that your model server is running at {endpoint}."
    return format_sandbox_error(msg, backend=settings.sandbox.backend, image=settings.sandbox.image)


async def _cleanup_sandbox_ref(
    settings: AppSettings,
    active_ref: WorkspaceRef | None,
    console: Console,
    *,
    sync_back: bool = True,
) -> None:
    if active_ref is None:
        return
    if sync_back and needs_project_sync(settings.sandbox):
        syncer = build_workspace_ref_syncer(settings.sandbox)
        try:
            files = await syncer(active_ref)
        except Exception as exc:
            console.print(f"[red]Sync-back failed: {escape(str(exc))}[/red]")
        else:
            if files:
                msg = format_sync_back_summary(files, show_files=settings.sandbox.show_synced_files)
                console.print(f"[dim]{escape(msg)}[/dim]")
    if not settings.sandbox.keep_sandbox:
        destroyer = build_workspace_ref_destroyer(settings.sandbox)
        await destroyer(active_ref)


async def run_repl(
    settings: AppSettings,
    *,
    console: Console,
    agent: Agent[Any, str] | None = None,
    approver: Approver | None = None,
    prompt_fn: PromptReader | None = None,
    resume: str | None = None,
    sessions_dir: Path | None = None,
    theme: str = "dark",
) -> None:
    """Run an interactive multi-turn terminal coding session."""
    if prompt_fn is None and approver is None and should_use_fullscreen(console):
        await run_fullscreen_repl(
            settings,
            agent=agent,
            resume=resume,
            sessions_dir=sessions_dir,
            theme=theme,
        )
        return
    remembered: set[RememberedApproval] = set()
    synced_refs: set[str] = set()
    resolved_approver = approver or make_terminal_approver(console)
    active_ref: WorkspaceRef | None = None

    def _on_ref(ref: WorkspaceRef) -> None:
        nonlocal active_ref
        active_ref = ref

    active_agent = agent or build_agent(
        settings,
        approver=resolved_approver,
        remembered=remembered,
        on_workspace_ref=_on_ref,
        synced_refs=synced_refs,
        on_sandbox_status=_make_sandbox_status_printer(console),
    )
    limits = build_usage_limits(settings.harness)
    history: list[ModelMessage] = []
    session_usage = RunUsage()
    session_id: str | None = None
    read_prompt = prompt_fn or _make_default_prompt_reader()

    def _save_session() -> None:
        nonlocal session_id
        if session_id is None:
            session_id = sessions_store.new_session_id()
        sessions_store.save_session(
            session_id,
            history,
            working_dir=settings.sandbox.working_dir,
            model=settings.agent.model,
            session_usage=session_usage,
            workspace_ref=None,
            sessions_dir=sessions_dir,
        )

    if resume is not None:
        target = resume.strip() or sessions_store.latest_session_id(sessions_dir=sessions_dir)
        record = sessions_store.load_session(target, sessions_dir=sessions_dir) if target else None
        if record is None:
            console.print("[red]No saved session found.[/red]")
        else:
            session_id = record.session_id
            history = list(record.history)
            session_usage = record.meta.session_usage
            console.print(f"[dim]Restored session {record.session_id}[/dim]")

    _print_banner(settings, console)

    skip_sync_back = False
    try:
        while True:
            try:
                line = await read_prompt()
            except (EOFError, KeyboardInterrupt):
                console.print()
                break

            text = line.strip()
            if not text:
                continue

            stripped_text = text.strip()
            if stripped_text.lower() == "/sessions":
                records = sessions_store.list_sessions(sessions_dir=sessions_dir)
                if not records:
                    console.print("[dim]No saved sessions yet.[/dim]")
                for rec in records:
                    console.print(f"[dim]{rec.session_id}  {rec.model}  {rec.updated_at:.0f}[/dim]")
                continue

            if stripped_text.lower() == "/resume" or stripped_text.lower().startswith("/resume "):
                target = stripped_text.split(maxsplit=1)[1].strip() if " " in stripped_text else ""
                if not target:
                    target = sessions_store.latest_session_id(sessions_dir=sessions_dir) or ""
                record = (
                    sessions_store.load_session(target, sessions_dir=sessions_dir)
                    if target
                    else None
                )
                if record is None:
                    console.print("[red]No saved session found.[/red]")
                else:
                    session_id = record.session_id
                    history = list(record.history)
                    session_usage = record.meta.session_usage
                    console.print(f"[dim]Restored session {record.session_id}[/dim]")
                continue

            if stripped_text.lower() == "/new":
                history.clear()
                session_usage = RunUsage()
                session_id = None
                remembered.clear()
                if agent is None:
                    active_agent = build_agent(
                        settings,
                        approver=resolved_approver,
                        remembered=remembered,
                        on_workspace_ref=_on_ref,
                        synced_refs=synced_refs,
                        on_sandbox_status=_make_sandbox_status_printer(console),
                    )
                console.print("[dim]Started a new session.[/dim]")
                continue

            if text.strip().lower() == "/sync-back":
                if not needs_project_sync(settings.sandbox):
                    console.print(
                        "[dim]Sync-back is only needed for unmounted sandboxes "
                        "(apple-container, smol).[/dim]"
                    )
                elif active_ref is None:
                    console.print("[dim]No active sandbox container yet.[/dim]")
                else:
                    syncer = build_workspace_ref_syncer(settings.sandbox)
                    try:
                        files = await syncer(active_ref)
                    except Exception as exc:
                        console.print(f"[red]Sync-back failed: {escape(str(exc))}[/red]")
                    else:
                        msg = format_sync_back_summary(
                            files, show_files=settings.sandbox.show_synced_files
                        )
                        console.print(f"[dim]{escape(msg)}[/dim]")
                continue

            handled, should_exit, updated = handle_slash_command(
                text, settings, history, console, session_usage=session_usage
            )
            if handled:
                if should_exit:
                    parts = text.strip().split(maxsplit=1)
                    cmd = parts[0].lower()
                    arg = parts[1].strip().lower() if len(parts) > 1 else ""
                    if cmd == "/exit!" or arg in ("--no-sync", "no-sync", "nosync"):
                        skip_sync_back = True
                    break
                if updated is not settings:
                    settings = updated
                    active_agent = build_agent(
                        settings,
                        approver=resolved_approver,
                        remembered=remembered,
                        on_workspace_ref=_on_ref,
                        synced_refs=synced_refs,
                        on_sandbox_status=_make_sandbox_status_printer(console),
                    )
                continue

            console.print()
            try:
                _, history = await run_turn(
                    active_agent,
                    text,
                    message_history=history,
                    usage_limits=limits,
                    console=console,
                    session_usage=session_usage,
                    workspace=active_ref,
                )
            except KeyboardInterrupt:
                console.print("\n[yellow]Interrupted current turn.[/yellow]")
            except (ModelAPIError, UsageLimitExceeded, UserError, PluginError) as exc:
                console.print(f"[red]{escape(_format_turn_error(exc, settings))}[/red]")
            else:
                _save_session()
    finally:
        await _cleanup_sandbox_ref(settings, active_ref, console, sync_back=not skip_sync_back)


async def _run_cli(args: argparse.Namespace, console: Console) -> int:
    _configure_logging(args)
    if args.inspect is not None:
        from small_coder.core.diagnostics import query_live_instance, read_recent_trace

        snapshot = await query_live_instance(section=args.inspect)
        if snapshot is None:
            snapshot = {"live": False, "trace": read_recent_trace(limit=40)}
        console.file.write(json.dumps(snapshot, indent=2, default=str) + "\n")
        console.file.flush()
        return 0
    if args.version:
        console.print(f"small-coder {__version__}")
        return 0

    settings = apply_cli_overrides(load_settings(config_file=args.config), args)
    if args.print_config:
        console.file.write(settings.model_dump_json(indent=2) + "\n")
        console.file.flush()
        return 0
    if args.build_sandbox:
        console.print(
            f"[dim]Building sandbox image {escape(settings.sandbox.image)} "
            f"(backend={escape(settings.sandbox.backend)})...[/dim]"
        )
        build_sandbox_image(settings.sandbox.backend, image=settings.sandbox.image)
        console.print(f"[green]Sandbox image ready:[/green] {escape(settings.sandbox.image)}")
        return 0

    if args.prompt:
        prompt = " ".join(args.prompt)
        active_ref: WorkspaceRef | None = None

        def _on_ref(ref: WorkspaceRef) -> None:
            nonlocal active_ref
            active_ref = ref

        agent = build_agent(
            settings,
            approver=make_terminal_approver(console),
            on_workspace_ref=_on_ref,
            on_sandbox_status=_make_sandbox_status_printer(console),
        )
        try:
            await run_turn(
                agent,
                prompt,
                message_history=[],
                usage_limits=build_usage_limits(settings.harness),
                console=console,
            )
        finally:
            await _cleanup_sandbox_ref(settings, active_ref, console)
        return 0

    await run_repl(
        settings,
        console=console,
        resume=getattr(args, "resume", None),
        sessions_dir=getattr(args, "sessions_dir", None),
        theme=getattr(args, "theme", "dark"),
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for `small-coder`."""
    console = Console()
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        return anyio.run(_run_cli, args, console)
    except (FileNotFoundError, PluginError, ModelAPIError, UserError) as exc:
        console.print(f"[red]Error:[/red] {escape(str(exc))}")
        return 1
    except KeyboardInterrupt:
        console.print()
        return 130


if __name__ == "__main__":
    sys.exit(main())
