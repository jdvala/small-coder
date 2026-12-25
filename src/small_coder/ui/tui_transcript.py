"""Structured transcript entries and flat rendering for the full-screen TUI."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from prompt_toolkit.utils import get_cwidth

StyleFragment = tuple[str, str]
StyledLine = list[StyleFragment]
EntryKind = Literal[
    "user",
    "assistant",
    "thinking",
    "tool_call",
    "tool_result",
    "diff",
    "notice",
    "meta",
]

_MAX_EXPANDED_LINES = 200
_MAX_EXPANDED_DIFF_LINES = 120
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_ORDERED_RE = re.compile(r"^(\s*)(\d+[.)])\s+(.*)$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)\s*(\S*)\s*$")
_RULE_RE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")
_INLINE_RE = re.compile(
    r"(?P<ticks>`+)(?P<code>.+?)(?P=ticks)"
    r"|\*\*(?P<bold>[^*\n]+?)\*\*"
    r"|__(?P<bold2>[^_\n]+?)__"
    r"|~~(?P<strike>[^~\n]+?)~~"
    r"|\[(?P<link_text>[^\]]+)\]\((?P<link_url>[^)]+)\)"
    r"|\*(?P<em_star>[^*\n]+?)\*"
    r"|(?<!\w)_(?P<em_under>[^_\n]+?)_(?!\w)"
)


@dataclass
class TranscriptEntry:
    """One logical item shown in the scrollable transcript."""

    kind: EntryKind
    text: str = ""
    title: str = ""
    tool_name: str = ""
    body: str = ""
    exit_code: int | None = None
    line_count: int = 0
    ok: bool = True
    tone: str = "info"
    truncated: bool = False
    streaming: bool = False
    expanded: bool | None = None
    call_id: str = ""


def _frag(style: str, text: str) -> StyleFragment:
    return (f"class:{style}", text)


def _split_text_lines(text: str) -> list[str]:
    if not text:
        return [""]
    return text.splitlines() or [""]


def _body_lines(body: str, limit: int) -> list[str]:
    lines = body.splitlines()
    if len(lines) <= limit:
        return lines
    extra = len(lines) - limit
    return [*lines[:limit], f"… +{extra} lines"]


def _render_user(entry: TranscriptEntry) -> list[StyledLine]:
    rendered: list[StyledLine] = []
    for index, line in enumerate(_split_text_lines(entry.text)):
        if index == 0:
            rendered.append(
                [
                    _frag("transcript.user", " ▎ ❯ "),
                    _frag("transcript.user.text", f"{line} "),
                ]
            )
        else:
            rendered.append(
                [
                    _frag("transcript.user", " ▎   "),
                    _frag("transcript.user.text", f"{line} "),
                ]
            )
    return rendered


def _inline_fragments(
    text: str,
    *,
    base: str = "transcript.assistant",
    depth: int = 0,
) -> StyledLine:
    """Render inline markdown spans while preserving unmatched literal text."""
    if depth > 3:
        return [_frag(base, text)]
    fragments: StyledLine = []
    pos = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > pos:
            fragments.append(_frag(base, text[pos : match.start()]))
        if match.group("code") is not None:
            fragments.append(_frag("transcript.code", match.group("code")))
        elif match.group("bold") is not None or match.group("bold2") is not None:
            inner = match.group("bold") or match.group("bold2") or ""
            fragments.extend(_inline_fragments(inner, base="transcript.strong", depth=depth + 1))
        elif match.group("strike") is not None:
            fragments.extend(
                _inline_fragments(
                    match.group("strike") or "",
                    base="transcript.assistant.faint",
                    depth=depth + 1,
                )
            )
        elif match.group("link_text") is not None:
            label = match.group("link_text") or ""
            url = match.group("link_url") or ""
            fragments.append(_frag("transcript.link", label))
            if url:
                fragments.append(_frag("transcript.assistant.dim", f" ({url})"))
        else:
            inner = match.group("em_star") or match.group("em_under") or ""
            fragments.extend(_inline_fragments(inner, base="transcript.emphasis", depth=depth + 1))
        pos = match.end()
    if pos < len(text):
        fragments.append(_frag(base, text[pos:]))
    return fragments


def _render_markdown_line(raw: str) -> list[StyledLine]:
    heading = _HEADING_RE.match(raw)
    if heading is not None:
        return [_inline_fragments(heading.group(2), base="transcript.heading")]
    if _RULE_RE.match(raw):
        return [[_frag("transcript.rule", "  " + "─" * 24)]]
    quote = _QUOTE_RE.match(raw)
    if quote is not None:
        content = _inline_fragments(quote.group(1), base="transcript.quote")
        return [[_frag("transcript.quote", "  │ "), *content]]
    bullet = _BULLET_RE.match(raw)
    if bullet is not None:
        prefix = bullet.group(1).replace("\t", "  ") + "  • "
        return [[_frag("transcript.assistant.dim", prefix), *_inline_fragments(bullet.group(2))]]
    ordered = _ORDERED_RE.match(raw)
    if ordered is not None:
        prefix = ordered.group(1).replace("\t", "  ") + f"  {ordered.group(2)} "
        return [[_frag("transcript.assistant.dim", prefix), *_inline_fragments(ordered.group(3))]]
    return [_inline_fragments(raw)]


_CODE_TOKEN_RE = re.compile(
    r"(?P<comment>#.*$|//.*$)"
    r"|(?P<string>'[^'\\]*(?:\\.[^'\\]*)*'|\"[^\"\\]*(?:\\.[^\"\\]*)*\")"
    r"|(?P<keyword>\b(?:async|await|break|class|const|continue|def|elif|else|except|"
    r"False|finally|for|from|fn|func|if|import|in|is|lambda|let|match|None|not|or|"
    r"pass|pub|raise|return|struct|True|try|type|var|while|with|yield|and|as)\b)"
    r"|(?P<number>\b\d+(?:\.\d+)?\b)"
)
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")


def _highlight_code_line(raw: str) -> StyledLine:
    """Apply lightweight syntax highlighting to one fenced-code line."""
    if not raw:
        return [_frag("transcript.code.block", "")]
    fragments: StyledLine = []
    pos = 0
    for match in _CODE_TOKEN_RE.finditer(raw):
        start, end = match.span()
        if start > pos:
            fragments.append(_frag("transcript.code.block", raw[pos:start]))
        kind = match.lastgroup or "block"
        style = f"transcript.code.{kind}"
        fragments.append(_frag(style, raw[start:end]))
        pos = end
    if pos < len(raw):
        fragments.append(_frag("transcript.code.block", raw[pos:]))
    return fragments


def _split_table_row(raw: str) -> list[str]:
    stripped = raw.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _render_markdown_table(table_lines: list[str]) -> list[StyledLine]:
    if len(table_lines) < 2 or not _TABLE_SEP_RE.match(table_lines[1]):
        rendered: list[StyledLine] = []
        for raw in table_lines:
            rendered.extend(_render_markdown_line(raw))
        return rendered
    parsed = [_split_table_row(line) for idx, line in enumerate(table_lines) if idx != 1]
    col_count = max(len(row) for row in parsed)
    widths = [0] * col_count
    for row in parsed:
        for col_idx in range(col_count):
            cell = row[col_idx] if col_idx < len(row) else ""
            widths[col_idx] = max(widths[col_idx], len(cell))
    out: list[StyledLine] = []
    for row_idx, row in enumerate(parsed):
        cells = [
            (row[col_idx] if col_idx < len(row) else "").ljust(widths[col_idx])
            for col_idx in range(col_count)
        ]
        style = "transcript.strong" if row_idx == 0 else "transcript.assistant"
        row_text = " │ ".join(cells)
        out.append([_frag("transcript.assistant.dim", "  "), _frag(style, row_text)])
        if row_idx == 0:
            sep_text = "─┼─".join("─" * w for w in widths)
            out.append([_frag("transcript.rule", "  " + sep_text)])
    return out


def _render_markdown(text: str) -> list[StyledLine]:
    rendered: list[StyledLine] = []
    table_buf: list[str] = []
    in_code = False

    def _flush_table() -> None:
        if table_buf:
            rendered.extend(_render_markdown_table(table_buf))
            table_buf.clear()

    for raw in _split_text_lines(text):
        fence = _FENCE_RE.match(raw)
        if fence is not None:
            _flush_table()
            in_code = not in_code
            continue
        if in_code:
            rendered.append([_frag("transcript.assistant.dim", "  │ "), *_highlight_code_line(raw)])
            continue
        stripped = raw.strip()
        if stripped.startswith("|") and "|" in stripped[1:]:
            table_buf.append(raw)
            continue
        _flush_table()
        if not stripped:
            rendered.append([_frag("transcript.assistant", "")])
            continue
        rendered.extend(_render_markdown_line(raw))
    _flush_table()
    return rendered


def _render_assistant(entry: TranscriptEntry) -> list[StyledLine]:
    lines = _render_markdown(entry.text)
    rendered: list[StyledLine] = []
    for index, line in enumerate(lines):
        prefix = " ▎ ✦ " if index == 0 else " ▎   "
        rendered.append(
            [_frag("transcript.assistant.bar", prefix), *line, _frag("transcript.assistant", " ")]
        )
    return rendered


def _rolling_thinking_line(phase: int | None) -> StyledLine:
    label = "Thinking..."
    pos = (phase or 0) % len(label)
    frags: StyledLine = [_frag("transcript.thinking.dim", "  ")]
    for idx, ch in enumerate(label):
        dist = (idx - pos) % len(label)
        style = "transcript.thinking.glow" if dist < 3 else "transcript.thinking.dim"
        frags.append(_frag(style, ch))
    return frags


def _render_thinking(
    entry: TranscriptEntry,
    *,
    show_thinking: bool,
    thinking_phase: int | None = None,
) -> list[StyledLine]:
    chars = len(entry.text)
    if chars == 0:
        if entry.streaming:
            return [_rolling_thinking_line(thinking_phase)]
        return []
    header = (
        _rolling_thinking_line(thinking_phase)
        if entry.streaming
        else [_frag("transcript.thinking.header", "  Thinking")]
    )
    if not show_thinking:
        return [header]
    lines: list[StyledLine] = [header]
    for line in _split_text_lines(entry.text):
        lines.append(
            [_frag("transcript.thinking.header", "  ┆ "), _frag("transcript.thinking", line)]
        )
    return lines


def _tool_display_name(name: str) -> str:
    return "Command" if name == "run_command" else name


def _render_tool_call(entry: TranscriptEntry) -> list[StyledLine]:
    name = _tool_display_name(entry.tool_name or "tool")
    detail = entry.text or name
    return [
        [
            _frag("transcript.dim", "  "),
            _frag("transcript.ok.blink", "● "),
            _frag("transcript.tool", f"Ran {name}"),
        ],
        [
            _frag("transcript.tool.rail", "  └─ "),
            _frag("transcript.tool.rail", f"{detail} · running"),
        ],
    ]


def _tool_result_summary(entry: TranscriptEntry) -> str:
    lines = entry.line_count if entry.line_count else len(entry.body.splitlines())
    if entry.exit_code is not None:
        return f"exit {entry.exit_code} · {lines} lines"
    if lines:
        return f"{lines} lines"
    return ""


def _tool_result_detail(entry: TranscriptEntry) -> str:
    title = entry.title or entry.tool_name
    if entry.tool_name and title.startswith(f"{entry.tool_name} "):
        return title[len(entry.tool_name) + 1 :]
    if entry.text:
        return entry.text
    return title


def _render_tool_result(entry: TranscriptEntry, *, expanded: bool) -> list[StyledLine]:
    mark = "●"
    mark_style = "transcript.ok" if entry.ok else "transcript.error"
    name = _tool_display_name(entry.tool_name or entry.title or "tool")
    name_style = "transcript.tool" if entry.ok else "transcript.error"
    detail = _tool_result_detail(entry)
    summary = _tool_result_summary(entry)
    hint = " (click to expand)" if entry.body and not expanded else ""
    parts = [part for part in (detail, summary) if part]
    second_line = " · ".join(parts) + hint
    if not second_line:
        second_line = "done" if entry.ok else "failed"

    lines: list[StyledLine] = [
        [
            _frag("transcript.dim", "  "),
            _frag(mark_style, mark),
            _frag("transcript.dim", " "),
            _frag(name_style, f"Ran {name}"),
        ],
        [
            _frag("transcript.tool.rail", "  └─ "),
            _frag("transcript.tool.rail", second_line),
        ],
    ]
    if not expanded or not entry.body:
        return lines
    for body_line in _body_lines(entry.body.rstrip("\n"), _MAX_EXPANDED_LINES):
        lines.append(
            [_frag("transcript.tool.rail", "    │ "), _frag("transcript.tool.body", body_line)]
        )
    return lines


def _diff_counts(diff: str) -> tuple[int, int]:
    added = 0
    removed = 0
    for line in diff.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return added, removed


def _diff_line_style(line: str) -> str:
    if line.startswith(("+++", "---")):
        return "transcript.diff.meta"
    if line.startswith("@@"):
        return "transcript.diff.hunk"
    if line.startswith("+"):
        return "transcript.diff.add"
    if line.startswith("-"):
        return "transcript.diff.del"
    return "transcript.dim"


def _render_diff(entry: TranscriptEntry, *, expanded: bool) -> list[StyledLine]:
    added, removed = _diff_counts(entry.body)
    header: StyledLine = [
        _frag("transcript.dim", "  "),
        _frag("transcript.tool", "✎ "),
        _frag("transcript.tool", entry.title or entry.text),
        _frag("transcript.ok", f" +{added}"),
        _frag("transcript.error", f" −{removed}"),
    ]
    if entry.truncated:
        header.append(_frag("transcript.faint", " (truncated)"))
    lines = [header]
    if not expanded:
        return lines
    for diff_line in _body_lines(entry.body.rstrip("\n"), _MAX_EXPANDED_DIFF_LINES):
        lines.append(
            [_frag("transcript.tool.rail", "  │ "), _frag(_diff_line_style(diff_line), diff_line)]
        )
    return lines


def _render_notice(entry: TranscriptEntry, *, expanded: bool = False) -> list[StyledLine]:
    tones = {
        "error": ("transcript.error", "✗"),
        "ok": ("transcript.ok", "✓"),
        "info": ("transcript.info", "•"),
        "dim": ("transcript.faint", "•"),
    }
    style, mark = tones.get(entry.tone, tones["info"])
    if entry.body:
        mark = "▾" if expanded else "↻"
    lines: list[StyledLine] = []
    text_lines = _split_text_lines(entry.text)
    for index, line in enumerate(text_lines):
        prefix = f"  {mark} " if index == 0 else "    "
        suffix = (
            " (click for details)"
            if entry.body and not expanded and index == len(text_lines) - 1
            else ""
        )
        frags = [_frag(style, prefix), _frag(style, line)]
        if suffix:
            frags.append(_frag("transcript.faint", suffix))
        lines.append(frags)
    if expanded and entry.body:
        for body_line in _body_lines(entry.body.rstrip("\n"), _MAX_EXPANDED_LINES):
            lines.append(
                [
                    _frag("transcript.tool.rail", "    │ "),
                    _frag("transcript.tool.body", body_line),
                ]
            )
    return lines


def _render_meta(entry: TranscriptEntry) -> list[StyledLine]:
    return [[_frag("transcript.faint", f"  ── {entry.text} ──")]]


@dataclass
class TranscriptState:
    """Mutable transcript model used by the full-screen TUI."""

    entries: list[TranscriptEntry] = field(default_factory=list)
    show_tool_outputs: bool = False
    show_thinking: bool = False
    thinking_phase: int | None = None

    def clear(self) -> None:
        self.entries.clear()

    def add_user(self, text: str) -> TranscriptEntry:
        entry = TranscriptEntry(kind="user", text=text)
        self.entries.append(entry)
        return entry

    def add_assistant_delta(self, delta: str) -> None:
        if not delta:
            return
        last = self.entries[-1] if self.entries else None
        if last is not None and last.kind == "thinking" and last.streaming and not last.text:
            self.entries.pop()
            last = self.entries[-1] if self.entries else None
        if last is not None and last.kind == "assistant" and last.streaming:
            last.text += delta
            return
        self.entries.append(TranscriptEntry(kind="assistant", text=delta, streaming=True))

    def start_thinking(self) -> TranscriptEntry:
        last = self.entries[-1] if self.entries else None
        if last is not None and last.kind == "thinking" and last.streaming:
            return last
        entry = TranscriptEntry(kind="thinking", text="", streaming=True)
        self.entries.append(entry)
        return entry

    def add_thinking_delta(self, delta: str) -> None:
        if not delta:
            return
        last = self.entries[-1] if self.entries else None
        if last is not None and last.kind == "thinking" and last.streaming:
            last.text += delta
            return
        self.entries.append(TranscriptEntry(kind="thinking", text=delta, streaming=True))

    def seal_streaming(self) -> None:
        if self.entries:
            self.entries[-1].streaming = False

    def add_tool_call(
        self, tool_name: str, summary: str = "", *, call_id: str = ""
    ) -> TranscriptEntry:
        self.seal_streaming()
        entry = TranscriptEntry(
            kind="tool_call", tool_name=tool_name, text=summary, call_id=call_id
        )
        self.entries.append(entry)
        return entry

    def _find_pending_tool_call(self, call_id: str, tool_name: str) -> TranscriptEntry | None:
        if call_id:
            for entry in reversed(self.entries):
                if entry.kind == "tool_call" and entry.call_id == call_id:
                    return entry
            return None
        for entry in reversed(self.entries):
            if entry.kind == "user":
                break
            if entry.kind == "tool_call" and (not tool_name or entry.tool_name == tool_name):
                return entry
        return None

    def add_tool_result(
        self,
        title: str,
        body: str = "",
        *,
        tool_name: str = "",
        exit_code: int | None = None,
        line_count: int = 0,
        ok: bool = True,
        call_id: str = "",
    ) -> TranscriptEntry:
        self.seal_streaming()
        pending = self._find_pending_tool_call(call_id, tool_name)
        if pending is not None:
            pending.kind = "tool_result"
            pending.title = title
            pending.body = body
            if tool_name:
                pending.tool_name = tool_name
            pending.exit_code = exit_code
            pending.line_count = line_count
            pending.ok = ok
            return pending
        entry = TranscriptEntry(
            kind="tool_result",
            title=title,
            body=body,
            tool_name=tool_name,
            exit_code=exit_code,
            line_count=line_count,
            ok=ok,
            call_id=call_id,
        )
        self.entries.append(entry)
        return entry

    def add_diff(self, path: str, diff: str, *, truncated: bool = False) -> TranscriptEntry:
        self.seal_streaming()
        entry = TranscriptEntry(kind="diff", title=path, body=diff, truncated=truncated)
        self.entries.append(entry)
        return entry

    def add_notice(self, text: str, *, tone: str = "info") -> TranscriptEntry:
        self.seal_streaming()
        entry = TranscriptEntry(kind="notice", text=text, tone=tone)
        self.entries.append(entry)
        return entry

    def add_meta(self, text: str) -> TranscriptEntry:
        self.seal_streaming()
        entry = TranscriptEntry(kind="meta", text=text)
        self.entries.append(entry)
        return entry

    def toggle_tool_outputs(self) -> bool:
        self.show_tool_outputs = not self.show_tool_outputs
        for entry in self.entries:
            if entry.kind in ("tool_result", "diff"):
                entry.expanded = None
        return self.show_tool_outputs

    def toggle_thinking(self) -> bool:
        self.show_thinking = not self.show_thinking
        for entry in self.entries:
            if entry.kind == "thinking":
                entry.expanded = None
        return self.show_thinking

    def _is_expanded(self, entry: TranscriptEntry) -> bool:
        if entry.kind == "notice":
            return False if entry.expanded is None else entry.expanded
        default = self.show_thinking if entry.kind == "thinking" else self.show_tool_outputs
        return default if entry.expanded is None else entry.expanded

    def _click_target(self, index: int) -> TranscriptEntry | None:
        entry = self.entries[index]
        if entry.kind in ("thinking", "tool_result", "diff"):
            return entry
        if entry.kind == "notice" and entry.body:
            return entry
        if entry.kind != "tool_call":
            return None
        if entry.call_id:
            for candidate in self.entries[index + 1 :]:
                if candidate.kind == "tool_result" and candidate.call_id == entry.call_id:
                    return candidate
        for candidate in self.entries[index + 1 :]:
            if candidate.kind in ("tool_call", "user"):
                break
            if candidate.kind == "tool_result":
                return candidate
        return None

    def toggle_entry(self, index: int) -> TranscriptEntry | None:
        if index < 0 or index >= len(self.entries):
            return None
        target = self._click_target(index)
        if target is None:
            return None
        target.expanded = not self._is_expanded(target)
        return target

    def render_entry(self, entry: TranscriptEntry) -> list[StyledLine]:
        if entry.kind == "user":
            return _render_user(entry)
        if entry.kind == "assistant":
            return _render_assistant(entry)
        expanded = self._is_expanded(entry)
        if entry.kind == "thinking":
            return _render_thinking(
                entry,
                show_thinking=expanded,
                thinking_phase=self.thinking_phase,
            )
        if entry.kind == "tool_call":
            return _render_tool_call(entry)
        if entry.kind == "tool_result":
            return _render_tool_result(entry, expanded=expanded)
        if entry.kind == "diff":
            return _render_diff(entry, expanded=expanded)
        if entry.kind == "notice":
            return _render_notice(entry, expanded=expanded)
        return _render_meta(entry)

    def render_lines_with_sources(self) -> list[tuple[int | None, StyledLine]]:
        rows: list[tuple[int | None, StyledLine]] = []
        compact_kinds = ("tool_call", "tool_result", "diff")
        prev_entry: TranscriptEntry | None = None
        for index, entry in enumerate(self.entries):
            entry_lines = self.render_entry(entry)
            if not entry_lines:
                continue
            compact_pair = (
                prev_entry is not None
                and prev_entry.kind in compact_kinds
                and entry.kind in compact_kinds
                and len(entry_lines) <= 2
                and not self._is_expanded(prev_entry)
            )
            if rows and not compact_pair:
                rows.append((None, []))
            for entry_line in entry_lines:
                rows.append((index, entry_line))
            prev_entry = entry
        return rows

    def render_lines(self) -> list[StyledLine]:
        return [line for _, line in self.render_lines_with_sources()]


def _append_char(line: StyledLine, style: str, char: str) -> None:
    if line and line[-1][0] == style:
        line[-1] = (style, line[-1][1] + char)
    else:
        line.append((style, char))


def _continuation_prefix(line: StyledLine, width: int) -> tuple[StyledLine, int]:
    if not line:
        return [], 0
    style, text = line[0]
    if style in ("class:transcript.user", "class:transcript.assistant.bar") and text.startswith(
        " ▎ "
    ):
        prefix = [(style, " ▎   ")]
    elif style == "class:transcript.thinking.header" and text.startswith("  ┆ "):
        prefix = [(style, "  ┆ ")]
    else:
        return [], 0
    prefix_width = sum(get_cwidth(ch) for _, chunk in prefix for ch in chunk)
    if prefix_width >= width:
        return [], 0
    return prefix, prefix_width


def wrap_styled_lines(lines: Sequence[StyledLine], width: int) -> list[StyledLine]:
    """Wrap styled lines to `width` terminal columns while preserving classes."""
    if width <= 0:
        return [list(line) for line in lines]
    wrapped: list[StyledLine] = []
    for line in lines:
        if not line:
            wrapped.append([])
            continue
        cont_prefix, cont_width = _continuation_prefix(line, width)
        current: StyledLine = []
        used = 0
        for style, text in line:
            for char in text:
                char_width = get_cwidth(char)
                if current and used + char_width > width:
                    wrapped.append(current)
                    current = list(cont_prefix)
                    used = cont_width
                _append_char(current, style, char)
                used += char_width
        if current:
            wrapped.append(current)
    return wrapped
