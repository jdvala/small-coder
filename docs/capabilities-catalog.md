# Capabilities & Workspaces Catalog (`pydantic-ai` 2.83 + `pydantic-ai-harness` 0.83)

This catalog maps everything offered by `pydantic-ai`, `pydantic-ai-harness`, and `pydantic-ai-apple-container` to how `small-coder` uses it for 20B–30B parameter models.

## 1. Enabled by Default (Zero Extra Tools)

These capabilities protect small models against overthinking, malformed JSON, context overflow, stale edits, and unverified finishes — **without adding any tools beyond the 4-tool core**:

| Capability | Module | Purpose in `small-coder` |
|---|---|---|
| `LocalWorkspace` | `pydantic_ai.capabilities` | Default workspace bound to `sandbox.working_dir`. |
| `AdaptiveReasoning` | `pydantic_ai_harness.adaptive_reasoning` | Sets `deliberate='low'` on new prompts/errors and `routine=False` on successful tool-result continuations. |
| `DetectLoops` + `ThinkingBudgetDetector` | `pydantic_ai_harness.detect_loops` + `small_coder.small_model` | Catches repeating tool calls/results/text/args and aborts runaway thinking past `max_thinking_tokens`. |
| `RepeatedToolGuard` | `small_coder.small_model` | Intercepts `harness.repeated_tool_threshold` (default `2`) consecutive identical tool calls before execution, notifies status, and summarizes the last 2 thoughts + 2 tool calls to force a pivot. |
| `RepairToolArguments` | `pydantic_ai_harness.repair_tool_arguments` | Fixes trailing commas and broken JSON from 20B–30B models before Pydantic validation. |
| `ReportToolErrors` | `pydantic_ai_harness.report_tool_errors` | Surfaces recoverable tool exceptions as `ToolFailed` instead of crashing the run. |
| `ExhaustedRetryRecovery` | `small_coder.small_model` | Converts exhausted `ModelRetry` errors (e.g., repeated `edit_file` mismatch) into `ToolFailed`. |
| `BoundToolOutputs` (`ToolOutputLimits`) | `small_coder.small_model` + `pydantic_ai_harness.tool_output_limits` | Spills oversized outputs to workspace (or truncates) with `get_toolset() -> None` (0 extra tools). |
| `CompactionThreshold` + `TieredCompaction` | `pydantic_ai.capabilities` + `pydantic_ai_harness.compaction` | Triggers at 70% of `agent.context_window` and escalates `DeduplicateFileReads` -> `ClearToolResults` -> `SlidingWindowCompaction`/`SummarizingCompaction`. |
| `ClampOversizedMessages` | `pydantic_ai_harness.compaction` | Clamps individual oversized response parts head+tail. |
| `RepoContext(walk_up='repo_root', tools=())` | `pydantic_ai_harness.repo_context` | Auto-loads `AGENTS.md` / `CLAUDE.md` from the workspace without adding `inventory_agent_context`. |
| `ReportStaleFiles` | `pydantic_ai_harness.report_stale_files` | Alerts the model when a file changed on disk since it was last read/written. |
| `RequireVerification` | `pydantic_ai_harness.require_verification` | Redirects the model to run tests/linters before finishing after code edits. |
| `ReportRemainingBudget` + `WrapUpAtLimits` | `pydantic_ai_harness.report_remaining_budget`, `wrap_up_at_limits` | Shows remaining budget and switches final step to `tool_choice='none'` for a clean summary instead of `UsageLimitExceeded`. |
| `SystemReminders([GoalReanchor()])` | `pydantic_ai_harness.system_reminders` | Re-anchors the original user goal in the ephemeral tail without invalidating prompt caches. |
| `Permissions` + `HandleDeferredToolCalls` | `pydantic_ai_harness.permissions` + `pydantic_ai.capabilities` | Enforces `'full' | 'auto' | 'read-only'` + allow/ask/deny rules + `protected_paths`, prompting inline via `approval_ask`. |
| `RetryOnModelErrors` + `Caching` | `pydantic_ai.capabilities` | Retries transient HTTP/model failures and enables prompt caching when supported. |

## 2. The 4-Tool Core

- `FileSystem(tools=('read_file', 'write_file', 'edit_file'), content_hashes=False, max_read_lines=400, max_read_chars=24_000, max_line_chars=1_000, max_retries=5)`
- `Shell(tools=('run_command',), denied_commands=[], default_timeout=30.0, max_output_chars=16_000, persist_cwd=True)`

## 3. Workspaces & Sandboxes (`sandbox.backend`)

| Key | Class | Notes |
|---|---|---|
| `local` | `LocalWorkspace` | Direct host directory; relies on `Permissions`. |
| `apple-container` | `AppleContainer` (`pydantic-ai-apple-container`) | Isolated Apple Silicon Linux micro-VM (`container system start`). |
| `docker` | `DockerContainer` (`pydantic_ai_harness.docker_container`) | Local Docker/Podman container; mounts `working_dir` when `mount_project=true`. |
| `boxlite` | `BoxLiteSandbox` (`pydantic_ai_harness.boxlite_sandbox`) | Requires `uv add 'small-coder[boxlite]'`; supports `allowed_hosts` egress filtering. |
| `smol` | `SmolSandbox` (`pydantic_ai_harness.smol_sandbox`) | Requires `uv add 'small-coder[smol]'`. |
| `module:Class` / entry point | `WorkspaceBackend` or `AbstractCapability` | Custom user workspaces or cloud sandboxes (`E2BSandbox`, `ModalSandbox`, `DaytonaSandbox`, `KubernetesSandbox`, `SSHWorkspace`, etc.). |

## 4. Optional `pydantic-ai-harness` Capabilities (Plug-In via `small-coder.toml`)

Enable any capability below via `plugins.capabilities` (set `plugins.allow_extra_tools = true` for capabilities that add tools):

### Zero-Tool Context, Safety & Guardrails
- `pydantic_ai_harness.guardrails:InputGuardrail`, `OutputGuardrail`, `ToolGuardrail`, `StreamGuardrail`
- `pydantic_ai_harness.prompt_injection_defender:PromptInjectionDefender`
- `pydantic_ai_harness.artifact_scanning:ArtifactScanner`
- `pydantic_ai_harness.approval_reviewer:ApprovalReviewer` (secondary-model approval review)
- `pydantic_ai_harness.tool_call_judge:ToolCallJudge`
- `pydantic_ai_harness.spend_limits:SpendLimits`
- `pydantic_ai_harness.compaction:WarnNearLimits`, `ReportContextUsage`, `ResetCompaction`, `FallbackCompaction`, `RelevanceCompaction`
- `pydantic_ai_harness.step_persistence:StepPersistence`
- `pydantic_ai_harness.warn_on_cache_busts:WarnOnCacheBusts`
- `pydantic_ai_harness.trajectory_judge:TrajectoryJudge`
- `pydantic_ai_harness.refine_output:RefineOutput`

### Extra-Tool Capabilities (Require `plugins.allow_extra_tools = true`)
- `pydantic_ai_harness.planning:Planning` / `pydantic_ai_harness.plan_mode:PlanMode`
- `pydantic_ai_harness.sub_agents:SubAgents` / `pydantic_ai_harness.peers:Peers`
- `pydantic_ai_harness.skills:Skills` (install extra `[skills]`)
- `pydantic_ai_harness.memory:Memory`
- `pydantic_ai_harness.work_log:WorkLog`
- `pydantic_ai_harness.ask_user:AskUser`
- `pydantic_ai_harness.code_mode:CodeMode` / `IPythonCodeMode` / `DynamicWorkflow`
- `pydantic_ai_harness.background_tools:BackgroundTools` / `Timers`
- `pydantic_ai_harness.capability_creation:CapabilityCreation`
- `pydantic_ai.capabilities:MCP`, `WebSearch`, `WebFetch`

### Example `small-coder.toml` Plugin Config

```toml
[plugins]
allow_extra_tools = false
capabilities = [
  "examples.custom_plugin:AuditToolPlugin",
  { "pydantic_ai_harness.tool_budgets:ToolBudgets" = { total = 50 } },
]
```
