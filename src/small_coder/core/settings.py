"""Centralized pydantic-settings configuration separated by concern."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_ai.messages import Authority
from pydantic_ai.settings import ThinkingLevel
from pydantic_ai_harness.permissions import PermissionMode
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)


class AgentSettings(BaseModel):
    """Model selection, inference defaults, and thinking controls for 20B-30B models."""

    model: str = "ollama:qwen4"
    base_url: str | None = None
    api_key: SecretStr | None = None
    context_window: int = Field(default=32_768, gt=0)
    temperature: float | None = Field(default=0.6, ge=0.0, le=2.0)
    tool_temperature: float | None = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=32_768, gt=0)
    thinking: ThinkingLevel = "low"
    adaptive_reasoning: bool = True
    deliberate_thinking: ThinkingLevel = "low"
    routine_thinking: ThinkingLevel = False
    max_thinking_tokens: int = Field(default=1_000, gt=0)
    supports_thinking: bool | None = None
    tool_strict: bool | None = False

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_thinking_chars(cls, data: Any) -> Any:
        if isinstance(data, dict) and "max_thinking_tokens" not in data:
            legacy_chars = data.get("max_thinking_chars")
            if legacy_chars is not None:
                with contextlib.suppress(TypeError, ValueError):
                    data = {
                        **data,
                        "max_thinking_tokens": max(1, int(legacy_chars) // 4),
                    }
        return data


class HarnessSettings(BaseModel):
    """Execution limits, tool output caps, compaction, and small-model safeguards."""

    request_limit: int = Field(default=40, gt=0)
    tool_calls_limit: int = Field(default=80, gt=0)
    max_read_lines: int = Field(default=250, gt=0)
    max_read_chars: int = Field(default=12_000, gt=0)
    max_command_output_chars: int = Field(default=16_000, gt=0)
    command_timeout: float = Field(default=30.0, gt=0.0)
    persist_cwd: bool = True
    compact_at_fraction: float = Field(default=0.70, gt=0.0, le=1.0)
    compact_target_fraction: float = Field(default=0.50, gt=0.0, le=1.0)
    compaction_strategy: Literal["clear", "sliding_window", "summarize"] = "clear"
    keep_pairs: int = Field(default=6, ge=0)
    keep_messages: int = Field(default=16, gt=0)
    deduplicate_file_reads: bool = True
    clamp_oversized_messages: bool = True
    detect_loops: bool = True
    repeated_tool_threshold: int = Field(default=2, ge=0)
    repair_tool_arguments: bool = True
    report_tool_errors: bool = True
    report_stale_files: bool = True
    report_remaining_budget: bool = True
    wrap_up_at_limits: bool = True
    require_verification: bool = True
    goal_reanchor: bool = True
    tool_budget_total: int | None = Field(default=None, gt=0)
    repo_context: bool = True
    retry_on_model_errors: bool = True
    caching: bool = True

    @model_validator(mode="after")
    def _validate_compaction_fractions(self) -> HarnessSettings:
        if self.compact_target_fraction >= self.compact_at_fraction:
            raise ValueError("`compact_target_fraction` must be less than `compact_at_fraction`.")
        return self


class PermissionsSettings(BaseModel):
    """Tool permission mode, rules, and protected path/command guards."""

    mode: PermissionMode = "read-only"
    ask_every_tool: bool = True
    no_permission: bool = False
    allow: list[str] = Field(default_factory=list)
    ask: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)
    protected_paths: list[str] = Field(
        default_factory=lambda: [".git/hooks", ".env", ".env.*", "*.pem", "*.key"]
    )
    protected_commands: list[str] = Field(default_factory=list)


def permission_mode_label(settings: PermissionsSettings) -> str:
    """Return user-facing permission mode label (`yolo | strict | read-only | auto | full`)."""
    if settings.no_permission:
        return "yolo"
    if settings.mode == "full":
        return "full"
    if settings.ask_every_tool:
        return "strict"
    return settings.mode


DEFAULT_SANDBOX_IMAGE = "small-coder-sandbox:latest"


class SandboxSettings(BaseModel):
    """Workspace and sandbox isolation configuration."""

    backend: str = "local"
    working_dir: Path = Field(default_factory=Path.cwd)
    container_working_dir: str = "/workspace"
    image: str = DEFAULT_SANDBOX_IMAGE
    allow_internet_access: bool = False
    allowed_hosts: list[str] = Field(default_factory=list)
    mount_project: bool = True
    keep_sandbox: bool = False
    warm_sandbox: bool = False
    show_synced_files: bool = True
    cpus: int | None = Field(default=2, gt=0)
    memory: str | None = "1G"
    container_user: str | None = "1001"
    read_only: bool = False
    authority: Authority = "operator"
    extra: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_network_options(self) -> SandboxSettings:
        if not self.allow_internet_access and self.allowed_hosts:
            raise ValueError("`allowed_hosts` requires `allow_internet_access=True`.")
        return self


class PluginSettings(BaseModel):
    """User-provided capability and entry-point plugin configuration."""

    capabilities: list[str | dict[str, dict[str, Any]]] = Field(default_factory=list)
    entry_point_group: str = "small_coder.core.plugins"
    allow_extra_tools: bool = False


def default_toml_files() -> list[Path]:
    """Return standard TOML config paths in lowest-to-highest precedence order."""
    return [
        Path.home() / ".config" / "small-coder" / "config.toml",
        Path("small-coder.toml"),
    ]


class AppSettings(BaseSettings):
    """Root settings aggregating agent, harness, permissions, sandbox, and plugin config."""

    model_config = SettingsConfigDict(
        env_prefix="SMALL_CODER_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    agent: AgentSettings = Field(default_factory=AgentSettings)
    harness: HarnessSettings = Field(default_factory=HarnessSettings)
    permissions: PermissionsSettings = Field(default_factory=PermissionsSettings)
    sandbox: SandboxSettings = Field(default_factory=SandboxSettings)
    plugins: PluginSettings = Field(default_factory=PluginSettings)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        toml_file = settings_cls.model_config.get("toml_file")
        sources: list[PydanticBaseSettingsSource] = [
            init_settings,
            env_settings,
            dotenv_settings,
        ]
        if toml_file is not None:
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=toml_file))
        else:
            existing = [p for p in default_toml_files() if p.is_file()]
            if existing:
                sources.append(
                    TomlConfigSettingsSource(settings_cls, toml_file=existing, deep_merge=True)
                )
        sources.append(file_secret_settings)
        return tuple(sources)


def load_settings(
    config_file: Path | None = None,
    **overrides: Any,
) -> AppSettings:
    """Load settings from optional TOML config, env vars, `.env`, and explicit overrides.

    Args:
        config_file: Optional path to a TOML settings file.
        **overrides: Explicit top-level section overrides passed to `AppSettings`.

    Returns:
        Validated `AppSettings` instance.

    Raises:
        FileNotFoundError: If an explicit `config_file` does not exist.
    """
    if config_file is None:
        return AppSettings(**overrides)
    if not config_file.is_file():
        raise FileNotFoundError(f"Config file not found: {config_file}")

    merged_config = SettingsConfigDict(**AppSettings.model_config)
    merged_config["toml_file"] = config_file
    custom_cls = type(
        "_ConfiguredAppSettings",
        (AppSettings,),
        {"model_config": merged_config},
    )
    return custom_cls(**overrides)
