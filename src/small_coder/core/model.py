"""Model and ModelSettings construction for local and cloud 20B-30B models."""

from __future__ import annotations

import os

from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers.ollama import OllamaProvider
from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider
from pydantic_ai.settings import ModelSettings

from small_coder.core.settings import AgentSettings

DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434/v1"


def _local_profile(settings: AgentSettings, *, is_ollama: bool = False) -> OpenAIModelProfile:
    false_body: dict[str, object] = (
        {"think": False} if is_ollama else {"chat_template_kwargs": {"enable_thinking": False}}
    )
    profile = OpenAIModelProfile(
        context_window=settings.context_window,
        openai_chat_thinking_false_body=false_body,
    )
    if settings.supports_thinking is not None:
        profile["supports_thinking"] = settings.supports_thinking
    return profile


def build_model(settings: AgentSettings) -> Model | str:
    """Build a Pydantic AI model from `AgentSettings`.

    Routes `ollama:*` models through `OllamaProvider` (preserving Ollama-specific
    profile settings and defaulting `OLLAMA_BASE_URL` to localhost) and routes
    custom `base_url` endpoints through `OpenAICompatibleProvider` with an explicit
    `context_window` profile so compaction works for local models.

    Args:
        settings: Agent model configuration.

    Returns:
        Configured `Model` instance or provider-prefixed model string.
    """
    if settings.model.startswith("ollama:"):
        model_name = settings.model.removeprefix("ollama:")
        base_url = settings.base_url or os.getenv("OLLAMA_BASE_URL") or DEFAULT_OLLAMA_BASE_URL
        return OpenAIChatModel(
            model_name,
            provider=OllamaProvider(base_url=base_url, api_key=settings.api_key),
            profile=_local_profile(settings, is_ollama=True),
        )

    if settings.base_url is not None:
        model_name = settings.model
        for prefix in ("openai:", "vllm:", "openai-compatible:"):
            if model_name.startswith(prefix):
                model_name = model_name.removeprefix(prefix)
                break
        api_key = settings.api_key.get_secret_value() if settings.api_key else "local-no-key"
        return OpenAIChatModel(
            model_name,
            provider=OpenAICompatibleProvider(
                name="openai-compatible",
                base_url=settings.base_url,
                api_key=api_key,
            ),
            profile=_local_profile(settings),
        )

    return settings.model


def build_model_settings(settings: AgentSettings) -> ModelSettings:
    """Build base `ModelSettings` from `AgentSettings`.

    When `adaptive_reasoning` is enabled, `AdaptiveReasoning` sets per-step `thinking`,
    so base `thinking` is omitted here.
    """
    model_settings: ModelSettings = {}
    if settings.temperature is not None:
        model_settings["temperature"] = settings.temperature
    if settings.max_tokens is not None:
        model_settings["max_tokens"] = settings.max_tokens
    if not settings.adaptive_reasoning:
        model_settings["thinking"] = settings.thinking
    return model_settings
