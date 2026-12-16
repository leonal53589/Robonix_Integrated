"""Orthogonal hardware runtime registry (Linux SocketCAN / Windows candle / Mock)."""

from __future__ import annotations

from typing import Any, Protocol

from ..config import RUNTIME_ALIASES, VlaSkillConfig
from .linux_runtime import LinuxSocketCanRuntime
from .mock_runtime import MockRobotRuntime
from .windows_runtime import WindowsCandleRuntime


class RobotRuntime(Protocol):
    """Hardware/OS execution boundary decoupled from policy model selection."""

    name: str

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]: ...

    def build_env(self, config: VlaSkillConfig, *, execute: bool) -> Any: ...

    def build_smoother(self, config: VlaSkillConfig) -> Any | None: ...


def resolve_runtime_name(config: VlaSkillConfig) -> str:
    requested = RUNTIME_ALIASES.get(config.runtime.lower(), config.runtime.lower())
    if requested != "auto":
        return requested
    if config.backend == "windows_can":
        return "windows"
    if config.backend == "sdk":
        return "linux"
    if config.desktop_config_path:
        return "linux"
    return "mock"


def select_runtime(config: VlaSkillConfig) -> RobotRuntime:
    name = resolve_runtime_name(config)
    if name == "mock":
        return MockRobotRuntime()
    if name == "linux":
        return LinuxSocketCanRuntime()
    if name == "windows":
        return WindowsCandleRuntime()
    raise ValueError(f"unknown VLA runtime: {config.runtime!r}")


__all__ = [
    "LinuxSocketCanRuntime",
    "MockRobotRuntime",
    "RobotRuntime",
    "WindowsCandleRuntime",
    "resolve_runtime_name",
    "select_runtime",
]
