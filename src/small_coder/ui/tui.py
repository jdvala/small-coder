"""Full-screen prompt-toolkit TUI with a fixed editor/footer and scrollable transcript."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterable, Callable, Generator, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from prompt_toolkit import Application
from prompt_toolkit.application import run_in_terminal
from prompt_toolkit.application.current import get_app
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Always, Condition, has_focus
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.history import FileHistory, History
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import (
    ConditionalContainer,
    Dimension,
    Float,
    FloatContainer,
    FormattedTextControl,
    HSplit,
    Layout,
    UIContent,
    UIControl,
    VSplit,
    Window,
)
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.layout.processors import AfterInput, ConditionalProcessor
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import TextArea
from pydantic_ai import Agent, CancellationToken, RunCancelled
from pydantic_ai.exceptions import ModelAPIError, UsageLimitExceeded, UserError
from pydantic_ai.messages import (
    AgentStreamEvent,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelMessage,
    ModelResponse,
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
from pydantic_ai.workspaces import WorkspaceRef
from pydantic_ai_harness.file_system import (
    FileChangeRequestedEvent,
    FileEditedEvent,
    FileWrittenEvent,
)
from pydantic_ai_harness.permissions import RememberedApproval
from pydantic_ai_harness.shell import CommandFinishedEvent, CommandOutputEvent
from rich.console import Console

from small_coder import __version__
from small_coder.core import sessions as sessions_store
from small_coder.core.agent import (
    CORE_TOOL_NAMES,
    build_agent,
    build_usage_limits,
    build_workspace_ref_destroyer,
    build_workspace_ref_syncer,
)
from small_coder.core.diagnostics import (
    LiveInspectServer,
    TraceRecorder,
    default_run_dir,
    read_recent_trace,
    summarize_history,
)
from small_coder.core.permissions import (
    ApprovalOutcome,
    ApprovalPromptInfo,
    PermissionSessionState,
    PromptApprover,
    build_chunked_diff,
)
from small_coder.core.plugins import PluginError, format_sync_back_summary, needs_project_sync
from small_coder.core.settings import AppSettings, SandboxSettings, permission_mode_label
from small_coder.sandbox import format_sandbox_error
from small_coder.ui.display import format_token_count, format_tool_args, format_usage_summary
from small_coder.ui.tui_theme import build_tui_style, resolve_palette
from small_coder.ui.tui_transcript import (
    StyledLine,
    TranscriptEntry,
    TranscriptState,
    wrap_styled_lines,
)

if TYPE_CHECKING:
    from prompt_toolkit.key_binding.key_bindings import NotImplementedOrNone

TUI_STYLE = build_tui_style()

_ESCAPE_FLUSH_SECONDS = 0.05
_EXIT_CODE_RE = re.compile(r"\[exit code:\s*(-?\d+)\]\s*$")
_SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
_BANNER_TITLE = "small-coder"
_BANNER_ROWS: tuple[tuple[str, str, str, str], ...] = (
    (" ▎ ", "╭─╮", "", "   "),
    (" ▎ ", "│", "❯", "│   "),
    (" ▎ ", "╰─╯", "", "   "),
)
_BANNER_SUBTITLES: tuple[tuple[str, str], ...] = (
    ("header.muted", "Coding Harness for Small Models"),
    ("header.dim", "Tools - read · write · edit · shell"),
)
_HELP_TEXT = (
    "Commands: /help · /tools · /settings · /usage · /compact · /clear · "
    "/permissions <strict|read-only|auto|full> · /theme <dark|light|high-contrast> · "
    "/find <text> · /hotkeys · /sync-back · /expand · /diffs · "
    "/sandbox · /resume [id] · /sessions · /exit [--no-sync]"
)
_SHORTCUTS_TEXT = (
    "Enter send · Ctrl+J newline · / commands · Esc stop · "
    "Ctrl+O output · Ctrl+T thinking · Ctrl+P safeguards"
)


@dataclass(frozen=True, slots=True)
class SlashCommand:
    """Metadata for one interactive slash command."""

    name: str
    args_hint: str = ""
    description: str = ""


SLASH_COMMANDS: tuple[SlashCommand, ...] = (
    SlashCommand("/help", "", "Show commands and keyboard shortcuts"),
    SlashCommand("/tools", "", "Show active core and plugin tools"),
    SlashCommand("/settings", "", "Show model, sandbox, and permission config"),
    SlashCommand(
        "/permissions",
        "<strict|read-only|auto|full>",
        "Switch permission mode for this session",
    ),
    SlashCommand("/diffs", "", "Show recorded file diffs"),
    SlashCommand("/sandbox", "", "Show active sandbox status and settings"),
    SlashCommand("/sync-back", "", "Copy changed files from sandbox to host"),
    SlashCommand("/expand", "", "Toggle expanded tool output and diffs"),
    SlashCommand("/usage", "", "Show cumulative token usage and context %"),
    SlashCommand("/compact", "", "Compact conversation history now"),
    SlashCommand("/clear", "", "Clear conversation history and transcript"),
    SlashCommand("/new", "", "Wipe context and start a fresh session"),
    SlashCommand("/resume", "[id]", "Restore a saved session or the latest one"),
    SlashCommand("/sessions", "", "List and pick saved sessions"),
    SlashCommand("/theme", "[dark|light|high-contrast]", "Switch color theme"),
    SlashCommand("/find", "<query>", "Search transcript for matching text"),
    SlashCommand("/hotkeys", "", "Show keyboard shortcuts"),
    SlashCommand("/exit", "[--no-sync]", "Exit small-coder (--no-sync skips sandbox sync-back)"),
)

_SUBCOMMAND_CHOICES: dict[str, tuple[str, ...]] = {
    "/permissions": ("strict", "read-only", "auto", "full"),
    "/theme": ("dark", "light", "high-contrast"),
    "/exit": ("--no-sync",),
}


def _is_no_sync_exit(cmd: str, arg: str) -> bool:
    """Return True when an exit command requests skipping sandbox sync-back."""
    return cmd == "/exit!" or arg.strip().lower() in ("--no-sync", "no-sync", "nosync")


_FILE_REF_RE = re.compile(r"(?:^|\s)@([^\s@]*)$")
_IGNORED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "dist",
        "build",
    }
)
_MAX_PROJECT_FILES = 2000
_MAX_FILE_SUGGESTIONS = 50
_MAX_DIFF_LISTING = 8
_STREAM_REFRESH_INTERVAL = 0.04

_PERMISSION_MODES: dict[str, tuple[str, bool]] = {
    "strict": ("read-only", True),
    "read-only": ("read-only", False),
    "auto": ("auto", False),
    "full": ("full", False),
}


class SlashCommandCompleter(Completer):
    """Responsive slash-command and subcommand completer with inline descriptions."""

    def __init__(self, commands: Sequence[SlashCommand] = SLASH_COMMANDS) -> None:
        self._commands = tuple(commands)

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterator[Completion]:
        _ = complete_event
        text = document.text_before_cursor
        if "\n" in text or not text.lstrip().startswith("/"):
            return

        stripped = text.lstrip()
        if " " not in stripped:
            prefix = stripped.lower()
            for cmd in self._commands:
                if cmd.name.startswith(prefix):
                    label = f"{cmd.name} {cmd.args_hint}".strip()
                    yield Completion(
                        cmd.name,
                        start_position=-len(stripped),
                        display=label,
                        display_meta=cmd.description,
                    )
            return

        head, _, rest = stripped.partition(" ")
        sub_prefix = rest.lstrip()
        if " " in sub_prefix:
            return
        for choice in _SUBCOMMAND_CHOICES.get(head.lower(), ()):
            if choice.startswith(sub_prefix.lower()):
                yield Completion(choice, start_position=-len(sub_prefix), display=choice)


def _fuzzy_match(query: str, candidate: str) -> bool:
    if not query or query in candidate:
        return True
    remaining = iter(candidate)
    return all(char in remaining for char in query)


def _git_ls_files(resolved: Path, *, limit: int) -> list[str] | None:
    """Return `.gitignore`-aware project files via `git ls-files`, or None outside git."""
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=resolved,
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    files: list[str] = []
    for raw in proc.stdout.splitlines():
        path = raw.strip()
        if not path or path.startswith(".") or "/." in path:
            continue
        files.append(path)
        if len(files) >= limit:
            break
    return sorted(files)


def list_project_files(root: Path, *, limit: int = _MAX_PROJECT_FILES) -> list[str]:
    """List project-relative files while skipping `.gitignore`d and cache directories."""
    resolved = root.resolve()
    if not resolved.exists():
        return []
    git_files = _git_ls_files(resolved, limit=limit)
    if git_files is not None:
        return git_files
    files: list[str] = []
    for dirpath, dirnames, filenames in os.walk(resolved):
        dirnames[:] = sorted(
            name for name in dirnames if name not in _IGNORED_DIRS and not name.startswith(".")
        )
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            files.append((Path(dirpath) / name).relative_to(resolved).as_posix())
            if len(files) >= limit:
                return files
    return files


class FileReferenceCompleter(Completer):
    """Fuzzy `@path` file reference completer inserted as plain paths."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._cache_root: Path | None = None
        self._files: list[str] = []

    def _files_for_root(self) -> list[str]:
        resolved = self._root.resolve()
        if resolved != self._cache_root:
            self._cache_root = resolved
            self._files = list_project_files(resolved)
        return self._files

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterator[Completion]:
        _ = complete_event
        before = document.text_before_cursor
        match = _FILE_REF_RE.search(before)
        if match is None:
            return
        query = match.group(1).lower()
        ranked: list[tuple[int, int, str]] = []
        for path in self._files_for_root():
            lower = path.lower()
            if not _fuzzy_match(query, lower):
                continue
            rank = 0 if lower.startswith(query) else (1 if query in lower else 2)
            ranked.append((rank, len(path), path))
        ranked.sort()
        start = -(len(match.group(1)) + 1)
        for _, _, path in ranked[:_MAX_FILE_SUGGESTIONS]:
            yield Completion(path, start_position=start, display=path, display_meta="file")


class PromptCompleter(Completer):
    """Combine slash command and `@file` reference completions."""

    def __init__(self, working_dir: Path) -> None:
        self._slash = SlashCommandCompleter()
        self._files = FileReferenceCompleter(working_dir)

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterator[Completion]:
        yield from self._slash.get_completions(document, complete_event)
        yield from self._files.get_completions(document, complete_event)


def format_sandbox_label(settings: SandboxSettings, ref: WorkspaceRef | None) -> str:
    """Format a compact sandbox label including active container ID when attached."""
    if ref is None:
        if settings.backend == "local":
            name = settings.working_dir.name or str(settings.working_dir)
            return f"local:{name}"
        return f"{settings.backend}:lazy"
    if ref.provider == "local":
        name = Path(ref.id).name or ref.id
        return f"local:{name}"
    short_id = ref.id.removeprefix("pydantic-ai-")
    if len(short_id) > 10:
        short_id = short_id[:10]
    return f"{ref.provider}:{short_id}"


def _current_context_tokens(messages: list[ModelMessage], fallback_tokens: int) -> int:
    """Return the latest request's context size rather than cumulative turn tokens."""
    for msg in reversed(messages):
        if isinstance(msg, ModelResponse):
            usage = getattr(msg, "usage", None)
            if usage is not None and usage.input_tokens:
                return usage.input_tokens + usage.output_tokens
    return fallback_tokens


@dataclass
class SessionStatusState:
    """Mutable session metrics displayed in the fixed footer."""

    settings: AppSettings
    session_usage: RunUsage = field(default_factory=RunUsage)
    active_workspace_ref: WorkspaceRef | None = None
    last_context_tokens: int = 0
    last_turn_summary: str = ""
    live_status: str = ""


def format_footer_line(
    state: SessionStatusState,
    *,
    width: int,
    scrolled: bool = False,
) -> str:
    """Build the width-aware metadata footer line."""
    perm = permission_mode_label(state.settings.permissions)
    sandbox = format_sandbox_label(state.settings.sandbox, state.active_workspace_ref)
    window = max(1, state.settings.agent.context_window)
    ctx_pct = min(100, round((state.last_context_tokens / window) * 100))
    cwd = state.settings.sandbox.working_dir.name or str(state.settings.sandbox.working_dir)
    scroll = " · ↑ scrolled" if scrolled else ""
    usage = state.session_usage
    totals = f"↑{format_token_count(usage.input_tokens)} ↓{format_token_count(usage.output_tokens)}"
    full = (
        f" {cwd} · {state.settings.agent.model} · {perm} · {sandbox} · "
        f"ctx {ctx_pct}% · {totals}{scroll}"
    )
    if len(full) <= width:
        return full
    compact = f" {cwd} · {state.settings.agent.model} · {perm} · ctx {ctx_pct}% · {totals}{scroll}"
    if len(compact) <= width:
        return compact
    return compact[: max(1, width)]


def _truncate_delimited(text: str, *, width: int, sep: str = " · ") -> str:
    """Truncate delimited text on separator boundaries when possible."""
    if len(text) <= width:
        return text
    if width <= 1:
        return text[: max(1, width)]
    parts = text.split(sep)
    if len(parts) == 1:
        return text[:width]
    kept = parts[0]
    for part in parts[1:]:
        candidate = f"{kept}{sep}{part}"
        if len(candidate) > width:
            break
        kept = candidate
    return kept[:width]


def _context_pct_style(ctx_pct: int) -> str:
    """Return semantic style token for context usage percentage."""
    if ctx_pct >= 90:
        return "transcript.error"
    if ctx_pct >= 70:
        return "footer.strong"
    return "footer"


def _context_bar(ctx_pct: int, *, width: int = 6) -> str:
    """Render a compact segmented context-usage bar."""
    filled = max(0, min(width, round((ctx_pct / 100) * width)))
    return ("▓" * filled) + ("░" * (width - filled))


def format_footer_lines(
    state: SessionStatusState,
    *,
    width: int,
    scrolled: bool = False,
) -> tuple[str, str]:
    """Build the two-line footer: session metadata plus last turn usage or hints."""
    meta = format_footer_line(state, width=width, scrolled=scrolled)
    if state.live_status:
        usage_line = _truncate_delimited(f" {state.live_status}", width=width)
    elif state.last_turn_summary:
        usage_line = _truncate_delimited(f" {state.last_turn_summary}", width=width)
    else:
        usage_line = _truncate_delimited(f" {_SHORTCUTS_TEXT}", width=width)
    return meta, usage_line


def format_status_bar_lines(state: SessionStatusState, *, width: int) -> tuple[str, str]:
    """Backward-compatible two-line status summary for tests and narrow terminals."""
    return format_footer_lines(state, width=width)


def _approval_choice_for_key(key: str, *, person_only: bool) -> ApprovalOutcome | None:
    lower = key.lower()
    if key in (Keys.ControlM, Keys.ControlJ, Keys.Enter, "\r", "\n") or lower == "y":
        return ApprovalOutcome(approved=True, scope="once")
    if key in (Keys.Escape, Keys.ControlC) or lower == "n":
        return ApprovalOutcome(approved=False, reason="Denied by user.")
    if lower == "s" and not person_only:
        return ApprovalOutcome(approved=True, scope="target")
    if lower == "t" and not person_only:
        return ApprovalOutcome(approved=True, scope="tool")
    return None


def _extract_exit_code(tool_name: str, outcome: str, content: str) -> int | None:
    if tool_name != "run_command":
        return None
    match = _EXIT_CODE_RE.search(content)
    if match is not None:
        return int(match.group(1))
    return 0 if outcome == "success" else 1


def _error_text(exc: Exception, settings: AppSettings) -> str:
    msg = f"{type(exc).__name__}: {exc}"
    if isinstance(exc, ModelAPIError) and (
        settings.agent.base_url or settings.agent.model.startswith("ollama:")
    ):
        endpoint = settings.agent.base_url or "http://localhost:11434/v1"
        return f"{msg}\nHint: check that your model server is running at {endpoint}."
    return format_sandbox_error(msg, backend=settings.sandbox.backend, image=settings.sandbox.image)


class TranscriptControl(UIControl):
    """Renders a wrapped transcript viewport with tail-following and scrollback."""

    def __init__(
        self,
        transcript: TranscriptState,
        *,
        on_change: Callable[[], None] | None = None,
        on_copy: Callable[[str], None] | None = None,
    ) -> None:
        self.transcript = transcript
        self.follow = True
        self.scroll_offset = 0
        self._on_change = on_change
        self._on_copy = on_copy
        self._dirty = True
        self._cache_width = 0
        self._wrapped: list[StyledLine] = []
        self._line_sources: list[int | None] = []
        self._last_height = 10
        self._visible_start = 0
        self._visible_width = 80
        self._selection_anchor: tuple[int, int] | None = None
        self._selection_focus: tuple[int, int] | None = None
        self._selecting = False
        self._dragged = False

    def invalidate(self) -> None:
        self._dirty = True

    def _lines_for_width(self, width: int) -> list[StyledLine]:
        if self._dirty or width != self._cache_width:
            wrapped: list[StyledLine] = []
            sources: list[int | None] = []
            for source, line in self.transcript.render_lines_with_sources():
                for row in wrap_styled_lines([line], max(1, width)):
                    wrapped.append(row)
                    sources.append(source)
            if wrapped:
                wrapped.append([])
                sources.append(None)
            self._wrapped = wrapped
            self._line_sources = sources
            self._cache_width = width
            self._dirty = False
        return self._wrapped

    def create_content(self, width: int, height: int) -> UIContent:
        self._last_height = max(1, height)
        wrapped = self._lines_for_width(width)
        if self.follow:
            start = max(0, len(wrapped) - height)
        else:
            max_start = max(0, len(wrapped) - height)
            start = max(0, max_start - self.scroll_offset)
        self._visible_start = start
        self._visible_width = width

        def get_line(index: int) -> StyleAndTextTuples:
            target = start + index
            if not (0 <= target < len(wrapped)):
                return []
            line = wrapped[target]
            source = self._line_sources[target] if target < len(self._line_sources) else None
            entry = self.transcript.entries[source] if source is not None else None
            bounds = self._selection_bounds()
            if bounds is not None:
                (start_line, start_char), (end_line, end_char) = bounds
                if start_line <= target <= end_line:
                    text = _line_text(line)
                    left = start_char if target == start_line else 0
                    right = end_char if target == end_line else len(text)
                    line = _highlight_line(line, left, right)
            return cast(StyleAndTextTuples, _pad_block_line(line, width, entry))

        return UIContent(
            get_line=get_line,
            line_count=min(height, max(0, len(wrapped) - start)),
            show_cursor=False,
        )

    def scroll_up(self, lines: int) -> None:
        self._dirty = self._dirty or not self._wrapped
        total = len(self._wrapped)
        max_offset = max(0, total - self._last_height)
        self.follow = False
        self.scroll_offset = min(max_offset, self.scroll_offset + lines)

    def scroll_down(self, lines: int) -> None:
        self.scroll_offset = max(0, self.scroll_offset - lines)
        if self.scroll_offset == 0:
            self.follow = True

    def scroll_to_bottom(self) -> None:
        self.follow = True
        self.scroll_offset = 0

    def scroll_to_line(self, line_index: int) -> None:
        """Scroll so `line_index` is visible near the top of the viewport."""
        self._dirty = self._dirty or not self._wrapped
        total = len(self._wrapped)
        max_offset = max(0, total - self._last_height)
        target_start = max(0, min(max_offset, line_index))
        self.scroll_offset = max(0, max_offset - target_start)
        self.follow = self.scroll_offset == 0

    def jump_to_user(self, direction: int) -> bool:
        """Jump to the previous (`-1`) or next (`+1`) user prompt entry."""
        self._dirty = self._dirty or not self._wrapped
        user_lines: list[int] = []
        seen_entries: set[int] = set()
        for line_idx, src in enumerate(self._line_sources):
            if src is None or src in seen_entries:
                continue
            seen_entries.add(src)
            if self.transcript.entries[src].kind == "user":
                user_lines.append(line_idx)
        if not user_lines:
            return False
        if direction < 0:
            candidates = [idx for idx in user_lines if idx < self._visible_start]
            target = candidates[-1] if candidates else user_lines[0]
        else:
            candidates = [idx for idx in user_lines if idx > self._visible_start]
            if not candidates:
                self.scroll_to_bottom()
                return True
            target = candidates[0]
        self.scroll_to_line(target)
        return True

    def find_text(self, query: str) -> bool:
        """Jump to the next transcript line matching `query` (case-insensitive)."""
        needle = query.strip().lower()
        if not needle:
            return False
        self._dirty = self._dirty or not self._wrapped
        total = len(self._wrapped)
        if total == 0:
            return False
        start = (self._visible_start + 1) % total
        for offset in range(total):
            idx = (start + offset) % total
            if needle in _line_text(self._wrapped[idx]).lower():
                self.scroll_to_line(idx)
                return True
        return False

    def _entry_index_at(self, event: MouseEvent) -> int | None:
        line_index = self._visible_start + event.position.y
        if line_index < 0 or line_index >= len(self._line_sources):
            return None
        return self._line_sources[line_index]

    def _position_at(self, event: MouseEvent) -> tuple[int, int] | None:
        line_index = self._visible_start + event.position.y
        if line_index < 0 or line_index >= len(self._wrapped):
            return None
        text = _line_text(self._wrapped[line_index])
        return line_index, _visible_to_char_index(text, event.position.x)

    def _selection_bounds(self) -> tuple[tuple[int, int], tuple[int, int]] | None:
        if self._selection_anchor is None or self._selection_focus is None:
            return None
        start, end = self._selection_anchor, self._selection_focus
        if start == end:
            return None
        return (start, end) if start < end else (end, start)

    def selected_text(self) -> str:
        bounds = self._selection_bounds()
        if bounds is None:
            return ""
        (start_line, start_char), (end_line, end_char) = bounds
        parts: list[str] = []
        for index in range(start_line, min(end_line + 1, len(self._wrapped))):
            text = _line_text(self._wrapped[index])
            left = start_char if index == start_line else 0
            right = end_char if index == end_line else len(text)
            parts.append(text[left:right])
        return "\n".join(parts)

    def _clear_selection(self) -> None:
        self._selection_anchor = None
        self._selection_focus = None
        self._selecting = False
        self._dragged = False

    def _finish_click(self, event: MouseEvent) -> None:
        entry_index = self._entry_index_at(event)
        if entry_index is None:
            return
        if self.transcript.toggle_entry(entry_index) is not None:
            self.invalidate()
            if self._on_change is not None:
                self._on_change()

    def mouse_handler(self, mouse_event: MouseEvent) -> NotImplementedOrNone:
        if mouse_event.event_type is MouseEventType.SCROLL_UP:
            self.scroll_up(3)
            return None
        if mouse_event.event_type is MouseEventType.SCROLL_DOWN:
            self.scroll_down(3)
            return None
        position = self._position_at(mouse_event)
        if mouse_event.event_type is MouseEventType.MOUSE_DOWN:
            if mouse_event.button is not MouseButton.LEFT or position is None:
                return NotImplemented
            self._selection_anchor = position
            self._selection_focus = position
            self._selecting = True
            self._dragged = False
            return None
        if mouse_event.event_type is MouseEventType.MOUSE_MOVE:
            if not self._selecting or position is None:
                return NotImplemented
            if position != self._selection_focus:
                self._dragged = True
            self._selection_focus = position
            return None
        if mouse_event.event_type is MouseEventType.MOUSE_UP and self._selecting:
            if position is not None:
                self._selection_focus = position
            self._selecting = False
            if self._dragged:
                text = self.selected_text()
                if text and self._on_copy is not None:
                    self._on_copy(text)
            else:
                self._clear_selection()
                self._finish_click(mouse_event)
            return None
        return NotImplemented


def _safeguards_lines(settings: AppSettings) -> list[StyledLine]:
    """Build structured lines explaining how small-coder tames 20B-30B models."""
    agent = settings.agent
    harness = settings.harness
    retries = "3" if harness.detect_loops else "1"
    rows: list[tuple[str, str]] = [
        ("safeguards.title", " ▎ ✦ How small-coder tames smaller (20B–30B) models"),
        (
            "safeguards.dim",
            f" ▎   model={agent.model} · temp={agent.temperature} · "
            f"max_thinking_tokens={agent.max_thinking_tokens} · retries={retries}",
        ),
        ("safeguards.dim", ""),
        ("safeguards.section", " ▎ 1. Strict 4-Tool Surface"),
        (
            "safeguards.body",
            " ▎   Exposes only read_file, write_file, edit_file, and run_command so smaller "
            "models do not hallucinate or pick between overlapping tools.",
        ),
        ("safeguards.dim", ""),
        ("safeguards.section", " ▎ 2. Anti-Overthinking & Loop Recovery"),
        (
            "safeguards.body",
            " ▎   • AdaptiveReasoning disables thinking (think: false on Ollama / "
            "enable_thinking: false on OpenAI-compatible) on routine tool-result steps.",
        ),
        (
            "safeguards.body",
            " ▎   • ThinkingBudgetDetector watches both thinking and <think> text streams, "
            f"interrupts past {agent.max_thinking_tokens} tokens, and forces "
            "thinking=False on retry.",
        ),
        (
            "safeguards.body",
            " ▎   • DetectLoops catches repeated tool calls, identical results, alternating "
            "calls, and repeated response text.",
        ),
        ("safeguards.dim", ""),
        ("safeguards.section", " ▎ 3. Schema & Argument Repair"),
        (
            "safeguards.body",
            " ▎   • SetToolStrict keeps strict=False on local APIs that reject strict "
            "JSON schemas.",
        ),
        (
            "safeguards.body",
            " ▎   • RepairToolArguments repairs malformed tool JSON and ReportToolErrors / "
            "ExhaustedRetryRecovery keep turns recovering instead of crashing.",
        ),
        ("safeguards.dim", ""),
        ("safeguards.section", " ▎ 4. Bounded Context, Outputs & Wrap-Up"),
        (
            "safeguards.body",
            f" ▎   • BoundToolOutputs spills or truncates outputs over "
            f"{harness.max_command_output_chars} chars without adding extra tools.",
        ),
        (
            "safeguards.body",
            f" ▎   • Compaction ({harness.compaction_strategy}) triggers at "
            f"{int(harness.compact_at_fraction * 100)}% context, and WrapUpAtLimits forces a "
            f"clean final answer at {harness.request_limit} requests.",
        ),
        ("safeguards.dim", ""),
        ("safeguards.section", " ▎ 5. Sequential Approvals & Sandboxing"),
        (
            "safeguards.body",
            " ▎   • Disables parallel_tool_calls in interactive permission modes so tool calls "
            "and approvals run one by one sequentially.",
        ),
    ]
    return [[("class:" + style, text)] if text else [] for style, text in rows]


class SafeguardsControl(UIControl):
    """Scrollable viewport displaying small-model safeguards and active config."""

    def __init__(self, settings_getter: Callable[[], AppSettings]) -> None:
        self._settings_getter = settings_getter
        self.scroll_offset = 0
        self._wrapped: list[StyledLine] = []
        self._cache_width = 0
        self._last_height = 10
        self._dirty = True

    def invalidate(self) -> None:
        self._dirty = True

    def reset_scroll(self) -> None:
        self.scroll_offset = 0
        self._dirty = True

    def _lines_for_width(self, width: int) -> list[StyledLine]:
        if self._dirty or width != self._cache_width:
            raw = _safeguards_lines(self._settings_getter())
            self._wrapped = wrap_styled_lines(raw, max(1, width))
            self._cache_width = width
            self._dirty = False
        return self._wrapped

    def scroll_up(self, lines: int = 1) -> None:
        self.scroll_offset = max(0, self.scroll_offset - lines)

    def scroll_down(self, lines: int = 1) -> None:
        max_offset = max(0, len(self._wrapped) - self._last_height)
        self.scroll_offset = min(max_offset, self.scroll_offset + lines)

    def create_content(self, width: int, height: int) -> UIContent:
        self._last_height = max(1, height)
        wrapped = self._lines_for_width(width)
        max_offset = max(0, len(wrapped) - height)
        self.scroll_offset = min(self.scroll_offset, max_offset)
        start = self.scroll_offset

        def get_line(index: int) -> StyleAndTextTuples:
            target = start + index
            if 0 <= target < len(wrapped):
                return cast(StyleAndTextTuples, wrapped[target])
            return []

        return UIContent(
            get_line=get_line,
            line_count=min(height, max(0, len(wrapped) - start)),
            show_cursor=False,
        )

    def mouse_handler(self, mouse_event: MouseEvent) -> NotImplementedOrNone:
        if mouse_event.event_type is MouseEventType.SCROLL_UP:
            self.scroll_up(3)
            return None
        if mouse_event.event_type is MouseEventType.SCROLL_DOWN:
            self.scroll_down(3)
            return None
        return NotImplemented


@dataclass
class PendingApproval:
    """In-flight permission prompt rendered inline above the editor."""

    info: ApprovalPromptInfo
    future: asyncio.Future[ApprovalOutcome]


class TranscriptStreamDisplay:
    """Translate pydantic-ai streaming events into structured transcript entries."""

    def __init__(
        self,
        transcript: TranscriptState,
        on_change: Callable[[], None],
        *,
        on_rejected_cb: Callable[[], None] | None = None,
    ) -> None:
        self.transcript = transcript
        self._on_change = on_change
        self._on_rejected_cb = on_rejected_cb
        self._call_titles: dict[str, str] = {}
        self._call_parts: dict[str, ToolCallPart] = {}
        self._pending_write_diffs: dict[str, tuple[str, str, bool]] = {}
        self._command_buffers: dict[str, list[str]] = {}
        self._reported_commands: set[str] = set()

    def _changed(self) -> None:
        self._on_change()

    def on_thinking(self, delta: str) -> None:
        self.transcript.add_thinking_delta(delta)
        self._changed()

    def on_text(self, delta: str) -> None:
        self.transcript.add_assistant_delta(delta)
        self._changed()

    def on_rejected(self) -> None:
        if self._on_rejected_cb is not None:
            self._on_rejected_cb()
        else:
            self.transcript.add_notice("Guard triggered — retrying...", tone="info")
        self._changed()

    def on_tool_call(self, part: ToolCallPart) -> None:
        summary = format_tool_args(part)
        self._call_titles[part.tool_call_id] = f"{part.tool_name} {summary}".strip()
        self._call_parts[part.tool_call_id] = part
        self.transcript.add_tool_call(part.tool_name, summary, call_id=part.tool_call_id)
        self._changed()

    def on_file_change_requested(self, event: FileChangeRequestedEvent) -> None:
        if event.operation == "write" and event.diff and event.tool_call_id:
            self._pending_write_diffs[event.tool_call_id] = (
                event.path,
                event.diff,
                event.truncated,
            )

    def _resolve_diff(self, call_id: str, diff: str, truncated: bool) -> tuple[str, bool]:
        if "@@" in diff:
            return diff, truncated
        part = self._call_parts.get(call_id)
        if part is not None:
            fallback = build_chunked_diff(part)
            if fallback is not None:
                return fallback
        return diff, truncated

    def on_file_edited(self, event: FileEditedEvent) -> None:
        call_id = event.tool_call_id or ""
        if call_id:
            self._pending_write_diffs.pop(call_id, None)
        diff, truncated = self._resolve_diff(call_id, event.diff, event.truncated)
        self.transcript.add_diff(event.path, diff, truncated=truncated)
        self._changed()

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
        resolved_diff, resolved_truncated = self._resolve_diff(event.tool_call_id, diff, truncated)
        self.transcript.add_diff(path, resolved_diff, truncated=resolved_truncated)
        self._changed()

    def on_command_output(self, event: CommandOutputEvent) -> None:
        if event.tool_call_id and event.text:
            self._command_buffers.setdefault(event.tool_call_id, []).append(event.text)

    def on_command_finished(self, event: CommandFinishedEvent) -> None:
        call_id = event.tool_call_id or ""
        content = "".join(self._command_buffers.pop(call_id, []))
        title = self._call_titles.get(call_id, event.tool_name or "shell")
        lines = event.line_count if event.line_count is not None else len(content.splitlines())
        self.transcript.add_tool_result(
            title,
            content,
            tool_name=event.tool_name or "run_command",
            exit_code=event.exit_code,
            line_count=lines,
            ok=event.exit_code in (None, 0),
            call_id=call_id,
        )
        self._reported_commands.add(call_id)
        self._changed()

    def on_tool_result(self, part: ToolReturnPart) -> None:
        if part.tool_call_id in self._reported_commands:
            return
        text = part.model_response_str(wrap_if_error=False)
        exit_code = _extract_exit_code(part.tool_name, part.outcome, text)
        title = self._call_titles.get(part.tool_call_id, part.tool_name)
        ok = part.outcome == "success" and exit_code in (None, 0)
        self.transcript.add_tool_result(
            title,
            text,
            tool_name=part.tool_name,
            exit_code=exit_code,
            line_count=len(text.splitlines()),
            ok=ok,
            call_id=part.tool_call_id,
        )
        self._changed()


def _dispatch_stream_event(display: TranscriptStreamDisplay, event: AgentStreamEvent) -> None:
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


def _text_fragment(style: str, text: str) -> tuple[str, str]:
    return (f"class:{style}", text)


def _copy_to_clipboard(text: str) -> None:
    """Copy text using the system clipboard with an OSC 52 fallback."""
    if not text:
        return
    for command in (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"]):
        if shutil.which(command[0]) is None:
            continue
        with contextlib.suppress(Exception):
            subprocess.run(command, input=text.encode("utf-8"), check=False, timeout=2)
            return
    with contextlib.suppress(Exception):
        payload = base64.b64encode(text.encode("utf-8")).decode("ascii")
        output = get_app().output
        output.write_raw(f"\x1b]52;c;{payload}\x07")
        output.flush()


def _visible_to_char_index(text: str, visual_x: int) -> int:
    """Translate a screen column into a character index within `text`."""
    if visual_x <= 0:
        return 0
    used = 0
    for index, char in enumerate(text):
        width = max(1, get_cwidth(char))
        if used + width > visual_x:
            return index
        used += width
    return len(text)


def _line_text(line: StyledLine) -> str:
    return "".join(text for _, text in line)


def _pad_block_line(line: StyledLine, width: int, entry: TranscriptEntry | None) -> StyledLine:
    """Pad user and assistant lines to `width` so their background renders as a full block."""
    if entry is None or entry.kind not in ("user", "assistant"):
        return line
    used = sum(get_cwidth(text) for _, text in line)
    if used >= width:
        return line
    style = "class:transcript.user.text" if entry.kind == "user" else "class:transcript.assistant"
    return [*line, (style, " " * (width - used))]


def _highlight_line(line: StyledLine, start: int, end: int) -> StyledLine:
    """Apply the selection style to character columns [start, end) of a line."""
    highlighted: StyledLine = []
    cursor = 0
    for style, text in line:
        for char in text:
            next_cursor = cursor + 1
            target_style = (
                "class:transcript.selected" if cursor < end and next_cursor > start else style
            )
            if highlighted and highlighted[-1][0] == target_style:
                highlighted[-1] = (target_style, highlighted[-1][1] + char)
            else:
                highlighted.append((target_style, char))
            cursor = next_cursor
    return highlighted


class _TranscriptLogHandler(logging.Handler):
    """Route WARNING+ logs to the TUI transcript instead of raw stderr."""

    def __init__(self, on_message: Callable[[str], None]) -> None:
        super().__init__(level=logging.WARNING)
        self._on_message = on_message
        self._seen: set[str] = set()

    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record).strip()
        if not msg or msg in self._seen:
            return
        self._seen.add(msg)
        self._on_message(msg)


def _approval_fragments(info: ApprovalPromptInfo) -> StyleAndTextTuples:
    tool = info.call.tool_name
    subject = " ".join(info.subject.splitlines()).strip()
    if len(subject) > 96:
        subject = f"{subject[:93]}..."
    heading = f"Protected Command - `{tool}`" if info.person_only else f"Allow - `{tool}`"
    return [
        _text_fragment("approval.border", " ▎ "),
        _text_fragment("approval.title", heading),
        _text_fragment("approval.border", "\n ▎ "),
        _text_fragment("approval.subject", subject),
    ]


def _approval_hint_fragments(info: ApprovalPromptInfo) -> StyleAndTextTuples:
    tool = info.call.tool_name
    fragments: StyleAndTextTuples = [
        _text_fragment("approval.border", " ▎ "),
        _text_fragment("approval.key.primary", " Enter "),
        _text_fragment("approval.hint", " Allow   "),
    ]
    if not info.person_only:
        fragments.extend(
            [
                _text_fragment("approval.key", " s "),
                _text_fragment("approval.hint", " This target   "),
                _text_fragment("approval.key", " t "),
                _text_fragment("approval.hint", f" All {tool}   "),
            ]
        )
    fragments.extend(
        [
            _text_fragment("approval.key.danger", " Esc "),
            _text_fragment("approval.hint", " Deny   "),
            _text_fragment("approval.key", " d "),
            _text_fragment("approval.hint", " Reason"),
        ]
    )
    return fragments


@dataclass(slots=True)
class PickerState:
    """In-flight bottom-anchored selector state for interactive slash commands."""

    title: str
    items: list[tuple[str, str]]
    index: int = 0
    on_select: Callable[[str], None] = lambda _value: None


class FullScreenTUI:
    """Owns one full-screen prompt-toolkit Application for an interactive session."""

    def __init__(
        self,
        settings: AppSettings,
        *,
        history_path: Path | None = None,
        history: History | None = None,
        permission_state: PermissionSessionState | None = None,
        remembered: set[RememberedApproval] | None = None,
        sessions_dir: Path | None = None,
        run_dir: Path | None = None,
        theme: str = "dark",
    ) -> None:
        self.settings = settings
        self.permission_state = permission_state or PermissionSessionState()
        self.remembered: set[RememberedApproval] = remembered if remembered is not None else set()
        self.synced_refs: set[str] = set()
        self.transcript = TranscriptState()
        self.status = SessionStatusState(settings=settings)
        self.history: list[ModelMessage] = []
        self.session_id: str | None = None
        self.sessions_dir: Path | None = sessions_dir
        effective_run_dir = (
            run_dir
            if run_dir is not None
            else (sessions_dir.parent / "run" if sessions_dir is not None else default_run_dir())
        )
        self._trace = TraceRecorder.for_pid(effective_run_dir)
        self._inspect_server = LiveInspectServer(
            effective_run_dir / f"inspect-{os.getpid()}.sock",
            self.inspect_snapshot,
            run_dir=effective_run_dir,
        )
        self.agent: Agent[Any, str] | None = None
        self.limits: UsageLimits = build_usage_limits(settings.harness)
        self.approver: PromptApprover = self._make_approver()
        self._pending_approval: PendingApproval | None = None
        self._deny_reason_mode = False
        self._busy = False
        self._turn_task: asyncio.Task[None] | None = None
        self._cancel_requested = False
        self._should_exit = False
        self.skip_sync_back = False
        self._theme_name = theme.strip().lower() or "dark"
        self._picker: PickerState | None = None
        self._sandbox_notice: TranscriptEntry | None = None
        self._guard_notice: TranscriptEntry | None = None
        self._guard_reported_this_step = False
        self._show_safeguards = False
        self._current_token: CancellationToken | None = None
        self._spinner_index = 0
        self._spinner_task: asyncio.Task[None] | None = None
        self._stream_refresh_handle: asyncio.TimerHandle | None = None
        self._last_stream_refresh = 0.0
        self._queue: list[str] = []
        self._last_ctrl_c = 0.0
        self._history_path = history_path
        self._history: History = history or self._make_history(history_path)
        self.transcript_control = TranscriptControl(
            self.transcript,
            on_change=self._refresh,
            on_copy=self._copy_selection,
        )
        self.safeguards_control = SafeguardsControl(lambda: self.settings)
        self._build_widgets()
        self.app = self._build_app()
        self._add_welcome()

    def _make_history(self, history_path: Path | None) -> History:
        resolved = history_path or (Path.home() / ".config" / "small-coder" / "history.txt")
        resolved.parent.mkdir(parents=True, exist_ok=True)
        return FileHistory(str(resolved))

    def _add_welcome(self) -> None:
        if self.transcript.entries:
            return
        cwd = self.settings.sandbox.working_dir.name or str(self.settings.sandbox.working_dir)
        agents_md = self.settings.sandbox.working_dir / "AGENTS.md"
        agents_note = " · AGENTS.md loaded" if agents_md.is_file() else ""
        self.transcript.add_notice(
            f"Ready in {cwd} · {self.settings.sandbox.backend} · "
            f"{self.settings.agent.model}{agents_note}\n"
            "Tips: @file to reference · /help or /hotkeys · Ctrl+P safeguards · !cmd for shell",
            tone="dim",
        )

    def set_theme(self, name: str) -> str:
        """Apply a named palette (`dark`, `light`, `high-contrast`) to the live app."""
        normalized = name.strip().lower()
        if normalized not in ("dark", "light", "high-contrast"):
            normalized = "dark"
        self._theme_name = normalized
        self.app.style = build_tui_style(resolve_palette(normalized))
        self._refresh()
        return normalized

    def _build_widgets(self) -> None:
        self.editor = TextArea(
            multiline=True,
            completer=PromptCompleter(self.settings.sandbox.working_dir),
            complete_while_typing=True,
            history=self._history,
            accept_handler=self._on_accept,
            prompt=" ❯ ",
            wrap_lines=True,
            height=Dimension(min=3, max=15),
            style="class:editor",
        )
        if self.editor.control.input_processors is None:
            self.editor.control.input_processors = []
        self.editor.control.input_processors.append(
            ConditionalProcessor(
                AfterInput(
                    "Ask anything, @file, /command, or !shell...",
                    style="class:editor.placeholder",
                ),
                filter=Condition(lambda: not self.editor.buffer.text),
            )
        )
        self.editor.window.dont_extend_height = Always()
        self.approval_control = FormattedTextControl(
            self._approval_fragments_for_control,
            focusable=True,
            show_cursor=False,
        )
        self.approval_content_window = Window(
            self.approval_control,
            wrap_lines=False,
            height=Dimension.exact(2),
            dont_extend_height=True,
            style="class:approval",
        )
        self.approval_hint_window = Window(
            FormattedTextControl(self._approval_hint_for_control),
            wrap_lines=False,
            height=Dimension.exact(1),
            dont_extend_height=True,
            style="class:approval.hint",
        )
        self.approval_panel = HSplit([self.approval_content_window, self.approval_hint_window])
        self.header_window = Window(
            FormattedTextControl(self._header_fragments),
            height=Dimension(min=1, max=4),
            dont_extend_height=True,
            wrap_lines=False,
            style="class:header",
        )
        self.header_rule_window = Window(
            height=1,
            char="─",
            style="class:header.rule",
        )
        self.transcript_window = Window(
            self.transcript_control,
            height=Dimension(weight=1),
            style="class:transcript",
        )
        self.scrollbar_window = Window(
            FormattedTextControl(self._scrollbar_fragments),
            width=1,
            dont_extend_width=True,
            style="class:scrollbar.background",
        )
        self.transcript_pane = VSplit([self.transcript_window, self.scrollbar_window])
        self.queue_banner = Window(
            FormattedTextControl(self._queue_banner_fragments),
            height=1,
            dont_extend_height=True,
            wrap_lines=False,
            style="class:queue.bar",
        )
        self.picker_window = Window(
            FormattedTextControl(self._picker_fragments),
            height=Dimension(min=2, max=8),
            dont_extend_height=True,
            wrap_lines=False,
            style="class:picker",
        )
        self.safeguards_window = Window(
            self.safeguards_control,
            height=Dimension(weight=1),
            style="class:safeguards",
        )
        self.safeguards_footer = Window(
            FormattedTextControl(
                lambda: [
                    _text_fragment(
                        "safeguards.footer",
                        " ↑/↓ · j/k · PgUp/PgDn scroll · Esc / q / Ctrl+P close ",
                    )
                ]
            ),
            height=1,
            style="class:safeguards.footer",
        )
        self.safeguards_panel = HSplit([self.safeguards_window, self.safeguards_footer])
        self.editor_top_rule = Window(
            FormattedTextControl(self._editor_top_rule_fragments),
            height=1,
            style="class:editor.rule",
        )
        self.editor_bottom_rule = Window(height=1, char="─", style="class:editor.rule")
        self.editor_container = HSplit([self.editor_top_rule, self.editor, self.editor_bottom_rule])
        self.footer_window = Window(
            FormattedTextControl(self._footer_fragments),
            height=2,
            style="class:footer",
        )
        self.layout = Layout(
            HSplit(
                [
                    self.header_window,
                    self.header_rule_window,
                    ConditionalContainer(
                        content=self.transcript_pane,
                        filter=Condition(lambda: not self._show_safeguards),
                    ),
                    ConditionalContainer(
                        content=self.safeguards_panel,
                        filter=Condition(lambda: self._show_safeguards),
                    ),
                    ConditionalContainer(
                        content=self.approval_panel,
                        filter=Condition(lambda: self._pending_approval is not None),
                    ),
                    ConditionalContainer(
                        content=self.picker_window,
                        filter=Condition(lambda: self._picker is not None),
                    ),
                    ConditionalContainer(
                        content=self.queue_banner,
                        filter=Condition(lambda: bool(self._queue)),
                    ),
                    FloatContainer(
                        content=self.editor_container,
                        floats=[
                            Float(
                                xcursor=True,
                                ycursor=True,
                                transparent=True,
                                content=CompletionsMenu(
                                    max_height=10,
                                    scroll_offset=1,
                                    extra_filter=has_focus(self.editor.buffer),
                                ),
                            )
                        ],
                    ),
                    self.footer_window,
                ]
            ),
            focused_element=self.editor.window,
        )

    def _approval_fragments_for_control(self) -> StyleAndTextTuples:
        if self._pending_approval is None:
            return []
        return _approval_fragments(self._pending_approval.info)

    def _approval_hint_for_control(self) -> StyleAndTextTuples:
        if self._pending_approval is None:
            return []
        return _approval_hint_fragments(self._pending_approval.info)

    def _term_width(self) -> int:
        try:
            return get_app().output.get_size().columns
        except Exception:
            return shutil.get_terminal_size((100, 24)).columns

    def _header_meta_fragments(self, *, include_title: bool) -> StyleAndTextTuples:
        left: StyleAndTextTuples = (
            [
                _text_fragment("header.accent", " ✦ "),
                _text_fragment("header", "small-coder"),
                _text_fragment("header.dim", f"  v{__version__}"),
            ]
            if include_title
            else [
                _text_fragment("header.banner.bar", " ▎ "),
                _text_fragment("header.dim", f"v{__version__}"),
            ]
        )
        cwd = self.settings.sandbox.working_dir.name or str(self.settings.sandbox.working_dir)
        if len(cwd) > 20:
            cwd = f"{cwd[:17]}..."
        perm = permission_mode_label(self.settings.permissions)
        perm_style = "header.badge.warn" if perm == "full" else "header.badge"
        model = self.settings.agent.model
        right: StyleAndTextTuples = [
            _text_fragment("header.muted", cwd),
            _text_fragment("header.dim", " · "),
            _text_fragment("header.model", model),
            _text_fragment("header.dim", "  "),
            _text_fragment(perm_style, f" {perm} "),
            _text_fragment("header.dim", " "),
        ]
        left_width = sum(get_cwidth(part[1]) for part in left)
        right_width = sum(get_cwidth(part[1]) for part in right)
        gap = self._term_width() - left_width - right_width
        if gap < 2:
            compact_right: StyleAndTextTuples = [
                _text_fragment(perm_style, f" {perm} "),
                _text_fragment("header.dim", " "),
            ]
            compact_gap = (
                self._term_width() - left_width - sum(get_cwidth(part[1]) for part in compact_right)
            )
            if compact_gap < 2:
                return left
            return [*left, _text_fragment("header.dim", " " * compact_gap), *compact_right]
        return [*left, _text_fragment("header.dim", " " * gap), *right]

    def _banner_right_lines(self, available: int) -> tuple[str, str, str]:
        if available < 24:
            return ("", "", "")
        line0_options = (
            "/help · /tools · /settings · /usage · /diffs · /expand · /clear · /exit",
            "/help · /tools · /settings · /usage · /clear · /exit",
            "/help · /tools · /usage · /clear · /exit",
            "/help · /tools · /exit",
        )
        line1_options = (
            "/permissions <strict|read-only|auto|full>",
            "/permissions <strict|auto|full>",
            "/permissions",
        )
        line2_options = (
            "Enter send · ^J newline · Esc stop · ^O output · ^T thinking · ^P safeguards",
            "Enter send · ^J nl · Esc stop · ^O out · ^T think · ^P info",
            "Enter send · Esc stop · ^O/^T/^P",
            "Enter send · Esc stop",
        )
        return (
            next((opt for opt in line0_options if len(opt) <= available), ""),
            next((opt for opt in line1_options if len(opt) <= available), ""),
            next((opt for opt in line2_options if len(opt) <= available), ""),
        )

    def _banner_title_fragments(self) -> StyleAndTextTuples:
        return [_text_fragment("header.banner", _BANNER_TITLE)]

    def _header_fragments(self) -> StyleAndTextTuples:
        width = self._term_width()
        if width < 48:
            return self._header_meta_fragments(include_title=True)
        row_widths = [
            get_cwidth(bar + open_ch + prompt_ch + close_ch)
            + get_cwidth(_BANNER_TITLE if index == 0 else _BANNER_SUBTITLES[index - 1][1])
            for index, (bar, open_ch, prompt_ch, close_ch) in enumerate(_BANNER_ROWS)
        ]
        left_width = max(row_widths) + 2
        right_lines = self._banner_right_lines(width - left_width - 2)
        fragments: StyleAndTextTuples = []
        for index, ((bar, open_ch, prompt_ch, close_ch), used, right) in enumerate(
            zip(_BANNER_ROWS, row_widths, right_lines, strict=True)
        ):
            fragments.append(_text_fragment("header.banner.bar", bar))
            fragments.append(_text_fragment("header.banner.emblem", open_ch))
            if prompt_ch:
                fragments.append(_text_fragment("header.banner.prompt", prompt_ch))
            fragments.append(_text_fragment("header.banner.emblem", close_ch))
            if index == 0:
                fragments.extend(self._banner_title_fragments())
            else:
                sub_style, sub_text = _BANNER_SUBTITLES[index - 1]
                fragments.append(_text_fragment(sub_style, sub_text))
            if right:
                pad = left_width - used
                fragments.append(_text_fragment("header.dim", f"{' ' * pad}│ "))
                fragments.append(_text_fragment("header.muted", right))
            fragments.append(_text_fragment("header.dim", "\n"))
        fragments.extend(self._header_meta_fragments(include_title=False))
        return fragments

    def _editor_top_rule_fragments(self) -> StyleAndTextTuples:
        width = max(10, self._term_width())
        if not self._busy:
            if not self.transcript_control.follow and self.transcript_control.scroll_offset > 0:
                label = f" ↑ {self.transcript_control.scroll_offset}L "
                left_rule = "───"
                right_width = max(1, width - len(left_rule) - len(label))
                return [
                    _text_fragment("editor.rule", left_rule),
                    _text_fragment("editor.status.dim", label),
                    _text_fragment("editor.rule", "─" * right_width),
                ]
            return [_text_fragment("editor.rule", "─" * width)]
        left_rule = "───"
        label = "Working"
        spinner = f" {_SPINNER_FRAMES[self._spinner_index]} "
        status_fragments: StyleAndTextTuples = [
            _text_fragment("editor.status", f"{spinner}{label} ")
        ]
        status_len = len(spinner) + len(label) + 1
        right_width = max(1, width - len(left_rule) - status_len)
        return [
            _text_fragment("editor.rule", left_rule),
            *status_fragments,
            _text_fragment("editor.rule", "─" * right_width),
        ]

    def _scrollbar_fragments(self) -> StyleAndTextTuples:
        height = max(1, self.transcript_control._last_height)
        total = len(self.transcript_control._wrapped)
        if total <= height:
            return [_text_fragment("scrollbar.background", " \n" * (height - 1) + " ")]
        thumb_h = max(1, round((height / total) * height))
        max_start = max(1, total - height)
        top = round((self.transcript_control._visible_start / max_start) * (height - thumb_h))
        rows = [
            _text_fragment("scrollbar.button", "┃")
            if top <= row < top + thumb_h
            else _text_fragment("scrollbar.background", "│")
            for row in range(height)
        ]
        fragments: StyleAndTextTuples = []
        for idx, frag in enumerate(rows):
            if idx:
                fragments.append(_text_fragment("scrollbar.background", "\n"))
            fragments.append(frag)
        return fragments

    def _queue_banner_fragments(self) -> StyleAndTextTuples:
        if not self._queue:
            return []
        preview = self._queue[-1].replace("\n", " ").strip()
        if len(preview) > 48:
            preview = preview[:45] + "..."
        return [
            _text_fragment(
                "queue.bar",
                f" Queued ({len(self._queue)}): {preview} · Alt+Up edit · Esc cancel ",
            )
        ]

    def _picker_fragments(self) -> StyleAndTextTuples:
        picker = self._picker
        if picker is None:
            return []
        fragments: StyleAndTextTuples = [
            _text_fragment("picker.title", f" {picker.title} "),
            _text_fragment("picker.hint", " ↑/↓ · Enter select · Esc cancel\n"),
        ]
        visible_start = max(0, picker.index - 5)
        for idx, (value, desc) in enumerate(picker.items[visible_start : visible_start + 6]):
            real_idx = visible_start + idx
            selected = real_idx == picker.index
            marker = " ▸ " if selected else "   "
            style = "picker.selected" if selected else "picker"
            line = f"{marker}{value}" + (f"  — {desc}" if desc else "")
            if idx:
                fragments.append(_text_fragment("picker", "\n"))
            fragments.append(_text_fragment(style, line))
        return fragments

    def _footer_fragments(self) -> StyleAndTextTuples:
        width = max(20, self._term_width())
        meta, usage = format_footer_lines(
            self.status,
            width=width,
            scrolled=not self.transcript_control.follow,
        )
        window = max(1, self.status.settings.agent.context_window)
        ctx_pct = min(100, round((self.status.last_context_tokens / window) * 100))
        ctx_token = f"ctx {ctx_pct}%"
        ctx_style = _context_pct_style(ctx_pct)
        ctx_display = f"ctx {_context_bar(ctx_pct)} {ctx_pct}%"
        if len(meta) - len(ctx_token) + len(ctx_display) > width or width < 88:
            ctx_display = ctx_token
        if ctx_token in meta:
            before, after = meta.split(ctx_token, 1)
            meta_fragments: StyleAndTextTuples = [
                _text_fragment("footer", before),
                _text_fragment(ctx_style, ctx_display),
                _text_fragment("footer", after),
            ]
        else:
            meta_fragments = [_text_fragment("footer", meta)]
        return [
            *meta_fragments,
            _text_fragment("footer.dim", "\n" + usage),
        ]

    def _build_app(self) -> Application[str]:
        last_size: tuple[int, int] | None = None

        def _on_before_render(app: Application[str]) -> None:
            nonlocal last_size
            size = app.output.get_size()
            current = (size.rows, size.columns)
            if last_size is not None and current != last_size:
                self.transcript_control.invalidate()
                self.safeguards_control.invalidate()
                app.renderer.clear()
            last_size = current

        return Application(
            layout=self.layout,
            key_bindings=self._build_key_bindings(),
            style=build_tui_style(resolve_palette(self._theme_name)),
            full_screen=True,
            mouse_support=True,
            before_render=_on_before_render,
        )

    def _build_key_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        approval_active = Condition(
            lambda: self._pending_approval is not None and not self._deny_reason_mode
        )
        safeguards_active = Condition(lambda: self._show_safeguards)
        picker_active = Condition(lambda: self._picker is not None)
        editor_focus = (
            has_focus(self.editor.buffer) & ~approval_active & ~safeguards_active & ~picker_active
        )
        approval_focus = approval_active & ~safeguards_active & ~picker_active

        @kb.add("enter", filter=editor_focus)
        def _submit(event: KeyPressEvent) -> None:
            event.current_buffer.validate_and_handle()

        @kb.add("c-j", filter=editor_focus)
        def _newline(event: KeyPressEvent) -> None:
            event.current_buffer.insert_text("\n")

        @kb.add("c-o")
        def _toggle_outputs(_event: KeyPressEvent) -> None:
            self.transcript.toggle_tool_outputs()
            self._refresh()

        @kb.add("c-t")
        def _toggle_thinking(_event: KeyPressEvent) -> None:
            self.transcript.toggle_thinking()
            self._refresh()

        @kb.add("c-p")
        def _toggle_safeguards(_event: KeyPressEvent) -> None:
            self.toggle_safeguards()

        @kb.add("c-g", filter=editor_focus)
        def _external_editor(_event: KeyPressEvent) -> None:
            asyncio.create_task(self._open_external_editor())

        @kb.add("c-f", filter=editor_focus)
        def _find_prompt(_event: KeyPressEvent) -> None:
            self.editor.buffer.text = "/find "
            self.editor.buffer.cursor_position = len(self.editor.buffer.text)
            self._refresh()

        @kb.add("escape", "up", filter=editor_focus)
        def _recall_queued(_event: KeyPressEvent) -> None:
            if not self._queue:
                return
            recalled = self._queue.pop()
            self.editor.buffer.text = recalled
            self.editor.buffer.cursor_position = len(recalled)
            self._refresh()

        @kb.add("escape", Keys.PageUp)
        def _jump_prev_user(_event: KeyPressEvent) -> None:
            self.transcript_control.jump_to_user(-1)
            self._refresh()

        @kb.add("escape", Keys.PageDown)
        def _jump_next_user(_event: KeyPressEvent) -> None:
            self.transcript_control.jump_to_user(1)
            self._refresh()

        @kb.add("up", filter=picker_active)
        @kb.add("k", filter=picker_active)
        def _picker_up(_event: KeyPressEvent) -> None:
            if self._picker is not None and self._picker.items:
                self._picker.index = (self._picker.index - 1) % len(self._picker.items)
                self._refresh()

        @kb.add("down", filter=picker_active)
        @kb.add("j", filter=picker_active)
        def _picker_down(_event: KeyPressEvent) -> None:
            if self._picker is not None and self._picker.items:
                self._picker.index = (self._picker.index + 1) % len(self._picker.items)
                self._refresh()

        @kb.add("enter", filter=picker_active)
        def _picker_select(_event: KeyPressEvent) -> None:
            picker = self._picker
            if picker is None or not picker.items:
                return
            value, _ = picker.items[picker.index]
            self._picker = None
            picker.on_select(value)
            self._refresh()

        @kb.add("escape", filter=picker_active)
        @kb.add("q", filter=picker_active)
        def _picker_cancel(_event: KeyPressEvent) -> None:
            self._picker = None
            self._refresh()

        @kb.add("up", filter=safeguards_active)
        @kb.add("k", filter=safeguards_active)
        def _safeguards_up(_event: KeyPressEvent) -> None:
            self.safeguards_control.scroll_up(1)
            self._refresh()

        @kb.add("down", filter=safeguards_active)
        @kb.add("j", filter=safeguards_active)
        def _safeguards_down(_event: KeyPressEvent) -> None:
            self.safeguards_control.scroll_down(1)
            self._refresh()

        @kb.add("pageup", filter=safeguards_active)
        def _safeguards_page_up(_event: KeyPressEvent) -> None:
            self.safeguards_control.scroll_up(8)
            self._refresh()

        @kb.add("pagedown", filter=safeguards_active)
        def _safeguards_page_down(_event: KeyPressEvent) -> None:
            self.safeguards_control.scroll_down(8)
            self._refresh()

        @kb.add(Keys.ScrollUp, filter=safeguards_active)
        def _safeguards_wheel_up(_event: KeyPressEvent) -> None:
            self.safeguards_control.scroll_up(3)
            self._refresh()

        @kb.add(Keys.ScrollDown, filter=safeguards_active)
        def _safeguards_wheel_down(_event: KeyPressEvent) -> None:
            self.safeguards_control.scroll_down(3)
            self._refresh()

        @kb.add("q", filter=safeguards_active)
        def _close_safeguards(_event: KeyPressEvent) -> None:
            self._show_safeguards = False
            self._refresh()

        @kb.add("pageup")
        def _scroll_up(_event: KeyPressEvent) -> None:
            self.transcript_control.scroll_up(10)
            self._refresh()

        @kb.add("pagedown")
        def _scroll_down(_event: KeyPressEvent) -> None:
            self.transcript_control.scroll_down(10)
            self._refresh()

        @kb.add(Keys.ScrollUp)
        def _wheel_up(_event: KeyPressEvent) -> None:
            self.transcript_control.scroll_up(3)
            self._refresh()

        @kb.add(Keys.ScrollDown)
        def _wheel_down(_event: KeyPressEvent) -> None:
            self.transcript_control.scroll_down(3)
            self._refresh()

        @kb.add("c-home")
        def _scroll_top(_event: KeyPressEvent) -> None:
            self.transcript_control.follow = False
            self.transcript_control.scroll_offset = max(
                0, len(self.transcript_control._wrapped) - self.transcript_control._last_height
            )
            self._refresh()

        @kb.add("c-end")
        def _scroll_bottom(_event: KeyPressEvent) -> None:
            self.transcript_control.scroll_to_bottom()
            self._refresh()

        @kb.add("escape")
        def _escape(_event: KeyPressEvent) -> None:
            if self._show_safeguards:
                self._show_safeguards = False
                self._refresh()
                return
            if self._pending_approval is not None:
                if self._deny_reason_mode:
                    self._deny_reason_mode = False
                self._resolve_approval(ApprovalOutcome(approved=False, reason="Denied by user."))
                return
            if self._busy:
                self._cancel_turn()
                return
            if self.editor.buffer.text:
                self.editor.buffer.reset()

        @kb.add("c-c")
        def _ctrl_c(_event: KeyPressEvent) -> None:
            self._handle_ctrl_c()

        @kb.add("c-d")
        def _ctrl_d(_event: KeyPressEvent) -> None:
            if not self.editor.buffer.text and self._pending_approval is None:
                self._request_exit()

        @kb.add("enter", filter=approval_focus)
        @kb.add("y", filter=approval_focus)
        @kb.add("s", filter=approval_focus)
        @kb.add("t", filter=approval_focus)
        @kb.add("n", filter=approval_focus)
        def _approval_key(event: KeyPressEvent) -> None:
            if self._pending_approval is None:
                return
            outcome = _approval_choice_for_key(
                event.data, person_only=self._pending_approval.info.person_only
            )
            if outcome is not None:
                self._resolve_approval(outcome)

        @kb.add("d", filter=approval_focus)
        def _approval_deny_reason(_event: KeyPressEvent) -> None:
            if self._pending_approval is None:
                return
            self._deny_reason_mode = True
            self.editor.buffer.reset()
            self.transcript.add_notice("Deny reason — Enter submit · Esc cancel.", tone="dim")
            self._refresh()
            self.app.layout.focus(self.editor.buffer)

        return kb

    def _handle_ctrl_c(self) -> None:
        if self.editor.buffer.text and self._pending_approval is None:
            self.editor.buffer.reset()
            self._last_ctrl_c = 0.0
            self._refresh()
            return
        now = time.monotonic()
        if now - self._last_ctrl_c <= 1.5:
            self._request_exit()
            return
        self._last_ctrl_c = now
        self.transcript.add_notice("Press Ctrl+C again to exit.", tone="dim")
        self._refresh()

    def _request_exit(self) -> None:
        if self._busy:
            self._should_exit = True
            self._cancel_turn()
            return
        self.app.exit()

    def toggle_safeguards(self) -> bool:
        """Toggle the Ctrl+P small-model safeguards view."""
        self._show_safeguards = not self._show_safeguards
        if self._show_safeguards:
            self.safeguards_control.reset_scroll()
        self._refresh()
        return self._show_safeguards

    def _refresh(self) -> None:
        self._last_stream_refresh = time.monotonic()
        self.transcript_control.invalidate()
        self.safeguards_control.invalidate()
        with contextlib.suppress(Exception):
            self.app.invalidate()

    def _cancel_stream_refresh(self) -> None:
        if self._stream_refresh_handle is not None:
            self._stream_refresh_handle.cancel()
            self._stream_refresh_handle = None

    def _schedule_stream_refresh(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_stream_refresh
        if elapsed >= _STREAM_REFRESH_INTERVAL:
            self._cancel_stream_refresh()
            self._refresh()
            return
        if self._stream_refresh_handle is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._refresh()
            return
        delay = _STREAM_REFRESH_INTERVAL - elapsed

        def _flush() -> None:
            self._stream_refresh_handle = None
            self._refresh()

        self._stream_refresh_handle = loop.call_later(delay, _flush)

    def _on_accept(self, buffer: Buffer) -> bool:
        text = buffer.text.strip()
        if self._deny_reason_mode:
            self._deny_reason_mode = False
            reason = text or "Denied by user."
            self._resolve_approval(ApprovalOutcome(approved=False, reason=reason))
            return False
        if not text:
            return False
        if text.startswith("/"):
            self._handle_slash(text)
            return False
        if text.startswith("!"):
            send_to_model = not text.startswith("!!")
            cmd = text[2:].strip() if not send_to_model else text[1:].strip()
            if cmd:
                asyncio.create_task(self._run_shell_shortcut(cmd, send_to_model=send_to_model))
            return False
        if self._busy:
            self._queue.append(text)
            self.transcript.add_notice(f"Queued: {text}", tone="dim")
            self._refresh()
            return False
        self._start_turn(text)
        return False

    async def _open_external_editor(self) -> None:
        editor_cmd = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
        current = self.editor.buffer.text
        with tempfile.NamedTemporaryFile("w+", suffix=".md", delete=False) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(current)
        try:
            await run_in_terminal(lambda: subprocess.run([editor_cmd, str(tmp_path)], check=False))
            edited = tmp_path.read_text(encoding="utf-8")
            self.editor.buffer.text = edited.rstrip("\n")
            self.editor.buffer.cursor_position = len(self.editor.buffer.text)
        except OSError as exc:
            self.transcript.add_notice(f"External editor failed: {exc}", tone="error")
        finally:
            tmp_path.unlink(missing_ok=True)
            self._refresh()

    async def _run_shell_shortcut(self, command: str, *, send_to_model: bool) -> None:
        self.transcript.add_tool_call("run_command", command, call_id="")
        self._refresh()
        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                cwd=self.settings.sandbox.working_dir,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            stdout, _ = await proc.communicate()
            output = stdout.decode("utf-8", errors="replace").strip()
            code = proc.returncode or 0
        except OSError as exc:
            output = str(exc)
            code = 1
        self.transcript.add_tool_result(
            "run_command",
            output or f"[exit code: {code}]",
            tool_name="run_command",
            exit_code=code,
            ok=code == 0,
        )
        self._refresh()
        if send_to_model and not self._busy:
            snippet = output[:4000] if output else "(no output)"
            self._start_turn(f"I ran `{command}` (exit {code}). Output:\n```\n{snippet}\n```")

    def _start_turn(self, prompt: str) -> None:
        self.transcript.add_user(prompt)
        self.transcript.start_thinking()
        self._busy = True
        self._cancel_requested = False
        self._current_token = CancellationToken()
        self._start_spinner()
        self._turn_task = asyncio.create_task(self._run_turn(prompt))
        self._refresh()

    def _start_spinner(self) -> None:
        if self._spinner_task is not None and not self._spinner_task.done():
            return
        with contextlib.suppress(RuntimeError):
            self._spinner_task = asyncio.create_task(self._spin())

    def _stop_spinner(self) -> None:
        task = self._spinner_task
        self._spinner_task = None
        if task is not None and not task.done():
            task.cancel()

    async def _spin(self) -> None:
        try:
            while self._busy:
                self._spinner_index = (self._spinner_index + 1) % len(_SPINNER_FRAMES)
                self._refresh()
                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            pass

    async def _run_turn(self, prompt: str) -> None:
        agent = self.agent
        if agent is None:
            self.transcript.add_notice("No agent configured.", tone="error")
            self._busy = False
            self._stop_spinner()
            self._refresh()
            return
        started = time.perf_counter()
        token = self._current_token
        self._trace.record("turn_start", prompt=prompt[:240], history_len=len(self.history))
        try:
            result = await agent.run(
                prompt,
                message_history=self.history or None,
                usage_limits=self.limits,
                cancellation_token=token,
                event_stream_handler=self._stream_events,
                workspace=self.status.active_workspace_ref,
            )
        except (RunCancelled, asyncio.CancelledError):
            self._trace.record("turn_cancelled")
            self.transcript.add_notice("Turn cancelled (Esc).", tone="ok")
        except (ModelAPIError, UsageLimitExceeded, UserError, PluginError) as exc:
            err_msg = _error_text(exc, self.settings)
            self._trace.record("turn_error", error=err_msg)
            self.transcript.add_notice(err_msg, tone="error")
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            self._trace.record("turn_error", error=err_msg)
            self.transcript.add_notice(f"Unexpected error: {err_msg}", tone="error")
        else:
            elapsed = time.perf_counter() - started
            self.status.session_usage.incr(result.usage)
            usage = result.usage
            self.history = list(result.all_messages())
            self.status.last_context_tokens = _current_context_tokens(
                self.history, usage.input_tokens
            )
            self.status.last_turn_summary = format_usage_summary(usage, elapsed)
            self._trace.record(
                "turn_end",
                elapsed_s=round(elapsed, 2),
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                context_tokens=self.status.last_context_tokens,
            )
            self._persist_session()
        finally:
            self._finish_turn()

    def _finish_turn(self) -> None:
        self._busy = False
        self.status.live_status = ""
        self._sandbox_notice = None
        self._guard_notice = None
        self._guard_reported_this_step = False
        self._stop_spinner()
        self._turn_task = None
        self._current_token = None
        if self._should_exit:
            self._should_exit = False
            self.transcript.seal_streaming()
            self._refresh()
            self.app.exit()
            return
        if self._cancel_requested:
            self._cancel_requested = False
            self._restore_queue_to_editor()
        elif self._queue:
            next_prompt = self._queue.pop(0)
            self._start_turn(next_prompt)
            return
        self.transcript.seal_streaming()
        self._refresh()

    def _restore_queue_to_editor(self) -> None:
        if not self._queue:
            return
        self.editor.buffer.text = "\n".join(self._queue)
        self._queue.clear()
        self.editor.buffer.cursor_position = len(self.editor.buffer.text)

    def _cancel_turn(self) -> None:
        self._cancel_requested = True
        if self._current_token is not None:
            self._current_token.cancel()
        if self._turn_task is not None and not self._turn_task.done():
            self._turn_task.cancel()

    async def _stream_events(self, ctx: Any, events: AsyncIterable[AgentStreamEvent]) -> None:
        _ = ctx
        display = TranscriptStreamDisplay(
            self.transcript,
            self._schedule_stream_refresh,
            on_rejected_cb=self._on_stream_rejected,
        )
        try:
            async for event in events:
                if isinstance(event, FunctionToolCallEvent):
                    self._trace.record(
                        "tool_call",
                        tool=event.part.tool_name,
                        args=str(event.part.args)[:200],
                    )
                elif isinstance(event, FunctionToolResultEvent):
                    self._trace.record(
                        "tool_result",
                        tool=event.part.tool_name,
                        preview=str(getattr(event.part, "content", ""))[:200],
                    )
                _dispatch_stream_event(display, event)
        finally:
            self._cancel_stream_refresh()
            self.transcript.seal_streaming()
            self._refresh()

    def _on_workspace_ref(self, ref: WorkspaceRef) -> None:
        self.status.active_workspace_ref = ref
        self._refresh()

    def _on_sandbox_status(self, message: str) -> None:
        self._trace.record("sandbox_status", message=message)
        if self._sandbox_notice is not None and self._sandbox_notice in self.transcript.entries:
            self._sandbox_notice.text = message
        else:
            self._sandbox_notice = self.transcript.add_notice(message, tone="dim")
        self._refresh()

    def _upsert_guard_notice(self, message: str, details: str | None = None) -> None:
        if self._guard_notice is not None and self._guard_notice in self.transcript.entries:
            self._guard_notice.text = message
            if details is not None:
                self._guard_notice.body = details
        else:
            self._guard_notice = self.transcript.add_notice(message, tone="info")
            if details is not None:
                self._guard_notice.body = details

    def _on_live_status(self, message: str) -> None:
        self.status.live_status = message
        self._guard_reported_this_step = True
        self._upsert_guard_notice(message)
        self._refresh()

    def _on_guard_event(self, summary: str, details: str) -> None:
        self._trace.record("guard", summary=summary, details=details[:400])
        self.status.live_status = summary
        self._guard_reported_this_step = True
        self._upsert_guard_notice(summary, details)
        # Seal this guard notice so any subsequent guard in the same turn gets its own line.
        self._guard_notice = None
        self._refresh()

    def _on_stream_rejected(self) -> None:
        if self._guard_reported_this_step:
            self._guard_reported_this_step = False
            return
        if self._guard_notice is None or self._guard_notice not in self.transcript.entries:
            self._upsert_guard_notice("Guard triggered — retrying...")

    def _copy_selection(self, text: str) -> None:
        _copy_to_clipboard(text)
        self._refresh()

    def _make_approver(self) -> PromptApprover:
        async def approve(request: ApprovalPromptInfo) -> ApprovalOutcome:
            loop = asyncio.get_running_loop()
            pending = PendingApproval(info=request, future=loop.create_future())
            self._pending_approval = pending
            self._refresh()
            with contextlib.suppress(Exception):
                self.app.layout.focus(self.approval_control)
            try:
                return await pending.future
            finally:
                self._pending_approval = None
                self._deny_reason_mode = False
                self._refresh()
                with contextlib.suppress(Exception):
                    self.app.layout.focus(self.editor.buffer)

        return approve

    def _resolve_approval(self, outcome: ApprovalOutcome) -> None:
        if self._pending_approval is None:
            return
        future = self._pending_approval.future
        if not future.done():
            future.set_result(outcome)
        self._refresh()

    def _handle_slash(self, text: str) -> None:
        parts = text.strip().split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        if cmd in ("/exit", "/quit", "/exit!"):
            self.skip_sync_back = _is_no_sync_exit(cmd, arg)
            self._request_exit()
            return
        if cmd == "/help":
            self.transcript.add_notice(_HELP_TEXT, tone="dim")
        elif cmd == "/tools":
            tools = ", ".join(sorted(CORE_TOOL_NAMES))
            extra = " (plus plugin tools)" if self.settings.plugins.allow_extra_tools else ""
            self.transcript.add_notice(f"{tools}{extra}", tone="dim")
        elif cmd == "/settings":
            self.transcript.add_notice(
                f"model={self.settings.agent.model}  sandbox={self.settings.sandbox.backend}  "
                f"permissions={permission_mode_label(self.settings.permissions)}  "
                f"context_window={self.settings.agent.context_window}",
                tone="dim",
            )
        elif cmd == "/usage":
            summary = format_usage_summary(self.status.session_usage, 0.0)
            self.transcript.add_notice(f"Session usage: {summary}", tone="dim")
        elif cmd == "/compact":
            self._compact_history()
        elif cmd == "/clear":
            self.history.clear()
            self.transcript.clear()
        elif cmd == "/new":
            self._new_session()
        elif cmd == "/resume":
            self._resume_session(arg)
        elif cmd == "/sessions":
            self._show_sessions()
        elif cmd == "/permissions":
            self._set_permissions(arg)
        elif cmd == "/theme":
            if arg:
                chosen = self.set_theme(arg)
                self.transcript.add_notice(f"Theme set to {chosen}.", tone="dim")
            else:
                self._picker = PickerState(
                    title="Select Theme",
                    items=[
                        ("dark", "Warm graphite dark theme"),
                        ("light", "Light terminal theme"),
                        ("high-contrast", "High-contrast dark theme"),
                    ],
                    on_select=self._apply_theme_choice,
                )
        elif cmd == "/find":
            if not arg:
                self.transcript.add_notice("Usage: /find <query>", tone="dim")
            elif not self.transcript_control.find_text(arg):
                self.transcript.add_notice(f"No match for {arg!r}.", tone="dim")
        elif cmd == "/hotkeys":
            self.transcript.add_notice(
                "Shortcuts: Enter send · Ctrl+J newline · Ctrl+G external editor · "
                "Ctrl+F find · Alt+PgUp/PgDn jump prompt · Alt+Up recall queued · "
                "Ctrl+O expand tools · Ctrl+T thinking · Ctrl+P safeguards · Esc stop",
                tone="dim",
            )
        elif cmd == "/expand":
            expanded = self.transcript.toggle_tool_outputs()
            state = "expanded" if expanded else "collapsed"
            self.transcript.add_notice(f"Tool output {state}.", tone="dim")
        elif cmd == "/diffs":
            self._show_diffs()
        elif cmd == "/sandbox":
            self._show_sandbox()
        elif cmd == "/sync-back":
            if not needs_project_sync(self.settings.sandbox):
                self.transcript.add_notice(
                    "Sync-back is only needed for unmounted sandboxes (apple-container, smol).",
                    tone="dim",
                )
            elif self.status.active_workspace_ref is None:
                self.transcript.add_notice("No active sandbox container yet.", tone="dim")
            else:
                self.transcript.add_notice("Syncing changes from sandbox...", tone="dim")
                asyncio.create_task(self._sync_back())
        else:
            self.transcript.add_notice(
                f"Unknown command {cmd!r}. Type /help for commands.", tone="error"
            )
        self._refresh()

    def _apply_theme_choice(self, name: str) -> None:
        chosen = self.set_theme(name)
        self.transcript.add_notice(f"Theme set to {chosen}.", tone="dim")

    def _diff_titles(self) -> list[str]:
        """Return unique modified file titles from recorded diffs, preserving order."""
        titles: list[str] = []
        for entry in self.transcript.entries:
            if entry.kind == "diff" and entry.title not in titles:
                titles.append(entry.title)
        return titles

    def _show_diffs(self) -> None:
        """Summarize recorded diffs and list the modified file paths."""
        titles = self._diff_titles()
        if not titles:
            self.transcript.add_notice("No file diffs recorded yet.", tone="dim")
            return
        shown, extra = titles[:_MAX_DIFF_LISTING], len(titles) - _MAX_DIFF_LISTING
        listing = ", ".join(shown)
        if extra > 0:
            listing = f"{listing} (+{extra} more)"
        self.transcript.add_notice(
            f"{len(titles)} diff(s) recorded: {listing} · press Ctrl+O to expand/collapse.",
            tone="dim",
        )

    def _show_sandbox(self) -> None:
        """Summarize the active sandbox backend, container, and mount settings."""
        sandbox = self.settings.sandbox
        ref = self.status.active_workspace_ref
        lines = [f"backend={sandbox.backend}"]
        if sandbox.backend != "local":
            lines.append(f"image={sandbox.image}")
        lines.append(f"container={ref.id if ref is not None else 'none'}")
        lines.append(
            f"mount={sandbox.mount_project}  read_only={sandbox.read_only}  "
            f"internet={sandbox.allow_internet_access}"
        )
        synced = (
            "yes" if ref is not None and f"{ref.provider}:{ref.id}" in self.synced_refs else "no"
        )
        lines.append(f"synced={synced}")
        self.transcript.add_notice("  ".join(lines), tone="dim")

    def _compact_history(self) -> None:
        """Compact the conversation history and show a notice."""
        from small_coder.core.agent import compact_history

        compacted, removed = compact_history(self.history, self.settings)
        if removed == 0:
            self.transcript.add_notice("Nothing to compact.", tone="dim")
            return
        self.history = compacted
        est_chars = sum(
            len(str(getattr(part, "content", "")))
            for msg in compacted
            for part in getattr(msg, "parts", ())
        )
        self.status.last_context_tokens = est_chars // 4
        self.transcript.add_notice(f"Compacted {removed} message(s)/tool result(s).", tone="dim")

    def _persist_session(self) -> None:
        """Write the active session to disk, creating an id on first save."""
        if self.session_id is None:
            self.session_id = sessions_store.new_session_id()
        ref = self.status.active_workspace_ref
        ws_ref = {"provider": ref.provider, "id": ref.id} if ref is not None else None
        sessions_store.save_session(
            self.session_id,
            list(self.history),
            working_dir=self.settings.sandbox.working_dir,
            model=self.settings.agent.model,
            session_usage=self.status.session_usage,
            workspace_ref=ws_ref,
            sessions_dir=self.sessions_dir,
        )

    def _resume_session(self, arg: str) -> None:
        """Restore a saved session's history and status into this TUI."""
        session_id = arg.strip() or sessions_store.latest_session_id(sessions_dir=self.sessions_dir)
        if session_id is None:
            self.transcript.add_notice("No saved sessions yet.", tone="warning")
            return
        record = sessions_store.load_session(session_id, sessions_dir=self.sessions_dir)
        if record is None:
            self.transcript.add_notice(f"Session {session_id!r} not found.", tone="error")
            return
        self.session_id = record.session_id
        self.history = list(record.history)
        self.status.session_usage = record.meta.session_usage
        self._add_welcome()
        self.transcript.add_notice(f"Restored session {record.session_id}.", tone="info")
        self._refresh()

    def _show_sessions(self) -> None:
        """List saved sessions and open an interactive resume picker."""
        records = sessions_store.list_sessions(sessions_dir=self.sessions_dir)
        if not records:
            self.transcript.add_notice("No saved sessions yet.", tone="warning")
            return
        items: list[tuple[str, str]] = []
        for meta in records:
            usage = format_usage_summary(meta.session_usage, 0.0)
            self.transcript.add_notice(
                f"{meta.session_id}  {meta.updated_at:.0f}  {usage}",
                tone="dim",
            )
            items.append((meta.session_id, usage))
        self._picker = PickerState(
            title="Resume Session",
            items=items,
            on_select=lambda sid: self._resume_session(sid),
        )

    def _new_session(self) -> None:
        """Wipe context, usage, and session permissions to start a fresh session."""
        self.history.clear()
        self.session_id = None
        self.transcript.clear()
        self._queue.clear()
        self.status.session_usage = RunUsage()
        self.status.last_context_tokens = 0
        self.status.last_turn_summary = ""
        self.status.live_status = ""
        self._sandbox_notice = None
        self._guard_notice = None
        self._guard_reported_this_step = False
        self.remembered.clear()
        self.permission_state.remembered_targets.clear()
        self.permission_state.allowed_exact_calls.clear()
        self.permission_state.allowed_tools.clear()
        if self.agent is not None:
            self.agent = build_agent(
                self.settings,
                approver=self.approver,
                remembered=self.remembered,
                permission_state=self.permission_state,
                on_workspace_ref=self._on_workspace_ref,
                on_sandbox_status=self._on_sandbox_status,
                on_status=self._on_live_status,
                on_guard=self._on_guard_event,
                synced_refs=self.synced_refs,
            )
        self._add_welcome()
        self.transcript.add_notice("Started a new session.", tone="dim")

    def _set_permissions(self, arg: str) -> None:
        if arg == "yolo":
            updated_perms = self.settings.permissions.model_copy(update={"no_permission": True})
        elif arg in _PERMISSION_MODES:
            mode, ask_every_tool = _PERMISSION_MODES[arg]
            updated_perms = self.settings.permissions.model_copy(
                update={"mode": mode, "ask_every_tool": ask_every_tool, "no_permission": False}
            )
        else:
            self.transcript.add_notice(
                "Usage: /permissions <strict|read-only|auto|full|yolo>", tone="error"
            )
            if not arg:
                self._picker = PickerState(
                    title="Select Permission Mode",
                    items=[
                        ("strict", "Ask before every tool call"),
                        ("read-only", "Allow reads, ask for writes/shell"),
                        ("auto", "Auto-approve safe edits, ask shell"),
                        ("full", "Allow all workspace actions"),
                        ("yolo", "Skip all permission checks"),
                    ],
                    on_select=lambda val: self._set_permissions(val),
                )
            return
        self.settings = self.settings.model_copy(update={"permissions": updated_perms})
        self.status.settings = self.settings
        self.agent = build_agent(
            self.settings,
            approver=self.approver,
            remembered=self.remembered,
            permission_state=self.permission_state,
            on_workspace_ref=self._on_workspace_ref,
            on_sandbox_status=self._on_sandbox_status,
            on_status=self._on_live_status,
            on_guard=self._on_guard_event,
            synced_refs=self.synced_refs,
        )
        self.transcript.add_notice(f"Permission mode set to {arg}.", tone="dim")

    async def _sync_back(self) -> None:
        ref = self.status.active_workspace_ref
        if ref is None:
            return
        syncer = build_workspace_ref_syncer(self.settings.sandbox)
        try:
            files = await syncer(ref)
        except Exception as exc:
            self.transcript.add_notice(f"Sync-back failed: {exc}", tone="error")
        else:
            msg = format_sync_back_summary(
                files, show_files=self.settings.sandbox.show_synced_files
            )
            self.transcript.add_notice(msg, tone="ok" if files else "dim")
        self._refresh()

    @contextlib.contextmanager
    def _capture_tui_logs(self) -> Generator[None]:
        """Prevent logging/warnings from writing raw text to stderr over the TUI."""

        def _emit(msg: str) -> None:
            self.transcript.add_notice(msg, tone="dim")
            self._schedule_stream_refresh()

        handler = _TranscriptLogHandler(_emit)
        root = logging.getLogger()
        root.addHandler(handler)
        logging.captureWarnings(True)
        try:
            yield
        finally:
            logging.captureWarnings(False)
            root.removeHandler(handler)

    def inspect_snapshot(self, section: str = "all") -> dict[str, Any]:
        """Return a read-only JSON-serializable snapshot for live debugging."""
        ref = self.status.active_workspace_ref
        state = {
            "live": True,
            "pid": os.getpid(),
            "busy": self._busy,
            "live_status": self.status.live_status,
            "session_id": self.session_id,
            "model": self.settings.agent.model,
            "backend": self.settings.sandbox.backend,
            "working_dir": str(self.settings.sandbox.working_dir),
            "context_tokens": self.status.last_context_tokens,
            "context_window": self.settings.agent.context_window,
            "history_len": len(self.history),
            "session_usage": {
                "input_tokens": self.status.session_usage.input_tokens,
                "output_tokens": self.status.session_usage.output_tokens,
                "requests": self.status.session_usage.requests,
                "tool_calls": self.status.session_usage.tool_calls,
            },
            "sandbox_ref": {"provider": ref.provider, "id": ref.id} if ref is not None else None,
        }
        if section == "state":
            return {"state": state}
        if section == "transcript":
            return {"transcript": self._transcript_snapshot()}
        if section == "history":
            return {"history": summarize_history(self.history)}
        if section == "trace":
            return {"trace": read_recent_trace(self._trace.path, limit=40)}
        return {
            "state": state,
            "transcript": self._transcript_snapshot(),
            "history": summarize_history(self.history),
            "trace": read_recent_trace(self._trace.path, limit=30),
        }

    def _transcript_snapshot(self) -> list[dict[str, Any]]:
        return [
            {
                "kind": entry.kind,
                "title": entry.title,
                "tool_name": entry.tool_name,
                "text": entry.text[:200],
                "body": entry.body[:300],
                "ok": entry.ok,
                "exit_code": entry.exit_code,
            }
            for entry in self.transcript.entries[-30:]
        ]

    async def run(self) -> None:
        await self._inspect_server.start()
        try:
            with self._capture_tui_logs():
                await self.app.run_async()
        finally:
            await self._inspect_server.stop()


async def run_fullscreen_repl(
    settings: AppSettings,
    *,
    agent: Agent[Any, str] | None = None,
    permission_state: PermissionSessionState | None = None,
    remembered: set[RememberedApproval] | None = None,
    history_path: Path | None = None,
    resume: str | None = None,
    sessions_dir: Path | None = None,
    theme: str = "dark",
) -> None:
    """Run an interactive full-screen TUI session until exit."""
    tui = FullScreenTUI(
        settings,
        history_path=history_path,
        permission_state=permission_state,
        remembered=remembered,
        sessions_dir=sessions_dir,
        theme=theme,
    )
    if resume is not None:
        tui._resume_session(resume)
    if agent is None:
        tui.agent = build_agent(
            settings,
            approver=tui.approver,
            remembered=tui.remembered,
            permission_state=tui.permission_state,
            on_workspace_ref=tui._on_workspace_ref,
            on_sandbox_status=tui._on_sandbox_status,
            on_status=tui._on_live_status,
            on_guard=tui._on_guard_event,
            synced_refs=tui.synced_refs,
        )
    else:
        tui.agent = agent
    try:
        await tui.run()
    finally:
        ref = tui.status.active_workspace_ref
        if ref is not None:
            if needs_project_sync(settings.sandbox) and not tui.skip_sync_back:
                syncer = build_workspace_ref_syncer(settings.sandbox)
                try:
                    files = await syncer(ref)
                except Exception as exc:
                    print(f"Sync-back failed: {exc}", file=sys.stderr)
                else:
                    if files:
                        print(
                            format_sync_back_summary(
                                files, show_files=settings.sandbox.show_synced_files
                            )
                        )
            if not settings.sandbox.keep_sandbox:
                destroyer = build_workspace_ref_destroyer(settings.sandbox)
                await destroyer(ref)


def should_use_fullscreen(console: Console) -> bool:
    """Return True when the interactive full-screen TUI can safely own the terminal."""
    return console.is_terminal and sys.stdin.isatty() and sys.stdout.isatty()
