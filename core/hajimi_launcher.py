"""按手柄和当前布局，为本次基米包启动准备 SDL 映射。"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import time
from contextlib import nullcontext
from ctypes import wintypes
from pathlib import Path

from core.hajimi_layout import STATIC_LIMITS
from core.hajimi_pulse import render_start_press, verified_pulse_library
from core.hajimi_source import read_current_layout

_TARGETS = {"hajimimod.exe", "nightreignmodlauncher.exe", "nightreign.exe"}


def validate_hajimi_exe(path: str) -> str:
    """保存和每次预览、启动时都校验，避免从当前目录或 PATH 查找程序。"""
    if not isinstance(path, str) or not path.strip():
        raise ValueError("请先点击「选择路径」，选择基米包启动器（.exe）。")
    path = path.strip()
    if path.startswith('"') and path.endswith('"'):
        path = path[1:-1]
    candidate = Path(path)
    if not candidate.is_absolute() or candidate.suffix.casefold() != ".exe":
        raise ValueError("请点击「选择路径」，指定基米包启动器的 .exe 绝对路径。")
    path = os.path.normpath(path)
    if not os.path.isfile(path):
        raise ValueError(f"找不到基米包启动器，请点击「选择路径」重新选择。\n{path}")
    return path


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


def _running_target(launcher_name: str, *, pid: int | None = None) -> str:
    """只检查进程名，不打开或干预任何游戏进程。"""
    targets = _TARGETS | {launcher_name.casefold()}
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
            if (pid is None or entry.th32ProcessID == pid) and entry.szExeFile.casefold() in targets:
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
            raise ValueError(f"{key} 已关闭，开始按压需要 Steam 手柄的 HIDAPI。可改用静态映射启动。")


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


class HajimiLauncher:
    """仅准备启动器子进程的环境，不干预现有进程或设备。"""

    def __init__(self) -> None:
        self._launcher: subprocess.Popen | None = None
        self._sdl_exe: Path | None = None
        self._launch_ns = 0
        self._runs_mtime = -1
        self._last_run: Path | None = None
        self.status = ""

    def expire_sdl_session(self) -> None:
        """启动器可能将控制交给子进程。进程全部退出后，不沿用本次启动记录。"""
        if self._sdl_exe and self._launcher and self._launcher.poll() is not None:
            if not _running_target(self._sdl_exe.name):
                self._sdl_exe = None

    def active_sdl_lan(self) -> bool:
        """仅接受本次带映射启动后创建、仍在运行且已初始化 SDL 的 LAN 游戏。"""
        if not self._sdl_exe:
            return False
        runs = self._sdl_exe.parent / "Launcher" / "App" / "Data" / "Runs"
        try:
            # 目录增删时才重新选最新一局。日志可能稍晚才出现或写完。
            mtime = runs.stat().st_mtime_ns
            if self._runs_mtime != mtime:
                self._last_run = max(
                    (d for d in runs.iterdir() if len(d.name) == 32 and d.is_dir()),
                    key=lambda d: os.path.getctime(d), default=None,
                )
                self._runs_mtime = mtime
            run = self._last_run
            if run is None:
                return False
            with (run / "lan-native.json").open("rb") as stream:
                record = json.loads(stream.read(4096))
            if not isinstance(record, dict) or record.get("runId") != run.name:
                return False
            pid = record.get("pid")
            if type(pid) is not int or pid <= 0:
                return False
            # lan-native 的 creation 是以 1601 年为起点的 Windows FILETIME。
            created_ns = (int(record["creation"]) - 116444736000000000) * 100
            if not self._launch_ns <= created_ns <= time.time_ns():
                return False
            with (run / "lan-steam.log").open("rb") as stream:
                if not re.search(rb"LANSTEAM\|PAD_SDL init=1(?:\s|$)", stream.read(4096)):
                    return False
            return _running_target(self._sdl_exe.name, pid=pid).casefold() == "nightreign.exe"
        except (OSError, KeyError, TypeError, ValueError, RecursionError):
            return False

    def _spawn(self, exe_path: str, env: dict[str, str]) -> None:
        # 避免外部启动器继承 PyInstaller 设置的 DLL 搜索路径。
        previous = _get_dll_directory() if getattr(sys, "frozen", False) else None
        if previous:
            _set_dll_directory(None)
        try:
            self._launcher = subprocess.Popen(
                [exe_path], cwd=os.path.dirname(exe_path), env=env, shell=False
            )
        finally:
            if previous:
                _set_dll_directory(previous)

    def launch(
        self, config_root: str, loaded: str = "", *, exe_path: str, preview: bool = False,
        start_press: bool = False, standard_notice: str = "", commit_guard=nullcontext,
    ) -> tuple[bool, str]:
        try:
            if self._launcher is not None and self._launcher.poll() is None:
                return False, "基米包启动器已在运行，请先退出再试。"
            exe_path = validate_hajimi_exe(exe_path)
            running = _running_target(os.path.basename(exe_path))
            if running:
                return False, f"{running} 已在运行，请先退出启动器和游戏再试。"

            env = os.environ.copy()
            if standard_notice:
                if preview:
                    return True, (
                        f"启动器：{exe_path}\n{standard_notice}\n"
                        "仅检测到第三方手柄，本次普通启动，不添加 SDL 手柄映射。"
                    )
                message = "已请求普通启动，未添加 SDL 手柄映射。"
            else:
                layout = read_current_layout(config_root, loaded)
                use_start_press = start_press and layout.supports_start_press
                _check_environment(env, start_press=use_start_press)
                if use_start_press:
                    try:
                        env["SDL3_DYNAMIC_API"] = verified_pulse_library()
                    except (OSError, ValueError) as exc:
                        return False, f"{exc} 可改用静态映射启动。"
                    env["SCS_START_PRESS"] = render_start_press(layout.start_press_sources)
                    env["SDL_GAMECONTROLLERCONFIG"] = layout.start_press_mapping
                    message = f"已向启动器传递 SDL 映射。{layout.start_press_notice()}"
                else:
                    env["SDL_GAMECONTROLLERCONFIG"] = layout.mapping
                    message = (
                        f"已向启动器传递静态 SDL 映射（转换 {layout.converted} 项）。"
                        f"{STATIC_LIMITS}请在基米包选择局域网模式。"
                    )
                if preview:
                    return True, f"启动器：{exe_path}\n{layout.summary(start_press=start_press)}"
            with commit_guard():
                started_ns = time.time_ns()
                try:
                    self._spawn(exe_path, env)
                except FileNotFoundError:
                    return False, f"找不到基米包启动器，请点击「选择路径」重新选择。\n{exe_path}"
                self._sdl_exe = None if standard_notice else Path(exe_path)
                self._launch_ns = started_ns
                self._runs_mtime = -1
                self.status = message
            return True, message
        except Exception as exc:
            action = "预览" if preview else "启动"
            return False, f"基米包{action}失败，{exc}"
