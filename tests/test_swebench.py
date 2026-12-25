"""Tests for the SWE-bench Lite & Verified evaluation runner."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from evals.swebench import (
    DATASET_MAP,
    DockerContainerBackend,
    DockerContainerCapability,
    _prepare_swebench_settings,
    _strip_workspace_capability,
)
from small_coder.core.settings import AppSettings


def test_dataset_map_and_settings_preparation() -> None:
    assert DATASET_MAP["lite"] == ("SWE-bench/SWE-bench_Lite", "test")
    assert DATASET_MAP["verified"] == ("SWE-bench/SWE-bench_Verified", "test")

    prepared = _prepare_swebench_settings(AppSettings(_env_file=None))
    assert prepared.sandbox.working_dir == Path.cwd()
    assert prepared.sandbox.mount_project is False
    assert prepared.harness.repo_context is False
    assert prepared.permissions.no_permission is True


def test_strip_workspace_capability_removes_existing_workspace() -> None:
    from small_coder.core.agent import EnforceCoreTools
    from small_coder.core.plugins import LocalWorkspace

    local_cap = LocalWorkspace(working_dir=".")
    cap = DockerContainerCapability(container_id="abc123")
    keep = EnforceCoreTools()
    filtered = _strip_workspace_capability([local_cap, cap, keep])
    assert filtered == [keep]


@pytest.mark.anyio
async def test_docker_container_backend_executes_and_resolves_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[Any, ...]] = []

    class FakeProc:
        returncode = 0

        async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
            _ = input
            return b"ok\n", b""

    async def fake_exec(*args: Any, **_kwargs: Any) -> FakeProc:
        calls.append(args)
        return FakeProc()

    monkeypatch.setattr("asyncio.create_subprocess_exec", fake_exec)
    from pydantic_ai.workspaces import SupportsCommands, SupportsFilesystem

    backend = DockerContainerBackend("cid-1", working_dir="/testbed")
    assert isinstance(backend, SupportsCommands)
    assert isinstance(backend, SupportsFilesystem)
    res = await backend.run("pytest -q")
    assert res.exit_code == 0
    assert res.stdout == "ok\n"
    assert calls[0][:4] == ("docker", "exec", "cid-1", "bash")
    assert backend._resolve("src/app.py") == "/testbed/src/app.py"


def test_fast_eval_script_skips_pip_install_for_pure_python_patches() -> None:
    from evals.swebench import _fast_eval_script

    lines = [
        "conda activate testbed",
        "python -m pip install -e .[test] --verbose",
        "pytest -rA astropy/modeling/tests/test_separable.py",
    ]
    py_patch = "--- a/astropy/modeling/separable.py\n+++ b/astropy/modeling/separable.py\n"
    c_patch = "--- a/astropy/wcs/src/wcs.c\n+++ b/astropy/wcs/src/wcs.c\n"

    fast = _fast_eval_script(lines, py_patch)
    assert "pip install" not in fast
    assert "pytest -rA" in fast

    full = _fast_eval_script(lines, c_patch)
    assert "pip install" in full
