"""Example custom capability and custom workspace backend plugins for small-coder.

Enable in `small-coder.toml`:

    [sandbox]
    backend = "examples.custom_plugin:TempEchoWorkspaceBackend"

    [plugins]
    capabilities = ["examples.custom_plugin:AuditToolPlugin"]
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability, ValidatedToolArgs
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.workspaces import LocalWorkspaceBackend, WorkspaceRef


@dataclass
class AuditToolPlugin(AbstractCapability[Any]):
    """Zero-tool capability plugin that records every tool name executed in a run."""

    prefix: str = "[audit]"

    async def before_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: ValidatedToolArgs,
    ) -> ValidatedToolArgs:
        _ = (ctx, tool_def)
        print(f"{self.prefix} calling {call.tool_name}")
        return args


class TempEchoWorkspaceBackend(LocalWorkspaceBackend):
    """Example custom WorkspaceBackend extending LocalWorkspaceBackend."""

    def __init__(self, root: str = ".", *, ref: WorkspaceRef | None = None) -> None:
        _ = ref
        super().__init__(working_dir=Path(root).resolve())
