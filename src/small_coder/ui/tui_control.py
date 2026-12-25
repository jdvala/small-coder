"""Transcript control widget for the TUI."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, cast

from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.layout import UIContent, UIControl
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.utils import get_cwidth

from small_coder.ui.tui_transcript import (
    StyledLine,
    TranscriptEntry,
    TranscriptState,
    wrap_styled_lines,
)

if TYPE_CHECKING:
    from prompt_toolkit.key_binding.key_bindings import NotImplementedOrNone


def _line_text(line: StyledLine) -> str:
    """Extract plain text from a styled line."""
    return "".join(text for _, text in line)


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

    @property
    def wrapped_lines(self) -> list[StyledLine]:
        """Public read-only access to wrapped lines."""
        return self._wrapped

    @property
    def visible_start(self) -> int:
        """Public read-only access to visible start position."""
        return self._visible_start

    @property
    def last_height(self) -> int:
        """Public read-only access to last height."""
        return self._last_height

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
