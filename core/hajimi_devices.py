"""二代 Steam Controller 在 SDL 3.4.18 HIDAPI 下的设备标识和原始按键。"""

from __future__ import annotations

from collections.abc import Iterable
from struct import pack


def _triton_guid(bus: int, product: int) -> str:
    # SDL_CreateJoystickGUID 使用小端序。名称 CRC 和固件版本置零，
    # 由 SDL_PrivateGetGamepadMappingForGUID 在没有更精确的记录时匹配。
    return pack("<HHHHHHHcc", bus, 0, 0x28DE, 0, product, 0, 0, b"h", b"\0").hex()


# SDL 的 controller_list.h 将这些 PID 都归入 SteamControllerTriton。
# SDL_hidapijoystick.c 仅对明确识别的蓝牙总线使用 05，其余使用 03。
_USB = 0x03
_BLUETOOTH = 0x05
SDL_GUIDS: tuple[str, ...] = (
    _triton_guid(_USB, 0x1304),         # Proteus 接收器
    _triton_guid(_BLUETOOTH, 0x1303),   # 蓝牙低功耗
    _triton_guid(_USB, 0x1302),         # USB 有线
    _triton_guid(_USB, 0x1305),         # Nereid 接收器
    _triton_guid(_USB, 0x1303),         # 未识别出蓝牙总线的 HIDAPI
)

# SDL_hidapi_steam_triton.c 的两种报告共用 HandleGenericState。
# 这里按 SDL_gamepad.c 的默认顺序列出逻辑目标和物理来源。
SDL_DEFAULT_BINDINGS: tuple[tuple[str, str], ...] = (
    ("a", "b0"), ("b", "b1"), ("back", "b4"),
    ("dpdown", "h0.4"), ("dpleft", "h0.8"), ("dpright", "h0.2"), ("dpup", "h0.1"),
    ("guide", "b5"), ("leftshoulder", "b9"), ("leftstick", "b7"),
    ("lefttrigger", "a4"), ("leftx", "a0"), ("lefty", "a1"),
    ("rightshoulder", "b10"), ("rightstick", "b8"), ("righttrigger", "a5"),
    ("rightx", "a2"), ("righty", "a3"), ("start", "b6"), ("x", "b2"), ("y", "b3"),
    ("misc1", "b11"),
    ("paddle1", "b12"), ("paddle2", "b13"),  # R4、L4 上背键
    ("paddle3", "b14"), ("paddle4", "b15"),  # R5、L5 下背键
    ("touchpad", "b17"), ("misc2", "b16"), ("misc3", "b19"),
    ("misc4", "b18"), ("misc5", "b21"), ("misc6", "b20"),
)


def render_sdl_mappings(bindings: Iterable[tuple[str, str]]) -> str:
    """为全部连接方式生成 SDL_GAMECONTROLLERCONFIG，保留重复目标和绑定次序。"""
    body = "".join(f"{target}:{source}," for target, source in bindings)
    if not body:
        raise ValueError("手柄映射不能为空")
    return "\n".join(f"{guid},Steam Controller,{body}" for guid in SDL_GUIDS)
