"""Tests for centralized pydantic-settings configuration."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from small_coder.core.settings import (
    AgentSettings,
    AppSettings,
    HarnessSettings,
    PermissionsSettings,
    SandboxSettings,
    load_settings,
    permission_mode_label,
)


def test_default_settings_target_qwen4_and_four_tool_defaults() -> None:
    settings = AppSettings(_env_file=None)
    assert settings.agent.model == "ollama:qwen4"
    assert settings.agent.context_window == 32_768
    assert settings.agent.adaptive_reasoning is True
    assert settings.agent.routine_thinking is False
    assert settings.agent.tool_strict is False
    assert settings.permissions.mode == "read-only"
    assert settings.permissions.ask_every_tool is True
    assert permission_mode_label(settings.permissions) == "strict"
    assert settings.sandbox.backend == "local"
    assert settings.sandbox.keep_sandbox is False
    assert settings.sandbox.warm_sandbox is False
    assert settings.plugins.allow_extra_tools is False


def test_permission_mode_label_variants() -> None:
    assert (
        permission_mode_label(PermissionsSettings(mode="read-only", ask_every_tool=True))
        == "strict"
    )
    assert (
        permission_mode_label(PermissionsSettings(mode="read-only", ask_every_tool=False))
        == "read-only"
    )
    assert permission_mode_label(PermissionsSettings(mode="auto", ask_every_tool=False)) == "auto"
    assert permission_mode_label(PermissionsSettings(mode="full", ask_every_tool=True)) == "full"


def test_env_vars_override_nested_sections(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMALL_CODER_AGENT__MODEL", "openrouter:qwen/qwen3-30b")
    monkeypatch.setenv("SMALL_CODER_AGENT__CONTEXT_WINDOW", "65536")
    monkeypatch.setenv("SMALL_CODER_HARNESS__REQUEST_LIMIT", "25")
    monkeypatch.setenv("SMALL_CODER_PERMISSIONS__MODE", "read-only")
    monkeypatch.setenv("SMALL_CODER_SANDBOX__BACKEND", "apple-container")
    monkeypatch.setenv("SMALL_CODER_PLUGINS__ALLOW_EXTRA_TOOLS", "true")

    settings = AppSettings(_env_file=None)
    assert settings.agent.model == "openrouter:qwen/qwen3-30b"
    assert settings.agent.context_window == 65_536
    assert settings.harness.request_limit == 25
    assert settings.permissions.mode == "read-only"
    assert settings.sandbox.backend == "apple-container"
    assert settings.plugins.allow_extra_tools is True


def test_toml_loading_and_env_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    toml_path = tmp_path / "small-coder.toml"
    toml_path.write_text(
        """
[agent]
model = "ollama:qwen4:32b"
max_thinking_tokens = 1500

[sandbox]
backend = "docker"
allow_internet_access = false

[permissions]
mode = "read-only"
allow = ["Bash(pytest:*)"]
""".strip(),
        encoding="utf-8",
    )
    monkeypatch.setenv("SMALL_CODER_PERMISSIONS__MODE", "auto")

    settings = load_settings(config_file=toml_path)
    assert settings.agent.model == "ollama:qwen4:32b"
    assert settings.agent.max_thinking_tokens == 1_500
    assert settings.sandbox.backend == "docker"
    assert settings.permissions.mode == "auto"
    assert settings.permissions.allow == ["Bash(pytest:*)"]


def test_legacy_max_thinking_chars_migrates_to_tokens(tmp_path: Path) -> None:
    toml_path = tmp_path / "legacy.toml"
    toml_path.write_text("[agent]\nmax_thinking_chars = 4000\n", encoding="utf-8")
    settings = load_settings(config_file=toml_path)
    assert settings.agent.max_thinking_tokens == 1_000


def test_load_settings_missing_toml_raises(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist.toml"
    with pytest.raises(FileNotFoundError):
        load_settings(config_file=missing)


def test_invalid_agent_bounds_rejected() -> None:
    with pytest.raises(ValidationError):
        AgentSettings(context_window=0)


def test_cross_field_validators_reject_invalid_combinations() -> None:
    with pytest.raises(ValidationError, match="compact_target_fraction"):
        HarnessSettings(compact_at_fraction=0.6, compact_target_fraction=0.7)

    with pytest.raises(ValidationError, match="allowed_hosts"):
        SandboxSettings(allow_internet_access=False, allowed_hosts=["pypi.org"])


def test_no_permission_yolo_label() -> None:
    assert permission_mode_label(PermissionsSettings(no_permission=True)) == "yolo"
    harness = HarnessSettings()
    assert harness.max_read_lines == 250
    assert harness.max_read_chars == 12_000
    assert harness.repeated_tool_threshold == 2


def test_repeated_tool_threshold_is_configurable(tmp_path: Path) -> None:
    toml_path = tmp_path / "small-coder.toml"
    toml_path.write_text("[harness]\nrepeated_tool_threshold = 0\n", encoding="utf-8")
    settings = load_settings(config_file=toml_path)
    assert settings.harness.repeated_tool_threshold == 0
