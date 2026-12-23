"""Minimal 4-tool coding harness tuned for 20B-30B models."""

from small_coder.core.agent import (
    CORE_TOOL_NAMES,
    build_agent,
    build_capabilities,
    build_usage_limits,
)
from small_coder.core.plugins import PluginError
from small_coder.core.settings import (
    AgentSettings,
    AppSettings,
    HarnessSettings,
    PermissionsSettings,
    PluginSettings,
    SandboxSettings,
    load_settings,
)

__version__ = "0.1.0"

__all__ = [
    "CORE_TOOL_NAMES",
    "AgentSettings",
    "AppSettings",
    "HarnessSettings",
    "PermissionsSettings",
    "PluginError",
    "PluginSettings",
    "SandboxSettings",
    "__version__",
    "build_agent",
    "build_capabilities",
    "build_usage_limits",
    "load_settings",
]
