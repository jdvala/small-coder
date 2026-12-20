# small-coder

A minimal, extensible 4-tool coding harness built with **`pydantic-ai`**, **`pydantic-ai-harness`**, **`pydantic-settings`**, and **`pydantic-ai-apple-container`**, tuned specifically for **20B–30B parameter models** (such as `qwen4`).

## Design Principles

- **Strictly 4 tools (inspired by `pi`):** Only `read_file`, `write_file`, `edit_file`, and `run_command` are registered by default. All safeguards operate via zero-tool capabilities, and `plugins.allow_extra_tools=false` prevents plugins from quietly expanding the tool list.
- **Built for 20B–30B model quirks:**
  - **Anti-overthinking:** `AdaptiveReasoning` drops thinking on routine tool-result continuations, and `DetectLoops` + `ThinkingBudgetDetector` aborts both repeating and runaway non-repeating thinking streams (`max_thinking_chars`).
  - **JSON & retry resilience:** `RepairToolArguments` fixes malformed JSON (`json-repair`), `ReportToolErrors` surfaces exceptions as `ToolFailed`, and `ExhaustedRetryRecovery` prevents repeated edit mismatches from aborting the run.
  - **Small-context hygiene:** `BoundToolOutputs` caps large outputs without extra tools, `CompactionThreshold` + `TieredCompaction` (`DeduplicateFileReads` → `ClearToolResults` → `SlidingWindowCompaction`/`SummarizingCompaction`) compacts at 70% of explicit `context_window`, and `ClampOversizedMessages` clamps single runaway parts.
  - **Groundedness & verification:** `RepoContext` loads `AGENTS.md`/`CLAUDE.md`, `ReportStaleFiles` flags externally modified files, `RequireVerification` prompts for test/lint verification after edits, and `WrapUpAtLimits` finishes cleanly at budget limits.
- **Centralized settings (`pydantic-settings`):** Separated `AgentSettings`, `HarnessSettings`, `PermissionsSettings`, `SandboxSettings`, and `PluginSettings` composed in `AppSettings` (supports `SMALL_CODER_*` env vars, `.env`, and `small-coder.toml`).
- **Permissions & Sandboxing:** Defaults to `LocalWorkspace` + `Permissions('auto')` with inline `[y/a/N]` approvals (`HandleDeferredToolCalls` + `approval_ask`), and swaps cleanly to `apple-container` (`pydantic-ai-apple-container`), `docker`, `boxlite`, `smol`, or custom `module:Class` plugins.

## Quick Start

```bash
uv sync --dev
uv run small-coder --help
uv run small-coder --version
uv run small-coder --print-config
```

Start an interactive REPL against local Ollama `qwen4`:

```bash
uv run small-coder
```

Run a single-shot task inside an Apple Silicon micro-VM (`container system start` running):

```bash
uv run small-coder --sandbox apple-container "Inspect this repo and write a quick test"
```

Run against Docker with read-only permissions:

```bash
uv run small-coder --sandbox docker --mode read-only "Review main.py for bugs"
```

## Project Structure

```text
src/small_coder/
├── settings.py      # Centralized pydantic-settings classes
├── model.py         # Ollama / OpenAI-compatible / cloud Model builder
├── plugins.py       # Capability & workspace plugin loader (module:Class + entry_points)
├── small_model.py   # ThinkingBudgetDetector, BoundToolOutputs, ExhaustedRetryRecovery
├── permissions.py   # Permissions rules & terminal [y/a/N] approval prompt
├── agent.py         # 4-tool Agent assembly + capability stack
├── display.py       # Flicker-free streaming text & thinking spinner display
└── cli.py           # REPL, slash commands (/usage, /settings, ...), single-shot runner
```

## Extending with Plugins

See [docs/capabilities-catalog.md](docs/capabilities-catalog.md) for the full list of `pydantic-ai` and `pydantic-ai-harness` capabilities and [examples/custom_plugin.py](examples/custom_plugin.py) for writing custom capabilities and `WorkspaceBackend` plugins.

## Development Checks

```bash
uv run ruff format --check .
uv run ruff check .
uv run ty check
uv run pytest -v
```
