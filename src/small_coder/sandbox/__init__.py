"""Dedicated sandbox image definition and builder helpers."""

from __future__ import annotations

import platform
import shutil
import subprocess
from pathlib import Path

from small_coder.core.plugins import PluginError
from small_coder.core.settings import DEFAULT_SANDBOX_IMAGE

CONTAINERFILE_PATH = Path(__file__).with_name("Containerfile")

MISSING_IMAGE_HINT = (
    "Run 'small-coder --build-sandbox' (or 'make sandbox-image') to build the sandbox image."
)
_MISSING_IMAGE_MARKERS = (
    "image not found",
    "unable to find image",
    "no such image",
    "pull access denied",
    "manifest unknown",
    "image does not exist",
    "image not known",
    "not found: image",
)


def is_missing_image_error(message: str) -> bool:
    """Return True when a container error message indicates the sandbox image is missing."""
    lowered = message.lower()
    return any(marker in lowered for marker in _MISSING_IMAGE_MARKERS)


def format_sandbox_error(message: str, *, backend: str, image: str) -> str:
    """Append the image build hint when the default sandbox image is missing."""
    if (
        backend in ("apple-container", "docker")
        and image == DEFAULT_SANDBOX_IMAGE
        and is_missing_image_error(message)
    ):
        return f"{message}\n{MISSING_IMAGE_HINT}"
    return message


def resolve_image_builder(backend: str) -> str:
    """Choose the container CLI (`container` or `docker`) for building the sandbox image."""
    if backend == "apple-container":
        tool = "container"
    elif backend == "docker":
        tool = "docker"
    elif (
        platform.system() == "Darwin"
        and platform.machine() == "arm64"
        and shutil.which("container")
    ):
        tool = "container"
    else:
        tool = "docker"

    if shutil.which(tool) is None:
        raise PluginError(
            f"Container builder {tool!r} was not found on PATH. "
            "Install Apple Container or Docker to build the sandbox image."
        )
    return tool


def build_sandbox_image_cmd(
    backend: str,
    image: str = DEFAULT_SANDBOX_IMAGE,
) -> list[str]:
    """Build the CLI command that constructs the dedicated sandbox image."""
    if not CONTAINERFILE_PATH.is_file():
        raise PluginError(f"Sandbox Containerfile not found at {CONTAINERFILE_PATH}")
    builder = resolve_image_builder(backend)
    return [
        builder,
        "build",
        "--tag",
        image,
        "--file",
        str(CONTAINERFILE_PATH),
        str(CONTAINERFILE_PATH.parent),
    ]


def build_sandbox_image(
    backend: str,
    image: str = DEFAULT_SANDBOX_IMAGE,
) -> None:
    """Build the dedicated polyglot (Python/Rust/Go) sandbox image."""
    cmd = build_sandbox_image_cmd(backend, image=image)
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as exc:
        raise PluginError(f"Sandbox image build failed (exit {exc.returncode}).") from exc
