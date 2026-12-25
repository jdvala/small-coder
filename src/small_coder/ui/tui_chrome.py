"""Chrome fragment builders for the TUI."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from prompt_toolkit.formatted_text import StyleAndTextTuples

from small_coder import __version__
from small_coder.ui.tui_fragments import PickerState, _text_fragment
from small_coder.ui.tui_status import (
    SessionStatusState,
    _context_bar,
    _context_pct_style,
    format_footer_lines,
)

if TYPE_CHECKING:
    from small_coder.ui.tui_control import TranscriptControl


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
_SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

# Re-export for backward compatibility
__all__ = [
    "_BANNER_TITLE",
    "_BANNER_ROWS",
    "_BANNER_SUBTITLES",
    "_HELP_TEXT",
    "_SPINNER_FRAMES",
    "ChromeContext",
    "_banner_title_fragments",
    "_header_fragments",
    "_editor_top_rule_fragments",
    "_scrollbar_fragments",
    "_queue_banner_fragments",
    "_picker_fragments",
    "_footer_fragments",
]


@dataclass(frozen=True)
class ChromeContext:
    """Read-only context for chrome fragment builders."""

    status: SessionStatusState
    transcript_control: TranscriptControl
    queue: list[str]
    picker: PickerState | None
    busy: bool
    spinner_index: int
    theme_name: str


def _term_width() -> int:
    """Get the current terminal width."""
    try:
        from prompt_toolkit.application.current import get_app

        return get_app().output.get_size().columns
    except Exception:
        import shutil

        return shutil.get_terminal_size((100, 24)).columns


def _banner_title_fragments() -> StyleAndTextTuples:
    """Build the banner title fragments."""
    return [
        _text_fragment("header.banner", _BANNER_TITLE),
        _text_fragment("header.dim", f"  v{__version__}"),
    ]


def _header_fragments() -> StyleAndTextTuples:
    """Build the header fragments."""
    if _term_width() < 48:
        return [
            _text_fragment("header.accent", " ✦ "),
            _text_fragment("header", _BANNER_TITLE),
            _text_fragment("header.dim", f"  v{__version__}"),
        ]
    fragments: StyleAndTextTuples = []
    for index, (bar, open_ch, prompt_ch, close_ch) in enumerate(_BANNER_ROWS):
        if index:
            fragments.append(_text_fragment("header.dim", "\n"))
        fragments.append(_text_fragment("header.banner.bar", bar))
        fragments.append(_text_fragment("header.banner.emblem", open_ch))
        if prompt_ch:
            fragments.append(_text_fragment("header.banner.prompt", prompt_ch))
        fragments.append(_text_fragment("header.banner.emblem", close_ch))
        if index == 0:
            fragments.extend(_banner_title_fragments())
        else:
            sub_style, sub_text = _BANNER_SUBTITLES[index - 1]
            fragments.append(_text_fragment(sub_style, sub_text))
    return fragments


def _editor_top_rule_fragments(ctx: ChromeContext) -> StyleAndTextTuples:
    """Build the editor top rule fragments."""
    width = max(10, _term_width())
    if not ctx.busy:
        if not ctx.transcript_control.follow and ctx.transcript_control.scroll_offset > 0:
            label = f" ↑ {ctx.transcript_control.scroll_offset}L "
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
    spinner = f" {_SPINNER_FRAMES[ctx.spinner_index]} "
    status_fragments: StyleAndTextTuples = [_text_fragment("editor.status", f"{spinner}{label} ")]
    status_len = len(spinner) + len(label) + 1
    right_width = max(1, width - len(left_rule) - status_len)
    return [
        _text_fragment("editor.rule", left_rule),
        *status_fragments,
        _text_fragment("editor.rule", "─" * right_width),
    ]


def _scrollbar_fragments(ctx: ChromeContext) -> StyleAndTextTuples:
    """Build the scrollbar fragments."""
    height = max(1, ctx.transcript_control.last_height)
    total = len(ctx.transcript_control.wrapped_lines)
    if total <= height:
        return [_text_fragment("scrollbar.background", " \n" * (height - 1) + " ")]
    thumb_h = max(1, round((height / total) * height))
    max_start = max(1, total - height)
    top = round((ctx.transcript_control.visible_start / max_start) * (height - thumb_h))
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


def _queue_banner_fragments(ctx: ChromeContext) -> StyleAndTextTuples:
    """Build the queue banner fragments."""
    if not ctx.queue:
        return []
    preview = ctx.queue[-1].replace("\n", " ").strip()
    if len(preview) > 48:
        preview = preview[:45] + "..."
    return [
        _text_fragment(
            "queue.bar",
            f" Queued ({len(ctx.queue)}): {preview} · Alt+Up edit · Esc cancel ",
        )
    ]


def _picker_fragments(ctx: ChromeContext) -> StyleAndTextTuples:
    """Build the picker fragments."""
    picker = ctx.picker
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


def _footer_fragments(ctx: ChromeContext) -> StyleAndTextTuples:
    """Build the footer fragments."""
    width = max(20, _term_width())
    meta, usage = format_footer_lines(
        ctx.status,
        width=width,
        scrolled=not ctx.transcript_control.follow,
    )
    window = max(1, ctx.status.settings.agent.context_window)
    ctx_pct = min(100, round((ctx.status.last_context_tokens / window) * 100))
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
