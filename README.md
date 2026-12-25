# small-coder

A minimal, extensible 4-tool coding harness built with **`pydantic-ai`**, **`pydantic-ai-harness`**, **`pydantic-settings`**, and **`pydantic-ai-apple-container`**, tuned specifically for **20B–30B parameter models** (such as `qwen4`).

## Design Principles

- **Strictly 4 tools (inspired by `pi`):** Only `read_file`, `write_file`, `edit_file`, and `run_command` are registered by default. All safeguards operate via zero-tool capabilities, and `plugins.allow_extra_tools=false` prevents plugins from quietly expanding the tool list.
- **Built for 20B–30B model quirks:**
  - **Anti-overthinking & loop guards:** `AdaptiveReasoning` disables thinking (`think: false` on Ollama, `enable_thinking: false` on OpenAI-compatible servers) on routine tool-result continuations and on overthinking retries; `DetectLoops` + `ThinkingBudgetDetector` aborts runaway thinking in both `thinking` and `<think>` text streams (`max_thinking_tokens = 1000`, `temperature = 0.6`, `retries = 10`), and `RepeatedToolGuard` (`harness.repeated_tool_threshold = 2`, `0` to disable) intercepts consecutive repeated tool calls early with a summary of the last 2 thoughts and tool calls.
  - **JSON & retry resilience:** `RepairToolArguments` fixes malformed JSON (`json-repair`), `ReportToolErrors` surfaces exceptions as `ToolFailed`, and `ExhaustedRetryRecovery` prevents repeated edit mismatches from aborting the run.
  - **Small-context hygiene:** `BoundToolOutputs` caps large outputs without extra tools, `CompactionThreshold` + `TieredCompaction` (`DeduplicateFileReads` → `ClearToolResults` → `SlidingWindowCompaction`/`SummarizingCompaction`) compacts at 70% of explicit `context_window`, and `ClampOversizedMessages` clamps single runaway parts.
  - **Groundedness & verification:** `RepoContext` loads `AGENTS.md`/`CLAUDE.md`, `ReportStaleFiles` flags externally modified files, `RequireVerification` prompts for test/lint verification after edits, and `WrapUpAtLimits` finishes cleanly at budget limits.
- **Centralized settings (`pydantic-settings`):** Separated `AgentSettings`, `HarnessSettings`, `PermissionsSettings`, `SandboxSettings`, and `PluginSettings` composed in `AppSettings` (supports `SMALL_CODER_*` env vars, `.env`, and `small-coder.toml`).
- **Permissions & Sandboxing:** Defaults to `strict` approvals (`mode="read-only"`, `ask_every_tool=True`) with inline approval prompts for every tool call, and swaps cleanly to `LocalWorkspace` or `apple-container` (`pydantic-ai-apple-container`), `docker`, `boxlite`, `smol`, or custom `module:Class` plugins.

## Quick Start

```bash
uv sync --dev
uv run small-coder --help
uv run small-coder --version
uv run small-coder --print-config
```

Start an interactive full-screen session against local Ollama `qwen4`:

```bash
uv run small-coder
```

Run a single-shot task inside an Apple Silicon micro-VM (`container system start` running):

```bash
uv run small-coder --sandbox apple-container "Inspect this repo and write a quick test"
```

Run against Docker (recommended on **Windows** via Docker Desktop + WSL2, and **Linux**) with read-only permissions:

```bash
# Build the included polyglot sandbox image (Python / Rust / Go)
uv run small-coder --build-sandbox --sandbox docker

# Run inside Docker
uv run small-coder --sandbox docker --mode read-only "Review main.py for bugs"
```

Or configure Docker in `small-coder.toml` so it is used automatically on Windows/Linux:

```toml
[sandbox]
backend = "docker"
image = "small-coder-sandbox:latest"
mount_project = true
allow_internet_access = true
```

On Windows, make sure **Docker Desktop** (with WSL2 enabled) is running, or run `small-coder` inside WSL2 with `--sandbox docker` (or `--sandbox boxlite` after `uv sync --extra boxlite`). `apple-container` is macOS Apple Silicon only.

## Sandbox Sync Behavior (`apple-container` / `smol`)

Unlike bind-mounted backends (`docker`, `boxlite`), `apple-container` and `smol` copy project files into an isolated container on the first turn (skipping `.venv` on macOS and running `uv sync` if `allow_internet_access = true`), and automatically sync modified files back to the host on exit (or manually via `/sync-back`).

- **Only byte-changed files are counted:** `/sync-back` compares container files against the host (excluding `.venv`, `.git`, and caches). After `/sync-back` writes changes, exiting immediately afterward sees `0` differences.
- **`uv sync` side effects:** Even without agent edits, `uv sync` on the first turn may update `uv.lock` or package metadata, which will be synced back.
- **Avoid host edits mid-session:** Do not edit files on the host while an unmounted sandbox container is running — sync-back treats any byte mismatch as a container change and will overwrite the host copy.
- **`git commit` and `git merge` are blocked:** `run_command` blocks `git commit` and `git merge` (even in `--no-permission` / YOLO mode). Because `.git` is excluded from sync-back to protect host repository history, commits made inside an isolated container would be lost on exit while leaving host files unstaged — review synced-back changes and run `git commit` / `git merge` on the host instead.

## Interactive Full-Screen TUI

When stdin and stdout are attached to a terminal, interactive sessions run a flat, pi-inspired full-screen TUI with a minimal header (brand/version and separator rule), scrollable transcript, compact bottom approval area, three-line editor, and two-line status footer. Piped stdin, tests, and custom prompt readers keep the plain line-oriented output path.

- **Transcript:** streamed assistant text renders markdown (headings, lists, quotes, fenced code, inline formatting, and links) and updates in place; `Ctrl+O` expands/collapses tool output and diffs, and `Ctrl+T` shows/hides thinking blocks. Mouse wheel, `PageUp`/`PageDown` scroll history, while `Ctrl+Home`/`Ctrl+End` jump to the top/bottom.
- **Editor:** three input lines framed by top/bottom rules; while a turn is running, the top rule splits on the left to show the animated working spinner; `Enter` sends, `Ctrl+J` inserts a newline, `/` completes slash commands with descriptions, and `@` fuzzy-completes project file paths. Typing while a turn is running queues the next message; `Esc` cancels the turn and returns queued input to the editor.
- **Approvals:** compact prompts appear inline at the bottom above the editor. `y`/`Enter` allows once, `s` allows the same target for the session, `t` allows the tool for the session, `n`/`Esc` denies, and `d` denies with a custom reason. Session-wide grants are disabled for `PERSON ONLY` protected paths/rules.
- **Slash commands:** `/help`, `/tools`, `/settings`, `/usage`, `/permissions <strict|read-only|auto|full>`, `/diffs`, `/expand`, `/clear`, and `/exit`.
- **Exit and cancellation:** `Ctrl+C` clears the editor on the first press and exits on a double press; `Ctrl+D` exits when the editor is empty.
- **Status footer:** line 1 shows working directory, model, permission mode, sandbox label/active container ID, context usage, session token totals, and whether the transcript is scrolled back; line 2 shows the last turn usage summary or keyboard hints before the first turn.

## Project Structure

```text
src/small_coder/
├── __init__.py          # Public package exports
├── cli.py               # CLI flags, single-shot runner, --inspect, and headless REPL
├── sandbox/             # Dedicated polyglot Containerfile & sandbox image builder
├── core/                # Main harness logic
│   ├── agent.py         # 4-tool Agent assembly, capability stack, compact_history
│   ├── model.py         # Ollama / OpenAI-compatible / cloud Model builder
│   ├── small_model.py   # ThinkingBudgetDetector, RepeatedToolGuard, EditFileRecovery, RepoSymbolMap
│   ├── permissions.py   # Permissions rules, approval scopes, terminal [y/s/t/n/d] prompts
│   ├── plugins.py       # Capability, workspace, and sync-in/sync-back plugin loader
│   ├── settings.py      # Centralized pydantic-settings classes
│   ├── sessions.py      # Session persistence & resume store
│   └── diagnostics.py   # Live JSONL TraceRecorder and read-only Unix inspect socket
└── ui/                  # Frontend TUI & terminal display
    ├── tui.py           # Full-screen prompt-toolkit app, approvals, slash commands, @ files
    ├── tui_theme.py     # Flat pi-inspired palette and prompt-toolkit style map
    ├── tui_transcript.py # Structured transcript entries, wrapping, and collapsible rendering
    └── display.py       # Headless Rich streaming display, token formatting, diffs, approval cards
```

See [docs/SMALL_MODEL_GUIDE.md](docs/SMALL_MODEL_GUIDE.md) for a deep dive into thinking-budget recovery, `RepeatedToolGuard`, edit/syntax safeguards, and configuration.

See [TUI_UI_IMPROVEMENT.md](TUI_UI_IMPROVEMENT.md) for the pi-parity gap analysis and remaining roadmap, and [TUI_PLAN.md](TUI_PLAN.md) / [TUI_TASKS.md](TUI_TASKS.md) for the historical Pax-inspired plan.

## Extending with Plugins

See [docs/capabilities-catalog.md](docs/capabilities-catalog.md) for the full list of `pydantic-ai` and `pydantic-ai-harness` capabilities and [examples/custom_plugin.py](examples/custom_plugin.py) for writing custom capabilities and `WorkspaceBackend` plugins.

## Development Checks

```bash
uv run ruff format --check .
uv run ruff check .
uv run ty check
uv run pytest -v
```
