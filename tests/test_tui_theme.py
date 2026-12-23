"""Tests for the flat pi-inspired TUI theme palette and style map."""

from __future__ import annotations

from small_coder.ui.tui_theme import DEFAULT_PALETTE, TuiPalette, build_tui_style


def test_default_palette_defines_semantic_colors() -> None:
    palette = TuiPalette()
    assert palette.text.startswith("#")
    assert palette.accent.startswith("#")
    assert palette.ok != palette.error
    assert palette == DEFAULT_PALETTE


def test_build_tui_style_covers_fullscreen_classes() -> None:
    style = build_tui_style()
    class_names = {rule[0] for rule in style.style_rules}
    expected = {
        "header",
        "header.rule",
        "footer",
        "editor.rule",
        "editor.status",
        "editor.border",
        "editor.title",
        "text-area",
        "text-area.prompt",
        "transcript",
        "transcript.user",
        "transcript.assistant",
        "transcript.heading",
        "transcript.strong",
        "transcript.emphasis",
        "transcript.quote",
        "transcript.code",
        "transcript.code.block",
        "transcript.link",
        "transcript.rule",
        "transcript.selected",
        "transcript.tool",
        "transcript.ok",
        "transcript.error",
        "transcript.diff.add",
        "transcript.diff.del",
        "transcript.diff.hunk",
        "approval.border",
        "approval.title",
    }
    assert expected.issubset(class_names)


def test_build_tui_style_uses_custom_palette() -> None:
    palette = TuiPalette(accent="#ff0000", bar_bg="#010203", dim="#123456")
    style = build_tui_style(palette)
    rules = dict(style.style_rules)
    assert "#ff0000" in rules["transcript.user"]
    assert "bg:#010203" in rules["completion-menu"]
    assert "#123456" in rules["editor.rule"]
    assert rules["footer"].startswith("bg:default")
    assert rules["header"].startswith("bg:default")
