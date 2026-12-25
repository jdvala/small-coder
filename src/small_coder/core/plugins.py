"""Simple capability and workspace plugin loader."""

from __future__ import annotations

import contextlib
import hashlib
import inspect
import io
import platform
import sys
import tarfile
import warnings
from collections.abc import Callable, Mapping, MutableSet, Sequence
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

from small_coder.core.settings import SandboxSettings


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
class ReadOnlyWorkspaceCapability(AbstractCapability[Any]):
    """Wrap any workspace capability so its resolved workspace is read-only."""

    inner: AbstractCapability[Any]

    def get_workspace(
        self,
        ctx: RunContext[Any],
        *,
        ref: WorkspaceRef | None,
    ) -> WorkspaceBackend | Workspace | None:
        resolved = self.inner.get_workspace(ctx, ref=ref)
        if resolved is None:
            return None
        ws = resolved if isinstance(resolved, Workspace) else Workspace(resolved)
        return ReadOnlyWorkspace(ws)

    async def destroy(self, ref: WorkspaceRef) -> None:
        await destroy_workspace_ref(self.inner, ref)


@dataclass
class SyncProjectCapability(AbstractCapability[Any]):
    """Copy project files into an unmounted sandbox once per workspace ref."""

    host_dir: Path
    allow_internet_access: bool = False
    on_status: Callable[[str], None] | None = None
    synced_refs: MutableSet[str] = field(default_factory=set, repr=False)
    base_hashes: dict[str, dict[str, str]] = field(default_factory=dict, repr=False)

    def _emit(self, message: str) -> None:
        if self.on_status is not None:
            self.on_status(message)

    async def before_run(self, ctx: RunContext[Any]) -> None:
        ws = ctx.workspace
        if ws is None or ws.read_only:
            return
        initial_ref = ws.ref
        if (
            initial_ref is not None
            and f"{initial_ref.provider}:{initial_ref.id}" in self.synced_refs
        ):
            return
        self._emit("Starting sandbox...")
        await ws.working_dir()
        ref = ws.ref
        key = f"{ref.provider}:{ref.id}" if ref is not None else "default"
        if key in self.synced_refs:
            return
        skip_venv = platform.system() == "Darwin"
        self._emit("Syncing project files to sandbox...")
        count = await sync_workspace_files(ws, self.host_dir, skip_venv=skip_venv)
        self._record_base_hashes(key)
        self._emit(f"Synced {count} files to sandbox.")
        if (
            skip_venv
            and self.allow_internet_access
            and (self.host_dir / "pyproject.toml").is_file()
        ):
            self._emit("Installing dependencies in sandbox (uv sync)...")
            summary = f"Sandbox ready ({count} files synced; uv sync failed)."
            with contextlib.suppress(Exception):
                res = await ws.run(
                    "if command -v uv >/dev/null 2>&1; then uv sync; else exit 127; fi",
                    shell=True,
                )
                if res.exit_code == 0:
                    summary = f"Sandbox ready ({count} files synced, dependencies installed)."
                elif res.exit_code == 127:
                    summary = (
                        f"Sandbox ready ({count} files synced; uv not found, skipped uv sync)."
                    )
                else:
                    summary = (
                        f"Sandbox ready ({count} files synced; uv sync exited {res.exit_code})."
                    )
            self._emit(summary)
        else:
            self._emit(f"Sandbox ready ({count} files synced).")
        self.synced_refs.add(key)

    def _record_base_hashes(self, key: str) -> None:
        """Record SHA-256 hashes of the host files synced into the container."""
        root = self.host_dir.resolve()
        hashes: dict[str, str] = {}
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if any(part in _SYNC_BACK_SKIP_PARTS for part in rel.parts):
                continue
            hashes[rel.as_posix()] = _sha256_bytes(path.read_bytes())
        self.base_hashes[key] = hashes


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
            import importlib

            module = importlib.import_module("pydantic_ai_apple_container")
            AppleContainer = module.AppleContainer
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
        if settings.container_user and "--user" not in docker_args and "-u" not in docker_args:
            docker_args = ["--user", settings.container_user, *docker_args]
        if settings.mount_project:
            host_dir = Path(settings.working_dir).resolve()
            mode = ":ro" if settings.read_only else ""
            docker_args = [
                "--volume",
                f"{host_dir}:{settings.container_working_dir}{mode}",
                *docker_args,
            ]
        cap = _instantiate(
            DockerContainer,
            "docker",
            image=settings.image,
            working_dir=settings.container_working_dir,
            allow_internet_access=settings.allow_internet_access,
            docker_args=docker_args,
            authority=settings.authority,
            **extra,
        )
        return ReadOnlyWorkspaceCapability(cap) if settings.read_only else cap

    if backend == "boxlite":
        try:
            from pydantic_ai_harness.boxlite_sandbox import BoxLiteSandbox
        except ImportError as exc:
            raise PluginError(
                "BoxLiteSandbox requires extra 'boxlite': run `uv add 'small-coder[boxlite]'`."
            ) from exc
        extra = dict(settings.extra)
        box_options = dict(extra.pop("box_options", {}) or {})
        if settings.mount_project:
            host_dir = Path(settings.working_dir).resolve()
            volumes = list(box_options.get("volumes", ()))
            volumes.append(
                (
                    str(host_dir),
                    settings.container_working_dir,
                    "ro" if settings.read_only else "rw",
                )
            )
            box_options["volumes"] = volumes
        cap = _instantiate(
            BoxLiteSandbox,
            "boxlite",
            image=settings.image,
            working_dir=settings.container_working_dir,
            allow_internet_access=settings.allow_internet_access,
            allowed_hosts=settings.allowed_hosts or None,
            cpus=settings.cpus,
            memory_mb=parse_memory_mb(settings.memory),
            box_options=box_options or None,
            authority=settings.authority,
            **extra,
        )
        return ReadOnlyWorkspaceCapability(cap) if settings.read_only else cap

    if backend == "smol":
        try:
            from pydantic_ai_harness.smol_sandbox import SmolSandbox
        except ImportError as exc:
            raise PluginError(
                "SmolSandbox requires extra 'smol': run `uv add 'small-coder[smol]'`."
            ) from exc
        cap = _instantiate(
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
        return ReadOnlyWorkspaceCapability(cap) if settings.read_only else cap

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


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_sync_tar(host_dir: Path, *, skip_venv: bool) -> tuple[bytes, int]:
    root = host_dir.resolve()
    buf = io.BytesIO()
    count = 0
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if skip_venv and any(part in _SYNC_BACK_SKIP_PARTS for part in rel.parts):
                continue
            tar.add(path, arcname=rel.as_posix(), recursive=False)
            count += 1
    return buf.getvalue(), count


async def sync_workspace_files(
    workspace: Workspace,
    host_dir: Path,
    *,
    skip_venv: bool = False,
) -> int:
    """Copy project files from `host_dir` into an unmounted sandbox `workspace`."""
    root = host_dir.resolve()
    archive_name = ".small_coder_sync.tar.gz"
    try:
        archive_bytes, count = _build_sync_tar(root, skip_venv=skip_venv)
        await workspace.write_bytes(archive_name, archive_bytes)
        result = await workspace.run(
            f"tar -xzf {archive_name} && rm -f {archive_name}",
            shell=True,
        )
        if result.exit_code == 0:
            return count
    except Exception:
        pass

    copied = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if skip_venv and any(part in _SYNC_BACK_SKIP_PARTS for part in rel.parts):
            continue
        await workspace.write_bytes(rel.as_posix(), path.read_bytes())
        copied += 1
    return copied


_SYNC_BACK_EXCLUDES = (
    ".venv",
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".small_coder_sync.tar.gz",
    ".small_coder_sync_back.tar.gz",
)
_SYNC_BACK_SKIP_PARTS = frozenset(
    {".venv", ".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "node_modules"}
)


def needs_project_sync(settings: SandboxSettings) -> bool:
    """Return True when the sandbox copies host files in instead of bind-mounting."""
    return (
        settings.backend in ("apple-container", "smol")
        and settings.mount_project
        and not settings.read_only
    )


def _host_file_conflicts(
    target: Path, container_data: bytes, base: Mapping[str, str], rel: str
) -> bool:
    """Return True when the host file changed since it was synced into the sandbox."""
    if not target.is_file() or rel not in base:
        return False
    current = _sha256_bytes(target.read_bytes())
    if current == _sha256_bytes(container_data):
        return False
    return current != base[rel]


def _extract_changed_tar_files(
    archive_bytes: bytes, root: Path, base_hashes: Mapping[str, str] | None = None
) -> tuple[list[str], list[str]]:
    changed: list[str] = []
    conflicts: list[str] = []
    base = base_hashes or {}
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            rel = Path(member.name)
            if rel.is_absolute() or any(part in _SYNC_BACK_SKIP_PARTS for part in rel.parts):
                continue
            if rel.name.startswith(".small_coder_sync"):
                continue
            target = (root / rel).resolve()
            if not target.is_relative_to(root):
                continue
            extracted = tar.extractfile(member)
            if extracted is None:
                continue
            data = extracted.read()
            if target.is_file() and target.read_bytes() == data:
                continue
            if _host_file_conflicts(target, data, base, rel.as_posix()):
                conflicts.append(rel.as_posix())
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            changed.append(rel.as_posix())
    return changed, conflicts


def format_sync_back_summary(files: Sequence[str], *, show_files: bool = True) -> str:
    """Format a user-facing summary of files synced back from a sandbox."""
    if not files:
        return "No changed files in sandbox."
    header = f"Synced {len(files)} changed file(s) from sandbox."
    if not show_files:
        return header
    listing = "\n".join(f"  - {path}" for path in files)
    return f"{header}\n{listing}"


async def sync_back_workspace_files(
    workspace: Workspace,
    host_dir: Path,
    *,
    base_hashes: Mapping[str, str] | None = None,
) -> list[str]:
    """Copy modified or new files from a sandbox `workspace` back into `host_dir`."""
    root = host_dir.resolve()
    archive_name = ".small_coder_sync_back.tar.gz"
    tmp_archive = f"/tmp/{archive_name}"
    excludes = " ".join(f"--exclude='{pat}'" for pat in _SYNC_BACK_EXCLUDES)
    result = await workspace.run(
        f"tar {excludes} -czf {tmp_archive} . && mv {tmp_archive} {archive_name}",
        shell=True,
    )
    if result.exit_code != 0:
        raise PluginError(
            f"Failed to archive sandbox files (exit {result.exit_code}): {result.stderr.strip()}"
        )
    try:
        archive_bytes = await workspace.read_bytes(archive_name)
    finally:
        with contextlib.suppress(Exception):
            await workspace.run(f"rm -f {archive_name}", shell=True)
    changed, conflicts = _extract_changed_tar_files(archive_bytes, root, base_hashes)
    for rel in conflicts:
        warnings.warn(
            f"Skipped syncing back {rel}: host file was modified since it was synced "
            "into the sandbox.",
            stacklevel=2,
        )
    return changed


async def sync_back_workspace_ref(
    capability: AbstractCapability[Any],
    ref: WorkspaceRef | None,
    host_dir: Path,
) -> list[str]:
    """Resolve `ref` on `capability` and copy changed files back to `host_dir`."""
    if ref is None:
        return []
    ctx = RunContext(deps=None, model=TestModel(), usage=RunUsage())
    resolved = capability.get_workspace(ctx, ref=ref)
    if resolved is None:
        return []
    ws = resolved if isinstance(resolved, Workspace) else Workspace(resolved)
    if ws.read_only:
        return []
    await ws.working_dir()
    base_hashes = getattr(capability, "base_hashes", {})
    key = f"{ref.provider}:{ref.id}"
    return await sync_back_workspace_files(ws, host_dir, base_hashes=base_hashes.get(key, {}))


async def warm_workspace(
    capability: AbstractCapability[Any],
    *,
    host_dir: Path | None = None,
    sync_project: bool = False,
) -> WorkspaceRef | None:
    """Initialize a workspace capability via `working_dir()` and return its `WorkspaceRef`."""
    ctx = RunContext(deps=None, model=TestModel(), usage=RunUsage())
    resolved = capability.get_workspace(ctx, ref=None)
    if resolved is None:
        return None
    ws = resolved if isinstance(resolved, Workspace) else Workspace(resolved)
    await ws.working_dir()
    if sync_project and host_dir is not None and not ws.read_only:
        await sync_workspace_files(ws, host_dir)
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
