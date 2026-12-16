"""轻量级 Steam 手柄方案手动切换器 — 后端核心包 (core — v1.3)。"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from core.backend_service import BackendService
    from core.controller_telemetry import (
        ControllerTelemetryMonitor,
        ControllerTelemetrySnapshot,
    )
    from core.launcher_compat_guard import LauncherCompatGuard
    from core.models import (
        AppSettings,
        ControllerProfile,
        EffectiveStatus,
        GameSavedScheme,
        SteamGameItem,
    )

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "AppSettings": ("core.models", "AppSettings"),
    "BackendService": ("core.backend_service", "BackendService"),
    "ControllerProfile": ("core.models", "ControllerProfile"),
    "ControllerTelemetryMonitor": ("core.controller_telemetry", "ControllerTelemetryMonitor"),
    "ControllerTelemetrySnapshot": ("core.controller_telemetry", "ControllerTelemetrySnapshot"),
    "EffectiveStatus": ("core.models", "EffectiveStatus"),
    "GameSavedScheme": ("core.models", "GameSavedScheme"),
    "LauncherCompatGuard": ("core.launcher_compat_guard", "LauncherCompatGuard"),
    "SteamGameItem": ("core.models", "SteamGameItem"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    mod = importlib.import_module(mod_name)
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val


__all__ = [
    "AppSettings",
    "BackendService",
    "ControllerProfile",
    "ControllerTelemetryMonitor",
    "ControllerTelemetrySnapshot",
    "EffectiveStatus",
    "GameSavedScheme",
    "LauncherCompatGuard",
    "SteamGameItem",
]
