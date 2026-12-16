"""独立无窗口 Steam「游戏中」状态守护子进程 (core/ingame_worker.py)。

职责：
1. 启动时立即注入环境变量 SteamAppId / SteamGameId。
2. 优先调用本机已安装正版游戏目录中的官方签名 steam_api64.dll (SteamAPI_InitFlat / SteamAPI_Init)，
   备选直连 <steam_root>/steamclient64.dll (ISteamClient::CreateSteamPipe + ConnectToGlobalUser)，
   使本地 Steam 客户端将当前账号状态设为对应游戏的绿色「游戏中」。
3. 内置 Win32 内核句柄看门狗 (OpenProcess + WaitForSingleObject) 与 stdin 管道 EOF 监听：
   父进程一旦退出或下发停止指令，0ms 唤醒并执行 Shutdown / ReleasePipe，100% 杜绝僵尸进程卡状态。
"""

from __future__ import annotations

import argparse
import ctypes
import glob
import os
import signal
import sys
import threading
import time
import winreg
from typing import Callable, Optional

SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102

_UNOFFICIAL_DLL_MARKERS = ("kaldaien", "specialk", "goldberg", "smartsteamemu", "ali213", "codex")


def _is_registry_running(app_id: int) -> bool:
    """检查注册表中 Steam 是否已将该 AppID 标记为正在运行。"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            val, _ = winreg.QueryValueEx(k, "RunningAppID")
            if int(val) == app_id:
                return True
    except OSError:
        pass

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, rf"Software\Valve\Steam\Apps\{app_id}"
        ) as k:
            val, _ = winreg.QueryValueEx(k, "Running")
            if int(val) == 1:
                return True
    except OSError:
        pass
    return False


def _wait_registry_confirm(app_id: int, timeout_sec: float = 0.45) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if _is_registry_running(app_id):
            return True
        time.sleep(0.03)
    return _is_registry_running(app_id)


def _discover_official_steam_api64_dlls(
    steam_root: str, dll_hint: str = ""
) -> list[str]:
    """搜索本机 Steam 库中的官方签名 steam_api64.dll 候选路径。"""
    candidates: list[str] = []
    if dll_hint and os.path.isfile(dll_hint):
        candidates.append(dll_hint)

    lib_roots = [steam_root]
    lf_vdf = os.path.join(steam_root, "steamapps", "libraryfolders.vdf")
    if os.path.isfile(lf_vdf):
        try:
            with open(lf_vdf, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if '"path"' in line.lower():
                        parts = line.split('"')
                        if len(parts) >= 4:
                            p = os.path.normpath(parts[3].replace("\\\\", "\\"))
                            if os.path.isdir(p) and p not in lib_roots:
                                lib_roots.append(p)
        except OSError:
            pass

    for lib in lib_roots:
        common_dir = os.path.join(lib, "steamapps", "common")
        if not os.path.isdir(common_dir):
            continue
        # 先扫浅层再扫深层，收集最多 6 个干净候选即可，保证毫秒级启动
        for pattern in (
            os.path.join(common_dir, "*", "steam_api64.dll"),
            os.path.join(common_dir, "*", "*", "steam_api64.dll"),
            os.path.join(common_dir, "*", "*", "*", "steam_api64.dll"),
            os.path.join(common_dir, "*", "**", "steam_api64.dll"),
        ):
            for path in glob.glob(pattern, recursive=("**" in pattern)):
                low = path.casefold()
                if any(m in low for m in _UNOFFICIAL_DLL_MARKERS):
                    continue
                if path not in candidates:
                    candidates.append(path)
                if len(candidates) >= 6:
                    return candidates
    return candidates


def _try_init_via_steam_api64(
    app_id: int, steam_root: str, dll_hint: str = ""
) -> Optional[tuple[str, Callable[[], None]]]:
    """尝试通过官方 steam_api64.dll 初始化会话。"""
    dll_paths = _discover_official_steam_api64_dlls(steam_root, dll_hint)
    if not dll_paths:
        return None

    added_dirs: list[Any] = []
    if os.path.isdir(steam_root) and hasattr(os, "add_dll_directory"):
        try:
            added_dirs.append(os.add_dll_directory(steam_root))
        except OSError:
            pass

    for dll_path in dll_paths:
        dll_dir = os.path.dirname(dll_path)
        dir_cookie = None
        if hasattr(os, "add_dll_directory") and os.path.isdir(dll_dir):
            try:
                dir_cookie = os.add_dll_directory(dll_dir)
            except OSError:
                dir_cookie = None

        try:
            api_dll = ctypes.CDLL(dll_path)
            shutdown_fn = getattr(api_dll, "SteamAPI_Shutdown", None)
            if shutdown_fn is not None:
                shutdown_fn.argtypes = []
                shutdown_fn.restype = None

            inited = False
            init_flat = getattr(api_dll, "SteamAPI_InitFlat", None)
            if init_flat is not None:
                init_flat.argtypes = [ctypes.c_char_p]
                init_flat.restype = ctypes.c_int
                err_buf = ctypes.create_string_buffer(1024)
                rc = init_flat(err_buf)
                inited = rc == 0
            else:
                init_legacy = getattr(api_dll, "SteamAPI_Init", None)
                if init_legacy is not None:
                    init_legacy.argtypes = []
                    init_legacy.restype = ctypes.c_bool
                    inited = bool(init_legacy())

            if inited:
                if _wait_registry_confirm(app_id, timeout_sec=0.4):
                    def _cleanup(fn: Any = shutdown_fn, _dll: Any = api_dll) -> None:
                        if fn is not None:
                            try:
                                fn()
                            except Exception:
                                pass

                    return (f"steam_api64:{os.path.basename(dll_dir)}", _cleanup)
                # 若该 DLL 绑定了固定游戏 ID 未能激活目标 AppID，立即释放重试下一个或回退 steamclient64
                if shutdown_fn is not None:
                    try:
                        shutdown_fn()
                    except Exception:
                        pass
        except OSError:
            if dir_cookie is not None:
                try:
                    dir_cookie.close()
                except Exception:
                    pass
            continue

    return None


def _try_init_via_steamclient64(
    app_id: int, steam_root: str
) -> Optional[tuple[str, Callable[[], None]]]:
    """直接调用 <steam_root>/steamclient64.dll 的 ISteamClient 虚表建立本地 IPC 管道。"""
    sc_dll_path = os.path.join(steam_root, "steamclient64.dll")
    if not os.path.isfile(sc_dll_path):
        return None

    if hasattr(os, "add_dll_directory") and os.path.isdir(steam_root):
        try:
            os.add_dll_directory(steam_root)
        except OSError:
            pass

    for dep in ("tier0_s64.dll", "vstdlib_s64.dll"):
        dep_path = os.path.join(steam_root, dep)
        if os.path.isfile(dep_path):
            try:
                ctypes.CDLL(dep_path)
            except OSError:
                pass

    try:
        sc_dll = ctypes.CDLL(sc_dll_path)
        create_iface = sc_dll.CreateInterface
        create_iface.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
        create_iface.restype = ctypes.c_void_p
    except (OSError, AttributeError):
        return None

    client_ptr: Optional[int] = None
    used_ver = ""
    err_code = ctypes.c_int(0)
    for ver in (
        b"SteamClient021",
        b"SteamClient020",
        b"SteamClient019",
        b"SteamClient018",
        b"SteamClient017",
    ):
        ptr = create_iface(ver, ctypes.byref(err_code))
        if ptr:
            client_ptr = ptr
            used_ver = ver.decode("ascii")
            break

    if not client_ptr:
        return None

    # ISteamClient MSVC x64 vtable:
    # [0] HSteamPipe CreateSteamPipe()
    # [1] bool BReleaseSteamPipe(HSteamPipe)
    # [2] HSteamUser ConnectToGlobalUser(HSteamPipe)
    # [4] void ReleaseUser(HSteamPipe, HSteamUser)
    vtable = ctypes.cast(
        client_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
    ).contents

    fn_create_pipe = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p)(vtable[0])
    fn_release_pipe = ctypes.CFUNCTYPE(
        ctypes.c_bool, ctypes.c_void_p, ctypes.c_int32
    )(vtable[1])
    fn_connect_user = ctypes.CFUNCTYPE(
        ctypes.c_int32, ctypes.c_void_p, ctypes.c_int32
    )(vtable[2])
    fn_release_user = ctypes.CFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32
    )(vtable[4])

    pipe = int(fn_create_pipe(client_ptr))
    if not pipe:
        return None

    user = int(fn_connect_user(client_ptr, pipe))
    if not user:
        try:
            fn_release_pipe(client_ptr, pipe)
        except Exception:
            pass
        return None

    _wait_registry_confirm(app_id, timeout_sec=0.35)

    def _cleanup(
        _dll: Any = sc_dll,
        _client: int = client_ptr,
        _pipe: int = pipe,
        _user: int = user,
        _rel_u: Any = fn_release_user,
        _rel_p: Any = fn_release_pipe,
    ) -> None:
        try:
            if _user:
                _rel_u(_client, _pipe, _user)
        except Exception:
            pass
        try:
            if _pipe:
                _rel_p(_client, _pipe)
        except Exception:
            pass

    return (f"steamclient64:{used_ver}", _cleanup)


def main() -> int:
    parser = argparse.ArgumentParser(description="Steam In-Game Status Worker")
    parser.add_argument("--appid", required=True, type=int, help="Target Steam AppID")
    parser.add_argument("--parent-pid", required=True, type=int, help="Parent PID")
    parser.add_argument("--steam-root", default=r"F:\Steam", help="Steam root directory")
    parser.add_argument("--dll-hint", default="", help="Optional steam_api64.dll path")
    args = parser.parse_args()

    if args.appid <= 0:
        sys.stdout.write("ERR invalid_appid\n")
        sys.stdout.flush()
        return 1

    # 必须在加载任何 Steam DLL 前设置环境变量
    app_id_str = str(args.appid)
    os.environ["SteamAppId"] = app_id_str
    os.environ["SteamGameId"] = app_id_str

    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CreateEventW.restype = ctypes.c_void_p
    kernel32.SetEvent.argtypes = [ctypes.c_void_p]
    kernel32.SetEvent.restype = ctypes.c_int
    kernel32.WaitForMultipleObjects.argtypes = [
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_int,
        ctypes.c_uint32,
    ]
    kernel32.WaitForMultipleObjects.restype = ctypes.c_uint32
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int

    h_parent = kernel32.OpenProcess(SYNCHRONIZE, 0, args.parent_pid)
    if not h_parent:
        # 父进程已不存在，直接退出防残留
        return 0

    h_quit_event = kernel32.CreateEventW(None, 1, 0, None)
    stop_event = threading.Event()

    def _trigger_stop() -> None:
        stop_event.set()
        if h_quit_event:
            try:
                kernel32.SetEvent(h_quit_event)
            except Exception:
                pass

    def _on_signal(_signum: int, _frame: Any) -> None:
        _trigger_stop()

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass

    def _stdin_watcher() -> None:
        try:
            while not stop_event.is_set():
                line = sys.stdin.readline()
                if not line or line.strip().lower() in ("quit", "exit", "stop", "q"):
                    _trigger_stop()
                    break
        except Exception:
            _trigger_stop()

    watcher_thread = threading.Thread(target=_stdin_watcher, daemon=True)
    watcher_thread.start()

    cleanup_fn: Optional[Callable[[], None]] = None
    try:
        # 优先使用官方签名 steam_api64.dll，失败则自动无缝回退 steamclient64.dll
        init_res = _try_init_via_steam_api64(
            args.appid, args.steam_root, args.dll_hint
        )
        if init_res is None:
            init_res = _try_init_via_steamclient64(args.appid, args.steam_root)

        if init_res is None:
            sys.stdout.write("ERR ipc_init_failed\n")
            sys.stdout.flush()
            return 2

        method_desc, cleanup_fn = init_res
        sys.stdout.write(f"READY method={method_desc} appid={args.appid}\n")
        sys.stdout.flush()

        # 双重内核句柄零 CPU 看门狗：同时等待父进程句柄与退出事件，任一触发 0ms 立即唤醒释放管道
        if h_quit_event and not stop_event.is_set():
            wait_handles = (ctypes.c_void_p * 2)(h_parent, h_quit_event)
            kernel32.WaitForMultipleObjects(2, wait_handles, 0, 0xFFFFFFFF)

        return 0
    finally:
        if cleanup_fn is not None:
            try:
                cleanup_fn()
            except Exception:
                pass
        if h_quit_event:
            try:
                kernel32.CloseHandle(h_quit_event)
            except Exception:
                pass
        if h_parent:
            try:
                kernel32.CloseHandle(h_parent)
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
