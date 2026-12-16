"""轻量级 Steam 手柄方案手动切换器 — 主程序集成入口 (main.py)。

职责：
1. 兼容 pythonw.exe 无控制台环境：入口第一时间兜底重定向为 None 的标准流至 os.devnull。
2. 单实例互斥与跨进程零 CPU 唤醒：通过 Win32 命名互斥体 (Local\\SteamControllerSwitcher_M3_Singleton)
   与命名自动重置事件 (Local\\SteamControllerSwitcher_M3_ShowEvent)，二次双击启动时自动唤醒并置顶已运行实例。
3. 组装启动流程：高 DPI 感知 -> BackendService -> MainWindow & TrayIcon -> 信号与异常退出全路径清理兜底。
"""

from __future__ import annotations

import os
import sys


def _ensure_safe_std_streams() -> None:
    """在 pythonw.exe / PyInstaller --noconsole 无控制台环境下，仅当流为 None 时兜底指向 os.devnull。

    注意：当主程序以 subprocess.Popen(..., stdin=PIPE, stdout=PIPE) 拉起 --ingame-worker 子进程时，
    stdin/stdout 为有效管道而非 None，绝不能覆盖非 None 的流对象。
    """
    if sys.stdin is None:
        try:
            sys.stdin = open(os.devnull, "r", encoding="utf-8", errors="replace")
        except OSError:
            pass
    if sys.stdout is None:
        try:
            sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
        except OSError:
            pass
    if sys.stderr is None:
        try:
            sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")
        except OSError:
            pass


_ensure_safe_std_streams()

if not getattr(sys, "frozen", False):
    _PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
    if _PROJECT_ROOT not in sys.path:
        sys.path.insert(0, _PROJECT_ROOT)

import argparse
import ctypes
from ctypes import wintypes
import signal
import threading
from typing import Any, Callable, Optional

SINGLETON_MUTEX_NAME = r"Local\SteamControllerSwitcher_M3_Singleton"
SINGLETON_SHOW_EVENT_NAME = r"Local\SteamControllerSwitcher_M3_ShowEvent"

ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0 = 0x00000000
INFINITE = 0xFFFFFFFF
ASFW_ANY = 0xFFFFFFFF


class SingleInstanceGuard:
    """Win32 命名互斥体 + 命名内核事件单实例守卫（0% 空闲 CPU 跨进程窗口唤醒）。"""

    def __init__(
        self,
        mutex_name: str = SINGLETON_MUTEX_NAME,
        show_event_name: str = SINGLETON_SHOW_EVENT_NAME,
    ) -> None:
        self.mutex_name = mutex_name
        self.show_event_name = show_event_name

        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._configure_win32_signatures()

        self._h_mutex: int = 0
        self._h_show_event: int = 0
        self._h_stop_event: int = 0
        self._wake_thread: Optional[threading.Thread] = None
        self._closed: bool = False

    def _configure_win32_signatures(self) -> None:
        self._kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        self._kernel32.CreateMutexW.restype = wintypes.HANDLE

        self._kernel32.CreateEventW.argtypes = [
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        self._kernel32.CreateEventW.restype = wintypes.HANDLE

        self._kernel32.SetEvent.argtypes = [wintypes.HANDLE]
        self._kernel32.SetEvent.restype = wintypes.BOOL

        self._kernel32.ResetEvent.argtypes = [wintypes.HANDLE]
        self._kernel32.ResetEvent.restype = wintypes.BOOL

        self._kernel32.WaitForMultipleObjects.argtypes = [
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        self._kernel32.WaitForMultipleObjects.restype = wintypes.DWORD

        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.restype = wintypes.BOOL

        self._user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
        self._user32.AllowSetForegroundWindow.restype = wintypes.BOOL

    def acquire_or_notify_existing(self) -> bool:
        """尝试获取单实例锁。

        若当前为首个实例则返回 True；
        若检测到已有实例运行，则授予前台激活权限并触发 ShowEvent 唤醒已有实例主面板，随后返回 False。
        """
        h_show = self._kernel32.CreateEventW(None, False, False, self.show_event_name)
        self._h_show_event = int(h_show) if h_show else 0

        ctypes.set_last_error(0)
        h_mtx = self._kernel32.CreateMutexW(None, False, self.mutex_name)
        last_err = ctypes.get_last_error()
        self._h_mutex = int(h_mtx) if h_mtx else 0

        if self._h_mutex and last_err == ERROR_ALREADY_EXISTS:
            # 授予已在运行的旧实例将窗口置顶到前台的权限，并触发唤醒事件
            try:
                self._user32.AllowSetForegroundWindow(ASFW_ANY)
            except Exception:
                pass
            if self._h_show_event:
                try:
                    self._kernel32.SetEvent(wintypes.HANDLE(self._h_show_event))
                except Exception:
                    pass
            self.close()
            return False

        # 当前为首个主实例：清理可能残留的事件信号并创建本地退出事件
        if self._h_show_event:
            try:
                self._kernel32.ResetEvent(wintypes.HANDLE(self._h_show_event))
            except Exception:
                pass

        h_stop = self._kernel32.CreateEventW(None, True, False, None)
        self._h_stop_event = int(h_stop) if h_stop else 0
        return True

    def start_wake_listener(self, on_wake: Callable[[], None]) -> None:
        """启动内核事件阻塞监听线程（空闲时 0.00% CPU，收到二次启动信号立即回调 on_wake）。"""
        if not self._h_show_event or not self._h_stop_event:
            return
        if self._wake_thread is not None and self._wake_thread.is_alive():
            return

        h_show = self._h_show_event
        h_stop = self._h_stop_event

        def _wait_loop() -> None:
            handles = (wintypes.HANDLE * 2)(
                wintypes.HANDLE(h_show),
                wintypes.HANDLE(h_stop),
            )
            while not self._closed:
                rc = self._kernel32.WaitForMultipleObjects(2, handles, False, INFINITE)
                if rc == WAIT_OBJECT_0:
                    if not self._closed:
                        try:
                            on_wake()
                        except Exception:
                            pass
                else:
                    # WAIT_OBJECT_0 + 1 (stop_event) 或句柄关闭异常，立即退出线程
                    break

        self._wake_thread = threading.Thread(
            target=_wait_loop,
            name="SteamCtrlSingletonWakeThread",
            daemon=True,
        )
        self._wake_thread.start()

    def close(self) -> None:
        """幂等停止唤醒监听线程并释放所有内核句柄。"""
        if self._closed:
            return
        self._closed = True

        if self._h_stop_event:
            try:
                self._kernel32.SetEvent(wintypes.HANDLE(self._h_stop_event))
            except Exception:
                pass

        if (
            self._wake_thread is not None
            and self._wake_thread.is_alive()
            and threading.current_thread() is not self._wake_thread
        ):
            self._wake_thread.join(timeout=1.0)
        self._wake_thread = None

        for attr in ("_h_stop_event", "_h_show_event", "_h_mutex"):
            handle_val = getattr(self, attr, 0)
            if handle_val:
                try:
                    self._kernel32.CloseHandle(wintypes.HANDLE(handle_val))
                except Exception:
                    pass
                setattr(self, attr, 0)


def parse_cli_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    """解析启动命令行参数。"""
    parser = argparse.ArgumentParser(
        prog="SteamControllerSwitcher",
        allow_abbrev=False,
        description="轻量级 Steam 手柄方案手动切换器 (Material 3 Expressive)",
    )
    parser.add_argument(
        "--tray",
        action="store_true",
        help="启动后默认隐藏主面板并驻留系统托盘",
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="等同于 --tray，启动后默认隐藏在系统托盘",
    )
    parser.add_argument(
        "--settings",
        default=None,
        help="可选自定义 settings.json 路径",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    """组装并运行 Steam 手柄方案手动切换器。"""
    _ensure_safe_std_streams()

    raw_argv = sys.argv[1:] if argv is None else list(argv)
    if raw_argv[:1] == ["--ingame-worker"]:
        orig_argv = list(sys.argv)
        try:
            sys.argv = [sys.argv[0]] + raw_argv[1:]
            from core.ingame_worker import main as worker_main

            return int(worker_main())
        finally:
            sys.argv = orig_argv

    # 在导入后端或 UI 之前拒绝未知参数，旧版子进程命令不得启动主程序。
    args = parse_cli_args(raw_argv)
    import tkinter as tk
    from core.backend_service import BackendService
    from ui import MainWindow, TrayIcon, enable_high_dpi_awareness

    # 1. 开启 Windows Per-Monitor v2 高 DPI 感知
    enable_high_dpi_awareness()
    start_in_tray = bool(args.tray or args.minimized)

    # 2. 单实例互斥锁检查：若已有实例在运行，自动通知旧实例弹出并置顶主窗口后静默退出
    guard = SingleInstanceGuard()
    if not guard.acquire_or_notify_existing():
        return 0

    backend: Optional[BackendService] = None
    tray: Optional[TrayIcon] = None
    app: Optional[MainWindow] = None
    ctrl_handler_ref: Any = None
    kernel32_ctrl: Any = None
    cleanup_lock = threading.Lock()
    cleaned_up = False

    def _idempotent_cleanup() -> None:
        nonlocal cleaned_up
        with cleanup_lock:
            if cleaned_up:
                return
            cleaned_up = True

        guard.close()
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        if backend is not None:
            try:
                backend.shutdown()
            except Exception:
                pass

    try:
        # 3. 初始化并启动后端核心服务
        backend = BackendService(settings_path=args.settings)
        backend.start()

        # 4. 初始化主窗口（若带 --tray / --minimized 启动，首帧即保持隐藏零闪烁）
        tk_root = tk.Tk()
        if start_in_tray:
            tk_root.withdraw()

        def _report_tk_callback_exception(
            _exc_type: Any, _exc_val: Any, _exc_tb: Any
        ) -> None:
            # 防止 pythonw 无控制台下任何意外 Tk 回调异常导致未处理崩溃
            pass

        tk_root.report_callback_exception = _report_tk_callback_exception

        app = MainWindow(backend, root=tk_root)
        tray = TrayIcon(
            on_show_window=app.show_and_focus,
            on_hand_back=app.hand_back_from_tray,
            on_activate_profile=app.activate_profile_from_tray,
            on_exit=app.request_exit,
            get_xinput_profiles=lambda: backend.get_profiles(force_refresh=False),
        )
        app.attach_tray(tray)
        tray.start()

        if start_in_tray:
            app.hide_to_tray()

        # 5. 启动单实例二次双击唤醒监听
        guard.start_wake_listener(app.show_and_focus)

        # 6. 注册 SIGINT / SIGTERM / SIGBREAK 与 Win32 控制台/关机事件优雅退出兜底
        def _request_graceful_shutdown(*_ignored: Any) -> None:
            if app is not None:
                try:
                    app.request_exit()
                    return
                except Exception:
                    pass
            _idempotent_cleanup()

        for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            sig_val = getattr(signal, sig_name, None)
            if sig_val is not None:
                try:
                    signal.signal(sig_val, _request_graceful_shutdown)
                except (ValueError, OSError):
                    pass

        if sys.platform == "win32":
            try:
                kernel32_ctrl = ctypes.WinDLL("kernel32", use_last_error=True)
                HANDLER_ROUTINE = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

                def _win32_ctrl_handler(ctrl_type: int) -> bool:
                    # 0=CTRL_C, 1=CTRL_BREAK, 2=CTRL_CLOSE, 5=CTRL_LOGOFF, 6=CTRL_SHUTDOWN
                    if ctrl_type in (0, 1):
                        _request_graceful_shutdown()
                        return True
                    if ctrl_type in (2, 5, 6):
                        _request_graceful_shutdown()
                        _idempotent_cleanup()
                        return True
                    return False

                ctrl_handler_ref = HANDLER_ROUTINE(_win32_ctrl_handler)
                kernel32_ctrl.SetConsoleCtrlHandler.argtypes = [
                    HANDLER_ROUTINE,
                    wintypes.BOOL,
                ]
                kernel32_ctrl.SetConsoleCtrlHandler.restype = wintypes.BOOL
                kernel32_ctrl.SetConsoleCtrlHandler(ctrl_handler_ref, True)
            except Exception:
                ctrl_handler_ref = None

        # 7. 进入 Tkinter 主事件循环
        app.run()
        return 0
    finally:
        if ctrl_handler_ref is not None and kernel32_ctrl is not None:
            try:
                kernel32_ctrl.SetConsoleCtrlHandler(ctrl_handler_ref, False)
            except Exception:
                pass
        _idempotent_cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
