"""Local evaluation runner for benchmarking small-coder on real models."""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from pydantic_ai import UsageLimits
from pydantic_ai.models import Model
from rich.console import Console
from rich.table import Table

from evals.tasks import EVAL_TASKS, EvalTask
from small_coder.core.agent import build_agent
from small_coder.core.settings import AppSettings, load_settings


@dataclass(frozen=True)
class EvalResult:
    """Measured outcome and harness telemetry for a single eval task."""

    name: str
    category: str
    passed: bool
    elapsed_s: float
    requests: int
    tool_calls: int
    edit_retries: int
    indent_recoveries: int
    syntax_warnings: int
    output_tokens: int
    tok_per_s: float
    error: str | None = None


def _collect_message_stats(messages: list[Any]) -> tuple[int, int, int, int]:
    """Count `(tool_calls, edit_retries, indent_recoveries, syntax_warnings)`."""
    tool_calls = 0
    edit_retries = 0
    indent_recoveries = 0
    syntax_warnings = 0
    for msg in messages:
        for part in getattr(msg, "parts", []):
            part_kind = getattr(part, "part_kind", "")
            if part_kind == "tool-call":
                tool_calls += 1
                continue
            if getattr(part, "tool_name", None) != "edit_file" and part_kind != "retry-prompt":
                if "Syntax check" in str(getattr(part, "content", "")):
                    syntax_warnings += 1
                continue
            text = str(getattr(part, "content", ""))
            if "Closest lines in" in text or "not found in" in text:
                edit_retries += 1
            if "matched with normalized indentation" in text:
                indent_recoveries += 1
            if "Syntax check" in text:
                syntax_warnings += 1
    return tool_calls, edit_retries, indent_recoveries, syntax_warnings


def _task_settings(base: AppSettings, workspace: Path) -> AppSettings:
    """Clone `base` settings for an isolated, non-interactive local eval workspace."""
    sandbox = base.sandbox.model_copy(update={"backend": "local", "working_dir": workspace})
    permissions = base.permissions.model_copy(update={"mode": "full", "no_permission": True})
    return base.model_copy(update={"sandbox": sandbox, "permissions": permissions})


def _verify_task(task: EvalTask, workspace: Path) -> tuple[bool, str | None]:
    """Run the task's verification test suite inside `workspace`."""
    proc = subprocess.run(
        [sys.executable, "-m", *task.test_command],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode == 0:
        return True, None
    tail = (proc.stdout + "\n" + proc.stderr).strip().splitlines()
    return False, tail[-1] if tail else f"exit code {proc.returncode}"


async def run_eval_task(
    task: EvalTask,
    base_settings: AppSettings,
    *,
    model: Model | str | None = None,
    timeout_s: float = 120.0,
) -> EvalResult:
    """Execute one `EvalTask` in a fresh temporary workspace and measure results."""
    with tempfile.TemporaryDirectory(prefix=f"small-coder-eval-{task.name}-") as tmp:
        workspace = Path(tmp)
        for rel_path, content in task.files.items():
            target = workspace / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        settings = _task_settings(base_settings, workspace)
        agent = build_agent(settings, model=model)
        limits = UsageLimits(
            request_limit=settings.harness.request_limit,
            tool_calls_limit=settings.harness.tool_calls_limit,
        )

        started = time.perf_counter()
        messages: list[Any] = []
        requests = 0
        output_tokens = 0
        run_error: str | None = None
        try:
            result = await asyncio.wait_for(
                agent.run(task.prompt, usage_limits=limits),
                timeout=timeout_s,
            )
            messages = list(result.all_messages())
            usage = result.usage
            requests = usage.requests
            output_tokens = usage.output_tokens
        except Exception as exc:  # noqa: BLE001
            run_error = f"{type(exc).__name__}: {exc}"

        elapsed_s = time.perf_counter() - started
        tool_calls, edit_retries, indent_recoveries, syntax_warnings = _collect_message_stats(
            messages
        )
        passed, verify_error = _verify_task(task, workspace)
        tok_per_s = output_tokens / elapsed_s if elapsed_s > 0 and output_tokens > 0 else 0.0
        return EvalResult(
            name=task.name,
            category=task.category,
            passed=passed,
            elapsed_s=round(elapsed_s, 2),
            requests=requests,
            tool_calls=tool_calls,
            edit_retries=edit_retries,
            indent_recoveries=indent_recoveries,
            syntax_warnings=syntax_warnings,
            output_tokens=output_tokens,
            tok_per_s=round(tok_per_s, 1),
            error=run_error or verify_error,
        )


async def run_suite(
    tasks: tuple[EvalTask, ...],
    base_settings: AppSettings,
    *,
    model: Model | str | None = None,
    timeout_s: float = 120.0,
) -> list[EvalResult]:
    """Run all selected eval tasks sequentially and return their results."""
    results: list[EvalResult] = []
    for task in tasks:
        results.append(await run_eval_task(task, base_settings, model=model, timeout_s=timeout_s))
    return results


def render_report(results: list[EvalResult], console: Console) -> None:
    """Print a Rich summary table and aggregate metrics for `results`."""
    table = Table(title="small-coder local eval suite")
    for col in ("Task", "Category", "Pass", "Time", "Reqs", "Tools", "Retries", "Indent", "Tok/s"):
        table.add_column(col)

    for item in results:
        status = "[green]PASS[/green]" if item.passed else "[red]FAIL[/red]"
        table.add_row(
            item.name,
            item.category,
            status,
            f"{item.elapsed_s:.1f}s",
            str(item.requests),
            str(item.tool_calls),
            str(item.edit_retries),
            str(item.indent_recoveries),
            f"{item.tok_per_s:.1f}",
        )

    console.print(table)
    passed = sum(1 for item in results if item.passed)
    total = len(results)
    avg_time = sum(item.elapsed_s for item in results) / total if total else 0.0
    avg_tps = sum(item.tok_per_s for item in results) / total if total else 0.0
    console.print(
        f"Score: {passed}/{total} passed | "
        f"Avg time: {avg_time:.1f}s | Avg speed: {avg_tps:.1f} tok/s"
    )
    for item in results:
        if not item.passed and item.error:
            console.print(f"[red]  {item.name}:[/red] {item.error}")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for running the local eval suite."""
    parser = argparse.ArgumentParser(description="Run small-coder local coding evals.")
    parser.add_argument("--config", type=Path, default=None, help="Optional TOML config path.")
    parser.add_argument("--model", type=str, default=None, help="Optional model override.")
    parser.add_argument("--task", type=str, default=None, help="Filter tasks by substring.")
    parser.add_argument("--timeout", type=float, default=120.0, help="Per-task timeout in seconds.")
    parser.add_argument("--output", type=Path, default=None, help="Write JSON results to path.")
    args = parser.parse_args(argv)

    settings = load_settings(config_file=args.config)
    selected = tuple(
        t for t in EVAL_TASKS if args.task is None or args.task.lower() in t.name.lower()
    )
    console = Console()
    if not selected:
        console.print(f"[red]No eval tasks matched filter {args.task!r}.[/red]")
        return 1

    results = asyncio.run(run_suite(selected, settings, model=args.model, timeout_s=args.timeout))
    render_report(results, console)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps([asdict(item) for item in results], indent=2),
            encoding="utf-8",
        )
    return 0 if all(item.passed for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
