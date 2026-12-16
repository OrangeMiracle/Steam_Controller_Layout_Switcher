"""只给显式启动的基米包进程树传递 SDL 映射及可选的开始按压配置。"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from contextlib import nullcontext

from core.hajimi_layout import STATIC_LIMITS
from core.hajimi_pulse import render_start_press, verified_pulse_library
from core.hajimi_source import read_current_layout

HAJIMI_EXE = r"E:\a风林月影\黑夜君临MOD\哈基米整合包-黑夜永不结束\HajimiMod.exe"
_TARGETS = {"hajimimod.exe", "nightreignmodlauncher.exe", "nightreign.exe"}


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * wintypes.MAX_PATH),
    ]


def _running_target() -> str:
    """只检查进程名，不打开或干预任何游戏进程。"""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot = kernel.CreateToolhelp32Snapshot
    snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    snapshot.restype = wintypes.HANDLE
    for step in (kernel.Process32FirstW, kernel.Process32NextW):
        step.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
        step.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    entry = _ProcessEntry()
    entry.dwSize = ctypes.sizeof(entry)
    handle = snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        step = kernel.Process32FirstW
        while step(handle, ctypes.byref(entry)):
            if entry.szExeFile.casefold() in _TARGETS:
                return entry.szExeFile
            step = kernel.Process32NextW
        error = ctypes.get_last_error()
        if error != 18:  # ERROR_NO_MORE_FILES
            raise ctypes.WinError(error)
        return ""
    finally:
        kernel.CloseHandle(handle)


def _check_environment(env: dict[str, str], *, start_press: bool) -> None:
    for key in (
        "SDL_GAMECONTROLLERCONFIG",
        "SDL_GAMECONTROLLERCONFIG_FILE",
        "SDL_GAMECONTROLLER_IGNORE_DEVICES",
        "SDL_GAMECONTROLLER_IGNORE_DEVICES_EXCEPT",
        "SDL_JOYSTICK_BLACKLIST_DEVICES",
        "SDL_HIDAPI_IGNORE_DEVICES",
        "SDL3_DYNAMIC_API",
        "SCS_START_PRESS",
    ):
        if env.get(key):
            raise ValueError(f"检测到已有 {key}，请使用原启动方式。")
    if start_press:
        # 按 SDL 3.4.18 的 Triton 驱动和 SDL_GetStringBoolean 判断，设备偏好优先。
        key = "SDL_JOYSTICK_HIDAPI_STEAM"
        if not env.get(key):
            key = "SDL_JOYSTICK_HIDAPI"
        value = env.get(key, "")
        if value.startswith("0") or value.casefold() == "false":
            raise ValueError(f"{key} 已关闭，开始按压实验需要 Steam 手柄的 HIDAPI。")


def _get_dll_directory() -> str | None:
    get_dir = ctypes.WinDLL("kernel32", use_last_error=True).GetDllDirectoryW
    get_dir.argtypes = (wintypes.DWORD, wintypes.LPWSTR)
    get_dir.restype = wintypes.DWORD
    buf = ctypes.create_unicode_buffer(32768)
    ctypes.set_last_error(0)
    size = get_dir(len(buf), buf)
    if not size and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())
    if size >= len(buf):
        raise OSError("无法读取当前 DLL 搜索路径")
    return buf.value or None


def _set_dll_directory(path: str | None) -> None:
    set_dir = ctypes.WinDLL("kernel32", use_last_error=True).SetDllDirectoryW
    set_dir.argtypes = (wintypes.LPCWSTR,)
    set_dir.restype = wintypes.BOOL
    if not set_dir(path):
        raise ctypes.WinError(ctypes.get_last_error())


class HajimiExperiment:
    """仅准备启动器子进程的环境，不干预现有进程或设备。"""

    def __init__(self) -> None:
        self._launcher: subprocess.Popen | None = None
        self.status = ""

    def _spawn(self, env: dict[str, str]) -> None:
        # 冻结版将自身依赖目录加入了 DLL 搜索路径，避免外部启动器继承它。
        previous = _get_dll_directory() if getattr(sys, "frozen", False) else None
        if previous:
            _set_dll_directory(None)
        try:
            self._launcher = subprocess.Popen(
                [HAJIMI_EXE], cwd=os.path.dirname(HAJIMI_EXE), env=env, shell=False
            )
        finally:
            if previous:
                _set_dll_directory(previous)

    def launch(
        self, config_root: str, loaded: str = "", *, preview: bool = False,
        start_press: bool = False, standard_notice: str = "", commit_guard=nullcontext,
    ) -> tuple[bool, str]:
        try:
            if self._launcher is not None and self._launcher.poll() is None:
                return False, "基米包启动器已在运行，请先退出再试。"
            if not os.path.isfile(HAJIMI_EXE):
                return False, f"找不到基米包启动器 {HAJIMI_EXE}"
            running = _running_target()
            if running:
                return False, f"{running} 已在运行，请先退出启动器和游戏再试。"

            env = os.environ.copy()
            if standard_notice:
                if start_press:
                    return False, "当前只检测到第三方手柄，开始按压实验仅适用于二代 Steam Controller。请改用普通启动。"
                if preview:
                    return True, f"{standard_notice}\n本次普通启动，不添加 SDL 手柄映射。{STATIC_LIMITS}"
                message = f"已请求普通启动，未添加 SDL 手柄映射。{STATIC_LIMITS}"
            else:
                _check_environment(env, start_press=start_press)
                layout = read_current_layout(config_root, loaded)
                if start_press:
                    if not layout.start_press_sources or not layout.start_press_mapping:
                        return False, "当前布局没有可用的单键「开始按压」，请改用静态映射。"
                    env["SDL3_DYNAMIC_API"] = verified_pulse_library()
                    env["SCS_START_PRESS"] = render_start_press(layout.start_press_sources)
                if preview:
                    return True, layout.summary(start_press=start_press)
                if start_press:
                    env["SDL_GAMECONTROLLERCONFIG"] = layout.start_press_mapping
                    message = f"已向启动器传递实验配置。{layout.start_press_notice()}"
                else:
                    env["SDL_GAMECONTROLLERCONFIG"] = layout.mapping
                    message = (
                        f"已向启动器传递静态 SDL 映射（转换 {layout.converted} 项）。"
                        f"{STATIC_LIMITS}请在基米包选择局域网模式。"
                    )
            with commit_guard():
                self._spawn(env)
                self.status = message
            return True, message
        except Exception as exc:
            action = "预览" if preview else "启动"
            return False, f"基米包{action}失败，{exc}"
