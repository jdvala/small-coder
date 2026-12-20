# TUI UI Improvements: Moving Toward a Pi-Style Terminal Harness

This document is a design gap analysis and prioritized roadmap for making `small-coder`'s terminal UI feel close to the **pi coding harness** (`badlogic/pi-mono`). It builds on `TUI_PLAN.md` and `TUI_TASKS.md` (the Pax-inspired baseline) and assumes the strict 4-tool invariant (unless `plugins.allow_extra_tools` is enabled), flat typed Python (max 3 nesting levels), and lightweight dependencies (`prompt-toolkit`, `rich`).

## Core Insight

Matching pi is not mainly about prettier colors. It is a different **terminal ownership model**:

- **One persistent frame**: a fixed editor and footer, with a transcript scrolling above them.
- **A re-renderable transcript**: entries can be collapsed and expanded in place, not just printed once.
- **A single terminal owner**: all agent output flows through the UI's render loop instead of mixing `Console.print`, `Live`, and `run_in_terminal` writes.

`small-coder` now implements the core of this model on TTY sessions: `src/small_coder/tui.py` owns one full-screen `prompt_toolkit.Application` with a structured, re-renderable transcript backed by `tui_transcript.py` and a centralized palette in `tui_theme.py`. `display.py` remains the line-oriented renderer for headless and non-TTY runs. Remaining gaps are mostly editor conveniences, richer overlays, and session persistence (see status below).

---

## What Pi Actually Does (Worth Copying)

### Layout
- Fullscreen mode by default: editor and status area stay fixed while the transcript scrolls inside the terminal. Regular scrollback mode is an option.
- Minimal flat visual language: no boxed panels around ordinary content, subtle borders, and the editor border color encodes the current thinking level.
- Startup header lists shortcuts and loaded context (`AGENTS.md` files, capabilities/skills) rather than a config panel.
- Footer shows cwd, session name, model, context usage, and token/cache usage/cost. Keyboard hints live behind `/hotkeys`, not permanently in the footer.

### Transcript
- Tool calls and results are compact single-line rows that can be expanded or collapsed inline with `Ctrl+O`.
- Thinking blocks can be shown or hidden with `Ctrl+T`.
- Assistant output is rendered as markdown (with code blocks), not raw streaming text.

### Editor
- `/` opens a command palette with descriptions.
- `@` opens fuzzy file search; `Tab` completes paths.
- `Ctrl+G` opens the current prompt in `$VISUAL` / `$EDITOR`.
- `!command` runs a shell command and sends its output to the model; `!!command` runs it without sending.
- Multi-line input via `Shift+Enter` (or `Ctrl+J` where terminal support is limited).

### Interaction Model
- You can keep typing while the agent works.
  - `Enter` sends a message that steers/queues and guides the next response.
  - `Alt+Enter` queues a follow-up for after the current task.
  - `Alt+Up` returns queued messages to the editor.
  - `Esc` aborts the current work and returns queued messages to the editor.
- `Ctrl+C` clears the editor on first press and exits on double press; `Ctrl+D` exits when the editor is empty.
- `Esc` twice opens `/tree`.
- `Ctrl+L` opens the model selector; `Shift+Tab` cycles the thinking level.

### Overlays and Sessions
- Interactive overlays replace the editor for `/settings`, `/model`, `/tree`, `/sessions`, and similar flows.
- Sessions are persisted with names and tree/branch navigation (`/tree`, `/fork`).

---

## Current State of `small-coder`

Status as of the `feat/terminal-ui` branch after the full-screen layout, theme refresh, markdown rendering, compact approvals, header activity spinner, and mouse scrolling updates:

| Area | Current behavior | Remaining gap vs pi |
|---|---|---|
| `tui.py` | Full-screen `prompt_toolkit.Application` wired into `cli.py` for TTY sessions; minimal header with separator rule and an editor top rule that shows the animated working spinner, scrollable transcript with mouse-wheel support, compact bottom approval panel, three-line rule-framed editor, two-line footer; headless/non-TTY path preserved | No `/sandbox` lifecycle commands in the full-screen slash handler, no overlays beyond inline approvals |
| Rendering | Structured `TranscriptState` entries (`user`, `assistant`, `thinking`, tool call/result, diff, notice, meta) rendered by `TranscriptControl` with wrapping and caches; assistant answers render common markdown blocks and inline styles | Markdown coverage is intentionally lightweight (no tables or nested block structures) |
| `Ctrl+O` | Toggles inline expansion of tool output and diffs; `/expand` and `/diffs` use the same state | Expansion is global rather than per-entry selection |
| Editor | Slash-command palette with descriptions and `/permissions` subcommand completion; fuzzy `@` file references via `PromptCompleter`/`FileReferenceCompleter`; `Ctrl+J` newline | File walker skips hidden/cache directories but does not parse `.gitignore`; no `!` shell mode, external editor (`Ctrl+G`), or interactive pickers |
| Turn input | `Enter` queues input while a turn runs; `Esc` cancels the turn (via `CancellationToken` and task cancellation) and restores queued text to the editor; `Ctrl+C`/`Ctrl+D` exit semantics | No `Alt+Enter` follow-up distinction or `Alt+Up` queue recall; steering does not inject into an in-flight model request |
| Header/footer | Minimal fixed header with brand/version and separator rule; the editor top rule splits on the left to show the animated working spinner while active; footer line 1 shows cwd, model, permissions, sandbox label/container ID, context %, session token totals, and scrolled indicator; footer line 2 shows last-turn usage or shortcuts | No cache/cost metrics, context bar, loaded `AGENTS.md`/capability summary, or `/hotkeys` overlay |
| Slash commands | `/help`, `/tools`, `/settings`, `/usage`, `/permissions <strict|read-only|auto|full>`, `/diffs`, `/expand`, `/clear`, `/exit` | No `/model`, `/sandbox`, `/sessions`, `/tree`, `/fork`, or `/export`; text output only, not pickers |
| Approvals | Compact bottom-anchored single-key panel (`y`/Enter once, `s` target, `t` tool, `n`/Esc deny, `d` deny+reason) with bounded diff preview and `PERSON ONLY` guard | No mouse or scrollable approval detail view beyond bounded preview |
| Sessions | In-memory message history and editor history file; `/clear` resets conversation | No persisted/named sessions, branching/tree navigation, or export |
| Thinking | Collapsible thinking blocks toggled with `Ctrl+T`; adaptive reasoning still controls model behavior | No `Shift+Tab` thinking-level cycling or persistent spinner-free status detail beyond editor title |
| Theming | Centralized flat `TuiPalette` + `build_tui_style` in `tui_theme.py` with custom palette support | Dark palette only; no selectable themes or Rich theme parity for headless output |

---

## Roadmap, in Priority Order

> **Status:** Phase 1, Phase 2.1–2.2 (basic `@` file completion and slash completion menu), Phase 3.1/3.2/3.3/3.6, and Phase 4's full-screen `prompt_toolkit` layout are implemented on `feat/terminal-ui`. The unchecked items below remain future work.

### Phase 1 — Finish the Foundation (mostly covered by `TUI_TASKS.md`)

1. **Wire `tui.py` into `cli.py`** per T2.1–T2.7:
   - Shared `PermissionSessionState` across agent rebuilds.
   - Shared `TurnTranscriptState`, `SessionStatusState`, and `TurnKeyWatcher`.
   - TUI approver via `make_tui_approver(...)`.
   - Cancellable turns via `run_cancellable_turn(...)` inside `tui_stdout_context(enabled=True)`.
   - `/sandbox`, `/diffs`, `/expand`, and `/permissions strict|read-only|auto|full`.
2. **Compact startup header**: version, model, cwd, loaded `AGENTS.md`, active tools/capabilities, and a hint to `/help` or `/hotkeys`. Replace `_print_banner`.
3. **Structured transcript model**: store typed entries in `TurnTranscriptState` (assistant text, thinking, tool call, tool result, diff, error, notice) so they can be re-rendered collapsed or expanded in place.
4. **Real `Ctrl+O` toggle**: collapse/expand tool output inline, with diffs shown as bounded blocks. Keep `/expand` and `/diffs` consistent with the same rendering path.

### Phase 2 — Editor and Input Loop (biggest "feels like pi" jump)

1. **`@` file completion**: walk the project (respect `.gitignore`) and fuzzy-match paths; insert the selected path as plain text. Add `Tab` path completion.
2. **Slash completion menu**: use `CompleteStyle.MULTI_COLUMN` or a clean single-column menu with descriptions. Turn `/permissions`, `/sandbox`, `/model`, and `/settings` into interactive pickers rather than text output.
3. **External editor**: `Ctrl+G` opens the current prompt buffer in `$VISUAL` / `$EDITOR` and reads the result back.
4. **Shell mode**: `!command` runs locally and sends output to the model; `!!command` runs without sending.
5. **Steer while running**: keep the prompt active during a turn.
   - `Enter` queues/steers the current turn.
   - `Alt+Enter` queues a follow-up for after the current task.
   - `Alt+Up` returns queued messages to the editor.
   - `Esc` aborts the turn and returns queued text to the editor.
6. **Key semantics**: `Ctrl+C` clears editor on first press and exits on double press; `Ctrl+D` exits when empty; `Ctrl+T` toggles thinking; `Shift+Tab` cycles thinking level if exposed.
7. **Multi-line input**: support `Shift+Enter` where terminal protocols allow it, keeping `Ctrl+J` as a reliable fallback.

### Phase 3 — Visual Language and Footer

1. **Centralized theme palette**: move Rich/prompt-toolkit styles into one theme module with dark/light variants and truecolor-to-256 fallback.
2. **Flatter layout**: remove Rich `Panel`s from normal transcript flow; keep panel-like framing only for approvals and errors.
3. **Compact tool rows**: e.g. `▶ edit_file src/app.py ✓ +3 −1`, with details shown when expanded. Avoid repeating verbose tool headers and result lines.
4. **Markdown output**: render assistant messages as markdown with fenced-code highlighting. Either buffer the final message and render once, or use a lightweight streaming markdown pass. Keep plain fallback for non-TTY output.
5. **Footer redesign**: `cwd · session · model · context% · ↑in ↓out R cache · cost`, width-aware truncation. Move keyboard hints out of the permanent footer into `/hotkeys`.
6. **Quiet thinking**: show a single collapsible thinking line rather than a persistent spinner with streaming tail text (spinner allowed as transient activity indicator only).

### Phase 4 — Full-Screen Component Renderer (exact parity)

Required for exact pi behavior: fixed editor/footer, scrollable transcript, transcript search, prompt jump, mouse scroll, and overlays.

Two options:

- **`prompt_toolkit` full-screen `Application`** (recommended for this repo):
  - Build a custom layout with `HSplit`/`VSplit`: scrollable transcript `Window`, editor pane, footer pane.
  - Use `FormattedTextControl` / custom `UIControl` per transcript entry, with per-entry render caches.
  - Add `PageUp`/`PageDown`, `Ctrl+Up/Down` prompt jump, transcript search, and overlay containers.
  - No new dependency; preserves existing `prompt_toolkit` input/key-binding code.
- **Textual**:
  - Faster to build widgets, scroll views, overlays, and CSS theming.
  - Adds a heavy dependency and effectively replaces the prompt-toolkit stack.

**Architectural rule from pi**: one component owns the terminal. Today `Console`, `Live`, `run_in_terminal`, and `patch_stdout` all write to stdout. Make all agent/display events update transcript state and let the app render/refresh (throttled ~30 fps). Do not re-render the entire transcript on every token: cache rendered lines per entry and only redraw the active entry.

Keep a fallback path: full-screen only when stdin/stdout are TTYs; non-TTY and plain mode keep current headless output behavior so tests and pipes remain stable.

### Phase 5 — Sessions and Extensibility

1. **Persistent sessions**: JSONL session files under `~/.config/small-coder/sessions/`, with `/sessions` picker and session naming.
2. **Tree/branching**: `/tree`, `/fork`, and navigation between branches.
3. **Export**: `/export` to markdown or JSON.
4. **Configurable keybindings**: named actions (pi-style) in `keybindings.toml`, plus `/hotkeys` to inspect active bindings.
5. **Themes**: selectable themes via `/settings` or config.
6. **Optional extension UI**: widgets/status/footer hooks if plugin UI matters later.

---

## Suggested Next Steps

The full-screen rewrite is in place. The highest-value follow-ups are now:

1. **Editor ergonomics:** `Ctrl+G` external editor, `!command`/`!!command` shell mode, `Shift+Enter` (where supported), and richer `@` path completion (`.gitignore`-aware).
2. **Interactive overlays:** picker panels for `/permissions`, `/model`, `/settings`, and `/sandbox [status|warm|stop]` plus lifecycle cleanup on exit.
3. **Transcript polish:** markdown rendering with fenced code blocks, per-entry expansion, and transcript search.
4. **Session continuity:** persisted JSONL sessions, `/sessions` picker, naming, and `/tree`/`/fork` branching.

---

## Verification Notes

- Preserve non-TTY behavior and keep `tests/test_cli.py` passing.
- `tests/test_tui.py`, `tests/test_tui_theme.py`, and `tests/test_tui_transcript.py` cover slash/`@` completion, footer formatting, approval key mapping, transcript wrapping/collapsing, streamed tool/diff events, slash commands, and unexpected-error surfacing.
- PTY smoke checks have covered startup, `/help`, `/exit`, streamed assistant output, and inline approval + `y`.
- Run before committing:
  - `uv run ruff format --check .`
  - `uv run ruff check .`
  - `uv run ty check`
  - `uv run pytest -v`
- Manual PTY smoke checks: toolbar/header responsiveness on resize, `Ctrl+O`/`Ctrl+T` toggles, `@` completion, steering while a slow turn runs, `Esc` across queued input, and clean output when piped.
