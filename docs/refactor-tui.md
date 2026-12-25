# Refactor plan: split `src/small_coder/ui/tui.py`

`tui.py` is ~2,074 lines and mixes ten concerns. The sibling modules
(`tui_transcript.py`, `tui_status.py`, `tui_completers.py`, `tui_theme.py`)
already exist, so the goal is to follow that pattern and shrink `tui.py` to
~600–700 lines containing only the `FullScreenTUI` orchestrator and the
public entry points.

Target module layout:

```
ui/
  tui.py            # FullScreenTUI orchestrator + re-exports (façade)
  tui_control.py    # TranscriptControl widget
  tui_stream.py     # TranscriptStreamDisplay + event dispatch
  tui_approval.py   # approval/picker fragments and key mapping
  tui_chrome.py     # header/footer/scrollbar/queue/picker fragment builders
  tui_commands.py   # slash-command router
  tui_sessions.py   # session persistence/resume logic
  tui_entrance.py   # run_fullscreen_repl / should_use_fullscreen
```

Rules for every task below:

- One module move per commit; no behavior changes in move commits.
- After each task run: `uv run ruff format --check .`, `uv run ruff check .`,
  `uv run ty check`, `uv run pytest -v`.
- Keep the public surface of `tui.py` stable (`run_fullscreen_repl`,
  `should_use_fullscreen`, `TUI_STYLE`) by re-exporting moved names, so
  `cli.py` and tests need no changes until the final phase.

---

## Phase 1 — extract leaf modules (pure moves, no new interfaces)

### Task 1.1: Create `ui/tui_control.py`

- [x] Move class `TranscriptControl` (currently L197–430) into `tui_control.py`.
- [x] Move its private helpers with it: `_line_text`, `_visible_to_char_index`,
      `_pad_block_line`, `_highlight_line` (L627–657 and related helpers).
- [x] Move `_text_fragment` into a new shared module `ui/tui_fragments.py`
      (needed by both the control and the chrome builders in Phase 2);
      import it into `tui_control.py` and `tui.py`.
- [x] Add public read-only properties on `TranscriptControl` for the
      underscore attributes the orchestrator currently reaches into:
      `wrapped_lines`, `visible_start`, `last_height`, `follow`,
      `scroll_offset` (used at L1026–1032 and L1237–1239).
- [x] In `tui.py`, replace direct `transcript_control._last_height` /
      `._wrapped` / `._visible_start` accesses with the new properties.
- [x] Re-export `TranscriptControl` from `tui.py` for compatibility.
- [x] Run checks; confirm `tests/test_tui.py` passes.

### Task 1.2: Create `ui/tui_stream.py`

- [ ] Move class `TranscriptStreamDisplay` (L440–561) into `tui_stream.py`.
- [ ] Move `_dispatch_stream_event` (L564–590), `_extract_exit_code`
      (L178–184), and `_error_text` (L187–194) with it.
- [ ] Move `_EXIT_CODE_RE` constant into `tui_stream.py`.
- [ ] Import the new names in `tui.py` (`from small_coder.ui.tui_stream import ...`).
- [ ] Run checks; confirm tests pass.

### Task 1.3: Create `ui/tui_approval.py`

- [x] Move `_approval_choice_for_key` (L165–175), `_approval_fragments`
      (L676–687), and `_approval_hint_fragments` (L690–714) into
      `tui_approval.py`.
- [x] Move the `PendingApproval` dataclass (L432–437) here as well — it is
      pure approval state, not orchestrator state.
- [x] Update imports in `tui.py`; re-export for compatibility.
- [x] Run checks; confirm tests pass.

---

## Phase 2 — extract chrome and command logic

### Task 2.1: Create `ui/tui_chrome.py`

- [x] Define a read-only `ChromeContext` dataclass in `tui_chrome.py` holding
      the state the fragment builders need: `status` (SessionStatusState),
      `transcript_control`, `queue` (list[str]), `picker` (PickerState | None),
      `busy` (bool), `spinner_index` (int), `theme_name` (str).
- [x] Move these fragment builders out of `FullScreenTUI` methods into
      module-level functions taking `ChromeContext`:
      `_banner_title_fragments`, `_header_fragments`,
      `_editor_top_rule_fragments`, `_scrollbar_fragments`,
      `_queue_banner_fragments`, `_picker_fragments`, `_footer_fragments`
      (L969–1105).
- [x] Move the associated constants: `_BANNER_TITLE`, `_BANNER_ROWS`,
      `_BANNER_SUBTITLES`, `_HELP_TEXT`, `_SPINNER_FRAMES`; leave
      `_MAX_DIFF_LISTING` in `tui.py` (used by `/diffs`).
- [x] In `tui.py`, replace each removed method with a thin call into
      `tui_chrome` passing a `ChromeContext` built from `self`.
- [x] Run checks; confirm tests pass.

### Task 2.2: Create `ui/tui_commands.py`

- [ ] Move `_handle_slash` (L1643–1729) and its helper methods into a
      `CommandRouter` class in `tui_commands.py`:
      `_show_diffs`, `_show_sandbox`, `_compact_history`,
      `_set_permissions`, `_apply_theme_choice`, `_diff_titles`
      (L1735–1916), plus the `_PERMISSION_MODES` table (L157–162).
- [ ] `CommandRouter.__init__` takes the `FullScreenTUI` instance (or a
      narrow protocol exposing `transcript`, `status`, `settings`, `history`,
      `sessions_dir`, `picker` setter, `_refresh`) as a dependency.
- [ ] Move `_TranscriptLogHandler` (L660–673) and the `_capture_tui_logs`
      context manager (L1934–1950) into `tui_commands.py` (or a small
      `tui_logging.py` if preferred — keep the choice to one module).
- [ ] In `tui.py`, keep `_handle_slash` as a one-line delegation to the
      router so key bindings and `_on_accept` need no changes.
- [ ] Run checks; confirm tests pass.

### Task 2.3: Create `ui/tui_sessions.py`

- [ ] Move session persistence/resume logic into `tui_sessions.py` as a
      `SessionManager` class (or free functions taking explicit args):
      `_persist_session` (L1793–1807), `_resume_session` (L1809–1824),
      `_show_sessions` (L1826–1844), `_new_session` (L1846–1876),
      `_add_welcome` (L800–808).
- [ ] Keep `sessions_store` imports in the new module, not in `tui.py`.
- [ ] In `tui.py`, replace the moved methods with delegations.
- [ ] Run checks; confirm tests pass.

---

## Phase 3 — slim the façade and clean up

### Task 3.1: Create `ui/tui_entrance.py`

- [ ] Move `run_fullscreen_repl` (L2013–2069) and `should_use_fullscreen`
      (L2072–2074) into `tui_entrance.py`.
- [ ] Re-export both from `tui.py` (`from small_coder.ui.tui_entrance import ...`)
      so `cli.py` imports keep working; then update `cli.py` to import from
      `tui_entrance` directly and remove the re-exports.
- [ ] Run checks; confirm tests pass.

### Task 3.2: Final cleanup of `tui.py`

- [ ] Verify `tui.py` is down to `TUI_STYLE`, `FullScreenTUI`, and the
      re-export shim; target ~600–700 lines.
- [ ] Remove now-unused imports from `tui.py` (ruff will flag them).
- [ ] Grep the repo for any remaining direct imports of names that moved
      (`grep -rn "from small_coder.ui.tui import" src tests`) and fix call
      sites.
- [ ] Run the full check suite one last time:
      `uv run ruff format --check . && uv run ruff check . && uv run ty check && uv run pytest -v`.
