"""SWE-bench Lite & Verified evaluation runner for `small-coder`."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import shlex
import subprocess
import time
from collections.abc import AsyncIterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    AgentStreamEvent,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
)
from pydantic_ai.workspaces import (
    CommandResult,
    FileEntry,
    WorkspaceBackend,
    WorkspaceCommand,
    WorkspaceRef,
)

from small_coder.core.agent import (
    SMALL_MODEL_INSTRUCTIONS,
    build_capabilities,
    build_usage_limits,
    default_agent_retries,
)
from small_coder.core.model import build_model, build_model_settings
from small_coder.core.settings import AppSettings, load_settings

DATASET_MAP: dict[str, tuple[str, str]] = {
    "lite": ("SWE-bench/SWE-bench_Lite", "test"),
    "verified": ("SWE-bench/SWE-bench_Verified", "test"),
}


class DockerContainerBackend(WorkspaceBackend):
    """`WorkspaceBackend` backed by a running Docker container via `docker exec`."""

    def __init__(self, container_id: str, *, working_dir: str = "/testbed") -> None:
        self.container_id = container_id
        self._working_dir = working_dir
        self._cwd = working_dir

    @property
    def ref(self) -> WorkspaceRef | None:
        return WorkspaceRef(provider="docker", id=self.container_id)

    async def working_dir(self) -> str:
        return self._cwd

    async def _run(
        self, argv: Sequence[str], *, input_bytes: bytes | None = None
    ) -> tuple[int, bytes, bytes]:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "exec",
            "-i",
            self.container_id,
            *argv,
            stdin=asyncio.subprocess.PIPE
            if input_bytes is not None
            else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate(input=input_bytes)
        return proc.returncode or 0, stdout, stderr

    async def execute(
        self,
        command: str,
        *,
        timeout: float | None = None,
        cwd: str | None = None,
    ) -> CommandResult:
        target_cwd = cwd or self._cwd
        script = f"cd {shlex.quote(target_cwd)} && {command}"
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "exec",
            self.container_id,
            "bash",
            "-lc",
            script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return CommandResult(
                exit_code=124, stdout="", stderr=f"Command timed out after {timeout}s"
            )
        return CommandResult(
            exit_code=proc.returncode or 0,
            stdout=stdout.decode("utf-8", errors="replace"),
            stderr=stderr.decode("utf-8", errors="replace"),
        )

    async def run(
        self,
        command: WorkspaceCommand,
        *,
        shell: bool = False,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> CommandResult:
        env_prefix = " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items()) + " " if env else ""
        if isinstance(command, str):
            cmd_str = command
        elif shell:
            cmd_str = " ".join(command)
        else:
            cmd_str = " ".join(shlex.quote(part) for part in command)
        return await self.execute(f"{env_prefix}{cmd_str}", timeout=timeout)

    def _resolve(self, path: str) -> str:
        candidate = Path(path)
        if candidate.is_absolute():
            return candidate.as_posix()
        return (Path(self._cwd) / path).as_posix()

    async def read_bytes(self, path: str) -> bytes:
        target = self._resolve(path)
        code, stdout, stderr = await self._run(["cat", target])
        if code != 0:
            raise FileNotFoundError(stderr.decode("utf-8", errors="replace") or target)
        return stdout

    async def write_bytes(self, path: str, content: bytes) -> None:
        target = self._resolve(path)
        parent = Path(target).parent.as_posix()
        await self._run(["mkdir", "-p", parent])
        code, _, stderr = await self._run(["tee", target], input_bytes=content)
        if code != 0:
            raise OSError(stderr.decode("utf-8", errors="replace") or f"Failed to write {target}")

    async def delete(self, path: str) -> None:
        target = self._resolve(path)
        await self._run(["rm", "-rf", target])

    async def remove(self, path: str) -> None:
        await self.delete(path)

    async def make_dir(self, path: str) -> None:
        target = self._resolve(path)
        await self._run(["mkdir", "-p", target])

    async def stat(self, path: str) -> FileEntry:
        target = self._resolve(path)
        code, stdout, stderr = await self._run(["stat", "-c", "%F:%s", target])
        if code != 0:
            raise FileNotFoundError(stderr.decode("utf-8", errors="replace") or target)
        kind_raw, size_raw = stdout.decode().strip().split(":", 1)
        is_dir = "directory" in kind_raw
        return FileEntry(
            name=Path(target).name,
            path=target,
            is_dir=is_dir,
            size=None if is_dir else int(size_raw),
        )

    async def exists(self, path: str) -> bool:
        target = self._resolve(path)
        code, _, _ = await self._run(["test", "-e", target])
        return code == 0

    async def list_dir(self, path: str) -> list[FileEntry]:
        target = self._resolve(path)
        code, stdout, stderr = await self._run(["ls", "-1Ap", target])
        if code != 0:
            raise FileNotFoundError(stderr.decode("utf-8", errors="replace") or target)
        entries: list[FileEntry] = []
        for raw in stdout.decode("utf-8", errors="replace").splitlines():
            if not raw:
                continue
            is_dir = raw.endswith("/")
            name = raw.rstrip("/")
            entries.append(
                FileEntry(
                    name=name,
                    path=(Path(target) / name).as_posix(),
                    is_dir=is_dir,
                    size=None,
                )
            )
        return entries

    async def glob(self, pattern: str, *, path: str | None = None) -> list[str]:
        base = self._resolve(path) if path else self._cwd
        script = (
            "python3 -c 'import glob, os, sys; "
            "os.chdir(sys.argv[1]); "
            'print("\\n".join(sorted(glob.glob(sys.argv[2], recursive=True))))\' '
            f"{shlex.quote(base)} {shlex.quote(pattern)}"
        )
        res = await self.execute(script)
        return [line for line in res.stdout.splitlines() if line]


@dataclass(slots=True)
class DockerContainerCapability(AbstractCapability[Any]):
    """Attach an already-running Docker container as the agent's workspace."""

    container_id: str
    working_dir: str = "/testbed"

    def get_workspace(
        self,
        ctx: RunContext[Any],
        *,
        ref: WorkspaceRef | None = None,
    ) -> WorkspaceBackend:
        _ = ctx, ref
        return DockerContainerBackend(self.container_id, working_dir=self.working_dir)


def _make_log_handler(log_path: Path) -> Any:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    def _write(line: str) -> None:
        elapsed = time.monotonic() - started
        formatted = f"[{elapsed:6.1f}s] {line}"
        print(f"  {formatted}", flush=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(formatted + "\n")

    async def _on_events(_ctx: RunContext[Any], events: AsyncIterable[AgentStreamEvent]) -> None:
        async for event in events:
            if isinstance(event, FunctionToolCallEvent):
                _write(f"CALL {event.part.tool_name} {str(event.part.args)[:160]}")
            elif isinstance(event, FunctionToolResultEvent):
                _write(f"DONE {event.part.tool_name}: {str(event.part.content)[:220]}")

    return _on_events


def _ensure_image(image: str) -> None:
    inspect = subprocess.run(
        ["docker", "image", "inspect", image], capture_output=True, check=False
    )
    if inspect.returncode == 0:
        return
    print(f"  Pulling {image}...", flush=True)
    pull = subprocess.run(
        ["docker", "pull", "--platform", "linux/amd64", image],
        check=False,
    )
    if pull.returncode != 0:
        raise RuntimeError(f"Failed to pull {image}")


def _start_container(image: str) -> str:
    proc = subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "--platform",
            "linux/amd64",
            "-w",
            "/testbed",
            image,
            "sleep",
            "infinity",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to start {image}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def _capture_git_diff(container_id: str) -> str:
    subprocess.run(
        ["docker", "exec", container_id, "git", "-C", "/testbed", "add", "-N", "."],
        capture_output=True,
        check=False,
    )
    proc = subprocess.run(
        ["docker", "exec", container_id, "git", "-C", "/testbed", "diff"],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout


def _stop_container(container_id: str) -> None:
    subprocess.run(["docker", "rm", "-f", container_id], capture_output=True, check=False)


def _prepare_swebench_settings(settings: AppSettings) -> AppSettings:
    sandbox = settings.sandbox.model_copy(
        update={
            "backend": "local",
            "working_dir": Path.cwd(),
            "mount_project": False,
        }
    )
    harness = settings.harness.model_copy(update={"repo_context": False})
    permissions = settings.permissions.model_copy(
        update={"mode": "full", "ask_every_tool": False, "no_permission": True}
    )
    return settings.model_copy(
        update={"sandbox": sandbox, "harness": harness, "permissions": permissions}
    )


def _strip_workspace_capability(
    capabilities: Sequence[AbstractCapability[Any]],
) -> list[AbstractCapability[Any]]:
    return [
        cap for cap in capabilities if type(cap).get_workspace is AbstractCapability.get_workspace
    ]


async def solve_instance(
    instance: dict[str, Any],
    settings: AppSettings,
    *,
    log_path: Path,
    timeout_sec: int = 900,
    model: Any = None,
) -> dict[str, str]:
    """Solve one SWE-bench instance inside its prebuilt Docker container."""
    make_test_spec = importlib.import_module("swebench.harness.utils").make_test_spec

    instance_id = str(instance["instance_id"])
    spec = make_test_spec(instance)
    _ensure_image(spec.image)
    container_id = _start_container(spec.image)
    resolved_settings = _prepare_swebench_settings(settings)

    try:
        caps = _strip_workspace_capability(build_capabilities(resolved_settings))
        caps.insert(0, DockerContainerCapability(container_id=container_id))
        agent = Agent(
            model if model is not None else build_model(resolved_settings.agent),
            name="small_coder",
            instructions=SMALL_MODEL_INSTRUCTIONS,
            model_settings=build_model_settings(resolved_settings.agent),
            retries=default_agent_retries(resolved_settings),
            capabilities=caps,
        )
        prompt = (
            f"Repository: {instance.get('repo', '')}\n"
            f"Instance: {instance_id}\n\n"
            f"Issue description:\n{instance['problem_statement']}\n\n"
            "Fix the issue in `/testbed` and run the relevant tests to verify your fix."
        )
        await asyncio.wait_for(
            agent.run(
                prompt,
                usage_limits=build_usage_limits(resolved_settings.harness),
                event_stream_handler=_make_log_handler(log_path),
            ),
            timeout=timeout_sec,
        )
        patch = _capture_git_diff(container_id)
    finally:
        _stop_container(container_id)

    return {
        "instance_id": instance_id,
        "model_name_or_path": resolved_settings.agent.model,
        "model_patch": patch,
    }


def _load_instances(
    dataset_key: str,
    *,
    limit: int | None,
    instance_ids: Sequence[str] | None,
) -> list[dict[str, Any]]:
    load_dataset = importlib.import_module("datasets").load_dataset

    dataset_name, split = DATASET_MAP[dataset_key]
    ds = load_dataset(dataset_name, split=split)
    rows = [dict(row) for row in ds]
    if instance_ids:
        wanted = set(instance_ids)
        rows = [row for row in rows if row["instance_id"] in wanted]
    if limit is not None:
        rows = rows[:limit]
    return rows


_NATIVE_EXTS = (".c", ".cc", ".cpp", ".h", ".hpp", ".pyx", ".pxd", "setup.py", "pyproject.toml")


def _patch_touches_native(patch: str) -> bool:
    for line in patch.splitlines():
        if line.startswith(("+++ b/", "--- a/")):
            path = line[6:].strip()
            if path.endswith(_NATIVE_EXTS):
                return True
    return False


def _fast_eval_script(eval_script_list: Sequence[str], patch: str) -> str:
    """Drop editable `pip install` rebuilds when `patch` only touches Python files."""
    if _patch_touches_native(patch):
        return "\n".join(eval_script_list) + "\n"
    kept = [
        line
        for line in eval_script_list
        if "pip install" not in line and "setup.py build" not in line
    ]
    return "\n".join(kept) + "\n"


def _grade_fast(
    instances: Sequence[dict[str, Any]],
    predictions: Sequence[dict[str, str]],
    run_dir: Path,
) -> dict[str, Any]:
    """Grade patches via `docker exec` without rebuilding unchanged C extensions."""
    make_test_spec = importlib.import_module("swebench.harness.utils").make_test_spec
    get_eval_report = importlib.import_module("swebench.harness.grading").get_eval_report

    by_id = {str(inst["instance_id"]): inst for inst in instances}
    reports_dir = run_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {}

    for pred in predictions:
        iid = pred["instance_id"]
        spec = make_test_spec(by_id[iid])
        inst_dir = reports_dir / iid
        inst_dir.mkdir(parents=True, exist_ok=True)
        patch_file = inst_dir / "patch.diff"
        eval_file = inst_dir / "eval.sh"
        log_file = inst_dir / "test_output.txt"
        patch_file.write_text(pred["model_patch"], encoding="utf-8")
        eval_file.write_text(
            _fast_eval_script(spec.eval_script_list, pred["model_patch"]),
            encoding="utf-8",
        )

        print(f"Fast-grading {iid}...", flush=True)
        _ensure_image(spec.image)
        cid = _start_container(spec.image)
        try:
            subprocess.run(["docker", "cp", str(patch_file), f"{cid}:/tmp/patch.diff"], check=True)
            subprocess.run(["docker", "cp", str(eval_file), f"{cid}:/eval.sh"], check=True)
            apply = subprocess.run(
                ["docker", "exec", cid, "git", "-C", "/testbed", "apply", "-v", "/tmp/patch.diff"],
                capture_output=True,
                text=True,
            )
            marker = (
                ">>>>> Applied Patch:\n" if apply.returncode == 0 else ">>>>> Patch Apply Failed:\n"
            )
            ev = subprocess.run(
                ["docker", "exec", cid, "bash", "/eval.sh"],
                capture_output=True,
                text=True,
            )
            log_file.write_text(
                f"{marker}{apply.stdout}{apply.stderr}\n"
                f">>>>> Start Test Output\n{ev.stdout}{ev.stderr}\n>>>>> End Test Output\n",
                encoding="utf-8",
            )
        finally:
            _stop_container(cid)

        report = get_eval_report(spec, pred, str(log_file), include_tests_status=True)
        summary[iid] = report[iid]
        print(f"  -> {iid}: resolved={report[iid].get('resolved')}", flush=True)

    resolved = sum(1 for item in summary.values() if item.get("resolved"))
    print(f"Fast-grade summary: {resolved}/{len(summary)} resolved")
    (reports_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


async def run_swebench(
    *,
    dataset_key: str,
    settings: AppSettings,
    run_dir: Path,
    limit: int | None = 5,
    instance_ids: Sequence[str] | None = None,
    timeout_sec: int = 900,
    evaluate: bool = True,
    fast_grade: bool = False,
) -> Path:
    """Run `small-coder` on SWE-bench Lite or Verified and optionally score patches."""
    instances = _load_instances(dataset_key, limit=limit, instance_ids=instance_ids)
    run_dir.mkdir(parents=True, exist_ok=True)
    predictions_path = run_dir / "predictions.jsonl"
    predictions: list[dict[str, str]] = []

    for idx, instance in enumerate(instances, 1):
        iid = str(instance["instance_id"])
        print(f"[{idx}/{len(instances)}] Running {iid}...")
        log_path = run_dir / "logs" / f"{iid}.log"
        try:
            pred = await solve_instance(
                instance,
                settings,
                log_path=log_path,
                timeout_sec=timeout_sec,
            )
        except Exception as exc:
            print(f"  -> Error on {iid}: {exc}")
            pred = {
                "instance_id": iid,
                "model_name_or_path": settings.agent.model,
                "model_patch": "",
            }
        predictions.append(pred)
        with predictions_path.open("w", encoding="utf-8") as fh:
            for item in predictions:
                fh.write(json.dumps(item) + "\n")
        print(f"  -> Patch bytes: {len(pred['model_patch'])}")

    if evaluate and predictions and fast_grade:
        _grade_fast(instances, predictions, run_dir)
    elif evaluate and predictions:
        run_evaluation = importlib.import_module("swebench.harness.run_evaluation")

        dataset_name, split = DATASET_MAP[dataset_key]
        run_evaluation.main(
            dataset_name=dataset_name,
            split=split,
            instance_ids=[p["instance_id"] for p in predictions],
            predictions_path=str(predictions_path),
            max_workers=1,
            open_file_limit=4096,
            run_id=run_dir.name,
            timeout=1800,
            rewrite_reports=False,
            modal=False,
            report_dir=str(run_dir / "reports"),
        )
    return predictions_path


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for SWE-bench Lite / Verified evaluation."""
    parser = argparse.ArgumentParser(description="Run small-coder on SWE-bench Lite or Verified.")
    parser.add_argument("--dataset", choices=("lite", "verified"), default="lite")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--instance-id", action="append", dest="instance_ids", default=None)
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--no-eval", action="store_true")
    parser.add_argument(
        "--fast-grade",
        action="store_true",
        help="Skip editable pip/C-extension rebuilds when grading pure-Python patches.",
    )
    parser.add_argument("--run-dir", type=Path, default=None)
    args = parser.parse_args(list(argv) if argv is not None else None)

    settings = load_settings(config_file=args.config)
    stamp = datetime.now().strftime("%Y-%m-%d__%H-%M-%S")
    run_dir = args.run_dir or Path("evals/swebench_runs") / f"{args.dataset}__{stamp}"
    asyncio.run(
        run_swebench(
            dataset_key=args.dataset,
            settings=settings,
            run_dir=run_dir,
            limit=args.limit,
            instance_ids=args.instance_ids,
            timeout_sec=args.timeout,
            evaluate=not args.no_eval,
            fast_grade=args.fast_grade,
        )
    )
    print(f"Predictions written to {run_dir / 'predictions.jsonl'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
