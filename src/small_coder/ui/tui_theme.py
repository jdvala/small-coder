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
    tool: str = "#4f8c5c"
    tool_body: str = "#a6a197"
    thinking: str = "#8f8a9c"
    ok: str = "#7ee787"
    error: str = "#d87c7c"
    info: str = "#89b0c4"
    pink: str = "#b88493"
    approval_bg: str = "#261f22"
    approval_pill_bg: str = "#362b30"
    bar_bg: str = "#1b1b19"
    user_bg: str = "#24221f"
    assistant_bg: str = "#1c1d20"
    bar_fg: str = "#d6d2c9"
    selection_bg: str = "#33312d"


DEFAULT_PALETTE = TuiPalette()


def build_tui_style(palette: TuiPalette = DEFAULT_PALETTE) -> Style:
    """Build the prompt-toolkit style map for the minimal flat interface."""
    rules = {
        "": f"{palette.text}",
        "header": f"bg:default {palette.bright} bold",
        "header.accent": f"bg:default {palette.accent} bold",
        "header.banner": f"bg:default {palette.info} bold",
        "header.banner.accent": f"bg:default {palette.accent} bold",
        "header.banner.bar": f"bg:default {palette.accent} bold",
        "header.banner.emblem": f"bg:default {palette.accent}",
        "header.banner.prompt": f"bg:default {palette.bright} bold",
        "header.banner.glow": "bg:default #d8f0fc bold",
        "header.banner.dim": "bg:default #5f8fa8 bold",
        "header.dim": f"bg:default {palette.dim}",
        "header.muted": f"bg:default {palette.muted}",
        "header.model": f"bg:default {palette.info}",
        "header.badge": f"bg:{palette.selection_bg} {palette.muted} bold",
        "header.badge.warn": f"bg:{palette.selection_bg} {palette.accent} bold",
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
        "editor.status.glow": f"bg:default {palette.bright} bold",
        "editor.status.dim": f"bg:default {palette.muted} bold",
        "editor.border": f"bg:default {palette.dim}",
        "editor.title": f"bg:default {palette.muted} bold",
        "text-area": f"bg:default {palette.text}",
        "text-area.prompt": f"bg:default {palette.accent} bold",
        "prompt": f"bg:default {palette.accent} bold",
        "transcript": f"bg:default {palette.text}",
        "transcript.user": f"bg:{palette.user_bg} {palette.accent} bold",
        "transcript.user.text": f"bg:{palette.user_bg} {palette.bright}",
        "transcript.assistant": f"bg:{palette.assistant_bg} {palette.bright}",
        "transcript.assistant.bar": f"bg:{palette.assistant_bg} {palette.info} bold",
        "transcript.assistant.dim": f"bg:{palette.assistant_bg} {palette.muted}",
        "transcript.assistant.faint": f"bg:{palette.assistant_bg} {palette.dim} italic",
        "transcript.heading": f"bg:{palette.assistant_bg} {palette.accent} bold",
        "transcript.strong": f"bg:{palette.assistant_bg} {palette.bright} bold",
        "transcript.emphasis": f"bg:{palette.assistant_bg} {palette.text} italic",
        "transcript.quote": f"bg:{palette.assistant_bg} {palette.muted} italic",
        "transcript.code": f"bg:{palette.assistant_bg} {palette.info}",
        "transcript.code.block": f"bg:{palette.assistant_bg} {palette.tool}",
        "transcript.link": f"bg:{palette.assistant_bg} {palette.info} underline",
        "transcript.dim": f"bg:default {palette.muted}",
        "transcript.faint": f"bg:default {palette.dim} italic",
        "transcript.rule": f"bg:{palette.assistant_bg} {palette.dim}",
        "transcript.selected": f"bg:{palette.selection_bg} {palette.bright}",
        "transcript.tool": f"bg:default {palette.tool} bold",
        "transcript.tool.rail": f"bg:default {palette.dim}",
        "transcript.tool.body": f"bg:default {palette.tool_body}",
        "transcript.ok": f"bg:default {palette.ok} bold",
        "transcript.ok.blink": f"bg:default {palette.ok} bold blink",
        "transcript.error": f"bg:default {palette.error}",
        "transcript.info": f"bg:default {palette.info}",
        "transcript.thinking": f"bg:default {palette.thinking} italic",
        "transcript.thinking.header": f"bg:default {palette.thinking} italic",
        "transcript.diff.add": f"bg:default {palette.ok}",
        "transcript.diff.del": f"bg:default {palette.error}",
        "transcript.diff.hunk": f"bg:default {palette.info}",
        "transcript.diff.meta": f"bg:default {palette.text} bold",
        "approval": f"bg:{palette.approval_bg} {palette.pink}",
        "approval.border": f"bg:{palette.approval_bg} {palette.pink} bold",
        "approval.title": f"bg:{palette.approval_bg} {palette.bright} bold",
        "approval.subject": f"bg:{palette.approval_bg} {palette.muted}",
        "approval.badge": f"bg:{palette.approval_bg} {palette.error} bold",
        "approval.hint": f"bg:{palette.approval_bg} {palette.muted}",
        "approval.key": f"bg:{palette.approval_pill_bg} {palette.pink} bold",
        "approval.key.primary": f"bg:{palette.pink} {palette.bar_bg} bold",
        "approval.key.danger": f"bg:{palette.approval_pill_bg} {palette.error} bold",
        "completion-menu": f"bg:{palette.bar_bg} {palette.bar_fg}",
        "completion-menu.completion": f"bg:{palette.bar_bg} {palette.bar_fg}",
        "completion-menu.completion.current": f"bg:{palette.selection_bg} {palette.bright} bold",
        "completion-menu.meta.completion": f"bg:{palette.bar_bg} {palette.accent}",
        "completion-menu.meta.completion.current": f"bg:{palette.selection_bg} {palette.ok}",
        "safeguards": f"bg:{palette.assistant_bg} {palette.text}",
        "safeguards.title": f"bg:{palette.assistant_bg} {palette.info} bold",
        "safeguards.section": f"bg:{palette.assistant_bg} {palette.accent} bold",
        "safeguards.key": f"bg:{palette.assistant_bg} {palette.bright} bold",
        "safeguards.body": f"bg:{palette.assistant_bg} {palette.text}",
        "safeguards.dim": f"bg:{palette.assistant_bg} {palette.muted}",
        "safeguards.footer": f"bg:{palette.bar_bg} {palette.muted}",
    }
    return Style.from_dict(rules)
