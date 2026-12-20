"""Flat, minimal pi-inspired palette and prompt-toolkit styles for the TUI."""

from __future__ import annotations

from dataclasses import dataclass

from prompt_toolkit.styles import Style


@dataclass(frozen=True, slots=True)
class TuiPalette:
    """Semantic colors shared by the full-screen TUI."""

    text: str = "#d7dae0"
    bright: str = "#ffffff"
    muted: str = "#737a8c"
    dim: str = "#4b5263"
    accent: str = "#7aa2f7"
    tool: str = "#e0af68"
    ok: str = "#9ece6a"
    error: str = "#f7768e"
    info: str = "#7dcfff"
    bar_bg: str = "#16181f"
    bar_fg: str = "#a9b1d6"
    selection_bg: str = "#2f3549"


DEFAULT_PALETTE = TuiPalette()


def build_tui_style(palette: TuiPalette = DEFAULT_PALETTE) -> Style:
    """Build the prompt-toolkit style map for the flat full-screen interface."""
    rules = {
        "": f"{palette.text}",
        "header": f"bg:{palette.bar_bg} {palette.bar_fg}",
        "header.dim": f"bg:{palette.bar_bg} {palette.muted}",
        "footer": f"bg:{palette.bar_bg} {palette.bar_fg}",
        "footer.dim": f"bg:{palette.bar_bg} {palette.muted}",
        "footer.strong": f"bg:{palette.bar_bg} {palette.accent} bold",
        "frame": f"bg:default {palette.accent}",
        "frame.border": f"bg:default {palette.accent}",
        "frame.label": f"bg:default {palette.accent} bold",
        "editor": f"bg:default {palette.text}",
        "editor.border": f"bg:default {palette.accent}",
        "editor.title": f"bg:default {palette.accent} bold",
        "text-area": f"bg:default {palette.text}",
        "text-area.prompt": f"bg:default {palette.accent} bold",
        "prompt": f"{palette.accent} bold",
        "transcript": f"bg:default {palette.text}",
        "transcript.user": f"bg:default {palette.accent} bold",
        "transcript.assistant": f"bg:default {palette.text}",
        "transcript.dim": f"bg:default {palette.muted}",
        "transcript.faint": f"bg:default {palette.dim} italic",
        "transcript.tool": f"bg:default {palette.tool} bold",
        "transcript.ok": f"bg:default {palette.ok}",
        "transcript.error": f"bg:default {palette.error}",
        "transcript.info": f"bg:default {palette.info}",
        "transcript.thinking": f"bg:default {palette.muted} italic",
        "transcript.diff.add": f"bg:default {palette.ok}",
        "transcript.diff.del": f"bg:default {palette.error}",
        "transcript.diff.hunk": f"bg:default {palette.info}",
        "transcript.diff.meta": f"bg:default {palette.text} bold",
        "approval.border": f"bg:default {palette.tool}",
        "approval.label": f"bg:default {palette.tool} bold",
        "approval.title": f"bg:default {palette.tool} bold",
        "approval.hint": f"bg:default {palette.muted}",
        "completion-menu": f"bg:{palette.bar_bg} {palette.bar_fg}",
        "completion-menu.completion": f"bg:{palette.bar_bg} {palette.bar_fg}",
        "completion-menu.completion.current": (f"bg:{palette.selection_bg} {palette.bright} bold"),
        "completion-menu.meta.completion": f"bg:{palette.bar_bg} {palette.accent}",
        "completion-menu.meta.completion.current": (f"bg:{palette.selection_bg} {palette.ok}"),
    }
    return Style.from_dict(rules)
