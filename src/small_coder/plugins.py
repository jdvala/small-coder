"""Simple capability and workspace plugin loader."""

from __future__ import annotations

import inspect
import sys
import warnings
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib import import_module
from importlib.metadata import entry_points as load_metadata_entry_points
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability, LocalWorkspace
from pydantic_ai.messages import Authority
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage
from pydantic_ai.workspaces import (
    AuthorityWorkspace,
    ReadOnlyWorkspace,
    Workspace,
    WorkspaceBackend,
    WorkspaceRef,
)

from small_coder.settings import SandboxSettings


class PluginError(RuntimeError):
    """Raised when a capability or workspace plugin cannot be loaded or instantiated."""


def load_symbol(spec: str) -> Any:
    """Load an object from `'module.path:Class'` or `'path/to/file.py:Class'`."""
    module_path, sep, attr_path = spec.partition(":")
    if not sep or not module_path or not attr_path:
        raise PluginError(f"Invalid plugin import path {spec!r}; expected 'module.path:ClassName'.")
    try:
        if module_path.endswith(".py") or "/" in module_path:
            file_path = Path(module_path).resolve()
            file_spec = spec_from_file_location(file_path.stem, file_path)
            if file_spec is None or file_spec.loader is None:
                raise ImportError(f"Cannot load plugin file {file_path}")
            target: Any = module_from_spec(file_spec)
            sys.modules[file_spec.name] = target
            file_spec.loader.exec_module(target)
        else:
            cwd = str(Path.cwd())
            if cwd not in sys.path:
                sys.path.insert(0, cwd)
            target = import_module(module_path)
        for part in attr_path.split("."):
            target = getattr(target, part)
    except (ImportError, AttributeError, OSError) as exc:
        raise PluginError(f"Could not load plugin {spec!r}: {exc}") from exc
    return target


def load_entry_points(group: str) -> dict[str, Any]:
    """Discover installed plugins registered under `group`, skipping broken entries."""
    discovered: dict[str, Any] = {}
    for ep in load_metadata_entry_points(group=group):
        try:
            discovered[ep.name] = ep.load()
        except Exception as exc:
            warnings.warn(f"Skipping broken plugin entry point {ep.name!r}: {exc}", stacklevel=2)
    return discovered


def _instantiate(factory: Any, name: str, /, **kwargs: Any) -> Any:
    try:
        return factory(**kwargs)
    except (TypeError, ValueError) as exc:
        raise PluginError(f"Invalid configuration for {name!r}: {exc}") from exc


def _parse_plugin_spec(
    item: str | Mapping[str, Mapping[str, Any]],
) -> tuple[str, dict[str, Any]]:
    if isinstance(item, str):
        return item, {}
    if len(item) != 1:
        raise PluginError(f"Plugin mapping must have exactly one key, got {list(item)}.")
    name, kwargs = next(iter(item.items()))
    return name, dict(kwargs)


def _lookup_target(name: str, entry_points: Mapping[str, Any]) -> Any:
    if name in entry_points:
        return entry_points[name]
    if ":" in name:
        return load_symbol(name)
    raise PluginError(
        f"Unknown plugin {name!r}: register it as an entry point or use 'module:Class'."
    )


def resolve_capability(
    item: str | Mapping[str, Mapping[str, Any]],
    entry_points: Mapping[str, Any] | None = None,
) -> AbstractCapability[Any]:
    """Instantiate an `AbstractCapability` from an entry point name or `'module:Class'`."""
    name, kwargs = _parse_plugin_spec(item)
    target = _lookup_target(name, entry_points or {})

    if isinstance(target, AbstractCapability):
        if kwargs:
            raise PluginError(f"Plugin instance {name!r} does not accept constructor arguments.")
        return target

    if isinstance(target, type) and issubclass(target, AbstractCapability):
        return _instantiate(target, name, **kwargs)

    if callable(target) and not isinstance(target, type):
        instance = _instantiate(target, name, **kwargs)
        if isinstance(instance, AbstractCapability):
            return instance

    raise PluginError(
        f"Plugin {name!r} must resolve to an AbstractCapability subclass or instance."
    )


@dataclass
class CustomWorkspaceCapability(AbstractCapability[Any]):
    """Wrap a user-supplied `WorkspaceBackend` class or instance as a capability."""

    backend_factory: type[Any] | WorkspaceBackend
    kwargs: dict[str, Any] = field(default_factory=dict)
    read_only: bool = False
    workspace_authority: Authority = "operator"

    def get_workspace(
        self,
        ctx: RunContext[Any],
        *,
        ref: WorkspaceRef | None,
    ) -> WorkspaceBackend | Workspace | None:
        if isinstance(self.backend_factory, type):
            init_kwargs = dict(self.kwargs)
            if ref is not None:
                init_kwargs["ref"] = ref
            backend = self.backend_factory(**init_kwargs)
        else:
            backend = self.backend_factory

        if not isinstance(backend, WorkspaceBackend):
            raise PluginError(f"Workspace backend {backend!r} does not implement WorkspaceBackend.")

        if not self.read_only and self.workspace_authority == "operator":
            return backend

        ws = Workspace(backend)
        if self.workspace_authority in ("user", "none"):
            ws = AuthorityWorkspace(ws, authority=self.workspace_authority)
        if self.read_only:
            ws = ReadOnlyWorkspace(ws)
        return ws


def parse_memory_mb(value: str | None) -> int | None:
    """Convert memory strings like `'1G'` or `'512M'` into integer MiB."""
    if value is None:
        return None
    raw = value.strip().upper()
    if raw.isdigit():
        return int(raw)
    multipliers = {"K": 1 / 1024, "KB": 1 / 1024, "M": 1, "MB": 1, "G": 1024, "GB": 1024}
    for suffix, factor in sorted(multipliers.items(), key=lambda kv: -len(kv[0])):
        if raw.endswith(suffix):
            num = raw[: -len(suffix)].strip()
            if num.isdigit():
                return max(1, int(int(num) * factor))
    raise PluginError(f"Invalid memory specification {value!r}; expected e.g. '512M' or '1G'.")


def resolve_workspace(
    settings: SandboxSettings,
    entry_points: Mapping[str, Any] | None = None,
) -> AbstractCapability[Any]:
    """Build the workspace or sandbox capability selected by `SandboxSettings`."""
    backend = settings.backend

    if backend == "local":
        return LocalWorkspace(
            working_dir=settings.working_dir,
            read_only=settings.read_only,
            authority=settings.authority,
        )

    if backend == "apple-container":
        try:
            from pydantic_ai_apple_container import AppleContainer
        except ImportError as exc:
            raise PluginError(
                "AppleContainer requires 'pydantic-ai-apple-container' (macOS Apple Silicon)."
            ) from exc
        return _instantiate(
            AppleContainer,
            "apple-container",
            image=settings.image,
            working_dir=settings.container_working_dir,
            allow_internet_access=settings.allow_internet_access,
            cpus=settings.cpus,
            memory=settings.memory,
            read_only=settings.read_only,
            authority=settings.authority,
            **settings.extra,
        )

    if backend == "docker":
        from pydantic_ai_harness.docker_container import DockerContainer

        extra = dict(settings.extra)
        docker_args = list(extra.pop("docker_args", ()))
        if settings.mount_project:
            host_dir = Path(settings.working_dir).resolve()
            docker_args = ["--volume", f"{host_dir}:{settings.container_working_dir}", *docker_args]
        return _instantiate(
            DockerContainer,
            "docker",
            image=settings.image,
            working_dir=settings.container_working_dir,
            allow_internet_access=settings.allow_internet_access,
            docker_args=docker_args,
            authority=settings.authority,
            **extra,
        )

    if backend == "boxlite":
        try:
            from pydantic_ai_harness.boxlite_sandbox import BoxLiteSandbox
        except ImportError as exc:
            raise PluginError(
                "BoxLiteSandbox requires extra 'boxlite': run `uv add 'small-coder[boxlite]'`."
            ) from exc
        return _instantiate(
            BoxLiteSandbox,
            "boxlite",
            image=settings.image,
            working_dir=settings.container_working_dir,
            allow_internet_access=settings.allow_internet_access,
            allowed_hosts=settings.allowed_hosts or None,
            cpus=settings.cpus,
            memory_mb=parse_memory_mb(settings.memory),
            authority=settings.authority,
            **settings.extra,
        )

    if backend == "smol":
        try:
            from pydantic_ai_harness.smol_sandbox import SmolSandbox
        except ImportError as exc:
            raise PluginError(
                "SmolSandbox requires extra 'smol': run `uv add 'small-coder[smol]'`."
            ) from exc
        return _instantiate(
            SmolSandbox,
            "smol",
            image=settings.image,
            working_dir=settings.container_working_dir,
            allow_internet_access=settings.allow_internet_access,
            cpus=settings.cpus,
            memory_mb=parse_memory_mb(settings.memory),
            authority=settings.authority,
            **settings.extra,
        )

    target = _lookup_target(backend, entry_points or {})
    if isinstance(target, AbstractCapability):
        return target
    if isinstance(target, type) and issubclass(target, AbstractCapability):
        return _instantiate(target, backend, **settings.extra)
    if isinstance(target, WorkspaceBackend) or (
        isinstance(target, type) and hasattr(target, "working_dir") and hasattr(target, "ref")
    ):
        return CustomWorkspaceCapability(
            backend_factory=target,
            kwargs=dict(settings.extra),
            read_only=settings.read_only,
            workspace_authority=settings.authority,
        )
    raise PluginError(
        f"Workspace plugin {backend!r} must be an AbstractCapability or WorkspaceBackend."
    )


async def warm_workspace(capability: AbstractCapability[Any]) -> WorkspaceRef | None:
    """Initialize a workspace capability via `working_dir()` and return its `WorkspaceRef`."""
    ctx = RunContext(deps=None, model=TestModel(), usage=RunUsage())
    resolved = capability.get_workspace(ctx, ref=None)
    if resolved is None:
        return None
    ws = resolved if isinstance(resolved, Workspace) else Workspace(resolved)
    await ws.working_dir()
    return ws.ref


async def destroy_workspace_ref(
    capability: AbstractCapability[Any], ref: WorkspaceRef | None
) -> bool:
    """Destroy `ref` if `capability` exposes a `destroy(ref)` lifecycle method."""
    if ref is None:
        return False
    destroy = getattr(capability, "destroy", None)
    if not callable(destroy):
        return False
    outcome = destroy(ref)
    if inspect.isawaitable(outcome):
        await outcome
    return True
