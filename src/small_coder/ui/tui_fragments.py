"""Shared fragment builders for TUI components."""

from __future__ import annotations


def _text_fragment(style: str, text: str) -> tuple[str, str]:
    """Create a styled text fragment for prompt-toolkit."""
    return (f"class:{style}", text)
