"""Steam 本地协议静默下发与「游戏中」状态子进程生命周期管理器 (core/steam_ipc.py)。"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import queue
import re
import subprocess
import sys
import threading
import time
import winreg
from typing import Optional

_SAFE_TARGET_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
EXCLUDED_INGAME_APP_IDS = frozenset({"0", "413080", "443510", "769", "241100", "413090"})

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JobObjectExtendedLimitInformation = 9


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _create_kill_on_close_job() -> Optional[int]:
    """创建带 JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE 的 Win32 内核作业对象，作为父进程强杀时的内核级防僵尸双保险。"""
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL

        h_job = kernel32.CreateJobObjectW(None, None)
        if not h_job:
            return None

        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            h_job,
            JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(h_job)
            return None
        return int(h_job)
    except Exception:
        return None


def _assign_pid_to_job(h_job: Optional[int], proc_handle_int: int) -> None:
    if not h_job or not proc_handle_int:
        return
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject(h_job, proc_handle_int)
    except Exception:
        pass


def resolve_steam_exe(steam_root: str) -> str:
    """解析本机 steam.exe 绝对路径。"""
    cand = os.path.join(steam_root, "steam.exe")
    if os.path.isfile(cand):
        return cand
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            val, _ = winreg.QueryValueEx(k, "SteamExe")
            if isinstance(val, str) and val.strip():
                norm = os.path.normpath(val.strip())
                if os.path.isfile(norm):
                    return norm
    except OSError:
        pass
    return cand


def dispatch_force_input_appid(
    steam_root: str,
    target_id: str,
    *,
    wait_completion: bool = False,
    wait_timeout: float = 1.5,
) -> tuple[bool, str]:
    """静默下发 steam://forceinputappid/<target_id>，绝不弹窗、绝不抢夺前台窗口焦点。"""
    tid = str(target_id or "").strip()
    if not tid or not _SAFE_TARGET_ID_RE.fullmatch(tid):
        return (False, f"无效的 forceinputappid 目标参数: {tid!r}")

    steam_exe = resolve_steam_exe(steam_root)
    if not os.path.isfile(steam_exe):
        return (False, f"未找到 Steam 主程序: {steam_exe}")

    url = f"steam://forceinputappid/{tid}"
    try:
        proc = subprocess.Popen(
            [steam_exe, url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
            close_fds=True,
        )
        if wait_completion:
            try:
                proc.wait(timeout=max(0.1, float(wait_timeout)))
            except Exception:
                pass
        else:
            # 后台异步回收转发器子进程退出码，既不阻塞 UI 又避免 ResourceWarning
            def _reap(p: subprocess.Popen[bytes]) -> None:
                try:
                    p.wait(timeout=8.0)
                except Exception:
                    pass

            threading.Thread(target=_reap, args=(proc,), daemon=True).start()
        return (True, url)
    except OSError as exc:
        return (False, f"下发 Steam 控制指令失败: {exc}")


def is_app_running_in_steam_registry(app_id: str) -> bool:
    """检查注册表 HKCU\\Software\\Valve\\Steam\\Apps\\<app_id>\\Running 是否已经为 1。"""
    aid = str(app_id or "").strip()
    if not aid.isdigit():
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, rf"Software\Valve\Steam\Apps\{aid}"
        ) as k:
            val, _ = winreg.QueryValueEx(k, "Running")
            if int(val) == 1:
                return True
    except OSError:
        pass
    return False


def _resolve_consoleless_python_exe() -> str:
    """获取用于运行后台 worker 的 python.exe (配合 CREATE_NO_WINDOW)。"""
    cur = sys.executable
    base_dir = os.path.dirname(cur)
    py_exe = os.path.join(base_dir, "python.exe")
    if os.path.isfile(py_exe):
        return py_exe
    return cur


class SteamInGameManager:
    """管理 core/ingame_worker.py 无窗口子进程的启动、切换与优雅销毁。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._active_app_id: str = ""
        self._active_name: str = ""
        self._job_handle: Optional[int] = _create_kill_on_close_job()
        self._reaper_threads: list[threading.Thread] = []

    def get_active_info(self) -> tuple[str, str]:
        """返回 (ingame_active_app_id, ingame_active_name)；若未模拟或进程已退出则返回 ("", "")。"""
        with self._lock:
            if self._proc is not None and self._proc.poll() is not None:
                self._proc = None
                self._active_app_id = ""
                self._active_name = ""
            return (self._active_app_id, self._active_name)

    def _join_reapers(self, timeout: float = 2.0) -> None:
        with self._lock:
            alive = [t for t in self._reaper_threads if t.is_alive()]
            self._reaper_threads = alive
        deadline = time.monotonic() + timeout
        for t in alive:
            if t is threading.current_thread():
                continue
            rem = max(0.05, deadline - time.monotonic())
            t.join(timeout=rem)
        with self._lock:
            self._reaper_threads = [t for t in self._reaper_threads if t.is_alive()]

    def stop(self, wait: bool = False) -> None:
        """终止当前正在运行的 ingame_worker 子进程。

        Args:
            wait: False (默认，UI 交互场景) 时立即发送 quit 并在后台守护线程异步回收子进程，主线程 < 5ms 返回；
                  True (程序退出 shutdown 场景) 时同步等待子进程彻底退出以保证 100% 稳妥清理。
        """
        with self._lock:
            proc = self._proc
            self._proc = None
            self._active_app_id = ""
            self._active_name = ""
            self._reaper_threads = [t for t in self._reaper_threads if t.is_alive()]

        if proc is None:
            if wait:
                self._join_reapers(timeout=2.0)
            return

        # 第一时间向 worker 发送退出信号并关闭 stdin，触发子进程立即执行 SteamAPI_Shutdown
        if proc.poll() is None and proc.stdin is not None:
            try:
                proc.stdin.write("quit\n")
                proc.stdin.flush()
                proc.stdin.close()
            except OSError:
                pass

        def _finalize_proc(p: subprocess.Popen[str]) -> None:
            try:
                if p.poll() is None:
                    try:
                        p.wait(timeout=1.8)
                    except subprocess.TimeoutExpired:
                        try:
                            p.terminate()
                        except Exception:
                            pass
                        try:
                            p.wait(timeout=0.5)
                        except Exception:
                            try:
                                p.kill()
                            except Exception:
                                pass
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
            finally:
                for pipe in (p.stdin, p.stdout, p.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except Exception:
                            pass

        if wait:
            _finalize_proc(proc)
            self._join_reapers(timeout=2.0)
        else:
            reaper = threading.Thread(
                target=_finalize_proc,
                args=(proc,),
                name="SteamInGameReaper",
                daemon=True,
            )
            with self._lock:
                self._reaper_threads.append(reaper)
            reaper.start()

    def sync_state(
        self,
        *,
        control_mode: str,
        target_app_id: str,
        game_name: str,
        auto_set_ingame_status: bool,
        steam_root: str,
    ) -> tuple[str, str]:
        """根据当前开关与控制权状态，自动启动、切换或关闭「Steam 游戏中」子进程。"""
        tid = str(target_app_id or "").strip()
        should_simulate = (
            bool(auto_set_ingame_status)
            and control_mode == "software"
            and tid.isdigit()
            and int(tid) > 0
            and tid not in EXCLUDED_INGAME_APP_IDS
        )

        if not should_simulate:
            self.stop()
            return ("", "")

        with self._lock:
            # 若同一游戏的模拟进程已在稳定运行，直接复用不重启
            if (
                self._proc is not None
                and self._proc.poll() is None
                and self._active_app_id == tid
            ):
                if game_name:
                    self._active_name = game_name
                return (self._active_app_id, self._active_name)

        # 需要切换游戏或新启动：先停掉旧 worker
        self.stop()

        with self._lock:
            # 启动前检查用户是否已经打开了真实游戏本体
            if is_app_running_in_steam_registry(tid):
                return ("", "")

            if getattr(sys, "frozen", False):
                cmd = [
                    sys.executable,
                    "--ingame-worker",
                    "--appid",
                    tid,
                    "--parent-pid",
                    str(os.getpid()),
                    "--steam-root",
                    steam_root,
                ]
            else:
                worker_script = os.path.join(
                    os.path.dirname(os.path.abspath(__file__)), "ingame_worker.py"
                )
                if not os.path.isfile(worker_script):
                    return ("", "")

                py_exe = _resolve_consoleless_python_exe()
                cmd = [
                    py_exe,
                    worker_script,
                    "--appid",
                    tid,
                    "--parent-pid",
                    str(os.getpid()),
                    "--steam-root",
                    steam_root,
                ]

            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    close_fds=True,
                )
            except OSError:
                return ("", "")

            # 绑定到内核级 KILL_ON_JOB_CLOSE 作业对象
            proc_handle = int(getattr(proc, "_handle", 0))
            _assign_pid_to_job(self._job_handle, proc_handle)

            # 带超时读取首行握手状态，防止异常卡住主线程
            handshake_q: queue.Queue[str] = queue.Queue(maxsize=1)

            def _read_first_line(p: subprocess.Popen[str]) -> None:
                try:
                    if p.stdout is not None:
                        handshake_q.put(p.stdout.readline().strip())
                    else:
                        handshake_q.put("")
                except Exception:
                    handshake_q.put("")

            threading.Thread(target=_read_first_line, args=(proc,), daemon=True).start()

            try:
                first_line = handshake_q.get(timeout=2.5)
            except queue.Empty:
                first_line = ""

            if first_line.startswith("READY") and proc.poll() is None:
                self._proc = proc
                self._active_app_id = tid
                self._active_name = game_name or f"AppID {tid}"
                return (self._active_app_id, self._active_name)

            # 握手未通过，彻底回收子进程
            self._proc = proc
            self.stop(wait=False)
            return ("", "")

    def close(self) -> None:
        self.stop(wait=True)
        with self._lock:
            if self._job_handle:
                try:
                    ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(self._job_handle))
                except Exception:
                    pass
                self._job_handle = None
