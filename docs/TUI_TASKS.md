# TUI_PLAN.md — Task Breakdown

> Historical task list, superseded for UI work by the full-screen `feat/terminal-ui` implementation (`tui.py`, `tui_theme.py`, `tui_transcript.py`). Items below describe the earlier Pax-style prompt session and should not be treated as the current design; see `README.md` and `TUI_UI_IMPROVEMENT.md` for current status and remaining gaps.

Source: `TUI_PLAN.md` (Pax-inspired TUI, per-tool permissions, sandbox lifecycle).
State audited 2026-12-20 on `feat/pax-tui` (HEAD == `main`):

- ✅ Branch 1 `feat/per-tool-permissions` — merged (`b93af8c`). `settings.py`, `permissions.py`
  (`RequireToolApproval`, `make_deferred_approval_handler`, `build_approval_preview`,
  `PermissionSessionState`), `agent.py` (`TrackWorkspaceRef`, `build_workspace_ref_destroyer`),
  `plugins.py` (`warm_workspace`, `destroy_workspace_ref`) already present.
- ✅ Branch 2 `feat/pax-diff-and-events` — merged (`4648ca8`). `display.py` already has
  `TurnTranscriptState`, `DisplayController.pause_for_prompt()`, `render_unified_diff`,
  `render_approval_card`, `render_expanded_output`, event dispatch.
- 🟡 Branch 3 `feat/pax-tui` — `src/small_coder/tui.py` (507 lines) exists but is **untracked,
  unwired, and untested**. `cli.py` still uses the old `WordCompleter` prompt, `make_terminal_approver`,
  `--mode` choices `("full", "auto", "read-only")`, and no `/sandbox`, `/diffs`, `/expand`,
  `--warm-sandbox`/`--keep-sandbox`. No test imports `tui`.
- ⬜ Branch 4 `feat/docs-tui` — not started.

Rule for every task: keep the 4-tool invariant, max 3 nesting levels, run before committing:
`uv run ruff format --check . && uv run ruff check . && uv run ty check && uv run pytest -v`

---

## 0. Baseline / safety

- [ ] **T0.1 — Verify merged branches 1–2 before building on them.** Run the four checks above;
  confirm `tests/test_permissions.py`, `test_agent.py`, `test_cli.py` pass. Record failures as
  blockers, don't fix unrelated code here.
- [ ] **T0.2 — Decide fate of untracked `tui.py`.** It parses and covers most of §4's `tui.py`
  surface, but deviates from the plan: `CompleteStyle.COLUMN` (plan: `MULTI_COLUMN`), newline is
  `Escape+Enter`/`Ctrl+J` (toolbar hint says `Alt+Enter`). Audit against TUI_PLAN §4 item-by-item
  and write down intentional deviations before editing. Don't discard it without checking first.

## 1. `feat/pax-tui` — TUI module (`tui.py`), unit-testable in isolation

- [ ] **T1.1 — Slash-command palette.** Verify `SlashCommand`/`SLASH_COMMANDS`/`SlashCommandCompleter`:
  completions only after leading `/`, top-level + `/permissions` and `/sandbox` subcommands,
  descriptions shown. Fix `CompleteStyle.COLUMN` → `MULTI_COLUMN` if the plan's layout is wanted.
  *Test:* `tests/test_tui.py` — completions for `/`, `/perm`, `/permissions `, `/permissions st`,
  `/sandbox w`, no completions for plain text / multi-word input.
- [ ] **T1.2 — Status toolbar.** Verify `format_sandbox_label` (local / lazy / `provider:short-id`)
  and `format_status_bar_lines` (model, perms badge via `permission_mode_label`, sandbox, tokens,
  ctx%, two width-aware hint lines; truncation at narrow widths). *Test:* table-driven cases
  including `width=40`, container ref `pydantic-ai-<32 hex>`, `full`/`strict`/`read-only`/`auto`.
- [ ] **T1.3 — Prompt session.** Verify `build_tui_prompt_session`: `FileHistory`, completer,
  `complete_while_typing=True`, `bottom_toolbar`, `Ctrl+O` → `run_in_terminal` + `render_expanded_output`
  (and "No tool output recorded yet." when empty). *Acceptance:* `Ctrl+O` never corrupts the buffer.
- [ ] **T1.4 — Single-key approver.** Verify `make_tui_approver` + `_key_to_choice`:
  `y`/`Enter`→once, `s`→target, `t`→tool, `n`/`Esc`/`Ctrl+C`→deny, `d`→deny + reason (via thread),
  `s`/`t` suppressed when `person_only`, non-TTY → deny, `DisplayController.pause_for_prompt()`
  before prompting. *Test:* inject fake `input_factory` returning canned `KeyPress`es; assert each
  `ApprovalOutcome` (scope/reason) and the `person_only` guard.
- [ ] **T1.5 — Turn cancellation.** Verify `TurnKeyWatcher` + `run_cancellable_turn`: `Esc`/`Ctrl+C`
  cancels via `CancellationToken` + cancel scope, prints `[yellow]Turn cancelled (Esc).[/yellow]`,
  preserves history, `paused()` releases stdin during approvals so approval keys aren't eaten.
  *Test:* slow async mock turn + fake key watcher → returns `(None, True)`; fast turn → `(result, False)`;
  watcher paused → no cancellation while approver is reading.
- [ ] **T1.6 — Stdout context.** Verify `tui_stdout_context(enabled=...)` only wraps
  `patch_stdout(raw=True)` when enabled (TTY). *Test:* non-TTY path is a no-op.

## 2. `feat/pax-tui` — CLI wiring (keep `cli.py` orchestrative)

- [ ] **T2.1 — `--mode` mapping.** Add `strict` to choices; map in `apply_cli_overrides`:
  `strict`→`mode="read-only", ask_every_tool=True`; `read-only`→`read-only/False`;
  `auto`→`auto/False`; `full`→`full/False`. *Test:* parametrize all four in `tests/test_cli.py`.
- [ ] **T2.2 — Sandbox flags + warm-up.** Add `--warm-sandbox` / `--keep-sandbox` (write
  `SandboxSettings.warm_sandbox`/`keep_sandbox`). On REPL/one-shot start, if warm requested (or
  backend ≠ local), call `warm_workspace` and stash the ref for the status bar; log failure but
  don't crash startup. *Test:* flag → settings override; warm helper called once (mocked).
- [ ] **T2.3 — Wire TUI approver + session state into `run_repl`.** Replace `make_terminal_approver`
  with `make_tui_approver(console, display_controller=…, watcher=…)`; create one shared
  `TurnTranscriptState`, `SessionStatusState`, `TurnKeyWatcher`, and a single
  `PermissionSessionState` shared across agent rebuilds (today `run_repl` rebuilds the agent on
  `/permissions` but drops session state — fix that here). *Acceptance:* `[s]`/`[t]` approvals
  survive a `/permissions` switch.
- [ ] **T2.4 — Wire TUI prompt + cancellable turns.** TTY REPL reads via
  `build_tui_prompt_session(...)` and runs turns through `run_cancellable_turn` inside
  `tui_stdout_context(enabled=True)`, feeding `SessionStatusState` from `on_workspace_ref`
  (`TrackWorkspaceRef`) + cumulative `RunUsage`. Non-TTY path keeps the plain `input()` reader
  and plain `run_turn`. *Acceptance:* headless behavior unchanged; `tests/test_cli.py` still passes.
- [ ] **T2.5 — Slash commands `/sandbox`, `/diffs`, `/expand`.** Extend `handle_slash_command`:
  `/sandbox [status|warm|stop]` (status prints label/ref; warm calls `warm_workspace`; stop calls
  destroyer and clears ref), `/diffs` → `render_diffs_summary`, `/expand` → latest
  `TurnTranscriptState` record. Update `HELP_TEXT` and `/permissions` to accept `strict` and to
  rebuild the agent *preserving* the shared permission state (see T2.3).
  *Test:* headless dispatch for each, including invalid args and empty transcript/diffs.
- [ ] **T2.6 — Exit cleanup.** On REPL exit (`/exit`, `Ctrl+D`, EOF) and `/sandbox stop`: if an
  ephemeral sandbox ref was created and `not settings.sandbox.keep_sandbox`, call
  `build_workspace_ref_destroyer` / `destroy_workspace_ref` and print `Stopped sandbox container …`.
  Local backend: no-op. *Test:* mocked destroyer called once on exit, not called with `--keep-sandbox`.
- [ ] **T2.7 — `run_turn` display wiring.** Thread `DisplayController`/`TurnTranscriptState`
  through `make_event_stream_handler` so `Ctrl+O`/`/expand` see live output and approver pauses
  the spinner. *Acceptance:* no spinner flicker during approval (manual PTY check, T4.3).

## 3. Docs

- [ ] **T3.1 — README.** Document approval keys `y`/`s`/`t`/`n`/`d`, `/permissions strict|read-only|auto|full`,
  `Esc`/`Ctrl+O`/`Ctrl+D` keybindings, `--warm-sandbox`/`--keep-sandbox`, and that sandboxes start
  lazily as `pydantic-ai-<hex>` unless warmed.
- [ ] **T3.2 — `small-coder.toml.example`.** Add `ask_every_tool`, `warm_sandbox`, `keep_sandbox`
  with comments matching the new defaults.

## 4. Final verification (branch 4 / before `--no-ff` merge to `main`)

- [ ] **T4.1 — Automated suite.** Full checks on `main` candidate; new coverage summary:
  `test_tui.py` (T1.1–T1.6), `test_cli.py` (T2.1, T2.2, T2.5, T2.6), `test_plugins.py`
  (destroy-on-exit helper if not already covered).
- [ ] **T4.2 — PTY smoke (local, `splash`):** sticky toolbar shows model/`strict`/sandbox/tokens and
  resizes cleanly; approval fires on **every** `read_file`; diff preview appears before `edit_file`;
  `y`/`s`/`t`/`n` each work; `Ctrl+O` expands last output; `Esc` mid-stream cancels to prompt.
- [ ] **T4.3 — Apple Container lifecycle:** `--sandbox apple-container --warm-sandbox` shows a
  `pydantic-ai-…` container immediately and its ID in the status bar; `/exit` removes it from
  `container ls -a`; `--keep-sandbox` leaves it running.
- [ ] **T4.4 — Merge.** `--no-ff` merge `feat/pax-tui` then `feat/docs-tui` into `main`;
  re-run checks on `main`.
