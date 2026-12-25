#!/usr/bin/env python3
"""Generate the multi-page small-coder documentation site in site/.

Source of truth for the static site: run `python3 scripts/build_site.py`.
Preserves the original single-page styling principles: centred 880px
table, ASCII logo header, dot-separated nav, <hr> separators, <details>,
bordered tables, <kbd>/<pre>/<samp>/<mark> markup, no CSS framework.
"""

NAV = [
    ("index.html", "Home"),
    ("getting-started.html", "Getting Started"),
    ("tutorials.html", "Tutorials"),
    ("features.html", "Features"),
    ("tools.html", "Tools"),
    ("cli.html", "CLI & Slash"),
    ("config.html", "Config"),
    ("api.html", "API"),
    ("api-guardrails.html", "Guardrails API"),
    ("api-permissions-plugins.html", "Permissions & Plugins"),
    ("api-sessions-diagnostics.html", "Sessions & Diagnostics"),
    ("architecture.html", "Architecture"),
    ("sandboxes.html", "Sandboxes"),
    ("evals.html", "Evals"),
]


def page(title: str, desc: str, body: str) -> str:
    nav = " · ".join(f'<a href="{href}">{label}</a>' for href, label in NAV)
    return f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>{title} — small-coder</title>
    <meta name="description" content="{desc}" />
  </head>
  <body>
    <center>
      <table width="880" border="0" cellpadding="8" cellspacing="0">
        <tr>
          <td>
            <header>
              <center>
                <table border="0" cellpadding="0" cellspacing="0">
                  <tr>
                    <td align="left">
                      <pre aria-hidden="true">╭─╮
│❯│  small-coder
╰─╯</pre>
                    </td>
                  </tr>
                </table>
                <p><strong>Coding Harness for 20B–35B Local Models</strong> · <mark>v0.1.0</mark></p>
                <nav aria-label="Primary">{nav}</nav>
              </center>
              <hr />
            </header>
            <main>
{body}
            </main>
            <footer>
              <hr />
              <center>
                <p><small>small-coder · Built with pydantic-ai &amp; pydantic-ai-harness · <a href="index.html">Home</a></small></p>
              </center>
            </footer>
          </td>
        </tr>
      </table>
    </center>
    <script src="app.js"></script>
  </body>
</html>
"""


def tbl(headers, rows):
    head = "".join(f'<th align="left">{h}</th>' for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<table border="1" cellpadding="6" cellspacing="0" width="100%"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def code(text):
    return f"<pre><code>{text}</code></pre>"


def note(text):
    return f"<p><mark>Note:</mark> {text}</p>"


PAGES: dict[str, tuple[str, str, str]] = {}

PAGES["index.html"] = (
    "small-coder — Coding Harness, Tutorials & API Docs",
    "Minimal 4-tool coding harness built on pydantic-ai and pydantic-ai-harness, tuned for 20B–35B local models on MLX and Ollama.",
    """
              <section id="intro">
                <center>
                  <h1>A focused 4-tool coding harness built for local models.</h1>
                  <p>Smaller local models on MLX and Ollama get stuck in thinking loops, miss indentation in edits, and overflow context. <strong>small-coder</strong> solves this with zero-tool capabilities — keeping only <code>read_file</code>, <code>write_file</code>, <code>edit_file</code>, and <code>run_command</code>. Every safeguard (thinking budgets, loop guards, edit recovery, syntax checks, permissions, sandboxes) is a capability, not a new tool, so the model never has to learn a bigger tool surface.</p>
                  <p><kbd>uv sync --dev &amp;&amp; uv run small-coder</kbd>
                    <button class="copy-btn" data-copy="uv sync --dev && uv run small-coder" type="button">Copy</button>
                    <button id="open-shortcuts" type="button">Keyboard Shortcuts</button>
                    <button id="open-builder" type="button">CLI Command Builder</button></p>
                </center>
              </section>
              <dialog id="shortcuts-dialog">
                <h3>TUI Keyboard Shortcuts</h3>
                """
    + tbl(
        ["Shortcut", "Action"],
        [
            ("<kbd>Enter</kbd>", "Send prompt (or approve once)"),
            ("<kbd>Ctrl+J</kbd>", "Insert newline"),
            ("<kbd>Ctrl+O</kbd>", "Expand / collapse tool output and diffs"),
            ("<kbd>Ctrl+T</kbd>", "Show / hide thinking blocks"),
            ("<kbd>Ctrl+P</kbd>", "Toggle safeguards &amp; capability panel"),
            ("<kbd>Esc</kbd>", "Cancel running turn &amp; restore queued prompt"),
        ],
    )
    + """
                <p align="right"><button id="close-shortcuts" type="button">Close</button></p>
              </dialog>
              <dialog id="builder-dialog">
                <h3>Interactive CLI Command Builder</h3>
                <form id="cmd-builder">
                  <table border="0" cellpadding="6" cellspacing="0" width="100%">
                    <tr><td><label for="b-model"><strong>Model</strong></label></td><td><select id="b-model"><option value="">Default (ollama:qwen4)</option><option value="mlx-community/Qwen4-35B-A3B-4bit">MLX Qwen4-35B-A3B-4bit</option><option value="ollama:qwen4">ollama:qwen4</option><option value="openrouter:qwen/qwen3-coder">openrouter:qwen/qwen3-coder</option></select></td></tr>
                    <tr><td><label for="b-sandbox"><strong>Sandbox</strong></label></td><td><select id="b-sandbox"><option value="">Default (local)</option><option value="local">local</option><option value="apple-container">apple-container</option><option value="docker">docker</option><option value="boxlite">boxlite</option><option value="smol">smol</option></select></td></tr>
                    <tr><td><label for="b-mode"><strong>Permissions</strong></label></td><td><select id="b-mode"><option value="">Default (read-only + ask)</option><option value="read-only">read-only</option><option value="auto">auto</option><option value="full">full</option><option value="yolo">--no-permission (yolo)</option></select></td></tr>
                    <tr><td><strong>Flags</strong></td><td><label><input type="checkbox" id="b-nothink" /> <code>--no-thinking</code></label> <label><input type="checkbox" id="b-resume" /> <code>--resume</code></label> <label><input type="checkbox" id="b-debug" /> <code>--debug</code></label></td></tr>
                  </table>
                  <p><strong>Generated command:</strong><br /><kbd><output id="b-output">uv run small-coder</output></kbd> <button id="b-copy" type="button">Copy</button></p>
                </form>
                <p align="right"><button id="close-builder" type="button">Close</button></p>
              </dialog>
              <hr />
              <section id="tui">
                <h2>TUI Session Preview</h2>
                <figure>
                  <figcaption>Session: <code>small-coder · mlx-community/Qwen4-35B-A3B-4bit · yolo · apple-container</code> | Context: <meter value="14" min="0" max="100" low="70" high="90" optimum="20">14%</meter> 14%</figcaption>
                  <p><samp>• Sandbox ready (153 files synced, dependencies installed).</samp></p>
                  <blockquote><p><strong>User:</strong> Fix pagination off-by-one and run pytest</p></blockquote>
                  <details><summary>↻ Thinking interrupted — switched to thinking=off, temp=0 (click for details)</summary><pre>What were you thinking before you were interrupted:
- Paginator slices page * page_size instead of (page - 1) * page_size.
- Next: patch paginator.py and run pytest -q.

Files already edited: none yet.</pre></details>
                  <ul><li><mark>●</mark> <strong>Ran edit_file</strong> — <samp>paginator.py · matched with normalized indentation</samp></li><li><mark>●</mark> <strong>Ran Command</strong> — <samp>pytest -q · exit 0 · 2 lines</samp></li></ul>
                  <blockquote><p><strong>Assistant:</strong> Fixed 1-indexed slicing in <code>paginator.py</code> and verified all tests pass.</p></blockquote>
                  <p><small>Footer: <code>small-coder · Qwen4-35B-A3B-4bit · ctx 14% · ↑23.4k ↓1.2k</code></small></p>
                </figure>
              </section>
              <hr />
              <section id="start-here">
                <h2>Start Here</h2>
                """
    + tbl(
        ["Goal", "Page"],
        [
            (
                "Install and run your first session",
                '<a href="getting-started.html">Getting Started</a>',
            ),
            (
                "Step-by-step tutorials (plugins, sandboxes, embedding, evals)",
                '<a href="tutorials.html">Tutorials</a>',
            ),
            (
                "Every feature, what it does and how to tune it",
                '<a href="features.html">Features</a>',
            ),
            (
                "The four tools in depth: arguments, limits, recovery",
                '<a href="tools.html">Tools</a>',
            ),
            ("Every CLI flag and slash command", '<a href="cli.html">CLI &amp; Slash</a>'),
            (
                "Every config field, precedence, and TOML examples",
                '<a href="config.html">Config</a>',
            ),
            (
                "Python API: embedding, guardrails, permissions, sessions",
                '<a href="api.html">API</a>',
            ),
            (
                "How the capability stack is ordered and why",
                '<a href="architecture.html">Architecture</a>',
            ),
            (
                "Local, container, and custom workspace backends",
                '<a href="sandboxes.html">Sandboxes</a>',
            ),
            ("Local eval suite and Terminal-Bench (Harbor)", '<a href="evals.html">Evals</a>'),
        ],
    )
    + """
              </section>
              <hr />
              <section id="why">
                <h2>Why Four Tools?</h2>
                <p>Large frontier models can juggle dozens of tools. A 20B–35B local model cannot reliably: it picks the wrong tool, invents arguments, and loops. small-coder therefore exposes exactly four tools and implements everything else — permissions, thinking budgets, loop detection, edit recovery, syntax checking, compaction, sandbox sync — as <em>capabilities</em> that intercept model requests and tool calls around the model. The model sees a tiny, predictable surface; the harness does the hard work. See <a href="architecture.html">Architecture</a> for the ordered capability stack and <a href="api-guardrails.html">Guardrails API</a> for each safeguard.</p>
              </section>
""",
)

PAGES["getting-started.html"] = (
    "Getting Started",
    "Install small-coder, run it against MLX, Ollama, or a hosted model, and understand permission modes.",
    """
              <h1>Getting Started</h1>
              <p>From clone to a working coding session in about five minutes. Prerequisites: Python 3.12+, <code>uv</code>, and a local model server (MLX or Ollama) — or an API key for a hosted provider.</p>
              <h2>1. Install</h2>
              """
    + code(
        "uv sync --dev          # core + dev tools (pytest, ruff, ty)\nuv sync --dev --extra anthropic   # optional: Anthropic models\nuv sync --dev --extra google      # optional: Google models\nuv sync --dev --extra boxlite     # optional: boxlite sandbox\nuv sync --dev --extra smol        # optional: smol sandbox\nuv sync --dev --extra skills      # optional: skills capability\nuv sync --dev --extra mcp         # optional: MCP support\nuv sync --dev --extra logfire     # optional: Logfire tracing"
    )
    + """
              <p>Extras are declared in <code>pyproject.toml</code>; install only what you use. The <code>small-coder</code> console script is installed by <code>uv sync</code> and maps to <code>small_coder.cli:main</code>.</p>
              <h2>2. Start a model server</h2>
              """
    + tbl(
        ["Provider", "Start", "Model string"],
        [
            (
                "MLX (Apple Silicon)",
                "<code>mlx_lm.server --model mlx-community/Qwen4-35B-A3B-4bit --port 8000</code>",
                "<code>mlx-community/Qwen4-35B-A3B-4bit</code> (OpenAI-compatible, port 8000)",
            ),
            (
                "Ollama",
                "<code>ollama serve</code> then <code>ollama pull qwen4</code>",
                "<code>ollama:qwen4</code> (the default)",
            ),
            (
                "OpenRouter / hosted",
                "Set <code>SMALL_CODER_AGENT__API_KEY</code> or <code>[agent] api_key</code>",
                "<code>openrouter:qwen/qwen3-coder</code>",
            ),
        ],
    )
    + """
              <p>MLX and Ollama are treated as <em>local</em> profiles: thinking is capped, tool calls are serialised unless the mode is <code>full</code>, and temperatures are lowered on tool steps. See <a href="api.html#model">build_model / build_model_settings</a>.</p>
              <h2>3. First run</h2>
              """
    + code(
        '# Interactive full-screen TUI (default)\nuv run small-coder\n\n# With a project config\nuv run small-coder --config small-coder.mlx.toml\n\n# Single-shot, headless prompt (no approval prompts)\nuv run small-coder --no-permission "Run pytest and fix any failing test"\n\n# Inspect the resolved configuration without running\nuv run small-coder --print-config'
    )
    + """
              <h2>4. Permission modes</h2>
              """
    + tbl(
        ["Mode", "Flag / config", "Behaviour"],
        [
            (
                "<code>read-only</code> (default)",
                '<code>--mode read-only</code> / <code>[permissions] mode = "read-only"</code>',
                "Reads freely; writes and commands ask for approval. Safest default for untrusted prompts.",
            ),
            (
                "<code>auto</code>",
                "<code>--mode auto</code>",
                "Approves routine, low-risk calls and asks for the rest.",
            ),
            (
                "<code>full</code>",
                "<code>--mode full</code>",
                "Approves everything except protected paths/commands; parallel tool calls allowed.",
            ),
            (
                "<code>yolo</code>",
                "<code>--no-permission</code> / <code>no_permission = true</code>",
                "Skips all permission checks and approval prompts. Use only in sandboxes or CI.",
            ),
        ],
    )
    + """
              <p>Approval prompts show a diff preview for <code>edit_file</code>/<code>write_file</code> and the exact command for <code>run_command</code>. Protected paths (<code>.git/hooks</code>, <code>.env</code>, <code>*.pem</code>, <code>*.key</code>) and <code>git commit</code>/<code>git merge</code> are blocked regardless of mode. See <a href="api-permissions-plugins.html">Permissions API</a>.</p>
              <h2>5. Your first task</h2>
              <ol><li>Open the TUI and type a concrete, verifiable task: <em>“Fix the pagination off-by-one in <code>paginator.py</code> and run <code>pytest -q</code>.”</em></li><li>Watch the transcript: thinking blocks, tool calls, guard notices (e.g. thinking-budget interruptions), and diffs.</li><li>Press <kbd>Ctrl+O</kbd> to expand a tool result, <kbd>Ctrl+T</kbd> to toggle thinking, <kbd>Ctrl+P</kbd> for the safeguards panel.</li><li>Use <code>/compact</code> when the footer context percentage climbs past ~70%, or <code>/help</code> for slash commands.</li></ol>
              <h2>Troubleshooting</h2>
              """
    + tbl(
        ["Symptom", "Likely cause / fix"],
        [
            (
                "<code>Config file not found</code>",
                "Pass an existing path to <code>--config</code>; <code>load_settings</code> raises <code>FileNotFoundError</code> for explicit paths only.",
            ),
            (
                "Model connection refused",
                "Start the server first; check <code>--base-url</code> / <code>[agent] base_url</code>.",
            ),
            (
                "Thinking loops / hangs",
                "Lower <code>max_thinking_tokens</code> or pass <code>--no-thinking</code>; the thinking-budget detector interrupts and retries with thinking off.",
            ),
            (
                "Edits fail on indentation",
                'Expected for small models — <code>EditFileRecovery</code> retries with normalised indentation; see <a href="tools.html#edit">edit_file</a>.',
            ),
            (
                "Sandbox sync overwrites my edits",
                'Sync-back uses SHA-256 base hashes and skips host-changed files; see <a href="sandboxes.html">Sandboxes</a>.',
            ),
        ],
    )
    + """
              <p>Next: <a href="tutorials.html">Tutorials</a> · <a href="config.html">Config</a> · <a href="cli.html">CLI &amp; Slash</a></p>
""",
)

PAGES["tutorials.html"] = (
    "Tutorials",
    "Step-by-step tutorials: local models, plugins, sandboxes, embedding, sessions, debugging and evals.",
    """
              <h1>Tutorials</h1>
              <p>Each tutorial is self-contained. They assume Python 3.12+ and <code>uv</code>. For reference material, see <a href="config.html">Config</a>, <a href="api.html">API</a> and <a href="architecture.html">Architecture</a>.</p>
              <details open><summary><strong>Tutorial 1 — Run locally with MLX or Ollama (5 min)</strong></summary>
                <ol><li>Install: <pre><code>uv sync --dev</code></pre></li>
                <li>Start a server: <code>mlx_lm.server</code> on port 8000, or <code>ollama serve</code> and <code>ollama pull qwen4</code>.</li>
                <li>Pick a config: <code>small-coder.mlx.toml</code> (MLX) or the default <code>ollama:qwen4</code>.</li>
                <li>Launch: <pre><code>uv run small-coder --config small-coder.mlx.toml
# single-shot, no prompts:
uv run small-coder --no-permission "Run pytest and fix any failing test"</code></pre></li></ol>
                <p>Verify with <code>uv run small-coder --print-config</code> — it prints the fully resolved settings as JSON and exits.</p></details>
              <details><summary><strong>Tutorial 2 — Write &amp; register a custom capability plugin</strong></summary>
                <p>Plugins should normally add <strong>zero new tools</strong> and hook <code>AbstractCapability</code> lifecycle methods (<code>before_model_request</code>, <code>after_tool_execute</code>, …). Adding tools requires <code>--allow-extra-tools</code> or <code>[plugins] allow_extra_tools = true</code>, enforced by <code>EnforceCoreTools</code>.</p>
                <pre><code># my_plugin.py
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest

class ProjectChecklist(AbstractCapability[object]):
    def __init__(self, note: str = "Run pytest before finishing.") -> None:
        self.note = note
    async def before_model_request(self, ctx, request_context):
        request_context.messages.append(
            ModelRequest.user_text_prompt(f"[Checklist] {self.note}"))
        return request_context</code></pre>
                <p>Register in TOML (kwargs as an inline table) or via entry-point group <code>small_coder.core.plugins</code>:</p>
                <pre><code>[plugins]
capabilities = [
  { "my_plugin:ProjectChecklist" = { note = "Always run ruff + pytest." } }
]</code></pre>
                <p>See <a href="api-permissions-plugins.html">Permissions &amp; Plugins API</a> and <code>examples/custom_plugin.py</code> for an audit plugin and a custom workspace backend.</p></details>
              <details><summary><strong>Tutorial 3 — Build the polyglot sandbox &amp; plug in a custom backend</strong></summary>
                <pre><code>uv run small-coder --build-sandbox          # Python/Rust/Go image
uv run small-coder --sandbox apple-container --mode auto
uv run small-coder --sandbox my_pkg.sandbox:CustomWorkspace</code></pre>
                <p><code>SyncProjectCapability</code> skips <code>.git</code>, <code>.venv</code>, <code>__pycache__</code>, <code>node_modules</code>; sync-back checks SHA-256 base hashes so mid-session host edits are never overwritten. Full guide: <a href="sandboxes.html">Sandboxes</a>.</p></details>
              <details><summary><strong>Tutorial 4 — Embed small-coder in Python</strong></summary>
                <pre><code>import asyncio
from pathlib import Path
from small_coder import build_agent, build_usage_limits, load_settings

async def main() -> None:
    settings = load_settings(Path("small-coder.mlx.toml"))
    settings.permissions.no_permission = True
    agent = build_agent(settings)
    limits = build_usage_limits(settings.harness)
    result = await agent.run("Summarize TODOs in src/", usage_limits=limits)
    print(result.output)

asyncio.run(main())</code></pre>
                <p>For approvals, pass <code>approver=</code> / <code>permission_state=</code> to <code>build_agent</code>; for status/guard callbacks use <code>on_status=</code> / <code>on_guard=</code>. See <a href="api.html">API</a>.</p></details>
              <details><summary><strong>Tutorial 5 — Sessions: resume, list, delete</strong></summary>
                <pre><code>uv run small-coder --resume            # latest session
uv run small-coder --resume abc123     # specific id
uv run small-coder --continue          # alias for --resume (latest)</code></pre>
                <p>In the REPL: <code>/sessions</code>, <code>/resume &lt;id&gt;</code>, <code>/new</code>, <code>/clear</code>. Programmatic access: <code>save_session</code>, <code>load_session</code>, <code>list_sessions</code>, <code>load_latest_session</code>, <code>delete_session</code> — see <a href="api-sessions-diagnostics.html">Sessions &amp; Diagnostics API</a>.</p></details>
              <details><summary><strong>Tutorial 6 — Debug &amp; inspect live sessions</strong></summary>
                <pre><code># Terminal 1
uv run small-coder --debug --log-file run.log
# Terminal 2
uv run small-coder --inspect state
uv run small-coder --inspect transcript
uv run small-coder --inspect history
uv run small-coder --inspect trace
uv run small-coder --inspect all</code></pre>
                <p>Every run writes JSONL events under <code>~/.config/small-coder/run/</code> and opens a read-only <code>0600</code> Unix socket. See <a href="api-sessions-diagnostics.html">Sessions &amp; Diagnostics API</a>.</p></details>
              <details><summary><strong>Tutorial 7 — Run and extend the eval suite</strong></summary>
                <pre><code>make eval
uv run python -m evals.runner --config small-coder.mlx.toml</code></pre>
                <p>Local tasks are pytest-verified <code>EvalTask</code> fixtures in <code>evals/tasks.py</code>; add one, then run <code>run_suite</code>. Terminal-Bench uses <code>evals.harbor_agent:SmallCoderHarborAgent</code>. See <a href="evals.html">Evals</a>.</p></details>
""",
)

PAGES["features.html"] = (
    "Features",
    "Every feature built into small-coder: guardrails, TUI, sandboxes, evals and diagnostics.",
    """
              <h1>Everything built into small-coder</h1>
              <fieldset><legend>Search &amp; Filter Features</legend>
                <p><label for="feature-search">Search:</label>
                <input type="search" id="feature-search" list="feature-topics" placeholder="e.g. compaction, thinking, sandbox, guard..." />
                <datalist id="feature-topics"><option value="ThinkingBudgetDetector"></option><option value="RepeatedToolGuard"></option><option value="EditFileRecovery"></option><option value="ImmediateSyntaxCheck"></option><option value="RepoSymbolMap"></option><option value="/compact"></option><option value="apple-container"></option><option value="--inspect"></option></datalist>
                <small>Showing <output id="feature-count">20</output> of 20 features</small></p>
                <button class="tab" data-filter="all" type="button">All (20)</button>
                <button class="tab" data-filter="guardrails" type="button">Small-Model Guardrails</button>
                <button class="tab" data-filter="ui" type="button">TUI &amp; CLI</button>
                <button class="tab" data-filter="sandbox" type="button">Sandboxes</button>
                <button class="tab" data-filter="evals" type="button">Evals &amp; Diagnostics</button>
              </fieldset><br />
              <table border="1" cellpadding="8" cellspacing="0" width="100%" id="feature-cards">
                <thead><tr><th align="left" width="28%">Feature</th><th align="left" width="16%">Area</th><th align="left">What it does</th></tr></thead><tbody>
"""
    + "".join(
        f'<tr class="card" data-category="{cat}"><td><strong>{name}</strong></td><td>{area}</td><td>{desc}</td></tr>'
        for cat, name, area, desc in [
            (
                "guardrails",
                "Strict 4-Tool Core",
                "Guardrails",
                "Exposes only <code>read_file</code>, <code>write_file</code>, <code>edit_file</code>, <code>run_command</code>; safeguards run as zero-tool capabilities. Enforced by <code>EnforceCoreTools</code>.",
            ),
            (
                "guardrails",
                "Token Thinking Budget &amp; Recovery",
                "Guardrails",
                "<code>ThinkingBudgetDetector</code> bounds thinking via <code>max_thinking_tokens</code> (legacy <code>max_thinking_chars</code> migrated ÷4), summarises into ≤5 bullets, tracks edited files, retries with <code>thinking=False</code>, temp 0.",
            ),
            (
                "guardrails",
                "Repeated Tool Guard + DetectLoops",
                "Guardrails",
                "<code>RepeatedToolGuard</code> (<code>repeated_tool_threshold=2</code>) intercepts consecutive identical calls, summarises last 2 thoughts + 2 results, blocks until the model pivots; <code>DetectLoops</code> catches alternating/text loops.",
            ),
            (
                "guardrails",
                "Indentation-Tolerant Edit Recovery",
                "Guardrails",
                "<code>EditFileRecovery</code> auto-applies unique stripped-line matches preserving relative indentation, or returns closest matching lines.",
            ),
            (
                "guardrails",
                "Immediate Syntax Check &amp; Symbol Map",
                "Guardrails",
                "<code>ImmediateSyntaxCheck</code> validates <code>.py</code>/<code>.json</code>/<code>.toml</code> after edits/writes. <code>RepoSymbolMap</code> injects a compact turn-1 AST outline.",
            ),
            (
                "guardrails",
                "Adaptive Temperature &amp; Retry Resilience",
                "Guardrails",
                "<code>AdaptiveToolTemperature</code> lowers temp on tool/retry steps (0.6 → 0.2), <code>RepairToolArguments</code> fixes broken JSON, <code>SetToolStrict</code> enforces schemas, <code>ExhaustedRetryRecovery</code> surfaces clean failures.",
            ),
            (
                "guardrails",
                "Bounded Tool Outputs",
                "Guardrails",
                "<code>BoundToolOutputs</code> / <code>build_tool_output_limits</code> clamp oversized results (<code>max_command_output_chars</code>, <code>max_read_chars</code>) so one noisy command cannot blow the context window.",
            ),
            (
                "guardrails",
                "Adaptive Reasoning",
                "Guardrails",
                "<code>build_adaptive_reasoning</code> uses deliberate thinking for hard steps and routine (often no) thinking for simple ones; <code>--no-thinking</code> disables both.",
            ),
            (
                "guardrails",
                "Budget Reporting &amp; Wrap-Up",
                "Guardrails",
                "<code>PrefixPreservingReportBudget</code> reports remaining request/tool budget without breaking the prompt prefix; <code>wrap_up_at_limits</code> makes the model finish cleanly at limits.",
            ),
            (
                "guardrails",
                "Git Guard",
                "Guardrails",
                "<code>BlockGitCommitAndMerge</code> / <code>find_blocked_git_subcommand</code> block <code>git commit</code> and <code>git merge</code> in every mode.",
            ),
            (
                "ui",
                "Full-Screen Pi-Inspired TUI",
                "TUI &amp; CLI",
                "Markdown rendering, mouse scrollback, drag-select copy, auto-expanding 15-line editor, <code>@</code> fuzzy file completion, clickable thinking/tool/guard entries.",
            ),
            (
                "ui",
                "Smart /compact &amp; Accurate Context %",
                "TUI &amp; CLI",
                "<code>/compact</code> clears older tool results even within a single turn without orphaning tool-call IDs; footer <code>ctx %</code> tracks the latest request, tokens in <code>k</code> units.",
            ),
            (
                "ui",
                "Rolling Status &amp; Guard Details",
                "TUI &amp; CLI",
                "Sandbox startup rolls on one line ending in a compact summary; guard notices update in place and expand on click.",
            ),
            (
                "ui",
                "Sessions &amp; Resume",
                "TUI &amp; CLI",
                "<code>--resume</code> / <code>--continue</code>, <code>/sessions</code>, <code>/resume</code>, <code>/new</code>, <code>/clear</code>; JSON session files under <code>~/.config/small-coder/sessions</code>.",
            ),
            (
                "ui",
                "Permission Approvals with Diffs",
                "TUI &amp; CLI",
                "<code>RequireToolApproval</code> shows chunked unified diffs for edits/writes and command previews; session grants remember approved targets.",
            ),
            (
                "sandbox",
                "Polyglot Sandboxes &amp; Dedicated Image",
                "Sandboxes",
                "<code>local</code>, <code>apple-container</code>, <code>docker</code>, <code>boxlite</code>, <code>smol</code>, or custom <code>module:Class</code>; <code>--build-sandbox</code> builds Python/Rust/Go image.",
            ),
            (
                "sandbox",
                "Conflict-Safe Sync-Back",
                "Sandboxes",
                "Skips cache dirs, uses SHA-256 base hashes to avoid overwriting mid-session host edits; <code>/sync-back</code> forces a sync.",
            ),
            (
                "sandbox",
                "Warm &amp; Keep Sandboxes",
                "Sandboxes",
                "<code>warm_sandbox</code> pre-builds the workspace; <code>keep_sandbox</code> preserves it between runs for faster iteration.",
            ),
            (
                "evals",
                "Local Eval Suite &amp; Terminal-Bench",
                "Evals",
                "Pytest-verified local tasks via <code>make eval</code>, plus <code>evals.harbor_agent:SmallCoderHarborAgent</code> for Terminal-Bench 2.0.",
            ),
            (
                "evals",
                "Live JSONL Trace &amp; --inspect Socket",
                "Diagnostics",
                "JSONL traces under <code>~/.config/small-coder/run/</code>, read-only <code>0600</code> Unix socket queried via <code>--inspect</code>, plus <code>--log-file</code> / <code>--debug</code>.",
            ),
        ]
    )
    + """
                </tbody></table>
              <p>Deep dives: <a href="tools.html">Tools</a> · <a href="api-guardrails.html">Guardrails API</a> · <a href="sandboxes.html">Sandboxes</a> · <a href="evals.html">Evals</a></p>
""",
)

PAGES["tools.html"] = (
    "Tools",
    "The four core tools: read_file, write_file, edit_file and run_command — arguments, limits, errors and recovery.",
    """
              <h1>The 4 core tools</h1>
              <p><code>CORE_TOOL_NAMES = ("read_file", "write_file", "edit_file", "run_command")</code>. They come from the harness <code>FileSystem</code> and <code>Shell</code> capabilities (see <a href="architecture.html">Architecture</a>); small-coder adds no tools of its own. Limits below are <code>HarnessSettings</code> defaults — see <a href="config.html">Config</a>.</p>
              <h2 id="read">read_file</h2>
              <p>Reads a text file, returning numbered lines. Defaults: <code>max_read_lines=250</code>, <code>max_read_chars=12000</code>, <code>max_line_chars=1000</code>. <code>deduplicate_file_reads=True</code> avoids re-reading unchanged files; <code>report_stale_files</code> warns when a file changed since it was last read. Use it before every edit — the model is expected to read, then edit, never guess.</p>
              <h2 id="write">write_file</h2>
              <p>Creates or overwrites a whole file. Prefer <code>edit_file</code> for existing files: a full rewrite risks dropping content a small model may not have fully read. After every write, <code>ImmediateSyntaxCheck</code> validates <code>.py</code> (AST), <code>.json</code> and <code>.toml</code> and reports errors immediately, while the file is still in context.</p>
              <h2 id="edit">edit_file</h2>
              <p>Replaces an exact <code>old_text</code> snippet with <code>new_text</code>. Small models frequently get indentation wrong; <code>EditFileRecovery</code> retries with stripped-line, normalised-indentation matching when the match is unique, preserving relative indentation, and otherwise returns the closest matching lines so the model can correct itself. If the snippet is not unique, the edit is rejected rather than guessed.</p>
              <h2 id="run">run_command</h2>
              <p>Runs a shell command in the workspace (local or sandbox). Defaults: <code>command_timeout=30.0</code>s, <code>max_command_output_chars=16000</code>, <code>persist_cwd=True</code> (working directory carries across calls). Output is bounded by <code>BoundToolOutputs</code>. <code>git commit</code> and <code>git merge</code> are always blocked by <code>BlockGitCommitAndMerge</code>; protected commands/paths are enforced by permissions. Prefer <code>pytest -q</code>, <code>uv run ruff check .</code> etc. over interactive commands.</p>
              <h2>Tool-call discipline</h2>
              <ul><li>One change, then verify: edit → run tests → report.</li><li>Repeated identical calls are intercepted by <code>RepeatedToolGuard</code> after <code>repeated_tool_threshold</code> (default 2) consecutive repeats.</li><li>Broken JSON arguments are repaired by <code>RepairToolArguments</code>; strict schemas via <code>SetToolStrict</code> when <code>tool_strict</code> is set.</li><li>When request/tool limits run out, <code>wrap_up_at_limits</code> and <code>ExhaustedRetryRecovery</code> produce a clean summary instead of a crash.</li></ul>
              <p>Next: <a href="cli.html">CLI &amp; Slash</a> · <a href="api-guardrails.html">Guardrails API</a></p>
""",
)

PAGES["cli.html"] = (
    "CLI & Slash Commands",
    "Every small-coder flag, single-shot vs REPL behaviour, slash commands, --inspect and --print-config.",
    """
              <h1>CLI &amp; Slash Commands</h1>
              <p>Entry point: <code>small-coder = small_coder.cli:main</code>. With a positional prompt it runs <strong>single-shot</strong> (one turn, then exits); without one it starts the interactive REPL (full-screen TUI when the terminal supports it, otherwise a prompt-toolkit REPL). <code>build_parser()</code> defines every flag below; <code>apply_cli_overrides()</code> applies explicit flags on top of loaded settings.</p>
              <h2>Flags</h2>
              """
    + tbl(
        ["Flag", "Effect"],
        [
            (
                "<code>prompt…</code>",
                "Single-shot prompt (all remaining words joined). Omit for interactive mode.",
            ),
            ("<code>--version</code>", "Print version and exit."),
            (
                "<code>--print-config</code>",
                "Print resolved settings as JSON and exit — use to debug precedence.",
            ),
            ("<code>--build-sandbox</code>", "Build the polyglot sandbox image and exit."),
            (
                "<code>--model MODEL</code>",
                "Override <code>[agent] model</code>, e.g. <code>ollama:qwen4</code>, <code>openrouter:qwen/qwen3-coder</code>.",
            ),
            ("<code>--base-url URL</code>", "Override OpenAI-compatible / Ollama base URL."),
            (
                "<code>--sandbox BACKEND</code>",
                "<code>local</code>, <code>apple-container</code>, <code>docker</code>, <code>boxlite</code>, <code>smol</code>, or <code>module:Class</code>.",
            ),
            ("<code>--mode full|auto|read-only</code>", "Permission mode."),
            (
                "<code>--no-permission</code>",
                "YOLO: skip all permission checks and approval prompts.",
            ),
            ("<code>--working-dir PATH</code>", "Project working directory."),
            ("<code>--config PATH</code>", "TOML settings file (explicit path must exist)."),
            (
                "<code>--allow-extra-tools</code>",
                "Allow plugin capabilities that add tools beyond the 4-tool core.",
            ),
            (
                "<code>--no-thinking</code>",
                "Disable thinking and adaptive reasoning (sets <code>thinking=False</code>, <code>adaptive_reasoning=False</code>).",
            ),
            (
                "<code>--resume [ID]</code> / <code>--continue</code>",
                "Resume a saved session by id, or the latest when no id is given.",
            ),
            (
                "<code>--sessions-dir PATH</code>",
                "Session storage directory (default <code>~/.config/small-coder/sessions</code>).",
            ),
            ("<code>--log-file PATH</code>", "Write debug logs to PATH."),
            ("<code>--debug</code>", "Debug logging to <code>--log-file</code> or stderr."),
            (
                "<code>--inspect [all|state|transcript|history|trace]</code>",
                "Inspect a running session (or latest trace) as JSON and exit.",
            ),
        ],
    )
    + """
              <h2>Slash commands (REPL)</h2>
              <p>Handled by <code>handle_slash_command()</code>; returns <code>(handled, should_exit, updated_settings)</code>. Unknown <code>/…</code> lines are sent to the model as prompts.</p>
              """
    + tbl(
        ["Command", "What it does"],
        [
            ("<code>/help</code>", "Show slash-command help."),
            ("<code>/tools</code>", "List the 4 core tools."),
            ("<code>/settings</code>", "Show resolved settings."),
            ("<code>/usage</code>", "Show token / request usage."),
            ("<code>/permissions</code>", "Show permission mode and rules."),
            ("<code>/sync-back</code>", "Sync sandbox changes back to the host."),
            (
                "<code>/compact</code>",
                "Compact history (clear older tool results, preserving tool-call pairing).",
            ),
            ("<code>/clear</code>", "Clear the transcript."),
            ("<code>/new</code>", "Start a new session."),
            ("<code>/resume [ID]</code>", "Resume a saved session."),
            ("<code>/sessions</code>", "List saved sessions."),
            ("<code>/exit</code> / <code>/quit</code>", "Exit the REPL."),
        ],
    )
    + """
              <h2>Inspecting a live session</h2>
              <pre><code>uv run small-coder --debug --log-file run.log   # terminal 1
uv run small-coder --inspect state              # terminal 2
uv run small-coder --inspect transcript
uv run small-coder --inspect history
uv run small-coder --inspect trace</code></pre>
              <p><code>--inspect</code> queries the read-only <code>0600</code> Unix socket served by <code>LiveInspectServer</code>, or falls back to the latest JSONL trace. See <a href="api-sessions-diagnostics.html">Sessions &amp; Diagnostics API</a>.</p>
              <p>Next: <a href="config.html">Config</a> · <a href="api.html">API</a></p>
""",
)

PAGES["config.html"] = (
    "Configuration",
    "Precedence, every settings field with defaults, TOML and environment-variable examples, and validation rules.",
    """
              <h1>Configuration</h1>
              <p>Settings are pydantic-settings models in <code>small_coder.core.settings</code>, loaded by <code>load_settings(config_file=None, **overrides)</code>. Precedence (lowest → highest): <code>~/.config/small-coder/config.toml</code> → <code>./small-coder.toml</code> → <code>.env</code> → <code>SMALL_CODER_&lt;SECTION&gt;__&lt;FIELD&gt;</code> env vars → explicit <code>load_settings</code> overrides → CLI flags. <code>default_toml_files()</code> lists the two standard TOML paths; an explicit <code>--config</code> path must exist or <code>FileNotFoundError</code> is raised.</p>
              <h2>AgentSettings — <code>[agent]</code></h2>
              """
    + tbl(
        ["Field", "Default", "Meaning"],
        [
            (
                "<code>model</code>",
                "<code>ollama:qwen4</code>",
                "Model spec: <code>ollama:…</code>, <code>openrouter:…</code>, MLX / OpenAI-compatible ids.",
            ),
            ("<code>base_url</code>", "<code>None</code>", "OpenAI-compatible / Ollama base URL."),
            ("<code>api_key</code>", "<code>None</code>", "Secret key (<code>SecretStr</code>)."),
            (
                "<code>context_window</code>",
                "<code>32768</code>",
                "Context budget used for compaction / footer %.",
            ),
            ("<code>temperature</code>", "<code>0.6</code>", "Base sampling temperature (0–2)."),
            (
                "<code>tool_temperature</code>",
                "<code>0.2</code>",
                "Temperature during tool/retry steps (<code>AdaptiveToolTemperature</code>).",
            ),
            ("<code>max_tokens</code>", "<code>4096</code>", "Max output tokens per request."),
            (
                "<code>thinking</code>",
                '<code>"low"</code>',
                'Thinking level: <code>False</code>, <code>"low"</code>, <code>"medium"</code>, <code>"high"</code>.',
            ),
            (
                "<code>adaptive_reasoning</code>",
                "<code>true</code>",
                "Deliberate vs routine thinking split.",
            ),
            (
                "<code>deliberate_thinking</code>",
                '<code>"low"</code>',
                "Thinking for planning / first steps.",
            ),
            (
                "<code>routine_thinking</code>",
                "<code>false</code>",
                "Thinking for routine tool steps.",
            ),
            (
                "<code>max_thinking_tokens</code>",
                "<code>1000</code>",
                "Thinking budget; legacy <code>max_thinking_chars</code> is migrated at <code>chars // 4</code>.",
            ),
            (
                "<code>supports_thinking</code>",
                "<code>None</code>",
                "Override thinking support detection.",
            ),
            (
                "<code>tool_strict</code>",
                "<code>false</code>",
                "Enforce strict OpenAI tool schemas (<code>SetToolStrict</code>).",
            ),
        ],
    )
    + """
              <h2>HarnessSettings — <code>[harness]</code></h2>
              """
    + tbl(
        ["Field", "Default", "Meaning"],
        [
            (
                "<code>request_limit</code>",
                "<code>40</code>",
                "Max model requests per run (<code>build_usage_limits</code>).",
            ),
            ("<code>tool_calls_limit</code>", "<code>80</code>", "Max tool calls per run."),
            ("<code>max_read_lines</code>", "<code>250</code>", "<code>read_file</code> line cap."),
            (
                "<code>max_read_chars</code>",
                "<code>12000</code>",
                "<code>read_file</code> character cap.",
            ),
            (
                "<code>max_command_output_chars</code>",
                "<code>16000</code>",
                "<code>run_command</code> output cap.",
            ),
            ("<code>command_timeout</code>", "<code>30.0</code>", "Seconds per command."),
            (
                "<code>persist_cwd</code>",
                "<code>true</code>",
                "Carry shell working directory across calls.",
            ),
            (
                "<code>compact_at_fraction</code>",
                "<code>0.70</code>",
                "Compact when context exceeds this fraction.",
            ),
            (
                "<code>compact_target_fraction</code>",
                "<code>0.50</code>",
                "Compact down to this fraction. Must be &lt; <code>compact_at_fraction</code>.",
            ),
            (
                "<code>compaction_strategy</code>",
                '<code>"clear"</code>',
                "<code>clear</code> | <code>sliding_window</code> | <code>summarize</code>.",
            ),
            (
                "<code>keep_pairs</code>",
                "<code>6</code>",
                "Tool-call pairs kept during compaction.",
            ),
            ("<code>keep_messages</code>", "<code>16</code>", "Messages kept during compaction."),
            (
                "<code>deduplicate_file_reads</code>",
                "<code>true</code>",
                "Skip re-reading unchanged files.",
            ),
            (
                "<code>clamp_oversized_messages</code>",
                "<code>true</code>",
                "Clamp messages that exceed the context window.",
            ),
            (
                "<code>detect_loops</code>",
                "<code>true</code>",
                "Enable <code>DetectLoops</code> (alternating / text loops).",
            ),
            (
                "<code>repeated_tool_threshold</code>",
                "<code>2</code>",
                "Consecutive identical calls before <code>RepeatedToolGuard</code> blocks.",
            ),
            (
                "<code>repair_tool_arguments</code>",
                "<code>true</code>",
                "Repair malformed tool-call JSON.",
            ),
            (
                "<code>report_tool_errors</code>",
                "<code>true</code>",
                "Surface tool errors to the model.",
            ),
            (
                "<code>report_stale_files</code>",
                "<code>true</code>",
                "Warn when a file changed since it was read.",
            ),
            (
                "<code>report_remaining_budget</code>",
                "<code>true</code>",
                "Report remaining request/tool budget.",
            ),
            (
                "<code>wrap_up_at_limits</code>",
                "<code>true</code>",
                "Summarise and stop gracefully at limits.",
            ),
            (
                "<code>require_verification</code>",
                "<code>true</code>",
                "Require a verification step before finishing.",
            ),
            (
                "<code>goal_reanchor</code>",
                "<code>true</code>",
                "Periodically re-state the original goal.",
            ),
            (
                "<code>tool_budget_total</code>",
                "<code>None</code>",
                "Optional shared tool budget across the run.",
            ),
            (
                "<code>repo_context</code>",
                "<code>true</code>",
                "Inject the turn-1 repo symbol map.",
            ),
            (
                "<code>retry_on_model_errors</code>",
                "<code>true</code>",
                "Retry transient model errors.",
            ),
            ("<code>caching</code>", "<code>true</code>", "Enable prompt caching where supported."),
        ],
    )
    + """
              <h2>PermissionsSettings — <code>[permissions]</code></h2>
              """
    + tbl(
        ["Field", "Default", "Meaning"],
        [
            (
                "<code>mode</code>",
                '<code>"read-only"</code>',
                "<code>read-only</code> | <code>auto</code> | <code>full</code>.",
            ),
            (
                "<code>ask_every_tool</code>",
                "<code>true</code>",
                "Prompt before every tool call (labelled <code>strict</code>).",
            ),
            ("<code>no_permission</code>", "<code>false</code>", "YOLO: skip all checks."),
            (
                "<code>allow</code> / <code>ask</code> / <code>deny</code>",
                "<code>[]</code>",
                "Rule lists matched against tool calls.",
            ),
            (
                "<code>protected_paths</code>",
                "<code>[.git/hooks, .env, .env.*, *.pem, *.key]</code>",
                "Paths never writable without approval.",
            ),
            (
                "<code>protected_commands</code>",
                "<code>[]</code>",
                "Command patterns requiring approval.",
            ),
        ],
    )
    + """
              <p><code>permission_mode_label()</code> maps settings to the footer label: <code>yolo</code> (no_permission) → <code>full</code> → <code>strict</code> (ask_every_tool) → otherwise the mode itself.</p>
              <h2>SandboxSettings — <code>[sandbox]</code></h2>
              """
    + tbl(
        ["Field", "Default", "Meaning"],
        [
            (
                "<code>backend</code>",
                '<code>"local"</code>',
                "<code>local</code>, <code>apple-container</code>, <code>docker</code>, <code>boxlite</code>, <code>smol</code>, or <code>module:Class</code>.",
            ),
            ("<code>working_dir</code>", "<code>Path.cwd()</code>", "Host project directory."),
            (
                "<code>container_working_dir</code>",
                '<code>"/workspace"</code>',
                "Working directory inside the container.",
            ),
            (
                "<code>image</code>",
                "<code>small-coder-sandbox:latest</code>",
                "Sandbox image (<code>DEFAULT_SANDBOX_IMAGE</code>).",
            ),
            (
                "<code>allow_internet_access</code>",
                "<code>false</code>",
                "Network access inside the sandbox.",
            ),
            (
                "<code>allowed_hosts</code>",
                "<code>[]</code>",
                "Allowed hosts; requires <code>allow_internet_access = true</code>.",
            ),
            (
                "<code>mount_project</code>",
                "<code>true</code>",
                "Mount the project into the sandbox.",
            ),
            ("<code>keep_sandbox</code>", "<code>false</code>", "Keep the sandbox after the run."),
            (
                "<code>warm_sandbox</code>",
                "<code>false</code>",
                "Pre-warm the sandbox before the first turn.",
            ),
            (
                "<code>show_synced_files</code>",
                "<code>true</code>",
                "Report synced files on startup.",
            ),
            ("<code>cpus</code>", "<code>2</code>", "CPU limit."),
            ("<code>memory</code>", '<code>"1G"</code>', "Memory limit."),
            ("<code>container_user</code>", '<code>"1001"</code>', "UID inside the container."),
            ("<code>read_only</code>", "<code>false</code>", "Read-only workspace."),
            ("<code>authority</code>", '<code>"operator"</code>', "Pydantic AI authority level."),
            ("<code>extra</code>", "<code>{}</code>", "Backend-specific passthrough options."),
        ],
    )
    + """
              <h2>PluginSettings — <code>[plugins]</code></h2>
              """
    + tbl(
        ["Field", "Default", "Meaning"],
        [
            (
                "<code>capabilities</code>",
                "<code>[]</code>",
                'List of <code>"module:Class"</code> strings or <code>{ "module:Class" = { kwargs } }</code> tables.',
            ),
            (
                "<code>entry_point_group</code>",
                '<code>"small_coder.core.plugins"</code>',
                "Entry-point group scanned for plugins.",
            ),
            (
                "<code>allow_extra_tools</code>",
                "<code>false</code>",
                "Allow plugin capabilities that add tools.",
            ),
        ],
    )
    + """
              <h2>Examples</h2>
              <pre><code># small-coder.mlx.toml
[agent]
model = "mlx-community/Qwen4-35B-A3B-4bit"
base_url = "http://localhost:8000/v1"
context_window = 32768
temperature = 0.6
tool_temperature = 0.2
max_thinking_tokens = 1000

[sandbox]
backend = "apple-container"
image = "small-coder-sandbox:latest"

[permissions]
mode = "auto"
ask_every_tool = false</code></pre>
              <pre><code># Environment variables (nested delimiter __)
SMALL_CODER_AGENT__MODEL=ollama:qwen4
SMALL_CODER_AGENT__MAX_THINKING_TOKENS=800
SMALL_CODER_HARNESS__REQUEST_LIMIT=60
SMALL_CODER_PERMISSIONS__MODE=auto
SMALL_CODER_SANDBOX__BACKEND=docker</code></pre>
              <p>Debug the result of all sources at once: <code>uv run small-coder --print-config</code>. Next: <a href="api.html">API</a> · <a href="sandboxes.html">Sandboxes</a></p>
""",
)

PAGES["api.html"] = (
    "Python API",
    "Top-level small_coder API: load_settings, build_agent, build_capabilities, build_usage_limits, model construction, compaction and embedding patterns.",
    """
              <h1>Python API</h1>
              <p>Public exports live in <code>small_coder/__init__.py</code>: <code>load_settings</code>, <code>build_agent</code>, <code>build_capabilities</code>, <code>build_usage_limits</code>, <code>CORE_TOOL_NAMES</code>, the five settings models, <code>PluginError</code> and <code>__version__</code>. Deeper extension points live in <code>small_coder.core.*</code> — see the linked sub-pages.</p>
              <h2>Top-level entry points</h2>
              """
    + tbl(
        ["Symbol", "Signature", "Purpose"],
        [
            (
                "<code>load_settings</code>",
                "<code>(config_file: Path | None = None, **overrides) -&gt; AppSettings</code>",
                "Load TOML, <code>.env</code>, <code>SMALL_CODER_*</code> env vars and explicit overrides. Raises <code>FileNotFoundError</code> for a missing explicit path.",
            ),
            (
                "<code>build_agent</code>",
                "<code>(settings=None, *, model=None, approver=None, remembered=None, permission_state=None, on_workspace_ref=None, on_sandbox_status=None, on_status=None, on_guard=None, synced_refs=None) -&gt; Agent[Any, str]</code>",
                "Build the configured Pydantic AI <code>Agent</code> (name <code>small_coder</code>) with the full capability stack.",
            ),
            (
                "<code>build_capabilities</code>",
                "<code>(settings, *, approver=None, remembered=None, permission_state=None, on_workspace_ref=None, on_sandbox_status=None, on_status=None, on_guard=None, synced_refs=None) -&gt; list[AbstractCapability[Any]]</code>",
                "Build the ordered capability pipeline (workspace, tools, permissions, guardrails, plugins).",
            ),
            (
                "<code>build_usage_limits</code>",
                "<code>(settings: HarnessSettings) -&gt; UsageLimits</code>",
                "<code>request_limit</code> + <code>tool_calls_limit</code> bounds for <code>agent.run(..., usage_limits=...)</code>.",
            ),
            (
                "<code>CORE_TOOL_NAMES</code>",
                "<code>tuple[str, ...]</code>",
                '<code>("read_file", "write_file", "edit_file", "run_command")</code>.',
            ),
        ],
    )
    + """
              <h2>Embedding patterns</h2>
              <pre><code>import asyncio
from pathlib import Path
from small_coder import build_agent, build_usage_limits, load_settings

async def main() -> None:
    settings = load_settings(Path("small-coder.mlx.toml"))
    settings.permissions.no_permission = True
    agent = build_agent(settings)
    result = await agent.run("Summarize TODOs in src/", usage_limits=build_usage_limits(settings.harness))
    print(result.output)

asyncio.run(main())</code></pre>
              <p>Custom approver (headless / CI): pass <code>approver=</code> to <code>build_agent</code> — an async callable receiving <code>ApprovalPromptInfo</code> and returning <code>ApprovalOutcome</code>. Share <code>PermissionSessionState</code> / <code>remembered</code> across runs to persist grants. Use <code>on_status</code> / <code>on_guard</code> callbacks for progress and guard notices, <code>on_sandbox_status</code> for sandbox startup, and <code>on_workspace_ref</code> to track the live <code>WorkspaceRef</code> for sync-back / destroy.</p>
              <h2>Model construction — <code>small_coder.core.model</code></h2>
              """
    + tbl(
        ["Function", "Signature", "Purpose"],
        [
            (
                "<code>build_model</code>",
                "<code>(settings: AgentSettings) -&gt; Model | str</code>",
                "Resolve <code>ollama:…</code> / <code>openrouter:…</code> / OpenAI-compatible specs, applying a local model profile for Ollama/MLX.",
            ),
            (
                "<code>build_model_settings</code>",
                "<code>(settings: AgentSettings) -&gt; ModelSettings</code>",
                "Temperature, <code>max_tokens</code>, thinking level and adaptive-reasoning settings.",
            ),
        ],
    )
    + """
              <h2>Compaction &amp; retries — <code>small_coder.core.agent</code></h2>
              """
    + tbl(
        ["Symbol", "Signature", "Purpose"],
        [
            (
                "<code>compact_history</code>",
                "<code>(messages, settings, ...) -&gt; list[ModelMessage]</code>",
                "Clear older tool results (or sliding-window / summarize per <code>compaction_strategy</code>) while preserving tool-call/result pairing.",
            ),
            (
                "<code>default_agent_retries</code>",
                "<code>(settings: AppSettings) -&gt; int</code>",
                "Retry count derived from harness settings.",
            ),
            (
                "<code>find_blocked_git_subcommand</code>",
                "<code>(command: str) -&gt; str | None</code>",
                "Detect blocked <code>git commit</code> / <code>git merge</code> subcommands.",
            ),
            (
                "<code>build_workspace_ref_destroyer</code> / <code>build_workspace_ref_syncer</code>",
                "<code>(settings, ...) -&gt; Callable</code>",
                "Factories for tearing down / syncing back a live workspace ref.",
            ),
        ],
    )
    + """
              <p>Sub-pages: <a href="api-guardrails.html">Guardrails</a> · <a href="api-permissions-plugins.html">Permissions &amp; Plugins</a> · <a href="api-sessions-diagnostics.html">Sessions &amp; Diagnostics</a> · <a href="architecture.html">Architecture</a></p>
""",
)

PAGES["api-guardrails.html"] = (
    "Guardrails API",
    "small_coder.core.small_model: thinking budgets, repeated-tool guard, edit recovery, syntax checks, symbol map, temperature and retry recovery.",
    """
              <h1>Guardrails API — <code>small_coder.core.small_model</code></h1>
              <p>All guardrails are zero-tool <code>AbstractCapability</code> subclasses wired by <code>build_capabilities</code>. They exist because 20B–35B models loop, over-think, and mis-indent edits; each class below fixes one failure mode.</p>
              <h2>Thinking budget</h2>
              """
    + tbl(
        ["Symbol", "Purpose"],
        [
            (
                "<code>ThinkingBudgetState</code>",
                "Tracks unclosed thinking tokens, edited files and interruption state for the current turn.",
            ),
            (
                "<code>ThinkingActionTracker</code>",
                "Capability recording tool actions so an interrupted turn can report what was already done.",
            ),
            (
                "<code>ThinkingBudgetDetector</code>",
                "Subclass of <code>RepetitionDetector</code>; interrupts reasoning over <code>max_thinking_tokens</code>, summarises into ≤5 bullets, and forces the next step to <code>thinking=False</code>, <code>temp=0</code>.",
            ),
            (
                "<code>build_adaptive_reasoning</code>",
                "<code>(settings, *, budget_state) -&gt; capability</code> — deliberate thinking for planning, routine (often off) thinking for tool steps.",
            ),
        ],
    )
    + """
              <h2>Loop &amp; repetition guards</h2>
              """
    + tbl(
        ["Symbol", "Purpose"],
        [
            (
                "<code>RepeatedToolGuard</code>",
                "Blocks <code>repeated_tool_threshold</code> (default 2) consecutive identical tool calls (same tool + target); summarises the last 2 thoughts + 2 tool results and keeps blocking until the model pivots.",
            ),
            (
                "<code>build_loop_detector</code>",
                "<code>(settings) -&gt; capability</code> — wraps <code>DetectLoops</code> for alternating / repeated-text loops when <code>detect_loops</code> is true.",
            ),
        ],
    )
    + """
              <h2>Edit &amp; syntax recovery</h2>
              """
    + tbl(
        ["Symbol", "Purpose"],
        [
            (
                "<code>EditFileRecovery</code>",
                "Retries failed <code>edit_file</code> calls with unique stripped-line, normalised-indentation matching (preserving relative indentation); otherwise returns closest matching lines.",
            ),
            (
                "<code>ImmediateSyntaxCheck</code>",
                "Validates <code>.py</code> via <code>ast.parse</code>, <code>.json</code> via <code>json.loads</code>, <code>.toml</code> via <code>tomllib.loads</code> immediately after <code>edit_file</code> / <code>write_file</code>.",
            ),
            (
                "<code>RepoSymbolMap</code>",
                "Injects a compact AST symbol map on turn 1 when <code>repo_context</code> is true.",
            ),
            (
                "<code>build_repo_symbol_map</code>",
                "<code>(root: Path, *, max_lines=80, max_chars=3000) -&gt; str</code> — classes/functions with line ranges, skipping <code>.git</code>, <code>.venv</code>, <code>__pycache__</code>, <code>node_modules</code>.",
            ),
        ],
    )
    + """
              <h2>Sampling, output bounds &amp; retries</h2>
              """
    + tbl(
        ["Symbol", "Purpose"],
        [
            (
                "<code>AdaptiveToolTemperature</code>",
                "Lowers temperature during tool/retry steps (<code>tool_temperature</code>, default 0.2 vs base 0.6).",
            ),
            (
                "<code>SetToolStrict</code>",
                "Enforces strict OpenAI tool schemas when <code>tool_strict</code> is set.",
            ),
            (
                "<code>BoundToolOutputs</code> / <code>build_tool_output_limits</code>",
                "Caps tool output at <code>max_command_output_chars</code> (default 16000).",
            ),
            (
                "<code>ExhaustedRetryRecovery</code>",
                "Turns exhausted retries into readable error outputs instead of crashes.",
            ),
        ],
    )
    + """
              <p>See also <a href="architecture.html">Architecture</a> for where these sit in the capability stack, and <a href="config.html">Config</a> for the knobs that tune them.</p>
""",
)
