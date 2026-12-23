# Small-Model Safeguards, Configuration & Benchmarking Guide

`small-coder` is tuned for **20B–35B local and open-weight models** (such as Qwen3/Qwen4 on MLX or Ollama). Instead of adding extra tools beyond the 4-tool core (`read_file`, `write_file`, `edit_file`, `run_command`), every safeguard is implemented as a zero-tool `pydantic-ai` capability in [`src/small_coder/small_model.py`](../src/small_coder/small_model.py) and wired in [`src/small_coder/agent.py`](../src/small_coder/agent.py).

---

## 1. Thinking Budget & Interrupted-Thinking Recovery

Local reasoning models can spend thousands of tokens deliberating without calling a tool. `small-coder` bounds thinking in **tokens** and recovers cleanly when cut off:

### Configuration
- **`agent.max_thinking_tokens`** (default: `1000`, `> 0`): Maximum estimated thinking tokens per turn (`_CHARS_PER_TOKEN = 4` characters per token).
- **Legacy migration:** Older configs specifying `agent.max_thinking_chars` are automatically converted to `max(1, int(max_thinking_chars) // 4)` when `max_thinking_tokens` is omitted.
- **`agent.adaptive_reasoning`** (default: `true`), **`deliberate_thinking`** (`"low"`), **`routine_thinking`** (`false`): Enables thinking on new user prompts or errors, and disables it on routine successful tool-result continuations.

### How cutoff & recovery work
1. **Detection (`ThinkingBudgetDetector`):** Watches both the `thinking` stream channel and unclosed `<think>` tags inside the `text` channel.
2. **Summarization (`_summarize_interrupted_thinking`):** As soon as `max_thinking_tokens` is exceeded:
   - Updates live status (`"Thinking budget reached — summarizing thoughts..."`).
   - Calls `model_request` on the active model with `thinking=False`, `temperature=0.0`, `max_tokens=220`, and a 15s timeout to condense the interrupted thinking into **at most 5 bullet points**.
   - Falls back automatically to `_extract_thinking_digest` (last 5 unique non-empty lines) if the summary call fails or times out.
3. **Action Tracking (`ThinkingActionTracker`):** Continuously records edited/written file paths (`edited_files`) and the last 8 tool calls (`recent_actions`) in `ThinkingBudgetState`.
4. **Action-first Retry (`_build_interrupted_recovery_prompt` + `AdaptiveToolTemperature`):**
   - Sets `suppress_next_thinking = True` and `force_zero_temperature = True` in `ThinkingBudgetState`.
   - Updates live status (`"Thinking interrupted — switching to thinking=off, temp=0..."`).
   - Enqueues a structured recovery prompt:
     - `## What were you thinking before you were interrupted`
     - `## Files you have already edited`
     - `## What you have done already`
     - Direct instruction to take concrete action immediately without deliberating.
5. **Live UI Status:**
   - **TUI (`src/small_coder/tui.py`):** Displays `SessionStatusState.live_status` as a single-line rolling notice in the fixed two-line footer (`format_footer_lines`) and clears it in `_finish_turn()`.
   - **CLI (`src/small_coder/cli.py`):** Prints status lines via `on_sandbox_status` when no custom `on_status` callback is passed.

---

## 2. Repeated Tool Guard vs. `DetectLoops`

Small models often get stuck retrying the exact same failing command or re-reading the exact same file slice. `small-coder` pairs two complementary guards:

### `RepeatedToolGuard` (early consecutive-repeat circuit breaker)
- **Setting:** `harness.repeated_tool_threshold` (default: `2`, set to `0` to disable).
- **Target signatures (`_tool_call_signature`):**
  - `read_file`: keyed by `(path, start_line, end_line, offset, limit)` so reading sequential line chunks (`1–50`, `51–100`) of the same file is **allowed**, while re-reading the exact same span is caught.
  - `edit_file`: keyed by `(path, old_text/edits)` so editing two different blocks in the same file is allowed, while repeating an identical edit is caught.
  - `write_file`: keyed by `(path, content hash)`.
  - `run_command`: keyed by whitespace-normalized command string.
- **Recovery flow (`before_tool_execute`):**
  1. Intercepts the `threshold`-th consecutive identical call **before** it executes.
  2. Emits live status: `"Repeated <tool> (<target>) detected — summarizing last steps..."`.
  3. Extracts the last 2 thinking blocks and last 2 tool calls/results (`_extract_recent_thinking_and_calls`) and summarizes them (`_summarize_repeated_tool_context`, falling back to `_extract_thinking_digest`).
  4. Forces `thinking=False` and `temperature=0.0` for the pivot turn via `ThinkingBudgetState`.
  5. Raises `ModelRetry` with sections: `## Repeated action detected`, `## What you were thinking (last 2 turns)`, `## Last 2 tool calls & results`, and `## What to do next`.

### `DetectLoops` (broader pattern safety net)
Configured in `build_loop_detector` (`harness.detect_loops = true`):
- `alternating_calls_threshold = 3` (catches `A → B → A → B` ping-ponging)
- `repeated_result_threshold = 3` (catches identical tool results)
- `repeated_text_threshold = 3` (catches repeated assistant text)
- `repeated_call_threshold = 4` (fallback if `repeated_tool_threshold = 0`)
- Hosts `ThinkingBudgetDetector` via `stream_detector`
- Uses `default_agent_retries(settings)` = `10` when `detect_loops` is enabled (`2` otherwise), preventing premature `OutputRetriesExceeded` aborts on long multi-step tasks.

---

## 3. Edit, Syntax & Context Safeguards

| Feature | Setting / Class | Behavior |
|---|---|---|
| **Turn-1 symbol map** | `harness.repo_context = true` (`RepoSymbolMap`) | Scans workspace `.py` files (up to 80 lines / 3,000 chars, skipping `.git`, `.venv`, `node_modules`, `__pycache__`) and injects class/function line ranges on turn 1. |
| **Indentation-tolerant `edit_file`** | `EditFileRecovery` | When `old_text` is not found, checks for a single unique block matching by stripped lines (`_apply_normalized_indent_edit`), re-indents `new_text` relative to the file's actual indentation, and applies it; falls back to `_find_closest_snippet` when 0 or >1 matches exist. |
| **Immediate syntax check** | `ImmediateSyntaxCheck` | Validates `.py` (`ast.parse`), `.json` (`json.loads`), and `.toml` (`tomllib.loads`) right after `edit_file` / `write_file` and appends line/column error details immediately. |
| **Adaptive tool temperature** | `agent.tool_temperature = 0.2` (`AdaptiveToolTemperature`) | Uses `default_temperature` (`0.6`) on open reasoning, `tool_temperature` (`0.2`) on tool/retry steps, and `0.0` immediately after a thinking cutoff or repeated-tool pivot. |
| **Strict tool schemas** | `agent.tool_strict` (`SetToolStrict`) | Propagates `strict` onto tool definitions where unset for constrained-decoding servers. |
| **Tool output & retry caps** | `BoundToolOutputs`, `ExhaustedRetryRecovery` | Caps oversized command/file outputs (`harness.max_command_output_chars = 16000`) and converts exhausted tool retries into `ToolFailed` instead of crashing the run. |

---

## 4. Recommended TOML Configuration (Local MLX / Ollama)

```toml
[agent]
model = "mlx-community/Qwen4-35B-A3B-4bit"
base_url = "http://127.0.0.1:8000/v1"
context_window = 131072
supports_thinking = true
routine_thinking = "low"
max_thinking_tokens = 2000
temperature = 0.6
tool_temperature = 0.2

[harness]
detect_loops = true
repeated_tool_threshold = 2
repo_context = true
request_limit = 40
tool_calls_limit = 80
```

---

## 5. Benchmarking & Evaluation

### Lightweight Local Eval Suite (`evals/`)
Runs 6 self-contained, `pytest`-verified coding tasks in fresh temporary workspaces using `build_agent(...)`:

```bash
# Run with small-coder.mlx.toml
make eval

# Or customize config, model, task filter, or JSON output
uv run python -m evals.runner --config small-coder.mlx.toml --output evals/results.json
uv run python -m evals.runner --model ollama:qwen4 --task nested_indent
```

Reports pass/fail, elapsed time, requests, tool calls, `edit_file` retries, normalized-indent recoveries, syntax warnings, and `tok/s`.

### Terminal-Bench 2.0 via Harbor (`evals/harbor_agent.py`)
`SmallCoderHarborAgent` bridges Harbor's `BaseEnvironment.exec(...)` into `pydantic_ai`'s `WorkspaceBackend` (`HarborWorkspaceBackend`), so `small-coder` runs on your host (reaching your local MLX/Ollama server directly) while all 4 tools execute inside Harbor's Docker task container:

```bash
# 1. Start Docker daemon on macOS (Colima) and ensure docker-compose plugin is linked
colima start
mkdir -p ~/.docker/cli-plugins
ln -sfn /opt/homebrew/bin/docker-compose ~/.docker/cli-plugins/docker-compose

# 2. Run 1 task (or --n-tasks 5 / --include-task-name <name>)
PYTHONPATH=. SMALL_CODER_CONFIG=small-coder.mlx.toml uv run --with harbor harbor run \
  --dataset terminal-bench@2.0 \
  --n-tasks 1 \
  --agent evals.harbor_agent:SmallCoderHarborAgent \
  --n-concurrent 1 \
  --jobs-dir jobs/small-coder

# 3. Tail live tool calls in another terminal
tail -f jobs/small-coder/*/*/agent/small_coder.log
```
