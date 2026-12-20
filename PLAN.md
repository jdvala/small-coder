# Implementation Plan: `small-coder` Harness for 20B–30B Models

## Goal Description

Build `small-coder` in `/Users/jay/Projects/small-coder` — a minimal, readable, pluggable terminal coding harness built with **Python 3.12+**, **`uv`**, **`pydantic-ai`**, **`pydantic-ai-harness`**, **`pydantic-settings`**, and **`pydantic-ai-apple-container`**.

The harness is explicitly designed around the behavior and constraints of **20B–30B parameter models** (both local OpenAI-compatible runtimes like Ollama / vLLM / llama.cpp and cloud providers like OpenRouter / Anthropic / OpenAI):

1. **Strict 4-tool core (like `pi`):** Expose only `read_file`, `write_file`, `edit_file` (from `FileSystem`) and `run_command` (from `Shell`) by default to minimize tool-schema overhead and prevent tool-selection confusion.
2. **Small-model anti-overthinking & reliability stack:** Compose zero-tool capabilities from `pydantic-ai` and `pydantic-ai-harness` (`AdaptiveReasoning`, `DetectLoops` with a custom `ThinkingBudgetDetector`, `RepairToolArguments`, `ReportToolErrors`, `ToolOutputLimits`, `CompactionThreshold` + `TieredCompaction` + `ClampOversizedMessages`, `ReportStaleFiles`, `RequireVerification`, `ReportRemainingBudget`, `WrapUpAtLimits`, `RepoContext`, `SystemReminders`, `RetryOnModelErrors`).
3. **Permissions & Sandboxing:** Default to `LocalWorkspace` gated by `Permissions('auto')` + interactive `[y/N/always]` approvals via `HandleDeferredToolCalls(approval_ask(...))`, and support seamless switching to isolated sandboxes — including **`AppleContainer`** (`pydantic-ai-apple-container`), **`DockerContainer`**, **`BoxLiteSandbox`**, **`SmolSandbox`**, or custom user `WorkspaceBackend`/`AbstractCapability` plugins.
4. **Centralized `pydantic-settings` & simple plugin architecture:** Separate configuration classes (`AgentSettings`, `HarnessSettings`, `PermissionsSettings`, `SandboxSettings`, `PluginSettings`) composed in `AppSettings(BaseSettings)`, loading from env vars, `.env`, or `small-coder.toml`.
5. **Simple Python, incremental git branches:** Shallow class hierarchy, ~8 small focused modules, committed step-by-step on feature branches merged cleanly into `main`.

---

## Architecture Overview

```mermaid
flowchart TB
    CLI["cli.py<br/>(REPL + one-shot runner + Rich stream)"] --> Builder["agent.py<br/>build_agent(settings)"]
    Settings["settings.py<br/>AppSettings (pydantic-settings)"] --> Builder
    Model["model.py<br/>Model + ModelSettings builder"] --> Builder
    Plugins["plugins.py<br/>Capability & Workspace loader"] --> Builder
    Perms["permissions.py<br/>Permissions + approval_ask"] --> Builder
    Small["small_model.py<br/>ThinkingBudgetDetector, _BoundToolOutputs,<br/>ExhaustedRetryRecovery"] --> Builder

    Builder --> Agent["pydantic_ai.Agent"]
    Agent --> Tools["Strictly 4 Tools:<br/>read_file, write_file, edit_file, run_command"]
    Agent --> ZeroToolCaps["Zero-Tool Small-Model Capabilities:<br/>AdaptiveReasoning, DetectLoops, RepairToolArguments,<br/>ClearToolResults, ToolOutputLimits, RepoContext,<br/>ReportStaleFiles, RequireVerification, WrapUpAtLimits"]
    Agent --> Workspace["Workspace / Sandbox:<br/>local | apple-container | docker | boxlite | smol | custom"]
```

---

## Complete `pydantic-ai` & `pydantic-ai-harness` Capabilities Catalog

Below is the verified inventory from `pydantic-ai==2.83.0` and `pydantic-ai-harness==0.83.0`, showing what is **enabled by default**, **disabled by default to protect 20B–30B models / keep 4 tools**, or **available via plugins**.

### A. Used by Default (Zero Extra Tools)

| Capability | Package | Why it matters for 20B–30B models |
|---|---|---|
| `LocalWorkspace` | `pydantic_ai.capabilities` | Default workspace (paired with `Permissions('auto')`). |
| `AdaptiveReasoning` | `pydantic_ai_harness` | Sets `deliberate='low'` on new turns/failures and `routine=False` (or `'minimal'`) on successful tool-result continuations to stop overthinking. |
| `DetectLoops` + `ThinkingBudgetDetector` | `pydantic_ai_harness` + custom | Catches verbatim thinking/text/arg repetition, repeated calls/results, A-B oscillations, **and** aborts runaway non-repeating thinking past `max_thinking_chars`. |
| `RepairToolArguments` | `pydantic_ai_harness` | Repairs malformed JSON (trailing commas, single quotes) emitted by 20B–30B models before schema validation. |
| `ReportToolErrors` | `pydantic_ai_harness` | Converts recoverable tool exceptions into `ToolFailed` so the model adapts rather than crashing. |
| `ToolOutputLimits` (`_BoundToolOutputs`) | `pydantic_ai_harness` + custom | Caps oversized outputs via `Spill(then=Truncate(...))` (spilling to workspace read via `read_file`, or truncating if read-only) without registering `read_tool_result`/`grep_tool_result`. |
| `CompactionThreshold` + `TieredCompaction` | `pydantic_ai` + `pydantic_ai_harness` | Triggers at `fraction=0.70` (with explicit `context_window`) and escalates cheap-to-expensive: `DeduplicateFileReads` -> `ClearToolResults` -> `SlidingWindowCompaction` (or `SummarizingCompaction`) until under `target_fraction=0.50`. |
| `ClampOversizedMessages` | `pydantic_ai_harness` | Head/tail clamps any single runaway part before it overflows small context windows. |
| `RepoContext(walk_up='repo_root', expose_inventory_tool=False)` | `pydantic_ai_harness` | Auto-loads `AGENTS.md` / `CLAUDE.md` from `ctx.workspace` into static instructions without adding a 5th tool. |
| `ReportStaleFiles` | `pydantic_ai_harness` | Alerts the model when a file changed on disk since it was last read/written. |
| `RequireVerification` | `pydantic_ai_harness` | Redirects the model to run tests/checks after edits before ending the run. |
| `ReportRemainingBudget` + `WrapUpAtLimits` | `pydantic_ai_harness` | Shows remaining requests/tokens and disables function tools on the final step to return a clean answer instead of `UsageLimitExceeded`. |
| `SystemReminders([GoalReanchor()])` | `pydantic_ai_harness` | Zero-LLM ephemeral tail anchor countering instruction fade without breaking prompt caching. |
| `Permissions` + `HandleDeferredToolCalls` | `pydantic_ai_harness` + `pydantic_ai` | Enforces `'full' | 'auto' | 'read-only'` + allow/ask/deny rules + `protected_paths`, prompting inline via `approval_ask`. |
| `RetryOnModelErrors` | `pydantic_ai.capabilities` | Retries transient local server / HTTP timeouts and empty responses. |
| `Caching` | `pydantic_ai.capabilities` | Enables prompt caching on providers that support it (no-op elsewhere). |

### B. Built-in 4 Tools

| Capability | Configuration | Registered Tools |
|---|---|---|
| `FileSystem` | `tools=('read_file', 'write_file', 'edit_file')`, `content_hashes=False`, `max_read_lines=400`, `max_read_chars=24_000`, `max_retries=5` | `read_file`, `write_file`, `edit_file` (3 tools) |
| `Shell` | `tools=('run_command',)`, `denied_commands=[]` (handled by `Permissions`), `default_timeout=30.0`, `max_output_chars=16_000`, `persist_cwd=True` | `run_command` (1 tool) |

### C. Available Sandbox & Workspace Providers

| Backend Key | Class | Notes on macOS Apple Silicon |
|---|---|---|
| `local` (default) | `LocalWorkspace` | Direct local directory; relies on `Permissions` (not kernel-isolated). |
| `apple-container` | `AppleContainer` (`pydantic-ai-apple-container`) | Hardware-isolated Linux micro-VM via Apple `container` CLI (`container system start`). |
| `docker` | `DockerContainer` | Local Docker/Podman container; supports `--volume` project mounting and `--network none`. |
| `boxlite` | `BoxLiteSandbox` (extra `[boxlite]`) | In-process micro-VM with host egress allowlist (`allowed_hosts`). |
| `smol` | `SmolSandbox` (extra `[smol]`) | Local `smolvm` micro-VM (`pydantic-ai-harness[smol]`). |
| `bubblewrap` / `ssh` / cloud | `BubblewrappedWorkspace`, `SSHWorkspace`, `E2BSandbox`, `ModalSandbox`, `DaytonaSandbox`, `KubernetesSandbox`, `RenderSandbox`, `SpritesSandbox`, `OpenSandbox`, `Agent37Sandbox`, `BoxdSandbox`, `BedrockAgentCoreSandbox` | Available via `module:Class` plugin syntax in `SandboxSettings.backend`. |

### D. Other `pydantic-ai-harness` Capabilities (Available via Plugins / Settings)

These are **not** enabled by default (to stay minimal and preserve the 4-tool invariant), and will be documented in `docs/capabilities-catalog.md`:
- **Context / Compaction alternatives:** `SlidingWindowCompaction`, `SummarizingCompaction`, `TieredCompaction`, `FallbackCompaction`, `InContextCompaction`, `ResetCompaction`, `CompactOnRequest`, `PruneToolResults`, `RelevanceCompaction`, `WarnNearLimits`, `ReportContextUsage`, `WorkLog`, `StepPersistence`, `ConversationSearch`, `Memory`.
- **Guardrails & Safety:** `InputGuardrail`, `OutputGuardrail`, `ToolGuardrail`, `StreamGuardrail`, `PromptInjectionDefender`, `ArtifactScanner`, `ApprovalReviewer`, `ToolCallJudge`, `ToolBudgets`, `SpendLimits`, `DenyUnanswered`, `RaiseContentFilterError`.
- **Extra-Tool / Multi-Agent / Research Capabilities (require `plugins.allow_extra_tools=True`):** `Planning`, `PlanMode`, `SubAgents`, `Peers`, `Skills`, `AskUser`, `CodeMode`, `IPythonCodeMode`, `DynamicWorkflow`, `BackgroundTools`, `Timers`, `CapabilityCreation`, `SmartSearch`, `MCP`, `WebSearch`, `WebFetch`, `ConvertFiles`, `FileUnderstanding`, `Coder`, `Researcher`.
- **Durability & Evals:** `TemporalDurability`, `DBOSDurability`, `PrefectDurability`, `AbsurdDurability`, `PGTaskDurability`, `AWSLambdaDurability`, `AzureDurableTaskDurability`, `TrajectoryJudge`, `Goal`, `RefineOutput`, `Instrumentation` (Logfire / OpenTelemetry).

---

## Git Branching & Commit Plan

Every milestone will be built on its own feature branch, verified with `ruff`, `ty`, and `pytest`, committed, and merged (`--no-ff`) into `main`:

1. **`main` (bootstrap):** Initialize git repo, `pyproject.toml` (`uv_build`), `.python-version` (`3.12`), `.gitignore`, `AGENTS.md`, `README.md`, `uv sync --dev`.
2. **`feat/settings`:** `src/small_coder/settings.py` + `tests/test_settings.py` (centralized `pydantic-settings` with separated config classes + TOML/env support).
3. **`feat/model-and-plugins`:** `src/small_coder/model.py` + `src/small_coder/plugins.py` + `tests/test_plugins.py` (local OpenAI-compatible & cloud model builder; capability & workspace plugin loader supporting `module:Class` and `entry_points`).
4. **`feat/small-model-guards`:** `src/small_coder/small_model.py` + `tests/test_small_model.py` (`ThinkingBudgetDetector`, `_BoundToolOutputs`, `ExhaustedRetryRecovery`, concise small-model instructions).
5. **`feat/permissions-and-agent`:** `src/small_coder/permissions.py` + `src/small_coder/agent.py` + `tests/test_agent.py` (workspace selection including `AppleContainer`, `Permissions` + `approval_ask`, full capability wiring, strict 4-tool enforcement).
6. **`feat/cli`:** `src/small_coder/cli.py` + `src/small_coder/__init__.py` + `tests/test_cli.py` (minimal Rich streaming CLI + single-shot + REPL + inline permission prompts).
7. **`feat/docs-and-examples`:** `docs/capabilities-catalog.md`, `examples/custom_plugin.py`, `.env.example`, final `README.md` polish.

---

## Proposed Changes

### Project Bootstrap (`main`)

#### [NEW] [pyproject.toml](file:///Users/jay/Projects/small-coder/pyproject.toml)
- Use `uv_build` backend and `requires-python = ">=3.12"` (matching `pydantic-ai-apple-container`).
- Core dependencies:
  - `pydantic-ai-slim[openai]>=2.83.0`
  - `pydantic-ai-harness[repair-tool-arguments]>=0.83.0`
  - `pydantic-settings>=2.12.0`
  - `pydantic-ai-apple-container>=0.1.0; sys_platform == "darwin" and platform_machine == "arm64"`
  - `rich>=13.0`
- Optional dependency groups: `anthropic`, `google`, `boxlite`, `smol`, `skills`, `mcp`, `logfire`.
- Dev dependencies: `pytest>=9.0`, `anyio>=4.7`, `ruff>=0.11`, `ty>=0.0.1a0`.
- Entry point `[project.scripts]`: `small-coder = "small_coder.cli:main"`.

#### [NEW] [.python-version](file:///Users/jay/Projects/small-coder/.python-version)
`3.12`

#### [NEW] [AGENTS.md](file:///Users/jay/Projects/small-coder/AGENTS.md)
Concise repo guidelines (run `uv run pytest`, `uv run ruff check .`, `uv run ty check`, keep tools strictly at 4, keep code flat and simple).

---

### Settings Layer (`feat/settings`)

#### [NEW] [settings.py](file:///Users/jay/Projects/small-coder/src/small_coder/settings.py)
Separate, strongly typed configuration models composed inside `AppSettings(BaseSettings)`:

```python
class AgentSettings(BaseModel):
    model: str = "ollama:qwen4"
    base_url: str | None = None
    api_key: SecretStr | None = None
    context_window: int = 32_768
    temperature: float | None = 0.2
    max_tokens: int | None = 4_096
    thinking: ThinkingLevel = "low"
    adaptive_reasoning: bool = True
    deliberate_thinking: ThinkingLevel = "low"
    routine_thinking: ThinkingLevel = False
    max_thinking_chars: int = 6_000
    tool_strict: bool | None = False  # False avoids strict-mode rejection on Qwen/local servers


class HarnessSettings(BaseModel):
    request_limit: int = 40
    tool_calls_limit: int = 80
    max_read_lines: int = 400
    max_read_chars: int = 24_000
    max_command_output_chars: int = 16_000
    command_timeout: float = 30.0
    persist_cwd: bool = True
    compact_at_fraction: float = 0.70
    compaction_strategy: Literal["clear", "sliding_window", "summarize"] = "clear"
    keep_pairs: int = 6
    keep_messages: int = 16
    deduplicate_file_reads: bool = True
    clamp_oversized_messages: bool = True
    detect_loops: bool = True
    repair_tool_arguments: bool = True
    report_tool_errors: bool = True
    report_stale_files: bool = True
    report_remaining_budget: bool = True
    wrap_up_at_limits: bool = True
    require_verification: bool = True
    goal_reanchor: bool = True
    tool_budget_total: int | None = None
    repo_context: bool = True
    retry_on_model_errors: bool = True
    caching: bool = True


class PermissionsSettings(BaseModel):
    mode: PermissionMode = "auto"
    allow: list[str] = Field(default_factory=list)
    ask: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)
    protected_paths: list[str] = Field(
        default_factory=lambda: [".git/hooks", ".env", ".env.*", "*.pem", "*.key"]
    )
    protected_commands: list[str] = Field(default_factory=list)


class SandboxSettings(BaseModel):
    backend: str = "local"
    working_dir: Path = Field(default_factory=Path.cwd)
    container_working_dir: str = "/workspace"
    image: str = "python:3.12-slim"
    allow_internet_access: bool = False
    allowed_hosts: list[str] = Field(default_factory=list)
    mount_project: bool = True
    cpus: int | None = 2
    memory: str | None = "1G"
    read_only: bool = False
    authority: Authority = "operator"
    extra: dict[str, Any] = Field(default_factory=dict)


class PluginSettings(BaseModel):
    capabilities: list[str | dict[str, dict[str, Any]]] = Field(default_factory=list)
    entry_point_group: str = "small_coder.plugins"
    allow_extra_tools: bool = False


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SMALL_CODER_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )
    agent: AgentSettings = Field(default_factory=AgentSettings)
    harness: HarnessSettings = Field(default_factory=HarnessSettings)
    permissions: PermissionsSettings = Field(default_factory=PermissionsSettings)
    sandbox: SandboxSettings = Field(default_factory=SandboxSettings)
    plugins: PluginSettings = Field(default_factory=PluginSettings)
```
Includes a small `load_settings(config_file: Path | None = None) -> AppSettings` helper using `TomlConfigSettingsSource` when `small-coder.toml` (or an explicit `--config` path) exists.

---

### Model & Plugin Loader (`feat/model-and-plugins`)

#### [NEW] [model.py](file:///Users/jay/Projects/small-coder/src/small_coder/model.py)
- `build_model(settings: AgentSettings) -> Model | str`:
  - If `settings.base_url` is set:
    - When `settings.model.startswith("ollama:")`, uses `OpenAIChatModel` + `OllamaProvider(base_url=..., api_key=...)` so Ollama-specific fields (`openai_chat_thinking_field='reasoning'`, `openai_chat_supports_max_completion_tokens=False`, `qwen_model_profile`) remain intact.
    - For generic OpenAI-compatible endpoints (vLLM, llama.cpp, LM Studio), uses `OpenAIChatModel` + `OpenAICompatibleProvider(base_url=..., api_key=...)` with `profile={'context_window': settings.context_window}`.
  - Otherwise returns `settings.model` string (resolved by Pydantic AI's built-in provider prefixing: `ollama:`, `openrouter:`, `anthropic:`, `openai:`, etc.).
- `build_model_settings(settings: AgentSettings) -> ModelSettings`:
  - Populates `temperature`, `max_tokens`, and base `thinking` when `adaptive_reasoning` is disabled.

#### [NEW] [plugins.py](file:///Users/jay/Projects/small-coder/src/small_coder/plugins.py)
Simple, zero-magic plugin loader:
- `load_symbol(spec: str) -> Any`: loads `"package.module:Symbol"` via `importlib`.
- `load_entry_point_plugins(group: str) -> dict[str, Any]`: reads `importlib.metadata.entry_points(group=group)` so third-party packages can register capabilities or workspaces under `[project.entry-points."small_coder.plugins"]`.
- `resolve_capability(item: str | dict[str, dict[str, Any]], entry_points: Mapping[str, Any]) -> AbstractCapability[Any]`: instantiates a capability from an entry point name or `"module:Class"` + optional kwargs dict.
- `resolve_workspace(settings: SandboxSettings, entry_points: Mapping[str, Any]) -> AbstractCapability[Any]`:
  - `"local"` -> `LocalWorkspace(working_dir=settings.working_dir, read_only=settings.read_only, authority=settings.authority)`
  - `"apple-container"` -> `AppleContainer(image=settings.image, working_dir=settings.container_working_dir, allow_internet_access=settings.allow_internet_access, cpus=settings.cpus, memory=settings.memory, read_only=settings.read_only, authority=settings.authority, **settings.extra)`
  - `"docker"` -> `DockerContainer(image=settings.image, working_dir=settings.container_working_dir, allow_internet_access=settings.allow_internet_access, docker_args=..., authority=settings.authority, **settings.extra)` (mounts `settings.working_dir` into `container_working_dir` when `settings.mount_project` is true)
  - `"boxlite"` -> `BoxLiteSandbox(image=settings.image, working_dir=settings.container_working_dir, allow_internet_access=settings.allow_internet_access, allowed_hosts=settings.allowed_hosts or None, cpus=settings.cpus, memory_mb=_parse_memory_mb(settings.memory), authority=settings.authority, **settings.extra)`
  - `"smol"` -> `SmolSandbox(image=settings.image, working_dir=settings.container_working_dir, allow_internet_access=settings.allow_internet_access, cpus=settings.cpus, memory_mb=_parse_memory_mb(settings.memory), authority=settings.authority, **settings.extra)`
  - Any custom `"module:Class"` or entry-point name -> either a `WorkspaceBackend` subclass (wrapped in a tiny `CustomWorkspaceCapability` returning `Workspace(backend(**kwargs))` or `backend`) or an `AbstractCapability` subclass directly!

---

### Small-Model Safeguards (`feat/small-model-guards`)

#### [NEW] [small_model.py](file:///Users/jay/Projects/small-coder/src/small_coder/small_model.py)
Focused helpers specifically targeting 20B–30B model failure modes:
1. **`ThinkingBudgetDetector(RepetitionDetector[Any])`**:
   - Subclasses `RepetitionDetector` (used as `DetectLoops(stream_detector=...)`).
   - Runs normal verbatim repetition checks across `'thinking'`, `'text'`, and `'tool_args'`.
   - In addition, if `sample.channel == "thinking"` and `sample.total_chars > self.max_thinking_chars`: immediately triggers stream interruption (`Repetition`) so `DetectLoops` cancels the runaway reasoning stream and nudges the model to stop overthinking and take action.
2. **`_BoundToolOutputs(ToolOutputLimits[Any])`**:
   - Subclass overriding `get_toolset() -> None` (identical to `Coder`'s pattern) so tool output limits never register `read_tool_result`/`grep_tool_result` and the 4-tool limit stays intact.
3. **`ExhaustedRetryRecovery(AbstractCapability[Any])`**:
   - ~15-line `on_tool_execute_error` hook converting exhausted `ModelRetry` errors (e.g. repeated `edit_file` exact-match failures) into `ToolFailed` so the model reads the current state and adapts instead of aborting the run.
4. **Concise small-model system prompt**:
   - Short, direct instructions (low token overhead, clear rules: inspect with `read_file` before editing, prefer small `edit_file` patches, run verification via `run_command`, stop thinking once a concrete next step is clear).

---

### Permissions & Agent Assembly (`feat/permissions-and-agent`)

#### [NEW] [permissions.py](file:///Users/jay/Projects/small-coder/src/small_coder/permissions.py)
- `build_permissions(settings: PermissionsSettings) -> Permissions[Any]`:
  - Uses `parse_permission_rules({'allow': ..., 'ask': ..., 'deny': ...})` when rules are configured.
  - Configures `Permissions(mode=settings.mode, rules=rules, protected_paths=settings.protected_paths, protected_commands=settings.protected_commands)`.
- `make_terminal_approver(console: Console | None = None) -> Callable[[PermissionRequest], Awaitable[PermissionDecision]]`:
  - Clean interactive prompt (`[y]es / [n]o / [a]lways (session)`) compatible with `HandleDeferredToolCalls(approval_ask(approver))` and non-interactive/auto-deny fallback when stdin is not a TTY.

#### [NEW] [agent.py](file:///Users/jay/Projects/small-coder/src/small_coder/agent.py)
- `CORE_TOOL_NAMES = frozenset({'read_file', 'write_file', 'edit_file', 'run_command'})`
- `build_capabilities(settings: AppSettings, *, approver=None) -> list[AbstractCapability[Any]]`:
  Composes in clean order:
  1. Workspace capability (`resolve_workspace`)
  2. `FileSystem(tools=('read_file', 'write_file', 'edit_file'), content_hashes=False, max_read_lines=..., max_read_chars=..., max_line_chars=1_000, max_retries=5)`
  3. `Shell(tools=('run_command',), denied_commands=[], default_timeout=..., max_output_chars=..., persist_cwd=...)`
  4. `Permissions` + `HandleDeferredToolCalls(approval_ask(approver))` (if `approver` provided or interactive)
  5. `RepoContext(walk_up='repo_root', expose_inventory_tool=False)` (reads from `ctx.workspace.working_dir` in any local or sandbox workspace)
  6. `AdaptiveReasoning(deliberate=..., routine=...)` (when `adaptive_reasoning=True`)
  7. `DetectLoops(stream_detector=ThinkingBudgetDetector(max_thinking_chars=...))`
  8. `RepairToolArguments()`, `ReportToolErrors()`, `ExhaustedRetryRecovery()`
  9. `_BoundToolOutputs(bands=[Band(over=..., action=Spill(then=Truncate(max_chars=...)))])`
  10. Compaction stack: `CompactionThreshold(fraction=..., context_window=settings.agent.context_window)` + `TieredCompaction(tiers=[DeduplicateFileReads(file_key=...), ClearToolResults(...), SlidingWindowCompaction(...)], target_fraction=0.50)` (or `SummarizingCompaction` when `compaction_strategy == "summarize"`) + `ClampOversizedMessages()`
  11. `ReportStaleFiles()`, `RequireVerification()`, `ReportRemainingBudget()`, `WrapUpAtLimits()`, `SystemReminders(dynamic_reminders=[GoalReanchor()])`, `RetryOnModelErrors()`, `Caching()`, optional `ToolBudgets(total=...)`, and `tool_strict` handling for Qwen/local tool-schema compatibility
  12. User plugins from `PluginSettings.capabilities` + tool-count check (`PrepareTools` or post-build assertion ensuring only `CORE_TOOL_NAMES` are exposed unless `allow_extra_tools=True`!).
- `build_agent(settings: AppSettings | None = None, *, approver=None) -> Agent[None, str]`:
  Returns the configured `Agent`.
- `build_usage_limits(settings: HarnessSettings) -> UsageLimits`:
  Returns `UsageLimits(request_limit=settings.request_limit, tool_calls_limit=settings.tool_calls_limit)`.

---

### Minimal CLI (`feat/cli`)

#### [NEW] [cli.py](file:///Users/jay/Projects/small-coder/src/small_coder/cli.py)
Simple, clean CLI using `argparse` + `rich`:
- **Single-shot mode:** `small-coder "Fix the failing tests"`
- **Interactive REPL mode:** `small-coder` (maintains `message_history` across turns, supports `/clear`, `/tools`, `/settings`, `/permissions <full|auto|read-only>`, `/exit`)
- **Flags:** `--model`, `--base-url`, `--sandbox` (`local`, `apple-container`, `docker`, `boxlite`, `smol`), `--mode` (`full`, `auto`, `read-only`), `--config`, `--working-dir`, `--allow-extra-tools`.
- Streams `PartStartEvent`/`PartDeltaEvent`, `FunctionToolCallEvent`, and `FunctionToolResultEvent` cleanly via `event_stream_handler` so the user sees thinking/text/tool activity live and can answer permission prompts inline.
- Also exposes a module-level `agent = build_agent()` in `small_coder/__init__.py` (or `small_coder/agent.py`) for programmatic import or `agent.to_web()` / `pax` compatibility.

---

### Docs & Plugin Example (`feat/docs-and-examples`)

#### [NEW] [capabilities-catalog.md](file:///Users/jay/Projects/small-coder/docs/capabilities-catalog.md)
Full reference of `pydantic-ai` + `pydantic-ai-harness` capabilities, showing which ones are enabled by default for small models and TOML/Python snippets for enabling any optional ones.

#### [NEW] [custom_plugin.py](file:///Users/jay/Projects/small-coder/examples/custom_plugin.py)
Concise example demonstrating:
1. A custom `AbstractCapability` plugin (e.g., logging tool calls or enforcing a project rule).
2. A custom `WorkspaceBackend` plugin.
3. How to load both via `SMALL_CODER_PLUGINS__CAPABILITIES` / `small-coder.toml`.

---

## Verification Plan

### Automated Tests (run after every feature branch & on final `main`)

All checks run via `uv`:
```bash
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run pytest -v
```

Test coverage across branches:
1. **`tests/test_settings.py`**: Validates nested env overrides (`SMALL_CODER_AGENT__MODEL`, `SMALL_CODER_SANDBOX__BACKEND`, `SMALL_CODER_PERMISSIONS__MODE`), TOML loading, and defaults.
2. **`tests/test_plugins.py`**: Validates resolving built-in workspaces (`local`, `apple-container`, `docker`, `boxlite`, `smol`), custom `module:Class` capability and workspace plugins, and invalid plugin error handling.
3. **`tests/test_small_model.py`**: Validates `ThinkingBudgetDetector` catches both verbatim thinking repetition and non-repeating thinking exceeding `max_thinking_chars`, `_BoundToolOutputs` exposes 0 tools, and `ExhaustedRetryRecovery` converts exhausted retries to `ToolFailed`.
4. **`tests/test_agent.py`** (using `TestModel` and `FunctionModel` with `agent.override(model=...)`):
   - Asserts **strictly 4 tools** (`{'read_file', 'write_file', 'edit_file', 'run_command'}`) are registered in `last_model_request_parameters.function_tools`.
   - Verifies extra-tool plugins are rejected when `allow_extra_tools=False` and allowed when `allow_extra_tools=True`.
   - Verifies `Permissions('read-only')` and `Permissions('auto')` intercept `write_file` / `rm -rf` via `approval_ask`, approving or denying cleanly.
   - Verifies `RepairToolArguments`, `DetectLoops` (thinking cap + repeated tool call), `CompactionThreshold` + `ClearToolResults`, and `WrapUpAtLimits` execute cleanly.
5. **`tests/test_cli.py`**: Smoke-tests CLI argument parsing, single-shot execution with mocked model, and REPL slash commands (`/tools`, `/settings`, `/permissions`).

### Manual Verification (in user's macOS environment)
1. Run `uv run small-coder --help` and inspect `--tools` / settings output.
2. Test against a local 20B–30B model (e.g., Ollama / vLLM / llama.cpp) with `SMALL_CODER_AGENT__MODEL=...` and `SMALL_CODER_AGENT__BASE_URL=...` on a sample task, observing thinking capping, 4-tool calls, and `[y/N/always]` permission prompts.
3. Optionally test `--sandbox apple-container` (after `container system start`) or `--sandbox docker` to verify isolated container execution.
