"""Slash-command, subcommand, and `@file` reference completions for the TUI."""

from __future__ import annotations

import os
import re
import subprocess
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document

_FILE_REF_RE = re.compile(r"(?:^|\s)@([^\s@\[]*)$")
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
_FILE_CACHE_TTL_S = 2.0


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

    def __init__(self, root: Path, *, cache_ttl_s: float = _FILE_CACHE_TTL_S) -> None:
        self._root = root
        self._cache_ttl_s = cache_ttl_s
        self._cache_root: Path | None = None
        self._cache_time: float = 0.0
        self._files: list[str] = []

    def invalidate(self) -> None:
        """Clear the cached file list so the next completion rescans `root`."""
        self._cache_root = None

    def _files_for_root(self) -> list[str]:
        resolved = self._root.resolve()
        now = time.monotonic()
        expired = (now - self._cache_time) >= self._cache_ttl_s
        if resolved != self._cache_root or expired:
            self._cache_root = resolved
            self._cache_time = now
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
            yield Completion(
                f"@[{path}]",
                start_position=start,
                display=path,
                display_meta="file",
            )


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
