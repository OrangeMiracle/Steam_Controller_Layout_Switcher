"""「基米包手柄方案兼容」独立可插拔守护模块 (core/launcher_compat_guard.py — v1.3)。

设计背景（来自 NightreignModLauncher.Infrastructure.dll -> LanSteamInputGuard 逆向分析）：
外部局域网启动器不会在游戏过程中循环刷指令，而是在游戏生命周期头尾各主动发送一次 Steam URL：
1. 点击「局域网启动」进游戏瞬间：LanSteamInputGuard::Force() 发送 steam://forceinputappid/2622380
   -> 若用户已在本软件挂载了纯 XInput 代理槽位（如 #400），该外部指令会把配置顶回原版 SIAPI 槽位（导致 L4/R4 失效）；
2. 退出游戏 5 秒后：LanSteamInputGuard::Release() 发送 steam://forceinputappid/0。

职责与解耦约束：
- 完全独立于 BackendService 与 ConsoleLogWatcher，通过注入回调解耦，支持设置页实时热开关 (enabled: bool)。
- 当 enabled == False 时：完全静默，绝不干预任何外部 forceinputappid 指令。
- 当 enabled == True 且处于「软件强制控制」(control_mode == "software") 时：
  一旦观察到非本软件自发的外部 forceinputappid/<ext_id> 且 ext_id != active_dispatch_id
  （无论外部发的是 "2622380"、"0" 还是任何其它非当前锁定槽位 ID），
  在 0.40s 后温和补发一次当前锁定的 active_dispatch_id，无感恢复纯 XInput 代理方案（内置 10s 最多 3 次防环限流）。
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Optional

DEFAULT_REASSERT_DELAY_SECONDS = 0.40
DEFAULT_SELF_DISPATCH_WINDOW_SECONDS = 2.2
DEFAULT_RATE_LIMIT_WINDOW_SECONDS = 10.0
DEFAULT_RATE_LIMIT_MAX_COUNT = 3


class LauncherCompatGuard:
    """独立可热插拔的外部启动器 forceinputappid 抢锁兼容守护器。"""

    def __init__(
        self,
        *,
        enabled: bool = True,
        get_lock_context: Callable[[], tuple[str, str, str, str]],
        dispatch_fn: Callable[[str, str], tuple[bool, str]],
        dispatch_lock: Optional[threading.RLock] = None,
        on_reasserted: Optional[Callable[[str, str], None]] = None,
        reassert_delay: float = DEFAULT_REASSERT_DELAY_SECONDS,
        self_dispatch_window: float = DEFAULT_SELF_DISPATCH_WINDOW_SECONDS,
        rate_limit_window: float = DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
        rate_limit_max: int = DEFAULT_RATE_LIMIT_MAX_COUNT,
    ) -> None:
        """初始化守护器。

        Args:
            enabled: 初始开关状态（对应 AppSettings.launcher_compat_mode）。
            get_lock_context: 返回当前 (control_mode, active_dispatch_id, logical_app_id, steam_root)。
            dispatch_fn: 执行 (steam_root, target_id) -> (ok, detail) 的底层静默下发函数。
            dispatch_lock: 与手动切换共享的可重入锁，用于串行化指令及其状态更新。
            on_reasserted: 成功夺回控制权后的通知回调 (dispatch_id, logical_app_id) -> None。
            reassert_delay: 检测到外部顶替后的温和重发延迟秒数（默认 0.40s）。
            self_dispatch_window: 本软件自发指令回显忽略时间窗（默认 2.2s）。
            rate_limit_window: 防死循环滑窗统计周期（默认 10.0s）。
            rate_limit_max: 单滑窗周期内最大允许自动补发次数（默认 3 次）。
        """
        self._lock = dispatch_lock if dispatch_lock is not None else threading.RLock()
        self._enabled: bool = bool(enabled)
        self._get_lock_context = get_lock_context
        self._dispatch_fn = dispatch_fn
        self._on_reasserted = on_reasserted

        self._reassert_delay = max(0.05, float(reassert_delay))
        self._self_dispatch_window = max(0.2, float(self_dispatch_window))
        self._rate_limit_window = max(1.0, float(rate_limit_window))
        self._rate_limit_max = max(1, int(rate_limit_max))

        # 记录本软件自己最近主动发送过的 target_id(小写) -> monotonic 时间戳
        self._self_dispatches: dict[str, float] = {}
        self._reassert_timestamps: list[float] = []
        self._pending_timer: Optional[threading.Timer] = None
        self._generation = 0
        self._stopped: bool = False

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        """实时热切换守护开关；关闭时立即取消任何待执行的补发定时器。"""
        flag = bool(enabled)
        with self._lock:
            self._enabled = flag
            if not flag:
                self._cancel_timer_locked()

    def _cancel_timer_locked(self) -> None:
        self._generation += 1
        if self._pending_timer is not None:
            try:
                self._pending_timer.cancel()
            except Exception:
                pass
            self._pending_timer = None

    def cancel_pending(self) -> None:
        """取消当前尚未触发的补发定时器（用于用户主动切换方案或交还 Steam 控制时）。"""
        with self._lock:
            self._cancel_timer_locked()

    def notify_self_dispatch(self, target_id: str, *, cancel_pending: bool = True) -> None:
        """登记本软件主动下发的 forceinputappid/<target_id>，避免 console_log.txt 回显误判为外部抢锁。"""
        tid = str(target_id or "").strip().casefold()
        if not tid:
            return
        now = time.monotonic()
        with self._lock:
            if cancel_pending:
                self._cancel_timer_locked()
            # 只过滤当前目标的回显。快速交还再锁定后，新的外部 /0 仍要处理。
            self._self_dispatches.clear()
            self._self_dispatches[tid] = now

    def on_force_url_observed(self, forced_arg: str) -> bool:
        """当 LogWatcher 在 console_log.txt 观察到增量 forceinputappid/<forced_arg> 时调用。

        返回 True 表示判定为外部顶替并已安排 0.40s 后温和补发夺回；返回 False 表示忽略。
        """
        ext_id = str(forced_arg or "").strip()
        if not ext_id:
            return False

        now = time.monotonic()
        ext_key = ext_id.casefold()

        with self._lock:
            if self._stopped or not self._enabled:
                return False

            # 1. 排除本软件自己在时间窗内主动发出的同目标指令回显
            self_ts = self._self_dispatches.get(ext_key)
            if self_ts is not None and (now - self_ts) <= self._self_dispatch_window:
                return False

            # 2. 检查当前是否处于「软件强制控制」且持有有效锁定目标
            mode, active_dispatch_id, _logical_aid, _steam_root = self._get_lock_context()
            act_clean = str(active_dispatch_id or "").strip()
            if mode != "software" or not act_clean or act_clean == "0":
                return False

            # 3. 若外部发送的目标恰好就是当前底层锁定的目标，无需重复补发
            if ext_key == act_clean.casefold():
                return False

            # 4. 若已有挂起的补发定时器正在倒计时，直接复用不重复记入限流配额
            if self._pending_timer is not None:
                return True

            # 5. 10s 滑窗限流（最多自动补发 3 次，彻底杜绝与未知恶意循环脚本互顶）
            self._reassert_timestamps = [
                ts
                for ts in self._reassert_timestamps
                if (now - ts) <= self._rate_limit_window
            ]
            if len(self._reassert_timestamps) >= self._rate_limit_max:
                return False
            self._generation += 1
            token = self._generation
            timer = threading.Timer(self._reassert_delay, lambda: self._execute_reassert(token))
            timer.daemon = True
            self._pending_timer = timer
            timer.start()
            return True

    def _execute_reassert(self, token: int) -> None:
        with self._lock:
            if token != self._generation or self._pending_timer is None:
                return
            self._pending_timer = None
            if self._stopped or not self._enabled:
                return
            mode, cur_dispatch, cur_logical, steam_root = self._get_lock_context()
            cur_dispatch = str(cur_dispatch or "").strip()
            if mode != "software" or not cur_dispatch or cur_dispatch == "0":
                return
            # 手动切换与此段共用锁，避免检查后交还 /0、旧定时器再覆盖 /0。
            self._reassert_timestamps.append(time.monotonic())
            self.notify_self_dispatch(cur_dispatch, cancel_pending=False)
            ok, _ = self._dispatch_fn(steam_root, cur_dispatch)
            if not ok or self._stopped or not self._enabled:
                return
            mode_after, dispatch_after, logical_after, _ = self._get_lock_context()
            if (
                mode_after != "software"
                or str(dispatch_after or "").strip() != cur_dispatch
            ):
                return
            # 刷新下发完成时刻的自发时间戳，覆盖进程创建耗时较长的场景
            self.notify_self_dispatch(cur_dispatch, cancel_pending=False)
            cb = self._on_reasserted

            if cb is not None:
                try:
                    cb(cur_dispatch, logical_after or cur_logical)
                except Exception:
                    pass

    def stop(self) -> None:
        """停止守护器并回收任何待执行定时器。"""
        with self._lock:
            self._stopped = True
            self._cancel_timer_locked()
            self._self_dispatches.clear()
            self._reassert_timestamps.clear()
