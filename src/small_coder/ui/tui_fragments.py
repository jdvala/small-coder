"""Shared fragment builders and state types for TUI components."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


def _text_fragment(style: str, text: str) -> tuple[str, str]:
    """Create a styled text fragment for prompt-toolkit."""
    return (f"class:{style}", text)


@dataclass(slots=True)
class PickerState:
    """In-flight bottom-anchored selector state for interactive slash commands."""

    title: str
    items: list[tuple[str, str]]
    index: int = 0
    on_select: Callable[[str], None] = lambda _value: None
