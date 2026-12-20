"""Tests for model building and plugin/workspace resolution."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from pydantic_ai.capabilities import AbstractCapability, LocalWorkspace
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.ollama import OllamaProvider
from pydantic_ai.workspaces import WorkspaceRef
from pydantic_ai_harness.docker_container import DockerContainer

from small_coder.agent import build_workspace_ref_destroyer
from small_coder.model import DEFAULT_OLLAMA_BASE_URL, build_model, build_model_settings
from small_coder.plugins import (
    CustomWorkspaceCapability,
    PluginError,
    destroy_workspace_ref,
    load_entry_points,
    parse_memory_mb,
    resolve_capability,
    resolve_workspace,
    warm_workspace,
)
from small_coder.settings import AgentSettings, SandboxSettings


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
        "small_coder.plugins.load_metadata_entry_points",
        lambda *, group: [BrokenEntryPoint(), GoodEntryPoint()],
    )
    with pytest.warns(UserWarning, match="Skipping broken plugin entry point 'broken'"):
        loaded = load_entry_points("small_coder.plugins")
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
