"""Harbor / Terminal-Bench agent adapter for `small-coder`."""

from __future__ import annotations

import asyncio
import os
import posixpath
import shlex
import time
from collections.abc import AsyncIterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from pydantic_ai import Agent, RunContext, UsageLimits
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    AgentStreamEvent,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
)
from pydantic_ai.models import Model
from pydantic_ai.workspaces import (
    CommandResult,
    WorkspaceBackend,
    WorkspaceCommand,
    WorkspaceRef,
)

from small_coder.core.agent import (
    SMALL_MODEL_INSTRUCTIONS,
    build_capabilities,
    default_agent_retries,
)
from small_coder.core.model import build_model, build_model_settings
from small_coder.core.settings import AppSettings, load_settings

if TYPE_CHECKING:
    _HarborBaseAgent = object
else:
    try:
        from harbor.agents.base import BaseAgent as _HarborBaseAgent
    except ImportError:
        _HarborBaseAgent = object


class HarborEnvironment(Protocol):
    """Minimal subset of Harbor's `BaseEnvironment` used by the adapter."""

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
    ) -> Any: ...


class HarborWorkspaceBackend:
    """`WorkspaceBackend` adapter backed by a Harbor `BaseEnvironment`."""

    def __init__(self, environment: HarborEnvironment, *, working_dir: str = "/app") -> None:
        self._env = environment
        self._working_dir = posixpath.normpath(working_dir)

    @property
    def ref(self) -> WorkspaceRef | None:
        return None

    async def working_dir(self) -> str:
        return self._working_dir

    async def run(
        self,
        command: WorkspaceCommand,
        *,
        shell: bool = False,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> CommandResult:
        return await self.run_in_directory(
            command,
            cwd=self._working_dir,
            shell=shell,
            env=env,
            timeout=timeout,
        )

    async def run_in_directory(
        self,
        command: WorkspaceCommand,
        *,
        cwd: str,
        shell: bool = False,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> CommandResult:
        if isinstance(command, str):
            cmd_str = command if shell else shlex.quote(command)
        else:
            cmd_str = " ".join(shlex.quote(part) for part in command)
        timeout_sec = max(1, int(timeout)) if timeout is not None else None
        env_dict = dict(env) if env is not None else None
        res = await self._env.exec(
            command=cmd_str,
            cwd=cwd,
            env=env_dict,
            timeout_sec=timeout_sec,
        )
        return CommandResult(
            exit_code=int(getattr(res, "return_code", 0) or 0),
            stdout=str(getattr(res, "stdout", "") or ""),
            stderr=str(getattr(res, "stderr", "") or ""),
        )


@dataclass
class HarborWorkspaceCapability(AbstractCapability[Any]):
    """Provide a `HarborWorkspaceBackend` as the agent's active workspace."""

    environment: HarborEnvironment
    working_dir: str = "/app"

    def get_workspace(
        self, ctx: RunContext[Any], *, ref: WorkspaceRef | None
    ) -> WorkspaceBackend | None:
        del ctx, ref
        return HarborWorkspaceBackend(self.environment, working_dir=self.working_dir)


def _strip_workspace_capability(
    caps: list[AbstractCapability[Any]],
) -> list[AbstractCapability[Any]]:
    return [cap for cap in caps if not cap._supplies_workspace]


def _make_log_handler(logs_dir: Path | None) -> Any:
    """Create a streaming event handler that writes live tool activity to `small_coder.log`."""
    if logs_dir is None:
        return None
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "small_coder.log"
    started = time.monotonic()

    async def _on_events(ctx: RunContext[Any], events: AsyncIterable[AgentStreamEvent]) -> None:
        del ctx
        with log_path.open("a", encoding="utf-8") as fh:
            async for event in events:
                elapsed = time.monotonic() - started
                if isinstance(event, FunctionToolCallEvent):
                    args_preview = str(event.part.args)[:160]
                    fh.write(f"[{elapsed:6.1f}s] CALL {event.part.tool_name} {args_preview}\n")
                    fh.flush()
                elif isinstance(event, FunctionToolResultEvent):
                    content_preview = str(getattr(event.part, "content", ""))[:160]
                    fh.write(f"[{elapsed:6.1f}s] DONE {event.part.tool_name}: {content_preview}\n")
                    fh.flush()

    return _on_events


class SmallCoderHarborAgent(_HarborBaseAgent):
    """Harbor `BaseAgent` adapter that runs `small-coder` against a task container."""

    def __init__(
        self,
        logs_dir: Path | None = None,
        model_name: str | None = None,
        config_path: str | Path | None = None,
        timeout_s: float | None = None,
        model: Model | str | None = None,
        **kwargs: Any,
    ) -> None:
        if _HarborBaseAgent is not object:
            super().__init__(logs_dir=logs_dir, model_name=model_name, **kwargs)
        self.logs_dir = logs_dir
        self.model_name = model_name
        self.config_path = config_path or os.environ.get("SMALL_CODER_CONFIG")
        self.timeout_s = timeout_s
        self._model_override = model

    @staticmethod
    def name() -> str:
        """Return Harbor agent identifier."""
        return "small-coder"

    @staticmethod
    def version() -> str:
        """Return Harbor agent version."""
        return "0.1.0"

    async def setup(self, environment: HarborEnvironment) -> None:
        """No container-side install needed; `small-coder` drives via `exec`."""
        del environment

    def _load_settings(self) -> AppSettings:
        cfg = Path(self.config_path) if self.config_path else None
        base = load_settings(config_file=cfg)
        agent_cfg = (
            base.agent.model_copy(update={"model": self.model_name})
            if self.model_name
            else base.agent
        )
        permissions = base.permissions.model_copy(update={"mode": "full", "no_permission": True})
        harness = base.harness.model_copy(update={"repo_context": False})
        sandbox = base.sandbox.model_copy(update={"backend": "local"})
        return base.model_copy(
            update={
                "agent": agent_cfg,
                "permissions": permissions,
                "harness": harness,
                "sandbox": sandbox,
            }
        )

    async def run(
        self,
        instruction: str,
        environment: HarborEnvironment,
        context: Any = None,
    ) -> None:
        """Run `small-coder` for `instruction` inside Harbor `environment`."""
        pwd_res = await environment.exec(command="pwd")
        cwd = str(getattr(pwd_res, "stdout", "") or "").strip() or "/app"

        settings = self._load_settings()
        caps = _strip_workspace_capability(build_capabilities(settings))
        caps.insert(0, HarborWorkspaceCapability(environment=environment, working_dir=cwd))

        model = (
            self._model_override
            if self._model_override is not None
            else build_model(settings.agent)
        )
        agent = Agent(
            model,
            name="small_coder",
            instructions=SMALL_MODEL_INSTRUCTIONS,
            model_settings=build_model_settings(settings.agent),
            retries=default_agent_retries(settings),
            capabilities=caps,
        )
        limits = UsageLimits(
            request_limit=settings.harness.request_limit,
            tool_calls_limit=settings.harness.tool_calls_limit,
        )
        run_coro = agent.run(
            instruction,
            usage_limits=limits,
            event_stream_handler=_make_log_handler(self.logs_dir),
        )
        if self.timeout_s is not None:
            result = await asyncio.wait_for(run_coro, timeout=self.timeout_s)
        else:
            result = await run_coro
        if context is not None:
            usage = result.usage
            if hasattr(context, "n_input_tokens"):
                context.n_input_tokens = usage.input_tokens
            if hasattr(context, "n_output_tokens"):
                context.n_output_tokens = usage.output_tokens
