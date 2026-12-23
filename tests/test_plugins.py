"""Tests for model building and plugin/workspace resolution."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import SecretStr
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability, LocalWorkspace
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.providers.ollama import OllamaProvider
from pydantic_ai.usage import RunUsage
from pydantic_ai.workspaces import ReadOnlyWorkspace, Workspace, WorkspaceRef
from pydantic_ai_harness.docker_container import DockerContainer

from small_coder.core.agent import build_workspace_ref_destroyer
from small_coder.core.model import DEFAULT_OLLAMA_BASE_URL, build_model, build_model_settings
from small_coder.core.plugins import (
    CustomWorkspaceCapability,
    PluginError,
    ReadOnlyWorkspaceCapability,
    SyncProjectCapability,
    destroy_workspace_ref,
    load_entry_points,
    parse_memory_mb,
    resolve_capability,
    resolve_workspace,
    sync_back_workspace_files,
    sync_workspace_files,
    warm_workspace,
)
from small_coder.core.settings import AgentSettings, SandboxSettings


@dataclass
class DummyCapability(AbstractCapability[Any]):
    """Sample custom capability plugin."""

    tag: str = "default"


class DummyWorkspaceBackend:
    """Minimal WorkspaceBackend-shaped stub for plugin testing."""

    ref = None

    def __init__(self, root: str = "/tmp") -> None:
        self.root = root

    async def working_dir(self) -> str:
        return self.root


def test_build_model_ollama_defaults_and_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    settings = AgentSettings(
        model="ollama:qwen4",
        context_window=65_536,
        supports_thinking=True,
    )
    model = build_model(settings)
    assert isinstance(model, OpenAIChatModel)
    assert model.model_name == "qwen4"
    assert isinstance(model._provider, OllamaProvider)
    assert model._provider.base_url.rstrip("/") == DEFAULT_OLLAMA_BASE_URL
    assert model.profile.get("context_window") == 65_536
    assert model.profile.get("supports_thinking") is True
    assert model.profile.get("openai_chat_thinking_false_body") == {"think": False}


def test_build_model_custom_openai_compatible_base_url() -> None:
    settings = AgentSettings(
        model="vllm:Qwen/Qwen4-30B",
        base_url="http://localhost:8000/v1",
        api_key=SecretStr("secret"),
        context_window=32_768,
    )
    model = build_model(settings)
    assert isinstance(model, OpenAIChatModel)
    assert model.model_name == "Qwen/Qwen4-30B"
    assert model.profile.get("context_window") == 32_768


def test_build_model_passthrough_cloud_string() -> None:
    settings = AgentSettings(model="openrouter:qwen/qwen3-30b")
    assert build_model(settings) == "openrouter:qwen/qwen3-30b"


def test_build_model_settings_respects_adaptive_reasoning() -> None:
    adaptive = build_model_settings(AgentSettings(adaptive_reasoning=True, thinking="high"))
    assert "thinking" not in adaptive

    fixed = build_model_settings(AgentSettings(adaptive_reasoning=False, thinking="minimal"))
    assert fixed["thinking"] == "minimal"


def test_resolve_capability_from_import_path_and_kwargs() -> None:
    cap = resolve_capability({f"{__name__}:DummyCapability": {"tag": "v1"}})
    assert isinstance(cap, DummyCapability)
    assert cap.tag == "v1"


def test_resolve_capability_from_entry_point() -> None:
    cap = resolve_capability("dummy", entry_points={"dummy": DummyCapability})
    assert isinstance(cap, DummyCapability)


def test_resolve_capability_invalid_raises() -> None:
    with pytest.raises(PluginError):
        resolve_capability("nonexistent_plugin")


def test_resolve_workspace_builtin_backends(tmp_path: Path) -> None:
    local = resolve_workspace(SandboxSettings(backend="local", working_dir=tmp_path))
    assert isinstance(local, LocalWorkspace)

    docker = resolve_workspace(
        SandboxSettings(backend="docker", working_dir=tmp_path, mount_project=True)
    )
    assert isinstance(docker, DockerContainer)
    assert "--volume" in docker.docker_args
    assert "--user" in docker.docker_args and "1001" in docker.docker_args

    docker_ro = resolve_workspace(
        SandboxSettings(backend="docker", working_dir=tmp_path, mount_project=True, read_only=True)
    )
    assert isinstance(docker_ro, ReadOnlyWorkspaceCapability)
    assert isinstance(docker_ro.inner, DockerContainer)
    assert any(arg.endswith(":ro") for arg in docker_ro.inner.docker_args)


def test_resolve_workspace_apple_container() -> None:
    apple_container = pytest.importorskip("pydantic_ai_apple_container")
    apple = resolve_workspace(
        SandboxSettings(
            backend="apple-container",
            image="ubuntu:24.04",
            cpus=2,
            memory="1G",
        )
    )
    assert isinstance(apple, apple_container.AppleContainer)
    assert apple.image == "ubuntu:24.04"
    assert apple.allow_internet_access is False


def test_resolve_workspace_custom_backend() -> None:
    cap = resolve_workspace(
        SandboxSettings(
            backend=f"{__name__}:DummyWorkspaceBackend",
            extra={"root": "/custom"},
        )
    )
    assert isinstance(cap, CustomWorkspaceCapability)


def test_parse_memory_mb() -> None:
    assert parse_memory_mb("1G") == 1024
    assert parse_memory_mb("512M") == 512
    assert parse_memory_mb(None) is None
    with pytest.raises(PluginError):
        parse_memory_mb("bad")


def test_example_plugins_resolve_cleanly(tmp_path: Path) -> None:
    cap = resolve_capability("examples.custom_plugin:AuditToolPlugin")
    cap_from_file = resolve_capability("examples/custom_plugin.py:AuditToolPlugin")
    assert cap is not None
    assert type(cap).__name__ == type(cap_from_file).__name__
    ws = resolve_workspace(
        SandboxSettings(
            backend="examples.custom_plugin:TempEchoWorkspaceBackend",
            extra={"root": str(tmp_path)},
        )
    )
    assert isinstance(ws, CustomWorkspaceCapability)


def test_invalid_workspace_extra_raises_plugin_error() -> None:
    with pytest.raises(PluginError, match="Invalid configuration for 'docker'"):
        resolve_workspace(
            SandboxSettings(
                backend="docker",
                extra={"nonexistent_option": 123},
            )
        )


def test_missing_sandbox_extras_raise_clear_plugin_error() -> None:
    with pytest.raises(PluginError, match="boxlite"):
        resolve_workspace(SandboxSettings(backend="boxlite"))
    with pytest.raises(PluginError, match="smol"):
        resolve_workspace(SandboxSettings(backend="smol"))


def test_load_entry_points_skips_broken_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenEntryPoint:
        name = "broken"

        def load(self) -> Any:
            raise RuntimeError("boom")

    class GoodEntryPoint:
        name = "good"

        def load(self) -> Any:
            return DummyCapability

    monkeypatch.setattr(
        "small_coder.core.plugins.load_metadata_entry_points",
        lambda *, group: [BrokenEntryPoint(), GoodEntryPoint()],
    )
    with pytest.warns(UserWarning, match="Skipping broken plugin entry point 'broken'"):
        loaded = load_entry_points("small_coder.core.plugins")
    assert loaded == {"good": DummyCapability}


@pytest.mark.anyio
async def test_warm_and_destroy_workspace_lifecycle(tmp_path: Path) -> None:
    local_cap = resolve_workspace(SandboxSettings(backend="local", working_dir=tmp_path))
    ref = await warm_workspace(local_cap)
    assert ref is not None
    assert ref.provider == "local"
    # LocalWorkspace does not implement destroy()
    assert await destroy_workspace_ref(local_cap, ref) is False

    destroyed: list[WorkspaceRef] = []

    @dataclass
    class DestroyableSandbox(AbstractCapability[Any]):
        async def destroy(self, target_ref: WorkspaceRef) -> None:
            destroyed.append(target_ref)

    fake_ref = WorkspaceRef(provider="fake", id="abc123")
    cap = DestroyableSandbox()
    assert await destroy_workspace_ref(cap, None) is False
    assert await destroy_workspace_ref(cap, fake_ref) is True
    assert destroyed == [fake_ref]

    destroyer = build_workspace_ref_destroyer(
        SandboxSettings(backend="local", working_dir=tmp_path)
    )
    assert await destroyer(ref) is False


@pytest.mark.anyio
async def test_sync_workspace_files_copies_all_files(tmp_path: Path) -> None:
    src = tmp_path / "src_repo"
    dst = tmp_path / "dst_repo"
    src.mkdir()
    dst.mkdir()
    (src / "app.py").write_text("print('ok')\n", encoding="utf-8")
    (src / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (src / ".venv").mkdir()
    (src / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    (src / ".git").mkdir()
    (src / ".git" / "config").write_text("git\n", encoding="utf-8")

    dst_cap = resolve_workspace(SandboxSettings(backend="local", working_dir=dst))
    ctx = RunContext(deps=None, model=TestModel(), usage=RunUsage())
    resolved = dst_cap.get_workspace(ctx, ref=None)
    assert resolved is not None
    ws = resolved if isinstance(resolved, Workspace) else Workspace(resolved)

    copied = await sync_workspace_files(ws, src)
    assert copied == 4
    assert (dst / "app.py").read_text(encoding="utf-8") == "print('ok')\n"
    assert (dst / ".env").read_text(encoding="utf-8") == "SECRET=1\n"
    assert (dst / ".venv" / "pyvenv.cfg").read_text(encoding="utf-8") == "home = /usr/bin\n"
    assert (dst / ".git" / "config").read_text(encoding="utf-8") == "git\n"
    assert isinstance(ReadOnlyWorkspace(ws), ReadOnlyWorkspace)


@pytest.mark.anyio
async def test_sync_workspace_files_skips_cache_dirs_when_skip_venv(tmp_path: Path) -> None:
    src = tmp_path / "src_repo"
    dst = tmp_path / "dst_repo"
    src.mkdir()
    dst.mkdir()
    (src / "app.py").write_text("print('ok')\n", encoding="utf-8")
    (src / ".git").mkdir()
    (src / ".git" / "config").write_text("git\n", encoding="utf-8")
    (src / "__pycache__").mkdir()
    (src / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"\x00\x01")
    (src / "node_modules").mkdir()
    (src / "node_modules" / "pkg.js").write_text("module.exports = {}\n", encoding="utf-8")

    dst_cap = resolve_workspace(SandboxSettings(backend="local", working_dir=dst))
    ctx = RunContext(deps=None, model=TestModel(), usage=RunUsage())
    resolved = dst_cap.get_workspace(ctx, ref=None)
    assert resolved is not None
    ws = resolved if isinstance(resolved, Workspace) else Workspace(resolved)

    copied = await sync_workspace_files(ws, src, skip_venv=True)
    assert copied == 1
    assert (dst / "app.py").read_text(encoding="utf-8") == "print('ok')\n"
    assert not (dst / ".git").exists()
    assert not (dst / "__pycache__").exists()
    assert not (dst / "node_modules").exists()


@pytest.mark.anyio
async def test_sync_back_workspace_files_skips_host_modified_conflicts(tmp_path: Path) -> None:
    import io
    import tarfile

    host = tmp_path / "host"
    host.mkdir()
    (host / "app.py").write_text("host-edit\n")
    (host / "clean.py").write_text("old\n")

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        entries = {"app.py": b"container\n", "clean.py": b"new\n"}
        for name, data in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    archive_bytes = buf.getvalue()

    class FakeWorkspace:
        read_only = False

        async def run(self, command: str, **kwargs: Any) -> Any:
            _ = kwargs
            return type("Res", (), {"exit_code": 0, "stderr": ""})()

        async def read_bytes(self, path: str) -> bytes:
            _ = path
            return archive_bytes

    # base_hashes records the host state at sync-in time: "app.py" was "old\n" then.
    import hashlib

    base_hashes = {"app.py": hashlib.sha256(b"old\n").hexdigest()}
    with pytest.warns(UserWarning, match="host file was modified"):
        changed = await sync_back_workspace_files(
            cast(Any, FakeWorkspace()), host, base_hashes=base_hashes
        )
    assert changed == ["clean.py"]
    assert (host / "app.py").read_text() == "host-edit\n"
    assert (host / "clean.py").read_text() == "new\n"


@pytest.mark.anyio
async def test_sync_project_capability_skips_venv_on_darwin_and_runs_uv_sync_when_online(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    src = tmp_path / "src_repo"
    src.mkdir()
    (src / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (src / ".venv").mkdir()
    (src / ".venv" / "pyvenv.cfg").write_text("mac\n", encoding="utf-8")

    monkeypatch.setattr("small_coder.core.plugins.platform.system", lambda: "Darwin")

    written: list[str] = []
    commands: list[str] = []

    class FakeWorkspace:
        read_only = False
        ref = WorkspaceRef(provider="apple-container", id="c1")

        async def working_dir(self) -> str:
            return "/workspace"

        async def write_bytes(self, path: str, data: bytes) -> None:
            _ = data
            written.append(path)

        async def run(self, command: str, **kwargs: Any) -> Any:
            _ = kwargs
            commands.append(command)
            return type("Res", (), {"exit_code": 0})()

    ctx_online = RunContext(deps=None, model=TestModel(), usage=RunUsage())
    ctx_online = ctx_online  # type: ignore[assignment]
    object.__setattr__(ctx_online, "workspace", FakeWorkspace())

    statuses: list[str] = []
    online_cap = SyncProjectCapability(
        host_dir=src, allow_internet_access=True, on_status=statuses.append
    )
    await online_cap.before_run(ctx_online)
    assert written == [".small_coder_sync.tar.gz"]
    assert any("tar -xzf .small_coder_sync.tar.gz" in cmd for cmd in commands)
    assert any("uv sync" in cmd for cmd in commands)
    assert any("Starting sandbox..." in s for s in statuses)
    assert any("Synced 1 files" in s for s in statuses)
    assert any("Sandbox ready (1 files synced, dependencies installed)." in s for s in statuses)

    commands.clear()
    written.clear()
    offline_cap = SyncProjectCapability(host_dir=src, allow_internet_access=False)
    await offline_cap.before_run(ctx_online)
    assert written == [".small_coder_sync.tar.gz"]
    assert not any("uv sync" in cmd for cmd in commands)


@pytest.mark.anyio
async def test_sync_back_workspace_files_copies_changed_and_skips_excluded(
    tmp_path: Path,
) -> None:
    import io
    import tarfile

    host = tmp_path / "host"
    host.mkdir()
    (host / "unchanged.py").write_text("same\n")
    (host / "app.py").write_text("old\n")
    (host / ".venv").mkdir()
    (host / ".venv" / "keep.txt").write_text("host-venv\n")

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        entries = {
            "unchanged.py": b"same\n",
            "app.py": b"new\n",
            "sub/added.py": b"added\n",
            ".venv/keep.txt": b"container-venv\n",
            ".git/HEAD": b"ref: bad\n",
            ".small_coder_sync.tar.gz": b"temp",
        }
        for name, data in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    archive_bytes = buf.getvalue()

    commands: list[str] = []

    class FakeWorkspace:
        read_only = False

        async def run(self, command: str, **kwargs: Any) -> Any:
            commands.append(command)
            return type("Res", (), {"exit_code": 0, "stderr": ""})()

        async def read_bytes(self, path: str) -> bytes:
            assert path == ".small_coder_sync_back.tar.gz"
            return archive_bytes

    changed = await sync_back_workspace_files(cast(Any, FakeWorkspace()), host)
    assert changed == ["app.py", "sub/added.py"]
    assert (host / "app.py").read_text() == "new\n"
    assert (host / "sub" / "added.py").read_text() == "added\n"
    assert (host / "unchanged.py").read_text() == "same\n"
    assert (host / ".venv" / "keep.txt").read_text() == "host-venv\n"
    assert not (host / ".git").exists()
    assert not (host / ".small_coder_sync.tar.gz").exists()
    assert any("rm -f .small_coder_sync_back.tar.gz" in c for c in commands)


@pytest.mark.anyio
async def test_sync_project_capability_shares_synced_refs_across_rebuilds(
    tmp_path: Path,
) -> None:
    src = tmp_path / "repo"
    src.mkdir()
    (src / "main.py").write_text("print('hi')\n")

    shared_synced: set[str] = set()
    statuses: list[str] = []
    writes: list[str] = []

    class FakeWorkspace:
        read_only = False
        ref = WorkspaceRef(provider="apple-container", id="c-shared")

        async def working_dir(self) -> str:
            return "/workspace"

        async def write_bytes(self, path: str, data: bytes) -> None:
            writes.append(path)

        async def run(self, command: str, **kwargs: Any) -> Any:
            return type("Res", (), {"exit_code": 0})()

    ctx = RunContext(deps=None, model=TestModel(), usage=RunUsage())
    ctx = RunContext(
        deps=ctx.deps,
        model=ctx.model,
        usage=ctx.usage,
        workspace=cast(Any, FakeWorkspace()),
    )

    cap1 = SyncProjectCapability(
        host_dir=src,
        on_status=statuses.append,
        synced_refs=shared_synced,
    )
    await cap1.before_run(ctx)
    assert len(writes) == 1
    assert "apple-container:c-shared" in shared_synced

    # Simulate rebuilding the agent (e.g. /permissions switch) with the same shared set.
    writes.clear()
    statuses.clear()
    cap2 = SyncProjectCapability(
        host_dir=src,
        on_status=statuses.append,
        synced_refs=shared_synced,
    )
    await cap2.before_run(ctx)
    assert writes == []
    assert statuses == []


def test_sandbox_containerfile_and_build_command(monkeypatch: pytest.MonkeyPatch) -> None:
    from small_coder.sandbox import CONTAINERFILE_PATH, build_sandbox_image_cmd

    assert CONTAINERFILE_PATH.is_file()
    containerfile_text = CONTAINERFILE_PATH.read_text()
    assert "ghcr.io/astral-sh/uv:python3.12-bookworm-slim" in containerfile_text
    assert "ripgrep" in containerfile_text
    assert "useradd -m -u 1001" in containerfile_text

    monkeypatch.setattr(
        "small_coder.sandbox.shutil.which",
        lambda name: f"/usr/bin/{name}" if name in ("container", "docker") else None,
    )
    cmd_apple = build_sandbox_image_cmd("apple-container", image="custom:1")
    assert cmd_apple[:4] == ["container", "build", "--tag", "custom:1"]

    cmd_docker = build_sandbox_image_cmd("docker")
    assert cmd_docker[:4] == ["docker", "build", "--tag", "small-coder-sandbox:latest"]


def test_sandbox_error_formatting_includes_build_hint() -> None:
    """format_sandbox_error appends the build hint when the default image is missing."""
    from small_coder.sandbox import format_sandbox_error, is_missing_image_error

    msg = "Error: image not found: small-coder-sandbox:latest"
    result = format_sandbox_error(msg, backend="docker", image="small-coder-sandbox:latest")
    assert "Run 'small-coder --build-sandbox'" in result
    assert "make sandbox-image" in result

    # Non-default image does not get the hint
    result2 = format_sandbox_error(msg, backend="docker", image="custom:1")
    assert result2 == msg

    # Non-container backend does not get the hint
    result3 = format_sandbox_error(msg, backend="local", image="small-coder-sandbox:latest")
    assert result3 == msg

    # is_missing_image_error detects various missing-image messages
    assert is_missing_image_error("unable to find image") is True
    assert is_missing_image_error("no such image") is True
    assert is_missing_image_error("manifest unknown") is True
    assert is_missing_image_error("connection refused") is False
