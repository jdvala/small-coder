# Implementation Plan — Remaining Pi-Parity & Production Features

Follow-up roadmap comparing `small-coder` against Pi (`pi-coding-agent`) and production-hardening goals. Each item below includes a self-contained prompt tailored for `small-coder`.

---

## 1. Session Persistence & `/resume`
Persist conversation `history` (`list[ModelMessage]`), `session_usage`, and `active_workspace_ref` under `~/.config/small-coder/sessions/` so sessions survive restarts and can be resumed via `--resume` / `/resume`.

### `small-coder` Prompt
```text
Implement session persistence and resume in `small-coder`:

1. Create `src/small_coder/sessions.py`:
   - Store sessions as JSON files under `Path.home() / ".config" / "small-coder" / "sessions"` (accepting an optional `sessions_dir: Path` parameter for tests).
   - Serialize/deserialize `history: list[ModelMessage]` using `pydantic_ai.messages.ModelMessagesTypeAdapter`.
   - Save metadata alongside messages: `session_id`, `updated_at`, `working_dir`, `model`, `session_usage` (`RunUsage`), and optional `workspace_ref` (`provider`, `id`).
   - Provide `save_session(...)`, `load_session(session_id, ...)`, `load_latest_session(...)`, and `list_sessions(...)`.

2. Wire into `src/small_coder/tui.py` and `src/small_coder/cli.py`:
   - Add `--resume [SESSION_ID]` (optional value: latest when omitted) and `--continue` alias to `build_parser()` in `src/small_coder/cli.py`.
   - Add `/resume [id]` and `/sessions` slash commands in `FullScreenTUI` (`SLASH_COMMANDS`, `_HELP_TEXT`, `_handle_slash`).
   - Auto-save the active session after each completed turn in `FullScreenTUI._run_turn` and `cli.py:run_repl`, and reset the active session ID on `/new`.

3. Tests & checks:
   - Add `tests/test_sessions.py` covering round-trip save/load, latest-session lookup, and `/resume` in `tests/test_tui.py` using `tmp_path`.
   - Keep code flat, typed, and simple (max 3 nesting levels).
   - Run `make fmt && make check` until all checks pass.
```

---

## 2. Live `/model` and `/thinking` Switching
Allow changing the active model or thinking level (`off | low | medium | high`) mid-session without restarting.

### `small-coder` Prompt
```text
Add live `/model` and `/thinking` slash commands in `src/small_coder/tui.py` and `src/small_coder/cli.py`:

1. In `src/small_coder/tui.py`:
   - Register `SlashCommand("/model", "<model>", "Switch active model for this session")` and `SlashCommand("/thinking", "<off|low|medium|high>", "Switch thinking level")` in `SLASH_COMMANDS`, `_SUBCOMMAND_CHOICES`, and `_HELP_TEXT`.
   - Extract a small helper `FullScreenTUI._rebuild_agent(self)` used by `_set_permissions`, `_new_session`, `/model`, and `/thinking` so `approver`, `remembered`, `permission_state`, `on_workspace_ref`, `on_sandbox_status`, and `synced_refs` are always preserved.
   - `/model <name>` updates `self.settings.agent.model`, rebuilds `self.agent`, updates `self.status.settings`, and adds a `dim` notice. Without args, prints the current model.
   - `/thinking <off|low|medium|high>` updates `self.settings.agent.thinking` (mapping `"off"` to `False`) and `routine_thinking`, rebuilds `self.agent`, and adds a `dim` notice.

2. In `src/small_coder/cli.py`:
   - Add `/model <name>` and `/thinking <off|low|medium|high>` handling in `handle_slash_command` / `run_repl`, rebuilding `active_agent` when `settings` changes.

3. Tests & checks:
   - Add tests in `tests/test_tui.py` and `tests/test_cli.py` verifying `/model` and `/thinking` update settings, preserve `synced_refs`, and reject invalid `/thinking` values.
   - Keep code flat, typed, and simple (max 3 nesting levels).
   - Run `make fmt && make check` until all checks pass.
```

---

## 3. Manual `/compact` Command
Allow triggering context compaction on demand (optionally with focus instructions) instead of waiting for the 70% automatic threshold.

### `small-coder` Prompt
```text
Add a `/compact` slash command in `src/small_coder/tui.py` and `src/small_coder/cli.py`:

1. Add a helper `compact_history(...)` in `src/small_coder/agent.py`:
   - Reuse the compaction logic (`DeduplicateFileReads` / `ClearToolResults` / `SlidingWindowCompaction`) or summarize older turns while keeping the most recent `settings.harness.keep_pairs` / `keep_messages` intact.
   - Return `(compacted_history, removed_count)` without mutating the caller's list in place until complete.

2. Wire `/compact` into `src/small_coder/tui.py` and `src/small_coder/cli.py`:
   - Register `SlashCommand("/compact", "", "Compact conversation history now")` in `SLASH_COMMANDS` and `_HELP_TEXT`.
   - When `/compact` runs, replace `self.history` (or `history` in `cli.py`) with the compacted history and print a notice showing how many messages/tool results were compacted.

3. Tests & checks:
   - Add unit tests in `tests/test_agent.py` and `tests/test_tui.py` verifying `/compact` shrinks older tool-call history while preserving recent turns.
   - Keep code flat, typed, and simple (max 3 nesting levels).
   - Run `make fmt && make check` until all checks pass.
```

---

## 4. Direct Shell Escape (`!command`)
Let users run quick shell commands directly from the prompt (`!git status`, `!pytest`) without burning an LLM request.

### `small-coder` Prompt
```text
Add `!command` shell escape support in `src/small_coder/tui.py` and `src/small_coder/cli.py`:

1. Add a helper `run_user_shell_command(command: str, settings: SandboxSettings, ref: WorkspaceRef | None) -> tuple[int, str]` (in `src/small_coder/plugins.py` or `tui.py`):
   - If `ref` is attached and `settings.backend != "local"`, execute the command inside the active sandbox workspace via `resolve_workspace(settings)` + `ws.run(command, shell=True)`.
   - Otherwise execute locally in `settings.working_dir` via `asyncio.create_subprocess_shell`.

2. Handle `!` prefix in `FullScreenTUI._on_accept` (`src/small_coder/tui.py`) and `run_repl` (`src/small_coder/cli.py`):
   - When the trimmed input starts with `!` and has a non-empty command after `!`, run it via an async task (without calling `agent.run`), record the command and output in the transcript (e.g. `add_tool_call` / `add_tool_result` or notice), and print exit code + bounded output.

3. Tests & checks:
   - Add tests in `tests/test_tui.py` and `tests/test_cli.py` mocking subprocess/workspace execution to verify `!echo hi` bypasses `agent.run` and renders output.
   - Keep code flat, typed, and simple (max 3 nesting levels).
   - Run `make fmt && make check` until all checks pass.
```

---

## 5. Skills & Prompt Templates (`SKILL.md`)
Wire `pydantic-ai-harness[skills]` (already an optional dependency in `pyproject.toml`) and reusable `.md` prompt templates.

### `small-coder` Prompt
```text
Wire optional `skills` support into `small-coder`:

1. In `src/small_coder/settings.py`:
   - Add `skills_dirs: list[Path] = Field(default_factory=list)` and `enable_skills: bool = False` to `PluginSettings`.

2. In `src/small_coder/agent.py`:
   - When `settings.plugins.enable_skills` is `True`, load the skills capability from `pydantic_ai_harness` (raising a clear `PluginError` instructing `uv add 'small-coder[skills]'` if the extra is not installed) and append it in `build_capabilities`.

3. In `src/small_coder/tui.py`:
   - Add `/skills` slash command (optional) or surface loaded skill directories in `/settings`.

4. Tests & checks:
   - Add tests in `tests/test_plugins.py` and `tests/test_settings.py` covering `enable_skills=False` (default) and missing-extra `PluginError` handling.
   - Keep code flat, typed, and simple (max 3 nesting levels).
   - Run `make fmt && make check` until all checks pass.
```

---

## 6. Smarter Copy-In Filtering & Conflict-Safe Sync-Back
Speed up unmounted container startup by honoring `.gitignore` / skipping caches, and prevent sync-back from overwriting host files edited mid-session.

### `small-coder` Prompt
```text
Improve sandbox copy-in filtering and conflict-safe sync-back in `src/small_coder/plugins.py`:

1. Copy-in filtering (`_build_sync_tar` and `sync_workspace_files`):
   - Skip `_SYNC_BACK_SKIP_PARTS` (`.git`, `__pycache__`, `.pytest_cache`, `.ruff_cache`, `.mypy_cache`, `node_modules`) during `_build_sync_tar` in addition to `.venv` when `skip_venv=True`.
   - Keep fallback file-by-file copy aligned with the same skip rules.

2. Conflict-safe sync-back (`SyncProjectCapability` & `sync_back_workspace_files`):
   - Record SHA-256 hashes of files synced into the container (`base_hashes: dict[str, str]`) keyed by workspace ref.
   - During `sync_back_workspace_files`, if a host file exists and its current hash differs from both the container file and the recorded `base_hashes` entry, skip overwriting it and return it in a `conflicts` list (or emit a warning) so host edits made mid-session are not clobbered.

3. Tests & checks:
   - Add tests in `tests/test_plugins.py` verifying `.git` / `__pycache__` are skipped on copy-in and host-modified files are not overwritten on conflict.
   - Keep code flat, typed, and simple (max 3 nesting levels).
   - Run `make fmt && make check` until all checks pass.
```

---

## 7. Signal Cleanup, Missing-Image UX, & Guardrail Notices
Harden container cleanup on `SIGTERM`/`SIGHUP`, give a clear error/build prompt if `small-coder-sandbox:latest` isn't built, surface guardrail notices in the transcript, and add `--debug` logging.

### `small-coder` Prompt
```text
Harden sandbox lifecycle, guardrail visibility, and diagnostics:

1. Missing default image check (`src/small_coder/sandbox/__init__.py`, `src/small_coder/tui.py`, `src/small_coder/cli.py`):
   - When `settings.sandbox.backend in ("apple-container", "docker")` and `settings.sandbox.image == DEFAULT_SANDBOX_IMAGE`, if container startup fails due to a missing image, include: `Run 'small-coder --build-sandbox' (or 'make sandbox-image') to build the sandbox image.` in the error message.

2. Guardrail visibility (`src/small_coder/small_model.py`, `src/small_coder/tui.py`):
   - Add an optional `on_guardrail: Callable[[str], None] | None = None` callback to `ThinkingBudgetState` / `build_loop_detector` and `ExhaustedRetryRecovery`, wired to `FullScreenTUI._on_sandbox_status` (or a `dim` transcript notice) when thinking budget interrupts or retry recovery triggers.

3. Diagnostics (`src/small_coder/cli.py`):
   - Add `--log-file PATH` (and/or `--debug`) to `build_parser()` to configure Python `logging` to a file for debugging container and model errors.

4. Tests & checks:
   - Add focused tests in `tests/test_small_model.py`, `tests/test_plugins.py`, and `tests/test_cli.py`.
   - Keep code flat, typed, and simple (max 3 nesting levels).
   - Run `make fmt && make check` until all checks pass.
```
