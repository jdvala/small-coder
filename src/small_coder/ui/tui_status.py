"""Session status state and width-aware footer/status-bar formatting for the TUI."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.usage import RunUsage
from pydantic_ai.workspaces import WorkspaceRef

from small_coder.core.settings import AppSettings, SandboxSettings, permission_mode_label
from small_coder.ui.display import format_token_count

_SHORTCUTS_TEXT = (
    "Enter send · Ctrl+J newline · / commands · Esc stop · Ctrl+O output · Ctrl+T thinking"
)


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
    uncached_in = max(0, usage.input_tokens - usage.cache_read_tokens)
    totals = f"↑{format_token_count(uncached_in)} ↓{format_token_count(usage.output_tokens)}"
    if usage.cache_read_tokens:
        totals = f"{totals} · cached {format_token_count(usage.cache_read_tokens)}"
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
