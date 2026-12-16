"""按当前账号和游戏读取 Steam 的第三方手柄策略，不写入 Steam 配置。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from pathlib import Path

from core import steam_scanner


class SteamInputMode(str, Enum):
    DEFAULT = "default"
    ENABLED = "enabled"
    DISABLED = "disabled"
    UNKNOWN = "unknown"


# Steam 属性页 SetThirdPartyControllerConfiguration 和 BControllerInMask。
_MODES = {"0": SteamInputMode.DISABLED, "1": SteamInputMode.DEFAULT, "2": SteamInputMode.ENABLED}
_BITS = {"ps": 1, "xbox": 2, "generic": 4, "switch": 8}
_GLOBAL_KEYS = {
    "ps": "steamcontroller_pssupport",
    "xbox": "steamcontroller_xboxsupport",
    "generic": "steamcontroller_genericgamepadsupport",
    "switch": "steamcontroller_switchsupport",
}


@dataclass(frozen=True)
class SteamInputPolicy:
    mode: SteamInputMode = SteamInputMode.UNKNOWN
    global_mask: int = 0
    known_mask: int = 0
    developer_mask: int | None = None

    def enabled_for(self, family: str) -> bool | None:
        """只有两项默认来源都明确关闭时才返回 False，缺失信息保留为未知。"""
        if family in ("steam", "remote"):
            return True
        bit = _BITS.get(family)
        if not bit or self.mode == SteamInputMode.UNKNOWN:
            return None
        if self.mode != SteamInputMode.DEFAULT:
            return self.mode == SteamInputMode.ENABLED
        if (self.global_mask | (self.developer_mask or 0)) & bit:
            return True
        if self.known_mask & bit and self.developer_mask is not None:
            return False
        return None


def _fold(mapping: dict) -> dict:
    return {key.casefold(): value for key, value in mapping.items()}


@lru_cache(maxsize=4)
def _read_settings(path: Path, mtime_ns: int, size: int) -> tuple[dict, dict]:
    # 只缓存手柄字段。账号配置还含有大量与手柄无关的个人数据。
    text = path.read_text(encoding="utf-8-sig")
    store = _fold(steam_scanner.parse_text_vdf_dict(text, strict=True)).get("userlocalconfigstore")
    if not isinstance(store, dict):
        raise ValueError("Steam 账号配置根节点缺失")
    store = _fold(store)
    apps = store.get("apps", {})
    if not isinstance(apps, dict):
        raise ValueError("Steam 游戏配置节点无效")
    overrides = {
        key: _fold(value).get("usesteamcontrollerconfig", "1") if isinstance(value, dict) else None
        for key, value in apps.items()
    }
    return overrides, {family: store.get(key) for family, key in _GLOBAL_KEYS.items()}


def read_steam_input_policy(steam_root: str, account_id: str, app_id: str) -> SteamInputPolicy:
    """只查源游戏。未设置覆盖值表示使用默认，无法读取配置时不推断为禁用。"""
    account_id, app_id = str(account_id), str(app_id)
    if not steam_root or not all(s.isascii() and s.isdecimal() for s in (account_id, app_id)):
        return SteamInputPolicy()
    path = Path(steam_root) / "userdata" / account_id / "config" / "localconfig.vdf"
    try:
        stat = path.stat()
        overrides, settings = _read_settings(path, stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError, RecursionError):
        return SteamInputPolicy()
    value = overrides.get(app_id, "1")
    mode = _MODES.get(value) if isinstance(value, str) else None
    if mode is None:
        return SteamInputPolicy()
    if mode != SteamInputMode.DEFAULT:
        return SteamInputPolicy(mode)

    enabled = known = 0
    for family, value in settings.items():
        # PS 的 1 只在原生支持与连接方式不匹配时启用，不能当作普通布尔值。
        if value == ("2" if family == "ps" else "1"):
            enabled |= _BITS[family]
        elif value != "0":
            continue
        known |= _BITS[family]
    developer = None
    if enabled != sum(_BITS.values()):
        developer = steam_scanner.read_steam_input_mask(steam_root, app_id)
    return SteamInputPolicy(mode, enabled, known, developer)
