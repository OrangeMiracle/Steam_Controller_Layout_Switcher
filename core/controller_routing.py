"""按当前设备类型合并游戏的 Steam 输入策略，不打开手柄或发送输入。"""

from __future__ import annotations

import ctypes
import os
import re
from collections.abc import Iterable
from datetime import datetime, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.steam_input_policy import SteamInputPolicy


# SDL 3.4.18 controller_list.h / usb_ids.h 中的常用原厂 VID、PID。
# 接收器、虚拟输出和未知型号不因厂商相同就算作在线实体手柄。
_KNOWN_PRODUCTS = {
    0x045E: ("xbox", {
        0x028E, 0x02A1, 0x02D1, 0x02DD, 0x02E0, 0x02E3, 0x02EA, 0x02FD, 0x02FF,
        0x0B00, 0x0B05, 0x0B0A, 0x0B0C, 0x0B12, 0x0B13, 0x0B20, 0x0B21, 0x0B22,
    }),
    0x054C: ("ps", {0x0268, 0x05C4, 0x09CC, 0x0CE6, 0x0DF2, 0x0E5F}),
    0x057E: ("switch", {
        0x2006, 0x2007, 0x2008, 0x2009, 0x2066, 0x2067, 0x2068, 0x2069,
    }),
}


def _hid_family(vendor: int, product: int, path: str) -> str | None:
    """仅处理 Raw Input 中的游戏手柄与摇杆顶层集合。"""
    path = path.casefold()
    if path.startswith("\\\\.\\pipe\\") or (vendor, product) == (0x28DE, 0x11FF):
        return None  # Steam 的虚拟 Xbox 输出不能再次当作输入源。
    if vendor == 0x28DE:
        # 无线接收器即使没有连接手柄也会枚举多个接口。蓝牙配对后关机
        # 也可能仍有设备节点。这两种情况由 Valve 在线遥测负责。
        if product in (0x1101, 0x1102, 0x1205, 0x1302):
            return "steam"
        return None
    if not vendor or not product:
        return "unknown"
    if vendor in _KNOWN_PRODUCTS:
        family, products = _KNOWN_PRODUCTS[vendor]
        return family if product in products else "unknown"
    # 非原厂 XInput 兼容设备会在 HID 路径标记 IG 接口。
    return "xbox" if "&ig_" in path else "generic"


class _RawDevice(ctypes.Structure):
    _fields_ = [("handle", ctypes.c_void_p), ("kind", ctypes.c_uint32)]


class _DeviceInfo(ctypes.Structure):
    # RID_DEVICE_INFO 的匿名联合体最大成员为 24 字节的键盘结构。
    _fields_ = [
        ("size", ctypes.c_uint32), ("kind", ctypes.c_uint32),
        ("vendor", ctypes.c_uint32), ("product", ctypes.c_uint32),
        ("version", ctypes.c_uint32), ("page", ctypes.c_uint16),
        ("usage", ctypes.c_uint16), ("padding", ctypes.c_uint32 * 2),
    ]


_RIDI_DEVICEINFO = 0x2000000B
_RIDI_DEVICENAME = 0x20000007


@lru_cache(maxsize=1)
def _raw_input_api():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    uint = ctypes.c_uint
    get_list = user32.GetRawInputDeviceList
    get_list.argtypes = (ctypes.POINTER(_RawDevice), ctypes.POINTER(uint), uint)
    get_list.restype = uint
    get_info = user32.GetRawInputDeviceInfoW
    get_info.argtypes = (ctypes.c_void_p, uint, ctypes.c_void_p, ctypes.POINTER(uint))
    get_info.restype = uint
    return get_list, get_info


def _raw_controller_families() -> set[str]:
    """按需读取设备元数据。枚举期间热插拔时不基于残缺名单决定释放锁。"""
    if os.name != "nt":
        return set()
    get_list, get_info = _raw_input_api()
    uint = ctypes.c_uint
    count = uint()
    failed = uint(-1).value
    if get_list(None, ctypes.byref(count), ctypes.sizeof(_RawDevice)) == failed:
        return {"unknown"}
    devices = (_RawDevice * count.value)()
    total = get_list(devices, ctypes.byref(count), ctypes.sizeof(_RawDevice))
    if total == failed:
        return {"unknown"}
    families = set()
    for device in devices[:total]:
        if device.kind != 2:  # RIM_TYPEHID
            continue
        info = _DeviceInfo(ctypes.sizeof(_DeviceInfo))
        size = uint(info.size)
        if get_info(device.handle, _RIDI_DEVICEINFO, ctypes.byref(info), ctypes.byref(size)) == failed:
            families.add("unknown")
            continue
        if info.page != 1 or info.usage not in (4, 5):
            continue
        path = ctypes.create_unicode_buffer(1024)
        length = uint(len(path))
        if get_info(device.handle, _RIDI_DEVICENAME, path, ctypes.byref(length)) == failed:
            families.add("unknown")
            continue
        family = _hid_family(info.vendor, info.product, path.value)
        if family:
            families.add(family)
    return families


_SESSION_CHANGE = re.compile(
    r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\](?:\[[\d.]+\])? "
    r"(?:Session state \w+ -> (?P<state>\w+)|(?P<start>Streaming started to )"
    r"|Encoding complete|System startup time:|CStartupModeManager::ComputeStartupMode)"
)


@lru_cache(maxsize=4)
def _last_stream_event(path: str, size: int, mtime_ns: int) -> tuple[datetime, bool] | None:
    """文件变化后才重读尾部。只缓存状态和时间，不保留日志内容。"""
    with open(path, "rb") as stream:
        stream.seek(max(0, size - 65536))
        tail = stream.read(65536).replace(b"\x00", b"").decode("utf-8", "replace")
    for line in reversed(tail.splitlines()):
        match = _SESSION_CHANGE.match(line)
        if match:
            active = match["state"] == "Streaming" or bool(match["start"])
            return datetime.fromisoformat(match[1]), active
    return None


def _remote_play_active(steam_root: str) -> bool:
    """只采信近期明确的串流状态，忽略设备配对、邀请和过去会话的配置。"""
    if not steam_root:
        return False
    # 主日志可能在会话中迅速滚动，仅在没有状态记录时再查串流日志。
    for name in ("console_log.txt", "streaming_log.txt"):
        path = os.path.join(steam_root, "logs", name)
        try:
            stat = os.stat(path)
            event = _last_stream_event(path, stat.st_size, stat.st_mtime_ns)
        except (OSError, ValueError):
            continue
        if event:
            timestamp, active = event
            return active and timedelta(0) <= datetime.now() - timestamp <= timedelta(hours=8)
    return False


def detect_controller_families(steam_root: str, steam_connected: bool) -> frozenset[str]:
    """合并现有在线遥测、Windows 手柄和远程畅玩会话。"""
    try:
        families = _raw_controller_families()
    except (OSError, AttributeError):
        families = {"unknown"}
    if steam_connected:
        families.add("steam")
    if _remote_play_active(steam_root):
        families.add("remote")
    return frozenset(families)


def should_use_steam_input(
    policy: SteamInputPolicy, families: Iterable[str]
) -> bool | None:
    """全局锁不能逐手柄释放。仅所有已识别设备明确禁用时交还控制权。"""
    decisions = {
        True if family in ("steam", "remote")
        else None if family == "unknown"
        else policy.enabled_for(family)
        for family in families
    }
    if True in decisions:
        return True
    return False if decisions == {False} else None
