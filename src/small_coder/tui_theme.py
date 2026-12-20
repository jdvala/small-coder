"""Minimal warm-graphite palette and prompt-toolkit styles for the TUI."""

from __future__ import annotations

from dataclasses import dataclass

from prompt_toolkit.styles import Style


@dataclass(frozen=True, slots=True)
class TuiPalette:
    """Semantic colors shared by the full-screen TUI."""

    text: str = "#d6d2c9"
    bright: str = "#f4f0e6"
    muted: str = "#9a958c"
    dim: str = "#625f59"
    accent: str = "#d9a566"
    tool: str = "#cbb994"
    ok: str = "#a7c080"
    error: str = "#d87c7c"
    info: str = "#89b0c4"
    bar_bg: str = "#1b1b19"
    bar_fg: str = "#d6d2c9"
    selection_bg: str = "#33312d"


DEFAULT_PALETTE = TuiPalette()


def build_tui_style(palette: TuiPalette = DEFAULT_PALETTE) -> Style:
    """Build the prompt-toolkit style map for the minimal flat interface."""
    rules = {
        "": f"{palette.text}",
        "header": f"bg:default {palette.bright} bold",
        "header.dim": f"bg:default {palette.dim}",
        "header.rule": f"bg:default {palette.dim}",
        "footer": f"bg:default {palette.muted}",
        "footer.dim": f"bg:default {palette.dim}",
        "footer.strong": f"bg:default {palette.accent} bold",
        "frame": f"bg:default {palette.dim}",
        "frame.border": f"bg:default {palette.dim}",
        "frame.label": f"bg:default {palette.muted} bold",
        "editor": f"bg:default {palette.text}",
        "editor.rule": f"bg:default {palette.dim}",
        "editor.status": f"bg:default {palette.accent} bold",
        "editor.border": f"bg:default {palette.dim}",
        "editor.title": f"bg:default {palette.muted} bold",
        "text-area": f"bg:default {palette.text}",
        "text-area.prompt": f"bg:default {palette.accent} bold",
        "prompt": f"bg:default {palette.accent} bold",
        "transcript": f"bg:default {palette.text}",
        "transcript.user": f"bg:default {palette.accent} bold",
        "transcript.assistant": f"bg:default {palette.text}",
        "transcript.heading": f"bg:default {palette.accent} bold",
        "transcript.strong": f"bg:default {palette.bright} bold",
        "transcript.emphasis": f"bg:default {palette.text} italic",
        "transcript.quote": f"bg:default {palette.muted} italic",
        "transcript.code": f"bg:default {palette.info}",
        "transcript.code.block": f"bg:default {palette.tool}",
        "transcript.link": f"bg:default {palette.info} underline",
        "transcript.dim": f"bg:default {palette.muted}",
        "transcript.faint": f"bg:default {palette.dim} italic",
        "transcript.rule": f"bg:default {palette.dim}",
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
        "completion-menu.completion.current": f"bg:{palette.selection_bg} {palette.bright} bold",
        "completion-menu.meta.completion": f"bg:{palette.bar_bg} {palette.accent}",
        "completion-menu.meta.completion.current": f"bg:{palette.selection_bg} {palette.ok}",
    }
    return Style.from_dict(rules)
