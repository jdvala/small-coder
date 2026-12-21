# Production Readiness Tasks

Follow-up tasks to harden `small-coder` for production use.

## 1. Session Persistence & Recovery
- [ ] **Save & resume sessions (`--resume` / `/resume`)**: Persist `history` (`ModelMessagesTypeAdapter`), `session_usage`, and `active_workspace_ref` under `~/.config/small-coder/sessions/` instead of keeping conversation state in memory only.

## 2. Sandbox Sync & Container Hardening
- [ ] **Ignore caches & `.gitignore` on copy-in (`src/small_coder/plugins.py`)**: Update `_build_sync_tar` to skip `.git`, `__pycache__`, `.pytest_cache`, `.ruff_cache`, `node_modules`, and `.gitignore` entries instead of only `.venv`.
- [ ] **Conflict-safe sync-back (`src/small_coder/plugins.py`)**: Track base hashes of files synced into the container so `sync_back_workspace_files` does not overwrite files modified on the host mid-session, and decide how to handle deletions/renames made in the container.
- [ ] **Signal & orphan container cleanup (`src/small_coder/tui.py`, `src/small_coder/cli.py`)**: Handle `SIGTERM`/`SIGHUP` for container cleanup on terminal close, and add a stale-container cleanup check or `/cleanup` command.
- [ ] **Missing default image UX (`src/small_coder/sandbox/__init__.py`)**: Detect when `small-coder-sandbox:latest` has not been built yet and either offer to build it or surface a clear actionable error telling the user to run `small-coder --build-sandbox` / `make sandbox-image`.

## 3. TUI & Small-Model Ergonomics
- [ ] **Auto-expanding prompt box (`src/small_coder/tui.py`)**: Allow `FullScreenTUI.editor` to expand dynamically for pasted multi-line/wrapped prompts and shrink back to 3 lines on submit.
- [ ] **Guardrail visibility (`src/small_coder/small_model.py`, `src/small_coder/tui.py`)**: Emit a brief status notice in the transcript when `ThinkingBudgetDetector` interrupts overthinking or `ExhaustedRetryRecovery` triggers.
- [ ] **Document/align YOLO vs `FileSystem` protected paths (`src/small_coder/agent.py`, `README.md`)**: Clarify (or override when `permissions.no_permission = true`) `pydantic_ai_harness.FileSystem`'s built-in `**/.env` protection.

## 4. Diagnostics & Distribution
- [ ] **Debug logging / telemetry (`src/small_coder/cli.py`)**: Add `--debug` / `--log-file` support (or wire up the optional `logfire` dependency) for inspecting raw model requests, tool payloads, and container commands.
