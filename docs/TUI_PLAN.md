# Implementation Plan: Pax-Inspired Responsive TUI, Per-Tool Permissions & Sandbox Lifecycle

> Historical design plan. Per-tool permissions, diff/event capture, and workspace tracking shipped as described; the interactive UI was ultimately implemented as a full-screen `prompt_toolkit` application (see `README.md` and `TUI_UI_IMPROVEMENT.md`) rather than the inline prompt/session design below.

## Goal Description

Upgrade `small-coder` from a minimal prompt-and-stream loop into a responsive, production-ready terminal coding interface inspired by **Pax** (`pydantic-ai-pax`), while keeping the strict 4-tool core (`read_file`, `write_file`, `edit_file`, `run_command`), flat typed Python (max 3 nesting levels), and lightweight existing dependencies (`prompt-toolkit`, `rich`, `pydantic-ai`, `pydantic-ai-harness`).

This milestone addresses three connected gaps discovered in interactive use:
1. **Per-tool-call permissions (every read, write, edit, command, and plugin tool):** Currently `PermissionsSettings.mode` defaults to `"auto"`, which skips confirmation on `read_file`, `write_file`, `edit_file`, and non-matching commands; even `"read-only"` leaves `read_file` unprompted and `approval_ask()` ignores calls lacking `_AskedMetadata`. We will gate every tool call by default and offer 1-key Pax-style approvals (`[y] Once`, `[s] Same target`, `[t] Tool session`, `[n] Deny`).
2. **Responsive, Pax-inspired TUI:** Replace the plain banner/prompt loop with a responsive `prompt-toolkit` + `Rich` terminal UI featuring a sticky dynamic bottom status toolbar, live `/` command palette with descriptions, inline unified diffs before edits and after execution, `Ctrl+O` expandable last tool/command output, responsive `Esc` / `Ctrl+C` turn cancellation, and non-blocking single-key inline approval prompts.
3. **Apple Container visibility & lifecycle:** Surface lazy container startup in the status bar (`container_id`), allow eager startup (`--warm-sandbox` / `/sandbox`), and cleanly `destroy()` ephemeral sandbox containers on exit unless `--keep-sandbox` is requested.

---

## User Review Required

> [!IMPORTANT]
> **Default Permission Strictness Change:** Launching `small-coder` without flags will now default to asking approval on **every** tool call (`read_file`, `write_file`, `edit_file`, `run_command`, and custom plugin tools), shown as `strict` in the status bar (`PermissionsSettings(mode="read-only", ask_every_tool=True)`). Users can switch dynamically anytime with `/permissions <strict|read-only|auto|full>` or `--mode`.

> [!NOTE]
> **Why Apple Container Appeared Missing Initially:** `pydantic-ai-apple-container` starts containers **lazily on the first tool call** with generated names `pydantic-ai-<32-hex>` (never named `small-coder`) and leaves them behind when exiting (`container ls -a` showed running container `pydantic-ai-e7c8cc34edab454e8aec3fe52b23bff4` alongside stopped containers from earlier runs). The plan tracks the active `WorkspaceRef`, displays it live in the status bar, and destroys session-created containers on REPL exit.

---

## Architecture & Flow

```mermaid
flowchart TB
    Call["Model issues tool call<br/>(read_file / edit_file / write_file / run_command / plugin)"]
    Perm["Harness Permissions<br/>(rules, protected_paths, mode)"]
    AllTools["RequireToolApproval<br/>(checks allow rules, session target/tool cache)"]
    Handler["make_deferred_approval_handler<br/>(unifies PermissionRequest + plain ApprovalRequired)"]
    Preview["Build diff / command / args preview"]
    KeyPrompt["1-key raw approval prompt<br/>[y] Once · [s] Same target · [t] Tool session · [n] Deny"]
    Exec["Execute tool in workspace<br/>(track WorkspaceRef & diff/output events)"]

    Call --> Perm
    Perm -->|"held (_AskedMetadata)"| Handler
    Perm -->|"passed through"| AllTools
    AllTools -->|"cached / allowed by rule"| Exec
    AllTools -->|"requires approval"| Handler
    Handler --> Preview --> KeyPrompt
    KeyPrompt -->|"y / s / t"| Exec
    KeyPrompt -->|"n (optional reason)"| Denied["ToolDenied returned to model"]
```

---

## Proposed Changes

### 1. Settings & Per-Tool Permission Engine

#### [MODIFY] [settings.py](src/small_coder/settings.py)
- Add `ask_every_tool: bool = True` to `PermissionsSettings`, and change default `mode` to `"read-only"` so all mutating calls go through `Permissions` while `RequireToolApproval` gates read/unannotated tools (`mode == "full"` bypasses both).
- Add `keep_sandbox: bool = False` and `warm_sandbox: bool = False` to `SandboxSettings` so ephemeral sandbox cleanup and startup behavior are declarative and inspectable via `--print-config`.

#### [MODIFY] [permissions.py](src/small_coder/permissions.py)
- Add `PermissionSessionState` dataclass holding:
  - `remembered_targets: set[RememberedApproval]` (for `Permissions` subjects)
  - `allowed_exact_calls: set[tuple[str, str]]` (for read/non-`_Asked` tool+subject session approvals)
  - `allowed_tools: set[str]` (when user presses `[t]` to allow a whole tool like `read_file` for the session)
- Add `ToolApprovalMetadata` & `RequireToolApproval(AbstractCapability[Any])`:
  - Uses `before_tool_execute`: when `mode != "full"` and `ask_every_tool=True`, skips only if matched by an explicit `PermissionsSettings.allow` rule (evaluated via `parse_permission_rules` + `decide`) or already approved in `PermissionSessionState` (`allowed_tools` or `allowed_exact_calls`), otherwise raises `ApprovalRequired` with subject/reason metadata.
  - Note: `write_file`, `edit_file`, `run_command`, and `protected_paths` are handled by `Permissions` first; `RequireToolApproval` cleanly covers `read_file` and any unannotated plugin tools without duplicating prompts.
- Add `ApprovalOutcome` / `make_deferred_approval_handler(approver, state=...)`:
  - Replaces `approval_ask(...)` in `HandleDeferredToolCalls` so BOTH `permission_requests(requests)` (`Permissions` asks) AND plain `ApprovalRequired` requests (`read_file` / custom tools) route through the same interactive approver, properly recording `approval_metadata('person', remember=...)` and updating `PermissionSessionState` (`exact` vs `tool`-wide).
  - Enforces `person_only` safety: `[t]` (`tool`-wide session grant) and `remember=True` are blocked whenever `request.person_only` is `True`.
- Add `build_approval_preview(call: ToolCallPart, working_dir: Path | None = None) -> tuple[str, str | None]`:
  - Formats the subject summary and builds a pre-execution unified diff (`difflib.unified_diff`) for `edit_file` (`old_text`/`new_text`/`replacements`) and `write_file` (diffing against existing local file if readable, or new-file `+` diff) so the user reviews the exact patch **before** approving.

---

### 2. Agent & Sandbox Workspace Tracking

#### [MODIFY] [agent.py](src/small_coder/agent.py)
- Wire `RequireToolApproval` and `make_deferred_approval_handler` into `build_capabilities(...)`.
- Add lightweight `TrackWorkspaceRef(AbstractCapability[Any])` hook (`after_run` / `before_tool_execute` reading `ctx.workspace.ref`) to report active `WorkspaceRef` (e.g., Apple Container `pydantic-ai-<hex>`, Docker container ID, or local path) back to the CLI session state in real time.
- Add `build_workspace_ref_destroyer(settings, entry_points)` / helper so `cli.py` can call `await capability.destroy(ref)` on `/exit` or `/sandbox stop` without coupling `cli.py` to backend internals.

#### [MODIFY] [plugins.py](src/small_coder/plugins.py)
- Ensure `resolve_workspace` cleanly exposes the workspace capability instance for lifecycle checks/cleanup (`destroy(ref)` if supported) and handles `warm_sandbox` probe cleanly (`Workspace.working_dir()`).

---

### 3. Pax-Inspired Display, Inline Diffs & Streaming Output

#### [MODIFY] [display.py](src/small_coder/display.py)
- Add `TurnTranscriptState` (tracks last tool outputs, last diffs, last command stdout/stderr, and active thinking/tool status for `Ctrl+O` expansion and `/diffs` / `/expand`).
- Handle native harness capability events inside `make_event_stream_handler`:
  - `PartStartEvent` / `PartDeltaEvent` (`ThinkingPart`, `TextPart`) — keep zero-flicker incremental streaming + 1-line transient spinner.
  - `FunctionToolCallEvent` — concise single-line tool call header (`▶ edit_file src/app.py`, `▶ read_file README.md (1..120)`, `▶ run_command uv run pytest`).
  - `FileEditedEvent` — render bounded syntax-colored unified diff (`+` green, `-` red, `@@` cyan, truncated cleanly at line cap) inline.
  - `CommandFinishedEvent` / `FunctionToolResultEvent` — single-line compact result summary (`✓ exit 0 · 14 lines (Ctrl+O to expand)` or concise snippet), stashing full text in `TurnTranscriptState` for instant `Ctrl+O` toggle.
- Add `render_unified_diff(diff_text: str, console: Console, *, max_lines: int = 40)` and `render_approval_card(request: ApprovalPromptInfo, console: Console)` using clean Rich styling cleanly bounded to terminal width (`console.width`).
- Expose `DisplayCallbacks` / `StreamDisplay.pause_for_prompt()` so any interactive approval or status redraw stops the thinking spinner cleanly before reading user input.

---

### 4. Responsive `prompt_toolkit` TUI & CLI Orchestration

#### [NEW] [tui.py](src/small_coder/tui.py)
Cleanly isolate all interactive terminal mechanics from `cli.py`:
- **`SlashCommand` registry & `SlashCommandCompleter`:** Structured metadata (`name`, `args_hint`, `description`) powering a responsive `prompt-toolkit` completion menu as soon as `/` is typed, styled cleanly with `CompleteStyle.MULTI_COLUMN` / concise descriptions (`complete_while_typing=True` for `/`).
- **`PromptStatusBar` (`bottom_toolbar`):** Dynamically renders a responsive, width-aware bottom bar using live session state:
  - Line 1 (compact): `model` · `perms badge (strict|read-only|auto|full)` · `sandbox (local | apple-container:<short-id> | docker:<short-id>)` · `tokens (in/out · ctx%)`
  - Line 2 (hints): `Enter submit · Alt+Enter newline · / commands · Esc stop turn · Ctrl+O last output · Ctrl+D exit`
- **`make_tui_approver(console, ...)`:**
  - Calls `render_approval_card(...)` (tool badge, reason, `PERSON ONLY` warning if protected, target/command, colorized unified diff preview for writes/edits).
  - Reads **single keypress** in raw terminal mode via `prompt_toolkit.input.create_input()` (async, non-blocking, responsive to `resize` / `Ctrl+C` / `Esc`), falling back cleanly to `input()` when stdin is not a TTY:
    - `y` / `Enter` -> approve once
    - `s` -> approve & remember exact target (`tool_name + subject`) for session
    - `t` -> approve & remember entire tool for session (unless `person_only`)
    - `n` / `Esc` -> deny
    - `d` -> deny + type a custom short instruction/reason returned to the model
- **`run_cancellable_turn(...)`:**
  - Wraps the agent turn in an `anyio` task group alongside an interactive key watcher (active in TTY outside approval prompts) so pressing **`Esc`** (or **`Ctrl+C`**) immediately cancels the streaming request (`scope.cancel()`), stops the spinner cleanly, notifies `[yellow]Turn cancelled (Esc).[/yellow]`, and keeps prior completed conversation history intact without hanging or corrupting state.
  - Binds **`Ctrl+O`** on the composer and displays the latest full command output / diff from `TurnTranscriptState`.
  - Runs stdout/console writes inside `prompt_toolkit.patch_stdout.patch_stdout(raw=True)` during interactive sessions so terminal state stays clean and responsive.

#### [MODIFY] [cli.py](src/small_coder/cli.py)
- Keep `cli.py` small and orchestrative: argument parsing (`build_parser`), CLI overrides (`apply_cli_overrides`), `run_turn`, slash commands (`/help`, `/tools`, `/settings`, `/permissions <strict|read-only|auto|full>`, `/sandbox [status|warm|stop]`, `/diffs`, `/expand`, `/usage`, `/clear`, `/exit`), headless/plain `run_repl`, and interactive TUI entry.
- Update `--mode` CLI choices to `("strict", "read-only", "auto", "full")` (mapping `strict` -> `mode="read-only", ask_every_tool=True`, `read-only` -> `mode="read-only", ask_every_tool=False`, `auto` -> `mode="auto", ask_every_tool=False`, `full` -> `mode="full", ask_every_tool=False`).
- Add `--warm-sandbox` and `--keep-sandbox` flags cleanly.
- On REPL exit (and `/sandbox stop`), if an ephemeral sandbox `WorkspaceRef` was created and `not settings.sandbox.keep_sandbox`, invoke `destroy(ref)` gracefully with a status notice (`Stopped sandbox container ...`).

#### [MODIFY] [README.md](README.md) & [small-coder.toml.example](small-coder.toml.example)
- Document per-tool approval keys (`y`/`s`/`t`/`n`/`d`), `/permissions strict|read-only|auto|full`, `Esc`/`Ctrl+O` keybindings, and Apple Container status/lifecycle options.

---

## Feature Branch Execution Order

1. `feat/per-tool-permissions`: Update `settings.py`, `permissions.py`, `agent.py`, and add thorough tests in `test_permissions.py` & `test_agent.py`. Verify & commit.
2. `feat/pax-diff-and-events`: Update `display.py` (pre-approval & post-edit colored unified diffs, `FileEditedEvent`/`CommandFinishedEvent` rendering, `TurnTranscriptState` output capture) + tests. Verify & commit.
3. `feat/pax-tui`: Add `tui.py` (status toolbar, slash command palette, raw single-key approver, `Esc`/`Ctrl+C` turn cancellation, `Ctrl+O` expansion, Apple Container status + cleanup lifecycle) + wire into `cli.py` + headless/TUI tests in `test_cli.py`. Verify & commit.
4. `feat/docs-tui`: Update `README.md` and `small-coder.toml.example` and run full CI checks + live PTY verification against `splash`. Merge all cleanly `--no-ff` into `main`.

---

## Verification Plan

### Automated Tests
After each feature branch and on final `main`:
```bash
uv run ruff format --check .
uv run ruff check .
uv run ty check
uv run pytest -v
```
New unit/integration tests will specifically cover:
1. `tests/test_permissions.py`: `RequireToolApproval` gating `read_file` by default, honoring explicit `allow` rules (`read_file(docs/*)`), `[y]`/`[s]`/`[t]`/`[n]`/`[d]` approval scopes, blocking `[t]` on `person_only` protected paths, and `mode="full"` bypass.
2. `tests/test_agent.py`: End-to-end 4-tool invariant preserved (`CORE_TOOL_NAMES`), `read_file` + `edit_file` + `run_command` all triggering the approver under default settings, plus cancellation safety.
3. `tests/test_cli.py`: `render_unified_diff` & `build_approval_preview` output, `SlashCommandCompleter` completions, status toolbar formatting (including container ID & token budget), `/permissions strict|auto|full`, `/sandbox`, `/diffs`, `/expand`, and `Esc` cancellation of an async slow mock turn in headless mode.
4. `tests/test_plugins.py`: Sandbox cleanup helper calling `destroy(ref)` on active workspace ref.

### Manual & Live PTY Verification
1. Start local REPL against `splash` (`http://127.0.0.1:8000/v1` with `meta-models/Muse-Glimmer-1.5-30B-GGUF:INT4-Q4_K`):
   - Verify sticky bottom toolbar shows model, `strict` mode, sandbox backend, and token usage; resize terminal window and confirm clean responsiveness.
   - Ask the model to inspect a file and propose an edit: verify approval prompt triggers on **each** `read_file`, displays diff preview before `edit_file`, accepts single-key `y` / `s` / `t` / `n`, and expands full shell output with `Ctrl+O`.
   - Start a long generation and hit `Esc` mid-stream: verify immediate cancellation back to prompt without UI corruption.
2. Run with `--sandbox apple-container --warm-sandbox`: verify `container ls` shows `pydantic-ai-...` immediately and status bar displays its container ID; exit REPL with `/exit` and verify `container ls` shows it cleanly removed.
