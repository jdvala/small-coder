"""Tests for the structured full-screen transcript model and flat rendering."""

from __future__ import annotations

from prompt_toolkit.utils import get_cwidth

from small_coder.ui.tui_transcript import (
    StyledLine,
    TranscriptState,
    wrap_styled_lines,
)


def _line_text(line: StyledLine) -> str:
    return "".join(text for _, text in line)


def _plain(lines: list[StyledLine]) -> str:
    return "\n".join(_line_text(line) for line in lines)


def test_streaming_assistant_and_thinking_append_to_same_entry() -> None:
    transcript = TranscriptState()
    transcript.add_user("Hello")
    transcript.add_assistant_delta("Hi ")
    transcript.add_assistant_delta("there")
    transcript.add_thinking_delta("plan ")
    transcript.add_thinking_delta("more")

    assert [entry.kind for entry in transcript.entries] == ["user", "assistant", "thinking"]
    assert transcript.entries[1].text == "Hi there"
    assert transcript.entries[2].text == "plan more"

    collapsed = _plain(transcript.render_lines())
    assert "❯ Hello" in collapsed
    assert "Hi there" in collapsed
    assert "  Thinking" in collapsed
    thinking_line = collapsed.splitlines()[-1]
    assert "✦" not in thinking_line
    assert "▸" not in thinking_line
    assert "chars)" not in collapsed
    assert "plan more" not in collapsed

    transcript.show_thinking = True
    expanded = _plain(transcript.render_lines())
    assert "plan more" in expanded


def test_tool_outputs_and_diffs_toggle_in_place() -> None:
    transcript = TranscriptState()
    transcript.add_tool_call("run_command", "pytest -q", call_id="c1")
    running = _plain(transcript.render_lines())
    assert running == "  ● Running pytest -q"

    transcript.add_tool_result(
        "run_command pytest -q",
        "2 passed\n",
        tool_name="run_command",
        exit_code=0,
        line_count=1,
        call_id="c1",
    )
    diff = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new"
    transcript.add_diff("app.py", diff)

    collapsed = _plain(transcript.render_lines())
    assert "Running" not in collapsed
    assert collapsed == "  ● Ran pytest -q\n  ✎ app.py +1 −1"
    assert "+new" not in collapsed

    assert transcript.toggle_tool_outputs() is True
    expanded = _plain(transcript.render_lines())
    assert "2 passed" in expanded
    assert "@@ -1 +1 @@" in expanded
    assert "+new" in expanded
    assert "-old" in expanded

    assert transcript.toggle_tool_outputs() is False
    assert "+new" not in _plain(transcript.render_lines())


def test_failed_command_auto_surfaces_error_tail() -> None:
    transcript = TranscriptState()
    transcript.add_tool_call("run_command", "pytest -q", call_id="c1")
    transcript.add_tool_result(
        "run_command pytest -q",
        "line 1\nline 2\nline 3\nline 4\nAssertionError: boom\n",
        tool_name="run_command",
        exit_code=1,
        line_count=5,
        ok=False,
        call_id="c1",
    )

    collapsed = _plain(transcript.render_lines())
    assert "  ● Ran pytest -q · exit 1" in collapsed
    assert "line 1" not in collapsed
    assert "    │ line 2" in collapsed
    assert "    │ AssertionError: boom" in collapsed


def test_notices_errors_meta_and_clear() -> None:
    transcript = TranscriptState()
    transcript.add_notice("Turn cancelled (Esc).", tone="ok")
    transcript.add_notice("boom", tone="error")
    transcript.add_meta("12 in · 4 out")

    rendered = _plain(transcript.render_lines())
    assert "✓ Turn cancelled (Esc)." in rendered
    assert "✗ boom" in rendered
    assert "── 12 in · 4 out ──" in rendered

    transcript.clear()
    assert transcript.render_lines() == []


def test_notice_with_body_toggles_details_in_place() -> None:
    transcript = TranscriptState()
    entry = transcript.add_notice("Repeated read_file (a.py) — pivoting at temp=0", tone="info")
    entry.body = "Summary:\n- Re-read a.py twice"

    collapsed = _plain(transcript.render_lines())
    assert "(click for details)" in collapsed
    assert "Re-read a.py twice" not in collapsed

    assert transcript.toggle_entry(0) is entry
    expanded = _plain(transcript.render_lines())
    assert "Re-read a.py twice" in expanded


def test_wrap_styled_lines_never_exceeds_width_and_preserves_text() -> None:
    line: StyledLine = [
        ("class:transcript.user", "❯ "),
        ("class:transcript.assistant", "abcdefghij"),
    ]
    wrapped = wrap_styled_lines([line], width=6)

    assert len(wrapped) > 1
    for row in wrapped:
        assert get_cwidth(_line_text(row)) <= 6
    assert "".join(_line_text(row) for row in wrapped) == "❯ abcdefghij"
    assert wrapped[0][0][0] == "class:transcript.user"


def test_long_expanded_output_is_bounded() -> None:
    transcript = TranscriptState(show_tool_outputs=True)
    body = "\n".join(f"line {i}" for i in range(260))
    transcript.add_tool_result("run_command", body, exit_code=0, line_count=260)

    rendered = _plain(transcript.render_lines())
    assert "line 199" in rendered
    assert "line 200" not in rendered
    assert "… +60 lines" in rendered


def test_assistant_markdown_renders_headings_lists_and_inline_styles() -> None:
    transcript = TranscriptState()
    transcript.add_assistant_delta(
        "# Summary\n"
        "- **bold** and *italic* with `code`\n"
        "1. see [docs](https://example.com)\n"
        "> quoted line\n"
        "---"
    )

    lines = transcript.render_lines()
    rendered = _plain(lines)
    assert "# Summary" not in rendered
    assert "Summary" in rendered
    assert "• bold and italic with code" in rendered
    assert "1. see docs (https://example.com)" in rendered
    assert "│ quoted line" in rendered
    assert "`code`" not in rendered
    assert "**" not in rendered
    styles = {style for line in lines for style, _ in line}
    assert "class:transcript.heading" in styles
    assert "class:transcript.strong" in styles
    assert "class:transcript.emphasis" in styles
    assert "class:transcript.code" in styles
    assert "class:transcript.link" in styles
    assert "class:transcript.quote" in styles
    assert "class:transcript.rule" in styles


def test_assistant_markdown_code_fences_render_without_fence_markers() -> None:
    transcript = TranscriptState()
    transcript.add_assistant_delta("Before\n```python\ndef greet():\n    return 'hi'\n```\nAfter")

    lines = transcript.render_lines()
    rendered = _plain(lines)
    assert "```" not in rendered
    assert "python" not in rendered
    assert "  │ def greet():" in rendered
    assert "  │     return 'hi'" in rendered
    assert "Before" in rendered
    assert "After" in rendered
    code_styles = {style for line in lines for style, _ in line}
    assert "class:transcript.code.block" in code_styles


def test_per_entry_click_expands_thinking_and_linked_tool_result() -> None:
    transcript = TranscriptState()
    transcript.add_thinking_delta("internal plan")
    transcript.add_tool_call("read_file", "demo.txt", call_id="r1")
    transcript.add_tool_result(
        "read_file demo.txt",
        "hello\nworld\n",
        tool_name="read_file",
        line_count=2,
        call_id="r1",
    )

    initial = _plain(transcript.render_lines())
    assert "internal plan" not in initial
    assert "hello" not in initial

    thinking_target = transcript.toggle_entry(0)
    assert thinking_target is not None and thinking_target.kind == "thinking"
    after_thinking = _plain(transcript.render_lines())
    assert "internal plan" in after_thinking
    assert "hello" not in after_thinking

    result_target = transcript.toggle_entry(1)
    assert result_target is not None and result_target.kind == "tool_result"
    after_tool = _plain(transcript.render_lines())
    assert "hello" in after_tool
    assert "world" in after_tool

    transcript.toggle_entry(1)
    assert "hello" not in _plain(transcript.render_lines())
    assert "internal plan" in _plain(transcript.render_lines())


def test_user_thinking_tool_and_assistant_render_with_distinct_lanes() -> None:
    transcript = TranscriptState(show_thinking=True, show_tool_outputs=True)
    transcript.add_user("Inspect repo\nplease")
    transcript.add_thinking_delta("checking layout")
    transcript.add_tool_call("read_file", "README.md", call_id="r1")
    transcript.add_tool_result(
        "read_file README.md",
        "line 1\n",
        tool_name="read_file",
        line_count=1,
        call_id="r1",
    )
    transcript.add_assistant_delta("Done.")

    lines = transcript.render_lines()
    styles = {style for line in lines for style, _ in line}
    rendered = _plain(lines)
    assert " ▎ ❯ Inspect repo" in rendered
    assert " ▎   please" in rendered
    assert "  ┆ checking layout" in rendered
    assert "    │ line 1" in rendered
    assert " ▎ ✦ Done." in rendered
    assert "class:transcript.user.text" in styles
    assert "class:transcript.assistant.bar" in styles
    assert "class:transcript.thinking" in styles
    assert "class:transcript.tool.rail" in styles
    assert "class:transcript.tool.body" in styles
    assert "class:transcript.assistant" in styles


def test_start_thinking_renders_immediately_below_user_prompt() -> None:
    transcript = TranscriptState()
    transcript.add_user("Hi")
    transcript.start_thinking()
    rendered = _plain(transcript.render_lines())
    assert rendered == " ▎ ❯ Hi \n\n  Thinking..."
    transcript.thinking_phase = 0
    phase0_styles = [style for style, _ in transcript.render_lines()[-1]]
    transcript.thinking_phase = 3
    phase3_styles = [style for style, _ in transcript.render_lines()[-1]]
    assert "class:transcript.thinking.glow" in phase0_styles
    assert "class:transcript.thinking.dim" in phase0_styles
    assert phase0_styles != phase3_styles
    transcript.add_thinking_delta("plan")
    assert "  Thinking..." in _plain(transcript.render_lines())
    assert "✦" not in _plain(transcript.render_lines())
    assert "▸" not in _plain(transcript.render_lines())
    assert "chars)" not in _plain(transcript.render_lines())


def test_wrapped_user_assistant_and_thinking_lines_keep_left_bars() -> None:
    transcript = TranscriptState(show_thinking=True)
    transcript.add_user("a " * 30)
    transcript.add_thinking_delta("b " * 30)
    transcript.add_assistant_delta("c " * 30)

    wrapped = wrap_styled_lines(transcript.render_lines(), 24)
    rows = ["".join(text for _, text in row) for row in wrapped]

    user_rows = [row for row in rows if "a " in row]
    thinking_rows = [row for row in rows if "b " in row]
    assistant_rows = [row for row in rows if "c " in row]

    assert len(user_rows) > 1
    assert len(thinking_rows) > 1
    assert len(assistant_rows) > 1
    assert all(row.startswith(" ▎ ") for row in user_rows)
    assert all(row.startswith(" ▎ ") for row in assistant_rows)
    assert all(row.startswith("  ┆ ") for row in thinking_rows)


def test_markdown_code_highlighting_and_aligned_tables() -> None:
    transcript = TranscriptState()
    transcript.add_assistant_delta(
        "```python\ndef add(a, b):\n    return a + 1  # ok\n```\n\n"
        "| Name | Role |\n| --- | --- |\n| small-coder | harness |\n| ui | tui |"
    )
    lines = transcript.render_lines()
    styles = {style for line in lines for style, _ in line}
    plain = _plain(lines)
    assert "class:transcript.code.keyword" in styles
    assert "class:transcript.code.comment" in styles
    assert "class:transcript.code.number" in styles
    assert "Name        │ Role" in plain
    assert "────────────┼────────" in plain
    assert "small-coder │ harness" in plain
