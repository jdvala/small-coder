"""Tests for the full-screen pi-inspired TUI helpers and interaction state."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.data_structures import Point
from prompt_toolkit.document import Document
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Dimension
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from pydantic_ai.messages import ToolCallPart, ToolReturnPart
from pydantic_ai.usage import RunUsage
from pydantic_ai.workspaces import WorkspaceRef
from pydantic_ai_harness.file_system import FileEditedEvent, FileWrittenEvent

from small_coder.core.agent import build_agent
from small_coder.core.permissions import ApprovalPromptInfo
from small_coder.core.settings import AppSettings, SandboxSettings
from small_coder.ui.tui import (
    FileReferenceCompleter,
    FullScreenTUI,
    PromptCompleter,
    SessionStatusState,
    SlashCommandCompleter,
    TranscriptControl,
    TranscriptStreamDisplay,
    _approval_choice_for_key,
    _approval_fragments,
    _approval_hint_fragments,
    format_footer_line,
    format_footer_lines,
    format_sandbox_label,
    list_project_files,
    run_fullscreen_repl,
)
from small_coder.ui.tui_transcript import TranscriptState


def test_slash_completer_offers_commands_and_permission_choices() -> None:
    completer = SlashCommandCompleter()
    doc = Document("/perm")
    completions = list(completer.get_completions(doc, CompleteEvent()))
    assert [c.text for c in completions] == ["/permissions"]
    assert completions[0].display_meta_text == "Switch permission mode for this session"

    sub = list(completer.get_completions(Document("/permissions st"), CompleteEvent()))
    assert [c.text for c in sub] == ["strict"]

    sub_ro = list(completer.get_completions(Document("/permissions read"), CompleteEvent()))
    assert [c.text for c in sub_ro] == ["read-only"]

    assert list(completer.get_completions(Document("plain text"), CompleteEvent())) == []


def test_sandbox_label_and_footer_line_are_width_aware(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(working_dir=tmp_path, backend="local"),
    )
    assert format_sandbox_label(settings.sandbox, None) == f"local:{tmp_path.name}"
    docker_settings = SandboxSettings(working_dir=tmp_path, backend="docker")
    assert format_sandbox_label(docker_settings, None) == "docker:lazy"
    ref = WorkspaceRef(provider="apple-container", id="pydantic-ai-abcdef1234567890")
    assert format_sandbox_label(docker_settings, ref) == "apple-container:abcdef1234"

    state = SessionStatusState(
        settings=settings,
        session_usage=RunUsage(input_tokens=120, output_tokens=30),
        last_context_tokens=4096,
    )
    line = format_footer_line(state, width=120)
    assert "ollama:qwen4" in line
    assert "strict" in line
    assert "ctx 12%" in line
    assert "↑120 ↓30" in line

    narrow = format_footer_line(state, width=24)
    assert len(narrow) <= 24

    scrolled = format_footer_line(state, width=120, scrolled=True)
    assert "↑ scrolled" in scrolled

    meta, hint = format_footer_lines(state, width=120)
    assert meta == format_footer_line(state, width=120)
    assert "Enter send" in hint

    k_state = SessionStatusState(
        settings=settings,
        session_usage=RunUsage(input_tokens=23_450, output_tokens=1_200),
        last_context_tokens=4096,
    )
    assert "↑23.4k ↓1.2k" in format_footer_line(k_state, width=120)

    cached_state = SessionStatusState(
        settings=settings,
        session_usage=RunUsage(input_tokens=23_450, cache_read_tokens=20_000, output_tokens=1_200),
        last_context_tokens=4096,
    )
    assert "↑3.5k ↓1.2k · cached 20k" in format_footer_line(cached_state, width=140)

    state.last_turn_summary = "1943 in · 42 out · 1 req · 9.0s (4.7 tok/s)"
    _, usage = format_footer_lines(state, width=120)
    assert usage.strip() == state.last_turn_summary
    _, narrow_usage = format_footer_lines(state, width=20)
    assert len(narrow_usage) <= 20
    assert not narrow_usage.endswith("42 o")

    state.last_turn_summary = ""
    _, hints_80 = format_footer_lines(state, width=80)
    assert len(hints_80) <= 80
    assert "Ctrl+T t" not in hints_80


def test_approval_key_choices_and_person_only_guard() -> None:
    once = _approval_choice_for_key("y", person_only=False)
    assert once is not None and once.approved and once.scope == "once"
    assert _approval_choice_for_key(Keys.Enter, person_only=False) == once
    target = _approval_choice_for_key("s", person_only=False)
    assert target is not None and target.scope == "target"
    tool = _approval_choice_for_key("t", person_only=False)
    assert tool is not None and tool.scope == "tool"
    denied = _approval_choice_for_key("n", person_only=False)
    assert denied is not None and not denied.approved
    assert _approval_choice_for_key("s", person_only=True) is None
    assert _approval_choice_for_key("t", person_only=True) is None
    assert _approval_choice_for_key("n", person_only=True) is not None


def test_transcript_control_follows_tail_and_supports_scrollback() -> None:
    transcript = TranscriptState()
    transcript.add_user("one")
    transcript.add_assistant_delta("two\nthree\nfour\nfive")
    control = TranscriptControl(transcript)

    content = control.create_content(width=40, height=2)
    assert content.line_count == 2
    bottom = ["".join(part[1] for part in content.get_line(i)) for i in range(content.line_count)]
    assert "five" in "".join(bottom)
    assert bottom[-1].strip() == ""

    control.scroll_up(2)
    assert not control.follow
    control.scroll_down(2)
    assert control.follow
    control.scroll_up(1)
    control.scroll_to_bottom()
    assert control.follow and control.scroll_offset == 0

    transcript.toggle_tool_outputs()
    control.invalidate()
    assert control.create_content(width=40, height=5).line_count <= 5


def test_transcript_stream_display_records_tools_and_diffs() -> None:
    transcript = TranscriptState()
    changes = 0

    def changed() -> None:
        nonlocal changes
        changes += 1

    display = TranscriptStreamDisplay(transcript, changed)
    display.on_thinking("plan")
    display.on_text("Working")
    display.on_tool_call(ToolCallPart("edit_file", {"path": "app.py"}, tool_call_id="e1"))
    display.on_file_edited(
        FileEditedEvent(
            tool_call_id="e1",
            path="app.py",
            root_dir="/tmp",
            content_hash="abc",
            diff="--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new",
            truncated=False,
        )
    )
    display.on_tool_result(ToolReturnPart("edit_file", "Edited app.py.", tool_call_id="e1"))
    display.on_tool_call(ToolCallPart("write_file", {"path": "b.py"}, tool_call_id="w1"))
    display.on_file_written(
        FileWrittenEvent(tool_call_id="w1", path="b.py", root_dir="/tmp", content_hash="def")
    )
    display.on_tool_result(ToolReturnPart("write_file", "Wrote b.py.", tool_call_id="w1"))

    kinds = [entry.kind for entry in transcript.entries]
    assert kinds.count("diff") == 1
    assert "tool_result" in kinds
    assert changes > 0
    assert transcript.entries[1].text == "Working"


def test_fullscreen_tui_slash_commands_and_layout(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(working_dir=tmp_path),
    )
    tui = FullScreenTUI(
        settings,
        history=InMemoryHistory(),
        sessions_dir=tmp_path / "sessions",
    )
    assert tui.app.full_screen is True
    assert tui.app.mouse_support() is True
    assert tui.header_rule_window.char == "─"
    tui._busy = True
    header_fragments = tui._header_fragments()
    header_text = "".join(part[1] for part in header_fragments)
    assert "Working" not in header_text
    assert "▎ ╭─╮   small-coder" in header_text
    assert "▎ │❯│   Coding Harness for Small Models" in header_text
    assert "v0.1.0" in header_text
    assert len(header_text.splitlines()) == 3
    assert not any(part[0] == "class:header.banner.glow" for part in header_fragments)
    assert "/help" not in header_text
    assert "/permissions" not in header_text
    assert "Enter send" not in header_text
    assert tui.settings.agent.model not in header_text
    top_rule_fragments = tui._editor_top_rule_fragments()
    top_rule = "".join(part[1] for part in top_rule_fragments)
    assert "Working" in top_rule
    assert "───" in top_rule
    assert top_rule.endswith("─")
    assert not any(part[0] == "class:editor.status.glow" for part in top_rule_fragments)
    tui.status.last_context_tokens = int(tui.settings.agent.context_window * 0.75)
    assert any(part[0] == "class:footer.strong" for part in tui._footer_fragments())
    tui.status.last_context_tokens = int(tui.settings.agent.context_window * 0.95)
    assert any(part[0] == "class:transcript.error" for part in tui._footer_fragments())
    tui.status.last_context_tokens = 0
    tui._busy = False
    idle_top_rule = "".join(part[1] for part in tui._editor_top_rule_fragments())
    assert "Working" not in idle_top_rule
    assert set(idle_top_rule) == {"─"}
    tui.transcript_control.follow = False
    tui.transcript_control.scroll_offset = 7
    scrolled_rule = "".join(part[1] for part in tui._editor_top_rule_fragments())
    assert "↑ 7L" in scrolled_rule
    tui.transcript_control.scroll_to_bottom()
    approval_height = cast(Dimension, tui.approval_content_window.height)
    assert approval_height.min == 2
    assert approval_height.max == 2
    assert len(tui.approval_panel.children) == 2
    editor_height = cast(Dimension, tui.editor.window.height)
    assert editor_height.min == 3
    assert editor_height.max == 15
    assert len(tui.editor_container.children) == 3

    tui._handle_slash("/permissions strict")
    assert tui.settings.permissions.mode == "read-only"
    assert tui.settings.permissions.ask_every_tool is True
    assert tui.status.settings is tui.settings
    assert tui.agent is not None

    tui._handle_slash("/permissions auto")
    assert tui.settings.permissions.mode == "auto"
    assert tui.settings.permissions.ask_every_tool is False

    tui._handle_slash("/permissions nope")
    assert any("Usage: /permissions" in entry.text for entry in tui.transcript.entries)

    tui._handle_slash("/expand")
    assert tui.transcript.show_tool_outputs is True
    tui._handle_slash("/diffs")
    assert any("No file diffs" in entry.text for entry in tui.transcript.entries)

    tui._handle_slash("/clear")
    assert tui.transcript.entries == []

    tui._handle_slash("/usage")
    assert any("Session usage:" in entry.text for entry in tui.transcript.entries)


@pytest.mark.anyio
async def test_editor_expands_for_long_prompt_and_resets_to_three_lines(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(working_dir=tmp_path),
    )
    tui = FullScreenTUI(
        settings,
        history=InMemoryHistory(),
        sessions_dir=tmp_path / "sessions",
    )
    assert tui.editor.window.preferred_height(80, 40).preferred == 3

    tui.editor.buffer.text = "\n".join(f"line {index}" for index in range(8))
    assert tui.editor.window.preferred_height(80, 40).preferred == 8

    tui.editor.buffer.text = "\n".join(f"line {index}" for index in range(30))
    assert tui.editor.window.preferred_height(80, 40).preferred == 15

    tui.editor.buffer.reset()
    assert tui.editor.window.preferred_height(80, 40).preferred == 3


@pytest.mark.anyio
async def test_unexpected_turn_error_is_shown_in_transcript_not_crash(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(working_dir=tmp_path),
        permissions={"mode": "full", "ask_every_tool": False},
    )
    tui = FullScreenTUI(
        settings,
        history=InMemoryHistory(),
        sessions_dir=tmp_path / "sessions",
    )

    class BoomAgent:
        async def run(self, *args: Any, **kwargs: Any) -> Any:
            raise ValueError("boom")

    tui.agent = cast(Any, BoomAgent())
    tui._busy = True
    await tui._run_turn("hi")

    assert tui._busy is False
    assert any(
        "Unexpected error: ValueError: boom" in entry.text for entry in tui.transcript.entries
    )


def test_at_file_completion_finds_fuzzy_matches_and_skips_ignored(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "src" / "main.py").write_text("\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "pkg.js").write_text("\n", encoding="utf-8")

    files = list_project_files(tmp_path)
    assert "src/app.py" in files
    assert "src/main.py" in files
    assert all(not path.startswith((".git/", "node_modules/")) for path in files)

    completer = FileReferenceCompleter(tmp_path)
    completions = list(completer.get_completions(Document("@app"), CompleteEvent()))
    assert [c.text for c in completions][0] == "@[src/app.py]"
    assert completions[0].display_text == "src/app.py"
    assert all(c.start_position == -4 for c in completions)
    assert completions[0].display_meta_text == "file"

    after_space = list(completer.get_completions(Document("look at @ma"), CompleteEvent()))
    assert "@[src/main.py]" in [c.text for c in after_space]

    assert list(completer.get_completions(Document("no reference"), CompleteEvent())) == []
    assert list(completer.get_completions(Document("check @[src/app.py]"), CompleteEvent())) == []

    # Newly created files appear after cache invalidation or TTL expiration.
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "generated.md").write_text("# Doc\n", encoding="utf-8")
    assert "@[docs/generated.md]" not in [
        c.text for c in completer.get_completions(Document("@generated"), CompleteEvent())
    ]
    completer.invalidate()
    assert "@[docs/generated.md]" in [
        c.text for c in completer.get_completions(Document("@generated"), CompleteEvent())
    ]
    ttl_completer = FileReferenceCompleter(tmp_path, cache_ttl_s=0.0)
    (tmp_path / "docs" / "second.md").write_text("# Doc 2\n", encoding="utf-8")
    assert "@[docs/second.md]" in [
        c.text for c in ttl_completer.get_completions(Document("@second"), CompleteEvent())
    ]

    prompt_completer = PromptCompleter(tmp_path)
    slash = list(prompt_completer.get_completions(Document("/set"), CompleteEvent()))
    assert [c.text for c in slash] == ["/settings"]


@pytest.mark.anyio
async def test_enter_accepts_selected_completion_without_submitting(tmp_path: Path) -> None:
    from prompt_toolkit.buffer import CompletionState
    from prompt_toolkit.completion import Completion

    (tmp_path / "README.md").write_text("# hi\n", encoding="utf-8")
    settings = AppSettings(_env_file=None, sandbox=SandboxSettings(working_dir=tmp_path))
    tui = FullScreenTUI(
        settings,
        history=InMemoryHistory(),
        sessions_dir=tmp_path / "sessions",
    )
    submitted: list[str] = []
    tui.editor.buffer.accept_handler = lambda buf: bool(submitted.append(buf.text))

    tui.editor.buffer.text = "check @REA"
    tui.editor.buffer.cursor_position = len(tui.editor.buffer.text)
    tui.editor.buffer.complete_state = CompletionState(
        tui.editor.buffer.document,
        completions=[Completion("@[README.md]", start_position=-4)],
        complete_index=0,
    )
    assert tui.editor.buffer.complete_state.current_completion is not None

    kb = tui._build_key_bindings()
    enter_bindings = [b for b in kb.bindings if b.keys == (Keys.ControlM,) or b.keys == ("enter",)]

    # Invoke the editor's enter handler directly with a minimal event.
    class _FakeEvent:
        current_buffer = tui.editor.buffer

    enter_bindings[0].handler(cast(Any, _FakeEvent()))
    assert tui.editor.buffer.text == "check @[README.md]"
    assert tui.editor.buffer.complete_state is None
    assert submitted == []

    # Second Enter with no active completion submits the prompt.
    enter_bindings[0].handler(cast(Any, _FakeEvent()))
    assert submitted == ["check @[README.md]"]


@pytest.mark.anyio
async def test_turn_usage_is_rendered_in_footer_not_transcript(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(working_dir=tmp_path),
        permissions={"mode": "full", "ask_every_tool": False},
    )
    tui = FullScreenTUI(
        settings,
        history=InMemoryHistory(),
        sessions_dir=tmp_path / "sessions",
    )

    class FakeResult:
        usage = RunUsage(
            input_tokens=1943,
            output_tokens=42,
            output_reasoning_tokens=25,
            requests=1,
        )

        def all_messages(self) -> list[Any]:
            return []

    class FakeAgent:
        async def run(self, *args: Any, **kwargs: Any) -> FakeResult:
            return FakeResult()

    tui.agent = cast(Any, FakeAgent())
    tui._busy = True
    await tui._run_turn("summarize the repo")

    assert tui.status.last_turn_summary.startswith("1.9k in · 42 out · 25 reasoning · 1 req")
    assert all(entry.kind != "meta" for entry in tui.transcript.entries)
    assert tui.status.session_usage.input_tokens == 1943
    assert tui.status.session_usage.output_tokens == 42


def test_compact_approval_fragments_and_person_only_hint() -> None:
    info = ApprovalPromptInfo(
        call=ToolCallPart("write_file", {"path": "app.py", "content": "new"}),
        action="write",
        subject="app.py",
        reason="Confirm write",
        diff_preview="--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new\n+extra\n+more",
    )
    fragments = _approval_fragments(info)
    text = "".join(part[1] for part in fragments)
    assert text.splitlines() == [" ▎ Allow - `write_file`", " ▎ app.py"]

    hint = "".join(part[1] for part in _approval_hint_fragments(info))
    assert "Enter" in hint
    assert "Enter/y" not in hint
    assert "Esc" in hint
    assert "Esc/n" not in hint
    assert "Allow" in hint
    assert "This target" in hint
    assert "All write_file" in hint

    protected = ApprovalPromptInfo(
        call=ToolCallPart("run_command", {"command": "rm -rf .env"}),
        action="command",
        subject="rm -rf .env",
        reason=info.reason,
        person_only=True,
    )
    protected_text = "".join(part[1] for part in _approval_fragments(protected))
    assert protected_text.splitlines() == [" ▎ Protected Command - `run_command`", " ▎ rm -rf .env"]
    assert "person only" not in protected_text
    protected_hint = "".join(part[1] for part in _approval_hint_fragments(protected))
    assert "Enter" in protected_hint
    assert "Enter/y" not in protected_hint
    assert "Esc" in protected_hint
    assert "Esc/n" not in protected_hint
    assert "This target" not in protected_hint
    assert "All write_file" not in protected_hint


def test_transcript_mouse_wheel_scrolls_and_follows_bottom() -> None:
    transcript = TranscriptState()
    for index in range(8):
        transcript.add_assistant_delta(f"line {index}\n")
    control = TranscriptControl(transcript)
    control.create_content(width=40, height=3)
    assert control.follow is True

    scroll_up = MouseEvent(
        position=Point(x=0, y=0),
        event_type=MouseEventType.SCROLL_UP,
        button=MouseButton.NONE,
        modifiers=frozenset(),
    )
    control.mouse_handler(scroll_up)
    assert control.follow is False
    assert control.scroll_offset > 0

    scroll_down = MouseEvent(
        position=Point(x=0, y=0),
        event_type=MouseEventType.SCROLL_DOWN,
        button=MouseButton.NONE,
        modifiers=frozenset(),
    )
    for _ in range(10):
        control.mouse_handler(scroll_down)
    assert control.follow is True
    assert control.scroll_offset == 0


def test_transcript_click_toggles_clicked_entry() -> None:
    transcript = TranscriptState()
    transcript.add_assistant_delta("answer")
    transcript.add_thinking_delta("reasoning")
    transcript.add_tool_call("read_file", "demo.txt", call_id="r1")
    transcript.add_tool_result(
        "read_file demo.txt", "file body\n", tool_name="read_file", line_count=1, call_id="r1"
    )
    control = TranscriptControl(transcript)
    content = control.create_content(width=60, height=10)
    assert content.line_count > 0

    def click(y: int) -> None:
        for event_type in (MouseEventType.MOUSE_DOWN, MouseEventType.MOUSE_UP):
            control.mouse_handler(
                MouseEvent(
                    position=Point(x=2, y=y),
                    event_type=event_type,
                    button=MouseButton.LEFT,
                    modifiers=frozenset(),
                )
            )

    line_texts = [
        "".join(part[1] for part in content.get_line(i)) for i in range(content.line_count)
    ]
    thinking_row = next(i for i, line in enumerate(line_texts) if "Thinking" in line)
    click(thinking_row)
    content = control.create_content(width=60, height=10)
    rendered = "\n".join(
        "".join(part[1] for part in content.get_line(i)) for i in range(content.line_count)
    )
    assert "reasoning" in rendered

    line_texts = [
        "".join(part[1] for part in content.get_line(i)) for i in range(content.line_count)
    ]
    tool_row = next(i for i, line in enumerate(line_texts) if "● Read demo.txt" in line)
    click(tool_row)
    content = control.create_content(width=60, height=10)
    rendered = "\n".join(
        "".join(part[1] for part in content.get_line(i)) for i in range(content.line_count)
    )
    assert "file body" in rendered


def test_transcript_drag_selects_and_copies_text() -> None:
    transcript = TranscriptState()
    transcript.add_assistant_delta("alpha beta\nsecond line")
    copied: list[str] = []
    control = TranscriptControl(transcript, on_copy=copied.append)
    content = control.create_content(width=60, height=10)
    rows = ["".join(part[1] for part in content.get_line(i)) for i in range(content.line_count)]
    first = next(i for i, text in enumerate(rows) if "alpha beta" in text)
    second = next(i for i, text in enumerate(rows) if "second line" in text)

    def mouse(event_type: MouseEventType, x: int, y: int) -> None:
        control.mouse_handler(
            MouseEvent(
                position=Point(x=x, y=y),
                event_type=event_type,
                button=MouseButton.LEFT,
                modifiers=frozenset(),
            )
        )

    mouse(MouseEventType.MOUSE_DOWN, 5, first)
    mouse(MouseEventType.MOUSE_MOVE, 9, first)
    content = control.create_content(width=60, height=10)
    highlighted = "".join(
        part[1] for part in content.get_line(first) if part[0] == "class:transcript.selected"
    )
    assert highlighted == "alph"
    mouse(MouseEventType.MOUSE_UP, 10, first)
    assert copied[-1] == "alpha"

    mouse(MouseEventType.MOUSE_DOWN, 5, second)
    mouse(MouseEventType.MOUSE_MOVE, 6, second)
    mouse(MouseEventType.MOUSE_UP, 6, second)
    assert copied[-1] == "s"

    mouse(MouseEventType.MOUSE_DOWN, 11, first)
    mouse(MouseEventType.MOUSE_MOVE, 11, second)
    mouse(MouseEventType.MOUSE_UP, 11, second)
    assert copied[-1] == "beta \n ▎   second"


def test_copy_selection_uses_clipboard(monkeypatch: Any, tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(working_dir=tmp_path),
    )
    copied: list[str] = []
    monkeypatch.setattr("small_coder.ui.tui._copy_to_clipboard", copied.append)
    tui = FullScreenTUI(
        settings,
        history=InMemoryHistory(),
        sessions_dir=tmp_path / "sessions",
    )
    tui._copy_selection("selected text")
    assert copied == ["selected text"]


def test_user_and_assistant_lines_pad_to_full_block_width() -> None:
    transcript = TranscriptState()
    transcript.add_user("hi")
    transcript.add_assistant_delta("hello")
    control = TranscriptControl(transcript)
    content = control.create_content(width=30, height=6)

    rows = [content.get_line(i) for i in range(content.line_count)]
    user_row = next(row for row in rows if "hi" in "".join(part[1] for part in row))
    assistant_row = next(row for row in rows if "hello" in "".join(part[1] for part in row))
    assert sum(len(part[1]) for part in user_row) == 30
    assert sum(len(part[1]) for part in assistant_row) == 30
    assert user_row[-1][0] == "class:transcript.user.text"
    assert assistant_row[-1][0] == "class:transcript.assistant"


def test_stream_display_shows_chunked_diff_when_event_diff_is_headers_only() -> None:
    transcript = TranscriptState(show_tool_outputs=True)
    display = TranscriptStreamDisplay(transcript, lambda: None)
    display.on_tool_call(
        ToolCallPart(
            "edit_file",
            {"path": "big.py", "old_text": "old_line\n", "new_text": "new_line\n"},
            tool_call_id="e_big",
        )
    )
    display.on_file_edited(
        FileEditedEvent(
            tool_call_id="e_big",
            path="big.py",
            root_dir="/tmp",
            content_hash="abc",
            diff="--- a/big.py\n+++ b/big.py",
            truncated=True,
        )
    )
    rendered = "\n".join("".join(part[1] for part in line) for line in transcript.render_lines())
    assert "+1 −1" in rendered
    assert "-old_line" in rendered
    assert "+new_line" in rendered


@pytest.mark.anyio
async def test_run_fullscreen_repl_destroys_sandbox_ref_on_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    destroyed: list[WorkspaceRef] = []
    ref = WorkspaceRef(provider="apple-container", id="c-exit")

    async def fake_run(self: FullScreenTUI) -> None:
        self._on_workspace_ref(ref)

    def fake_destroyer(_sandbox: SandboxSettings) -> Any:
        async def _destroy(target: WorkspaceRef) -> bool:
            destroyed.append(target)
            return True

        return _destroy

    monkeypatch.setattr(FullScreenTUI, "run", fake_run)
    monkeypatch.setattr("small_coder.ui.tui.build_workspace_ref_destroyer", fake_destroyer)

    await run_fullscreen_repl(
        AppSettings(_env_file=None, sandbox=SandboxSettings(working_dir=tmp_path)),
        agent=cast(Any, object()),
        history_path=tmp_path / "history.txt",
    )
    assert destroyed == [ref]

    destroyed.clear()
    await run_fullscreen_repl(
        AppSettings(
            _env_file=None, sandbox=SandboxSettings(working_dir=tmp_path, keep_sandbox=True)
        ),
        agent=cast(Any, object()),
        history_path=tmp_path / "history.txt",
    )
    assert destroyed == []


@pytest.mark.anyio
async def test_tui_reuses_active_workspace_ref_across_turns(tmp_path: Path) -> None:
    tui = FullScreenTUI(
        AppSettings(_env_file=None, sandbox=SandboxSettings(working_dir=tmp_path)),
        history_path=tmp_path / "history.txt",
        sessions_dir=tmp_path / "sessions",
    )
    ref = WorkspaceRef(provider="apple-container", id="c-session")
    seen_workspaces: list[WorkspaceRef | None] = []

    class FakeResult:
        output = "ok"
        usage = RunUsage()

        def all_messages(self) -> list[Any]:
            return []

    class FakeAgent:
        async def run(self, *args: Any, **kwargs: Any) -> FakeResult:
            seen_workspaces.append(kwargs.get("workspace"))
            if tui.status.active_workspace_ref is None:
                tui._on_workspace_ref(ref)
            return FakeResult()

    tui.agent = cast(Any, FakeAgent())
    await tui._run_turn("first")
    await tui._run_turn("second")
    assert seen_workspaces == [None, ref]


@pytest.mark.anyio
async def test_tui_sync_back_command_and_exit_autosync(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events: list[tuple[str, WorkspaceRef]] = []
    ref = WorkspaceRef(provider="apple-container", id="c-sync")

    def fake_syncer(_sandbox: SandboxSettings) -> Any:
        async def _sync(target: WorkspaceRef) -> list[str]:
            events.append(("sync", target))
            return ["src/a.py", "src/b.py"]

        return _sync

    def fake_destroyer(_sandbox: SandboxSettings) -> Any:
        async def _destroy(target: WorkspaceRef) -> bool:
            events.append(("destroy", target))
            return True

        return _destroy

    monkeypatch.setattr("small_coder.ui.tui.build_workspace_ref_syncer", fake_syncer)
    monkeypatch.setattr("small_coder.ui.tui.build_workspace_ref_destroyer", fake_destroyer)

    sandbox = SandboxSettings(backend="apple-container", working_dir=tmp_path)
    assert sandbox.show_synced_files is True
    tui = FullScreenTUI(
        AppSettings(_env_file=None, sandbox=sandbox),
        history_path=tmp_path / "history.txt",
    )
    tui._on_workspace_ref(ref)
    await tui._sync_back()
    assert events == [("sync", ref)]
    assert any(
        "Synced 2 changed file(s) from sandbox." in e.text and "src/a.py" in e.text
        for e in tui.transcript.entries
    )

    tui.transcript.clear()
    tui.settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(
            backend="apple-container", working_dir=tmp_path, show_synced_files=False
        ),
    )
    await tui._sync_back()
    last_notice = tui.transcript.entries[-1].text
    assert last_notice == "Synced 2 changed file(s) from sandbox."
    assert "src/a.py" not in last_notice

    events.clear()

    async def fake_run(self: FullScreenTUI) -> None:
        self._on_workspace_ref(ref)

    monkeypatch.setattr(FullScreenTUI, "run", fake_run)
    await run_fullscreen_repl(
        AppSettings(_env_file=None, sandbox=sandbox),
        agent=cast(Any, object()),
        history_path=tmp_path / "history.txt",
    )
    assert events == [("sync", ref), ("destroy", ref)]

    events.clear()

    async def fake_run_no_sync(self: FullScreenTUI) -> None:
        self._on_workspace_ref(ref)
        monkeypatch.setattr(self.app, "exit", lambda *_args, **_kwargs: None)
        self._handle_slash("/exit --no-sync")

    monkeypatch.setattr(FullScreenTUI, "run", fake_run_no_sync)
    await run_fullscreen_repl(
        AppSettings(_env_file=None, sandbox=sandbox),
        agent=cast(Any, object()),
        history_path=tmp_path / "history.txt",
    )
    assert events == [("destroy", ref)]


def test_slashes_diffs_command_lists_modified_files(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(working_dir=tmp_path),
        permissions={"mode": "full", "ask_every_tool": False},
    )
    tui = FullScreenTUI(
        settings,
        history=InMemoryHistory(),
        sessions_dir=tmp_path / "sessions",
    )

    tui._handle_slash("/diffs")
    assert any("No file diffs recorded yet" in entry.text for entry in tui.transcript.entries)

    tui.transcript.add_diff("src/a.py", "--- a\n+++ b\n")
    tui.transcript.add_diff("src/b.py", "--- a\n+++ b\n")
    tui.transcript.add_diff("src/a.py", "--- a\n+++ b\n")

    tui._handle_slash("/diffs")
    notices = [entry.text for entry in tui.transcript.entries if entry.kind == "notice"]
    assert any("2 diff(s) recorded: src/a.py, src/b.py" in text for text in notices)

    for index in range(12):
        tui.transcript.add_diff(f"src/f{index}.py", "--- a\n+++ b\n")
    tui._handle_slash("/diffs")
    notices = [entry.text for entry in tui.transcript.entries if entry.kind == "notice"]
    assert any("14 diff(s) recorded: src/a.py, src/b.py, src/f0.py" in text for text in notices)
    assert any("(+6 more)" in text for text in notices)


def test_slashes_sandbox_command_reports_settings(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(backend="local", working_dir=tmp_path),
        permissions={"mode": "full", "ask_every_tool": False},
    )
    tui = FullScreenTUI(
        settings,
        history=InMemoryHistory(),
        sessions_dir=tmp_path / "sessions",
    )

    tui._handle_slash("/sandbox")
    notices = [entry.text for entry in tui.transcript.entries if entry.kind == "notice"]
    assert any("backend=local" in text and "container=none" in text for text in notices)
    assert not any("image=" in text for text in notices)

    remote = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(backend="apple-container", working_dir=tmp_path, image="img:test"),
        permissions={"mode": "full", "ask_every_tool": False},
    )
    tui.settings = remote
    tui.status.settings = remote
    tui._handle_slash("/sandbox")
    notices = [entry.text for entry in tui.transcript.entries if entry.kind == "notice"]
    assert any("image=img:test" in text for text in notices)

    ref = WorkspaceRef(provider="apple-container", id="c-1")
    tui.status.active_workspace_ref = ref
    tui._handle_slash("/sandbox")
    notices = [entry.text for entry in tui.transcript.entries if entry.kind == "notice"]
    assert any("container=c-1" in text and "synced=no" in text for text in notices)

    tui.synced_refs.add("apple-container:c-1")
    tui._handle_slash("/sandbox")
    notices = [entry.text for entry in tui.transcript.entries if entry.kind == "notice"]
    assert any("synced=yes" in text for text in notices)


def test_new_command_wipes_context_usage_and_session_permissions(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(backend="local", working_dir=tmp_path),
    )
    tui = FullScreenTUI(
        settings,
        history=InMemoryHistory(),
        sessions_dir=tmp_path / "sessions",
    )
    old_agent = build_agent(settings)
    tui.agent = old_agent
    tui.history.append(cast(Any, object()))
    tui._queue.append("queued prompt")
    tui.transcript.add_user("hello")
    tui.status.session_usage.requests = 3
    tui.status.session_usage.input_tokens = 1200
    tui.status.last_context_tokens = 900
    tui.status.last_turn_summary = "3 reqs"
    ref = WorkspaceRef(provider="apple-container", id="c-keep")
    tui.status.active_workspace_ref = ref
    tui.synced_refs.add("apple-container:c-keep")
    tui.remembered.add(cast(Any, ("read_file", "foo.py")))
    tui.permission_state.allowed_tools.add("read_file")

    tui._handle_slash("/new")

    assert tui.history == []
    assert tui._queue == []
    assert tui.status.session_usage.requests == 0
    assert tui.status.session_usage.input_tokens == 0
    assert tui.status.last_context_tokens == 0
    assert tui.status.last_turn_summary == ""
    assert tui.remembered == set()
    assert tui.permission_state.allowed_tools == set()
    assert tui.status.active_workspace_ref == ref
    assert "apple-container:c-keep" in tui.synced_refs
    assert tui.agent is not old_agent
    assert not any(e.kind == "user" for e in tui.transcript.entries)
    assert any("Started a new session." in e.text for e in tui.transcript.entries)


@pytest.mark.anyio
async def test_stream_refresh_throttles_bursts_and_flushes_on_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tui = FullScreenTUI(
        AppSettings(_env_file=None, sandbox=SandboxSettings(working_dir=tmp_path)),
        history=InMemoryHistory(),
    )
    refreshes = 0
    orig_refresh = tui._refresh

    def counted_refresh() -> None:
        nonlocal refreshes
        refreshes += 1
        orig_refresh()

    monkeypatch.setattr(tui, "_refresh", counted_refresh)

    for _ in range(50):
        tui._schedule_stream_refresh()

    assert refreshes == 1
    tui._cancel_stream_refresh()


def test_tui_captures_logging_warnings_and_clears_renderer_on_resize(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import logging

    tui = FullScreenTUI(
        AppSettings(_env_file=None, sandbox=SandboxSettings(working_dir=tmp_path)),
        history=InMemoryHistory(),
    )

    with tui._capture_tui_logs():
        logger = logging.getLogger("pydantic_ai_harness.compaction")
        logger.warning("TieredCompaction target unreached")
        logger.warning("TieredCompaction target unreached")

    assert capsys.readouterr().err == ""
    notices = [e.text for e in tui.transcript.entries if e.kind == "notice"]
    assert notices.count("TieredCompaction target unreached") == 1

    cleared = 0
    sizes = iter([(24, 100), (24, 70)])

    class FakeOutput:
        def get_size(self) -> Any:
            rows, cols = next(sizes)
            return type("Size", (), {"rows": rows, "columns": cols})()

    class FakeRenderer:
        def clear(self) -> None:
            nonlocal cleared
            cleared += 1

    monkeypatch.setattr(tui.app, "output", FakeOutput())
    monkeypatch.setattr(tui.app, "renderer", FakeRenderer())
    tui.app.before_render.fire()
    assert cleared == 0
    tui.app.before_render.fire()
    assert cleared == 1


@pytest.mark.anyio
async def test_tui_resume_and_sessions_commands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    from small_coder.core import sessions as sessions_store

    sessions_dir = tmp_path / "sessions"
    settings = AppSettings(_env_file=None, sandbox=SandboxSettings(working_dir=tmp_path))
    sessions_store.save_session(
        "s-tui-1",
        [ModelRequest(parts=[UserPromptPart(content="hello saved")])],
        working_dir=tmp_path,
        model=settings.agent.model,
        session_usage=RunUsage(input_tokens=42, output_tokens=7, requests=1),
        sessions_dir=sessions_dir,
    )

    tui = FullScreenTUI(settings, history=InMemoryHistory(), sessions_dir=sessions_dir)
    tui._handle_slash("/sessions")
    assert any("s-tui-1" in e.text for e in tui.transcript.entries)

    tui._handle_slash("/resume s-tui-1")
    assert tui.session_id == "s-tui-1"
    assert len(tui.history) == 1
    assert tui.status.session_usage.input_tokens == 42

    resumed_histories: list[int] = []

    async def fake_run(self: FullScreenTUI) -> None:
        resumed_histories.append(len(self.history))

    monkeypatch.setattr(FullScreenTUI, "run", fake_run)
    await run_fullscreen_repl(
        settings,
        agent=cast(Any, object()),
        history_path=tmp_path / "history.txt",
        resume="",
        sessions_dir=sessions_dir,
    )
    assert resumed_histories == [1]


def test_sandbox_status_rolls_on_single_transcript_line(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(backend="local", working_dir=tmp_path),
    )
    tui = FullScreenTUI(
        settings,
        history=InMemoryHistory(),
        sessions_dir=tmp_path / "sessions",
    )
    before_count = len(tui.transcript.entries)
    tui._on_sandbox_status("Starting sandbox...")
    tui._on_sandbox_status("Syncing project files to sandbox...")
    tui._on_sandbox_status("Synced 42 files to sandbox.")
    tui._on_sandbox_status("Sandbox ready (42 files synced, dependencies installed).")

    assert len(tui.transcript.entries) == before_count + 1
    assert (
        tui.transcript.entries[-1].text
        == "Sandbox ready (42 files synced, dependencies installed)."
    )


def test_compact_command_shrinks_history_and_adds_notice(tmp_path: Path) -> None:
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    from small_coder.core.settings import HarnessSettings

    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(backend="local", working_dir=tmp_path),
        harness=HarnessSettings(keep_messages=3),
    )
    tui = FullScreenTUI(
        settings,
        history=InMemoryHistory(),
        sessions_dir=tmp_path / "sessions",
    )
    tui.history = [ModelRequest(parts=[UserPromptPart(f"Msg {i}")]) for i in range(6)]

    tui._handle_slash("/compact")

    assert len(tui.history) == 3
    assert "Compacted 3 message(s)/tool result(s)." in tui.transcript.entries[-1].text


def test_guard_notice_rolls_updates_and_expands_details_on_click(tmp_path: Path) -> None:
    settings = AppSettings(
        _env_file=None,
        sandbox=SandboxSettings(backend="local", working_dir=tmp_path),
    )
    tui = FullScreenTUI(
        settings,
        history=InMemoryHistory(),
        sessions_dir=tmp_path / "sessions",
    )
    before = len(tui.transcript.entries)
    tui._on_live_status("Thinking budget reached — summarizing thoughts...")
    tui._on_guard_event(
        "Thinking interrupted — switched to thinking=off, temp=0",
        "Bullet 1\nBullet 2",
    )
    tui._on_stream_rejected()

    assert len(tui.transcript.entries) == before + 1
    idx = len(tui.transcript.entries) - 1
    collapsed = "\n".join("".join(f[1] for f in line) for line in tui.transcript.render_lines())
    assert "Thinking interrupted — switched to thinking=off, temp=0" in collapsed
    assert "(click for details)" in collapsed
    assert "Bullet 1" not in collapsed

    assert tui.transcript.toggle_entry(idx) is not None
    expanded = "\n".join("".join(f[1] for f in line) for line in tui.transcript.render_lines())
    assert "Bullet 1" in expanded
    assert "Bullet 2" in expanded

    # A second guard in the same turn gets its own transcript entry
    tui._on_guard_event("Repeated read_file (a.py) — pivoting", "Details 2")
    assert len(tui.transcript.entries) == before + 2


def test_current_context_tokens_uses_last_response_not_cumulative_sum() -> None:
    from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
    from pydantic_ai.usage import RequestUsage

    from small_coder.ui.tui import _current_context_tokens

    messages = [
        ModelRequest(parts=[UserPromptPart("step 1")]),
        ModelResponse(
            parts=[TextPart("ok 1")], usage=RequestUsage(input_tokens=10_000, output_tokens=200)
        ),
        ModelRequest(parts=[UserPromptPart("step 2")]),
        ModelResponse(
            parts=[TextPart("ok 2")], usage=RequestUsage(input_tokens=18_000, output_tokens=500)
        ),
    ]
    assert _current_context_tokens(messages, fallback_tokens=140_000) == 18_500
    assert _current_context_tokens([], fallback_tokens=1_200) == 1_200


@pytest.mark.anyio
async def test_tui_welcome_theme_picker_find_jump_and_shell_shortcut(tmp_path: Path) -> None:
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    (tmp_path / "kept.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "ignored.txt").write_text("skip\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("# rules\n", encoding="utf-8")

    from small_coder.ui.tui import list_project_files

    files = list_project_files(tmp_path)
    assert "kept.py" in files
    assert "ignored.txt" not in files

    settings = AppSettings(_env_file=None, sandbox=SandboxSettings(working_dir=tmp_path))
    tui = FullScreenTUI(settings=settings, history_path=tmp_path / "history.txt")
    assert any("AGENTS.md loaded" in entry.text for entry in tui.transcript.entries)

    tui._handle_slash("/theme")
    assert tui._picker is not None
    assert tui._picker.title == "Select Theme"
    tui._picker = None

    tui._handle_slash("/theme light")
    assert tui._theme_name == "light"

    tui._handle_slash("/hotkeys")
    assert any("Alt+Up" in entry.text for entry in tui.transcript.entries)

    tui.transcript.add_user("alpha question")
    tui.transcript.add_assistant_delta("beta answer\n" * 20)
    tui.transcript.add_user("gamma question")
    tui.transcript_control.create_content(width=60, height=6)
    assert tui.transcript_control.find_text("alpha")
    assert tui.transcript_control.jump_to_user(1)

    await tui._run_shell_shortcut("echo shell_ok", send_to_model=False)
    assert any("shell_ok" in entry.text for entry in tui.transcript.entries)

    tui._queue.append("queued prompt")
    banner = "".join(part[1] for part in tui._queue_banner_fragments())
    assert "Queued (1): queued prompt" in banner


@pytest.mark.anyio
async def test_live_status_tracks_phase_and_auto_clears_guard_warnings(tmp_path: Path) -> None:
    from pydantic_ai.messages import (
        FunctionToolCallEvent,
        FunctionToolResultEvent,
        PartStartEvent,
        TextPart,
        ThinkingPart,
        ToolCallPart,
        ToolReturnPart,
    )

    settings = AppSettings(_env_file=None, sandbox=SandboxSettings(working_dir=tmp_path))
    tui = FullScreenTUI(
        settings,
        history=InMemoryHistory(),
        sessions_dir=tmp_path / "sessions",
    )
    tui._turn_started = 1.0

    # Guard warning is shown immediately, then cleared when normal streaming/tool activity resumes.
    tui._on_live_status("Repeated read_file — pivoting")
    assert tui.status.live_status == "Repeated read_file — pivoting"
    assert tui._live_is_guard is True

    async def _events():
        yield PartStartEvent(index=0, part=ThinkingPart(content="plan"))
        assert tui.status.live_status.startswith("Thinking… · ")
        assert tui._live_is_guard is False
        yield FunctionToolCallEvent(
            part=ToolCallPart("run_command", {"command": "pytest -q"}, tool_call_id="c1")
        )
        assert tui.status.live_status.startswith("Running pytest -q · ")
        yield FunctionToolResultEvent(
            part=ToolReturnPart("run_command", "2 passed\n", tool_call_id="c1")
        )
        assert tui.status.live_status.startswith("Thinking… · ")
        yield PartStartEvent(index=1, part=TextPart(content="Done"))
        assert tui.status.live_status.startswith("Streaming… · ")

    await tui._stream_events(None, _events())
    tui._finish_turn()
    assert tui.status.live_status == ""
