"""线程安全后端统一门面服务 (core/backend_service.py — v1.3)。

严格实现 implementation_plan.md 第 3.2 节冻结接口契约，统一编排：
- SteamScanner (已有方案扫描 + 单游戏多套方案聚合 + 按需索引过滤离线全量游戏库检索)
- vdf_converter (通用 SIAPI/工坊/模板 -> 严格 2 逗号纯 XInput 原地 AST 外科手术转换与安全部署)
- 选游戏直接使用 Steam 当前布局，仅显式选择其他副本时才启用 XInput 代理池
- LauncherCompatGuard (独立可热开关的「基米包手柄方案兼容」守护模块：兼容进游戏发 2622380 与退游戏发 0)
- steam_ipc & SteamInGameManager (静默下发 forceinputappid + Steam「游戏中」状态子进程守护)
- ConsoleLogWatcher (console_log.txt 尾部 64KB 共享只读增量监听)
- ControllerTelemetryMonitor (HID 0xFF00 0x43 被动电量遥测 + controller.txt 瞬时上下线监控)
- settings.json 持久化与 atexit 优雅清理兜底
"""

from __future__ import annotations

import atexit
import dataclasses
import gc
import json
import os
import sys
import threading
import time
import weakref
from contextlib import contextmanager
from typing import Callable, Optional

from core.controller_routing import detect_controller_families, should_use_steam_input
from core.controller_telemetry import (
    ControllerTelemetryMonitor,
    ControllerTelemetrySnapshot,
)
from core.hajimi_launcher import HajimiLauncher, validate_hajimi_exe
from core.launcher_compat_guard import DEFAULT_SELF_DISPATCH_WINDOW_SECONDS, LauncherCompatGuard
from core.log_watcher import ConsoleLogWatcher, LogSnapshot
from core.models import (
    AppSettings,
    ControllerProfile,
    EffectiveStatus,
    GameSavedScheme,
    SteamGameItem,
)
from core.steam_input_policy import read_steam_input_policy
from core.steam_ipc import (
    SteamInGameManager,
    dispatch_force_input_appid,
)
from core.steam_scanner import (
    PROTECTED_APP_IDS,
    PROXY_MARKER_FILENAME,
    SteamScanner,
    VdfMetadata,
    detect_active_account_id,
    detect_steam_root,
    inspect_controller_vdf,
)
from core.vdf_converter import (
    assert_target_writable,
    convert_and_deploy_sc_xinput,
    deploy_vdf_to_proxy_slot,
    register_multiple_in_configset_neptune,
    write_proxy_slot_marker,
)

PROXY_POOL_SIZE = 10
_ACCOUNT_NOTICE = "未确认当前 Steam 账号或账号已切换，请登录 Steam 后重启切换器。"
_BLE_LAN_NOTICE = "蓝牙局域网使用 SDL 映射，切换器不强制锁定 Steam 布局。"


@dataclasses.dataclass(frozen=True)
class _InputRoute:
    families: frozenset[str]
    enabled: bool | None
    original_only: bool
    notice: str


def _clip_label(text: str, max_chars: int) -> str:
    s = (text or "").strip()
    if len(s) <= max_chars:
        return s
    return s[: max(1, max_chars - 1)].rstrip() + "…"


def _atexit_shutdown_weak(ref: "weakref.ReferenceType[BackendService]") -> None:
    svc = ref()
    if svc is not None:
        try:
            svc.shutdown()
        except Exception:
            pass


class BackendService:
    """前端 UI 与系统托盘调用的唯一线程安全后端门面。"""

    def __init__(self, settings_path: Optional[str] = None) -> None:
        self._lock = threading.RLock()
        # 代理部署、手动下发与定时补发按同一顺序完成。状态查询无需等待文件写入。
        self._control_lock = threading.RLock()
        if getattr(sys, "frozen", False):
            base_dir = os.path.dirname(os.path.abspath(sys.executable))
        else:
            base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self._settings_path: str = (
            os.path.abspath(settings_path)
            if settings_path
            else os.path.join(base_dir, "settings.json")
        )

        self._settings_dirty: bool = False
        self._settings: AppSettings = self._load_settings_from_disk()
        self._scanner = SteamScanner(
            steam_root=self._settings.steam_root,
            account_id=self._settings.account_id,
        )
        if (
            self._settings.steam_root != self._scanner.steam_root
            or self._settings.account_id != self._scanner.account_id
        ):
            self._settings.control_mode = "steam"
            self._settings.selected_app_id = ""
            self._settings.proxy_pool_app_ids = []
            self._settings.selected_schemes = {}
            self._settings.steam_root = self._scanner.steam_root
            self._settings.account_id = self._scanner.account_id
            self._settings_dirty = True

        self._ingame_mgr = SteamInGameManager()
        self._hajimi_launch_lock = threading.Lock()
        self._hajimi_launcher = HajimiLauncher()
        self._input_route_notice = ""
        self._resume_intent: tuple[str, str] | None = None
        self._release_echo_until = 0.0
        self._release_failed = False
        self._routing_stop = threading.Event()

        # 独立可热插拔「基米包手柄方案兼容」守护模块
        self._compat_guard = LauncherCompatGuard(
            dispatch_lock=self._control_lock,
            enabled=self._settings.launcher_compat_mode,
            get_lock_context=self._get_guard_lock_context,
            dispatch_fn=self._reassert_if_allowed,
            on_reasserted=self._on_compat_guard_reasserted,
        )

        self._log_watcher = ConsoleLogWatcher(
            steam_root=self._scanner.steam_root,
            on_change=self._on_log_snapshot_changed,
            match_id_fn=self._scanner.matches_app_or_force_id,
            on_force_url_observed=self._on_force_url_observed,
        )
        self._telemetry_monitor = ControllerTelemetryMonitor(
            steam_root=self._scanner.steam_root,
            on_change=self._on_telemetry_changed,
        )

        self._subscribers: list[Callable[[EffectiveStatus], None]] = []
        self._vdf_meta_cache: dict[tuple[str, float], VdfMetadata] = {}
        self._context_scheme_summary_cache: dict[
            tuple[str, str], tuple[int, str, str]
        ] = {}

        # 10 槽位环形纯 XInput 代理池运行时状态
        self._proxy_pool_initialized: bool = False
        self._proxy_ring_cursor: int = 0
        self._session_key_to_proxy: dict[tuple[str, str, int], str] = {}
        self._session_proxy_to_key: dict[str, tuple[str, str, int]] = {}
        self._proxy_file_stats: dict[str, tuple[int, int]] = {}
        # proxy_app_id -> (logical_app_id, scheme_id, scheme_title)
        self._proxy_slot_info: dict[str, tuple[str, str, str]] = {}

        self._using_xinput_proxy: bool = False
        self._active_proxy_id: str = ""
        self._active_dispatch_id: str = ""

        self._started: bool = False
        self._is_shutdown: bool = False
        self._dispatched_lock_in_session: bool = False

        self._restore_existing_proxy_markers_from_disk()
        atexit.register(_atexit_shutdown_weak, weakref.ref(self))

    def _input_route(self, app_id: str) -> _InputRoute:
        """只查看原游戏的偏好，不能用代理槽位的 AppID 判断。"""
        steam_root = self._settings.steam_root
        connected = self._telemetry_monitor.get_snapshot().controller_is_connected is True
        families = detect_controller_families(steam_root, connected)
        policy = read_steam_input_policy(steam_root, self._settings.account_id, app_id)
        enabled = should_use_steam_input(policy, families)
        native = enabled is False
        original_only = not native and any(policy.enabled_for(f) is False for f in families)
        if native:
            notice = "当前手柄不使用 Steam 输入，已保留原生控制。"
        elif original_only:
            notice = "部分手柄不使用 Steam 输入，按原游戏分别处理。"
        elif families.intersection({"steam", "remote"}):
            notice = "Steam 手柄和远程畅玩始终启用 Steam 输入。"
        else:
            notice = {
                "default": "Steam 输入跟随默认设置。",
                "enabled": "此游戏已启用 Steam 输入。",
                "disabled": "此游戏已禁用第三方手柄的 Steam 输入。",
            }.get(policy.mode.value, "")
        return _InputRoute(families, enabled, original_only, notice)

    def _cancel_resume(self, notice: str = "") -> bool:
        with self._lock:
            if not self._resume_intent:
                return False
            self._resume_intent = None
            self._release_echo_until = 0.0
            self._input_route_notice = notice
        self._notify_subscribers()
        return True

    def _on_force_url_observed(self, forced_id: str) -> None:
        with self._control_lock:
            if self._resume_intent:
                if forced_id == "0" and time.monotonic() <= self._release_echo_until:
                    # Steam 会回显我们刚发出的交还指令，只忽略一次。
                    self._release_echo_until = 0.0
                    return
                self._cancel_resume("检测到外部切换，已取消自动恢复。")
                return
            self._compat_guard.on_force_url_observed(forced_id)

    def _use_native_input(
        self, app_id: str, notice: str, *, temporary: bool = False, preserve_launcher: bool = False
    ) -> tuple[bool, str]:
        """仅释放本会话仍持有的锁，不干预 Steam 或其他启动器接管的状态。"""
        self._compat_guard.cancel_pending()
        snap = self._log_watcher.get_snapshot()
        owns_lock = (
            self._dispatched_lock_in_session and snap.last_forced_id == self._active_dispatch_id
            and not (preserve_launcher and snap.last_force_via_shell)
        )
        if owns_lock:
            ok, detail = dispatch_force_input_appid(self._settings.steam_root, "0")
            if not ok:
                self._release_failed = True
                return False, f"无法交还之前的手柄锁定，{detail}"
            self._compat_guard.notify_self_dispatch("0")
        self._ingame_mgr.stop(wait=False)
        with self._lock:
            if temporary and owns_lock:
                self._resume_intent = (app_id, self._explicit_scheme_id_locked(app_id))
                self._release_echo_until = time.monotonic() + DEFAULT_SELF_DISPATCH_WINDOW_SECONDS
                notice = "已暂停锁定，Steam 输入可用时将自动恢复。"
            self._settings.control_mode = "steam"
            self._settings.selected_app_id = app_id
            self._input_route_notice = notice
            self._active_dispatch_id = self._active_proxy_id = ""
            self._using_xinput_proxy = self._dispatched_lock_in_session = False
            self._save_settings_locked()
        if owns_lock:
            self._log_watcher.notify_force_dispatched(force_id="0", app_id="0")
        self._notify_subscribers()
        return False, notice

    def _triton_ble_online(self) -> bool:
        tel = self._telemetry_monitor.get_snapshot()
        return (
            tel.controller_is_connected is True and tel.controller_conn_state == "bluetooth"
            and tel.triton_ble_connected is True
        )

    def _bluetooth_lan_active(self, app_id: str) -> bool:
        return (
            app_id == "2622380" and self._settings.launcher_compat_mode
            and self._triton_ble_online() and self._hajimi_launcher.active_sdl_lan()
        )

    def _yield_bluetooth_lan(self) -> tuple[bool, str]:
        """只撤回切换器自己的黑夜君临锁；保留启动器的指令与本局 SDL 映射。"""
        if self._resume_intent:
            self._cancel_resume(_BLE_LAN_NOTICE)
        if self._active_dispatch_id and self._settings.selected_app_id == "2622380":
            if self._release_failed:
                return False, self._input_route_notice
            _, detail = self._use_native_input("2622380", _BLE_LAN_NOTICE, preserve_launcher=True)
            if self._release_failed:
                with self._lock:
                    self._input_route_notice = f"蓝牙局域网交还失败，请手动交还 Steam。{detail}"
                self._notify_subscribers()
                return False, self._input_route_notice
        elif not self._active_dispatch_id and self._input_route_notice != _BLE_LAN_NOTICE:
            with self._lock:
                self._input_route_notice = _BLE_LAN_NOTICE
            self._notify_subscribers()
        return False, _BLE_LAN_NOTICE

    def refresh_input_routing(self) -> bool:
        """只复核当前锁和因设备偏好暂停的本会话锁。返回旧锁能否继续补发。"""
        with self._control_lock:
            if self._is_shutdown:
                return False
            if (self._active_dispatch_id or self._resume_intent) and not self._scanner.account_is_current():
                # 已经换号时不向新账号发送旧锁或交还命令。
                self._compat_guard.cancel_pending()
                self._ingame_mgr.stop(wait=False)
                with self._lock:
                    self._resume_intent = None
                    self._settings.control_mode = "steam"
                    self._settings.selected_app_id = ""
                    self._active_dispatch_id = self._active_proxy_id = ""
                    self._using_xinput_proxy = self._dispatched_lock_in_session = False
                    self._input_route_notice = _ACCOUNT_NOTICE
                    self._save_settings_locked()
                self._notify_subscribers()
                return False
            self._hajimi_launcher.expire_sdl_session()
            if self._active_dispatch_id or self._resume_intent:
                if self._bluetooth_lan_active(self._settings.selected_app_id):
                    self._yield_bluetooth_lan()
                    return False
            elif self._input_route_notice == _BLE_LAN_NOTICE and not self._bluetooth_lan_active("2622380"):
                with self._lock:
                    self._input_route_notice = ""
                self._notify_subscribers()
            if self._resume_intent:
                app_id, scheme_id = self._resume_intent
                if self._log_watcher.get_snapshot().last_forced_id not in ("", "0"):
                    self._cancel_resume("检测到外部切换，已取消自动恢复。")
                    return False
                route = self._input_route(app_id)
                if route.enabled is True:
                    # 只尝试一次；失败时不反复派发，也不降级为另一个副本。
                    with self._lock:
                        self._resume_intent = None
                        self._release_echo_until = 0.0
                    ok, detail = self._activate_game_scheme(app_id, scheme_id, route=route)
                    if not ok:
                        with self._lock:
                            self._input_route_notice = f"自动恢复失败，{detail}"
                        self._notify_subscribers()
                return False
            if not self._active_dispatch_id or self._settings.control_mode != "software":
                return False
            app_id = self._settings.selected_app_id
            route = self._input_route(app_id)
            if route.enabled is False:
                if self._release_failed and self._log_watcher.get_snapshot().last_forced_id == self._active_dispatch_id:
                    return False
                _, detail = self._use_native_input(app_id, route.notice, temporary=True)
                if self._release_failed:
                    with self._lock:
                        self._input_route_notice = detail
                    self._notify_subscribers()
                return False
            self._release_failed = False
            if route.original_only and self._using_xinput_proxy:
                self._activate_game_scheme(app_id, "", route=route)
                return False
            elif route.notice != self._input_route_notice:
                with self._lock:
                    self._input_route_notice = route.notice
                self._notify_subscribers()
            return True

    def _watch_input_routing(self) -> None:
        while not self._routing_stop.wait(3.0):
            try:
                self.refresh_input_routing()
            except OSError:
                # 拔插或 Steam 正在替换索引时等待下一轮，不推断设备已禁用。
                continue

    def _reassert_if_allowed(self, steam_root: str, target: str) -> tuple[bool, str]:
        # 守护器的定时器可能比下一次设备刷新更早触发。
        if not self.refresh_input_routing() or target != self._active_dispatch_id:
            return False, "当前输入方式已改变。"
        return dispatch_force_input_appid(steam_root, target)

    def _get_guard_lock_context(self) -> tuple[str, str, str, str]:
        with self._lock:
            if self._is_shutdown:
                return ("steam", "", "", self._settings.steam_root)
            return (
                self._settings.control_mode,
                self._active_dispatch_id,
                self._settings.selected_app_id,
                self._settings.steam_root,
            )

    def _on_compat_guard_reasserted(
        self, dispatch_id: str, logical_app_id: str
    ) -> None:
        self._log_watcher.notify_force_dispatched(
            force_id=dispatch_id, app_id=logical_app_id
        )
        self._notify_subscribers()

    def _load_settings_from_disk(self) -> AppSettings:
        raw = {}
        try:
            with open(self._settings_path, "r", encoding="utf-8-sig") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                raw = loaded
        except (OSError, ValueError, RecursionError):
            pass

        # 保存的目录仅在注册表失效时作备选。旧账号即使还在 userdata 里也不能覆盖当前登录账号。
        saved_root = str(raw.get("steam_root", "")).strip().strip('"')
        saved_acc = str(raw.get("account_id", "")).strip()
        steam_root = detect_steam_root(fallback=saved_root)
        account_id = detect_active_account_id(steam_root)
        defaults = AppSettings(steam_root=steam_root, account_id=account_id)
        if not raw:
            return defaults

        try:
            mode = str(raw.get("control_mode", defaults.control_mode)).strip().lower()
            if mode not in ("steam", "software"):
                mode = "steam"

            account_changed = (
                not steam_root
                or account_id == "0"
                or saved_acc != account_id
                or not os.path.isabs(saved_root)
                or os.path.normcase(os.path.realpath(saved_root)) != os.path.normcase(steam_root)
            )

            selected_app_id = str(raw.get("selected_app_id", "")).strip()
            selected_schemes: dict[str, str] = {}
            proxy_pool_app_ids: list[str] = []

            if account_changed:
                # 跨机或切换 Steam 账号自愈：清空属于旧电脑/旧账号的代理槽位池与锁定态，防止串号
                mode = "steam"
                selected_app_id = ""
            else:
                raw_schemes = raw.get("selected_schemes", {})
                if isinstance(raw_schemes, dict):
                    for k, v in raw_schemes.items():
                        ks = str(k or "").strip()
                        vs = str(v or "").strip()
                        if ks and vs:
                            selected_schemes[ks] = vs

                raw_pool = raw.get("proxy_pool_app_ids", [])
                if isinstance(raw_pool, list):
                    seen_p: set[str] = set()
                    for item in raw_pool:
                        ps = str(item or "").strip()
                        if (
                            ps.isdigit()
                            and ps not in PROTECTED_APP_IDS
                            and ps not in seen_p
                        ):
                            seen_p.add(ps)
                            proxy_pool_app_ids.append(ps)

            if account_changed:
                self._settings_dirty = True

            # 暂时不可用的磁盘也保留原路径，文件存在性在用户操作时检查。
            exe_path = raw.get("hajimi_exe_path", "")
            return AppSettings(
                control_mode=mode,
                selected_app_id=selected_app_id,
                auto_set_ingame_status=bool(
                    raw.get("auto_set_ingame_status", defaults.auto_set_ingame_status)
                ),
                release_on_exit=bool(
                    raw.get("release_on_exit", defaults.release_on_exit)
                ),
                minimize_to_tray_on_close=bool(
                    raw.get(
                        "minimize_to_tray_on_close",
                        defaults.minimize_to_tray_on_close,
                    )
                ),
                steam_root=steam_root,
                account_id=account_id,
                selected_schemes=selected_schemes,
                proxy_pool_app_ids=proxy_pool_app_ids,
                launcher_compat_mode=bool(
                    raw.get("launcher_compat_mode", defaults.launcher_compat_mode)
                ),
                hajimi_exe_path=exe_path if isinstance(exe_path, str) else "",
            )
        except (OSError, ValueError, TypeError):
            return defaults

    def _save_settings_locked(self, *, pending: Optional[AppSettings] = None) -> None:
        """后台保存沿用容错策略；显式传入待提交设置时，写盘失败须通知调用者。"""
        data = dataclasses.asdict(pending if pending is not None else self._settings)
        parent = os.path.dirname(self._settings_path)
        tmp_path = f"{self._settings_path}.tmp_{os.getpid()}_{threading.get_ident()}"
        try:
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp_path, self._settings_path)
            self._settings_dirty = False
        except (OSError, UnicodeError) as exc:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            if pending is not None:
                raise OSError(f"无法保存设置到 {self._settings_path}，原设置未更改。{exc}") from exc

    def _restore_existing_proxy_markers_from_disk(self) -> None:
        """从磁盘已存在的 .sc_proxy_marker 恢复代理槽位与逻辑游戏的归属关系，使首帧日志还原无缝衔接。"""
        cfg_root = self._scanner.config_root_dir
        if not os.path.isdir(cfg_root):
            return
        # 配置中的候选 AppID 可能已被用户改回真实游戏布局，只认实际标记。
        discovered_proxy_ids: set[str] = set()
        try:
            for entry in os.scandir(cfg_root):
                if not entry.is_dir():
                    continue
                mp = os.path.join(entry.path, PROXY_MARKER_FILENAME)
                if not os.path.isfile(mp):
                    continue
                discovered_proxy_ids.add(entry.name)
                try:
                    with open(mp, "r", encoding="utf-8") as f:
                        meta = json.load(f)
                    if isinstance(meta, dict):
                        laid = str(meta.get("logical_app_id", "")).strip()
                        sid = str(meta.get("scheme_id", "")).strip()
                        stitle = str(meta.get("scheme_title", "")).strip()
                        if laid:
                            self._proxy_slot_info[entry.name] = (laid, sid, stitle)
                except (OSError, ValueError):
                    continue
        except OSError:
            pass

        if discovered_proxy_ids:
            self._scanner.set_proxy_pool_ids(discovered_proxy_ids)

    def _ensure_proxy_pool_initialized(self, force_replenish: bool = False) -> list[str]:
        """初始化并预注册 10 个干净自有数字 AppID 构成的环形纯 XInput 代理池。"""
        if not self._scanner.account_is_current():
            return []
        with self._lock:
            if self._proxy_pool_initialized and not force_replenish:
                return list(self._settings.proxy_pool_app_ids)
            existing = list(self._settings.proxy_pool_app_ids)
            cfg_root = self._scanner.config_root_dir

        pool = self._scanner.select_clean_proxy_candidates(
            count=PROXY_POOL_SIZE,
            preferred_existing=existing,
        )

        if pool and os.path.isdir(os.path.dirname(cfg_root)):
            self._scanner.set_proxy_pool_ids(pool)
            for pid in pool:
                mp = os.path.join(cfg_root, pid, PROXY_MARKER_FILENAME)
                if not os.path.isfile(mp):
                    try:
                        write_proxy_slot_marker(cfg_root, pid)
                    except Exception:
                        pass
            try:
                register_multiple_in_configset_neptune(cfg_root, pool)
            except Exception:
                pass

        with self._lock:
            self._proxy_pool_initialized = True
            if pool != self._settings.proxy_pool_app_ids:
                self._settings.proxy_pool_app_ids = list(pool)
                self._save_settings_locked()
            return list(self._settings.proxy_pool_app_ids)

    def _allocate_and_deploy_proxy_scheme(
        self, app_id: str, scheme: GameSavedScheme
    ) -> tuple[str, str]:
        """在 10 槽位环形代理池中复用或分配下一个代理槽位，编译写入纯 XInput VDF。"""
        pool = self._ensure_proxy_pool_initialized()
        if not pool:
            raise RuntimeError("当前账号 localconfig.vdf 中未找到可用的空闲代理槽位 AppID。")

        cache_key = (app_id, scheme.scheme_id, os.stat(scheme.vdf_path).st_mtime_ns)
        cfg_root = self._scanner.config_root_dir

        with self._lock:
            cached_pid = self._session_key_to_proxy.get(cache_key, "")
            if (
                cached_pid
                and cached_pid in pool
                and self._session_proxy_to_key.get(cached_pid) == cache_key
            ):
                cached_vdf = os.path.join(cfg_root, cached_pid, "controller_neptune.vdf")
                # 缓存命中不等于文件还在。仅在原专用槽仍有标记时修复被覆盖或删除的代理。
                if not os.path.isfile(os.path.join(cfg_root, cached_pid, PROXY_MARKER_FILENAME)):
                    raise RuntimeError(f"代理槽 #{cached_pid} 标记已丢失，已停止写入")
                if os.path.isfile(cached_vdf):
                    stat = os.stat(cached_vdf)
                    if (stat.st_mtime_ns, stat.st_size) == self._proxy_file_stats.get(cached_pid):
                        return (cached_pid, cached_vdf)
                chosen_pid = cached_pid
            else:
                n_pool = len(pool)
                idx = self._proxy_ring_cursor % n_pool
                chosen_pid = pool[idx]
                if n_pool > 1 and chosen_pid == self._active_dispatch_id:
                    idx = (idx + 1) % n_pool
                    chosen_pid = pool[idx]
                self._proxy_ring_cursor = (idx + 1) % n_pool

            old_key = self._session_proxy_to_key.pop(chosen_pid, None)
            if old_key is not None:
                self._session_key_to_proxy.pop(old_key, None)

            steam_root = self._settings.steam_root
            account_id = self._settings.account_id

        proxy_title = scheme.title
        if (
            scheme.original_is_siapi
            and "XInput" not in proxy_title
            and "xinput" not in proxy_title
        ):
            proxy_title = f"{scheme.title} (纯XInput)"

        dest_vdf = deploy_vdf_to_proxy_slot(
            steam_root=steam_root,
            account_id=account_id,
            proxy_app_id=chosen_pid,
            source_vdf_path=scheme.vdf_path,
            logical_app_id=app_id,
            scheme_id=scheme.scheme_id,
            custom_title=proxy_title,
        )

        stat = os.stat(dest_vdf)
        with self._lock:
            self._vdf_meta_cache.clear()
            self._proxy_file_stats[chosen_pid] = (stat.st_mtime_ns, stat.st_size)
            self._session_key_to_proxy[cache_key] = chosen_pid
            self._session_proxy_to_key[chosen_pid] = cache_key
            self._proxy_slot_info[chosen_pid] = (
                app_id,
                scheme.scheme_id,
                scheme.title,
            )

        return (chosen_pid, dest_vdf)

    def _get_cached_vdf_meta(self, vdf_path: str) -> VdfMetadata:
        if not vdf_path or not os.path.isfile(vdf_path):
            return VdfMetadata(
                title=os.path.basename(vdf_path) if vdf_path else "",
                description="",
                controller_type="",
                is_siapi=False,
            )
        try:
            mtime = os.path.getmtime(vdf_path)
        except OSError:
            mtime = 0.0

        cache_key = (os.path.normcase(vdf_path), mtime)
        with self._lock:
            cached = self._vdf_meta_cache.get(cache_key)
            if cached is not None:
                return cached

        meta = inspect_controller_vdf(vdf_path)
        with self._lock:
            if len(self._vdf_meta_cache) > 128:
                self._vdf_meta_cache.clear()
            self._vdf_meta_cache[cache_key] = meta
        return meta

    def _explicit_scheme_id_locked(self, app_id: str) -> str:
        """仅正在锁定的副本可覆盖 Steam 当前布局的选中标识。"""
        if (
            self._settings.control_mode == "software"
            and self._settings.selected_app_id == app_id
            and self._using_xinput_proxy
        ):
            return self._settings.selected_schemes.get(app_id, "")
        return ""

    def _get_context_scheme_summary_locked(self, app_id: str) -> tuple[int, str, str]:
        aid = (app_id or "").strip()
        if not aid or aid == "0":
            return (0, "", "")

        pref_sid = self._explicit_scheme_id_locked(aid)
        ck = (aid, pref_sid)
        cached = self._context_scheme_summary_cache.get(ck)
        if cached is not None:
            return cached

        schemes = self._scanner.get_game_schemes(
            aid, selected_scheme_id=pref_sid, force_refresh=False
        )
        sel = next((s for s in schemes if s.scheme_id == pref_sid), None)
        if sel is None:
            sel = next((s for s in schemes if s.source_type == "active"), None)
        summary = (len(schemes), sel.scheme_id if sel else "", sel.title if sel else "")

        if len(self._context_scheme_summary_cache) > 128:
            self._context_scheme_summary_cache.clear()
        self._context_scheme_summary_cache[ck] = summary
        return summary

    def _build_effective_status_locked(
        self, snap: Optional[LogSnapshot] = None
    ) -> EffectiveStatus:
        if snap is None:
            snap = self._log_watcher.get_snapshot()

        mode = self._settings.control_mode
        sel_id = self._settings.selected_app_id

        if mode == "software" and sel_id and sel_id != "0":
            target_app_id = sel_id
            target_display_name = self._scanner.resolve_game_name(sel_id)
        else:
            target_app_id = "0"
            target_display_name = "Steam 自动跟随"

        raw_eff_id = snap.effective_app_id
        eff_vdf_path = snap.effective_vdf_path
        # 同一 AppID 还可能加载 Steam 默认模板。只有槽位内实际部署的文件可映射回源游戏。
        proxy_mapped_info = self._proxy_slot_info.get(raw_eff_id)
        if proxy_mapped_info:
            expected_path = os.path.join(
                self._scanner.config_root_dir, raw_eff_id, "controller_neptune.vdf"
            )
            if (
                os.path.normcase(os.path.normpath(eff_vdf_path)) != os.path.normcase(expected_path)
                or not os.path.isfile(os.path.join(os.path.dirname(expected_path), PROXY_MARKER_FILENAME))
            ):
                proxy_mapped_info = None

        if proxy_mapped_info is not None:
            logical_eff_id, _p_sid, p_stitle = proxy_mapped_info
            eff_app_id = logical_eff_id
            eff_game_name = self._scanner.resolve_game_name(logical_eff_id)
            vdf_meta = self._get_cached_vdf_meta(eff_vdf_path)
            eff_vdf_title = vdf_meta.title or p_stitle
            eff_is_siapi = vdf_meta.is_siapi
        elif raw_eff_id:
            eff_app_id = raw_eff_id
            eff_game_name = self._scanner.resolve_game_name(raw_eff_id)
            vdf_meta = self._get_cached_vdf_meta(eff_vdf_path)
            eff_vdf_title = vdf_meta.title
            eff_is_siapi = vdf_meta.is_siapi
        else:
            eff_app_id = ""
            eff_game_name = ""
            eff_vdf_title = ""
            eff_is_siapi = False

        ingame_id, ingame_name = self._ingame_mgr.get_active_info()

        pending = snap.pending_wake
        if mode == "steam":
            pending = False
        elif self._active_dispatch_id and not self._using_xinput_proxy:
            # 即使旧槽位属于同一个游戏，也必须等到 Steam 真正加载原 AppID。
            pending = (
                pending
                or snap.last_forced_id != self._active_dispatch_id
                or not self._scanner.matches_app_or_force_id(
                    self._active_dispatch_id, raw_eff_id, eff_vdf_path
                )
            )

        tel = self._telemetry_monitor.get_snapshot()

        if mode == "software" and target_app_id not in ("", "0"):
            ctx_app_id = target_app_id
        elif eff_app_id not in ("", "0"):
            ctx_app_id = eff_app_id
        elif sel_id not in ("", "0"):
            ctx_app_id = sel_id
        else:
            ctx_app_id = ""

        if ctx_app_id:
            ctx_game_name = self._scanner.resolve_game_name(ctx_app_id)
            ctx_count, act_sid, act_stitle = self._get_context_scheme_summary_locked(
                ctx_app_id
            )
        else:
            ctx_game_name = ""
            ctx_count = 0
            act_sid = ""
            act_stitle = ""

        if mode == "software" and self._using_xinput_proxy and self._active_proxy_id:
            proxy_id = self._active_proxy_id
            using_proxy = (
                not pending
                and snap.last_forced_id == proxy_id
                and raw_eff_id == proxy_id
                and proxy_mapped_info is not None
                and os.path.isfile(eff_vdf_path)
                and not eff_is_siapi
            )
            pending = not using_proxy
        else:
            using_proxy = False
            proxy_id = ""
            if mode == "software" and self._active_dispatch_id and not pending and eff_vdf_title:
                # Steam 自行切换云端/本地布局后，标题以实际加载记录为准。
                act_stitle = eff_vdf_title

        return EffectiveStatus(
            control_mode=mode,
            target_app_id=target_app_id,
            target_display_name=target_display_name,
            effective_app_id=eff_app_id,
            effective_game_name=eff_game_name,
            effective_vdf_title=eff_vdf_title,
            effective_vdf_path=eff_vdf_path,
            effective_is_siapi=eff_is_siapi,
            effective_timestamp=snap.effective_timestamp,
            last_url_cmd=snap.last_url_cmd,
            pending_wake=pending,
            ingame_active_app_id=ingame_id,
            ingame_active_name=ingame_name,
            controller_conn_state=tel.controller_conn_state,
            controller_is_connected=tel.controller_is_connected,
            controller_status_text=tel.controller_status_text,
            battery_percent=tel.battery_percent,
            battery_voltage_mv=tel.battery_voltage_mv,
            battery_is_charging=tel.battery_is_charging,
            battery_is_cached=tel.battery_is_cached,
            context_app_id=ctx_app_id,
            context_game_name=ctx_game_name,
            context_scheme_count=ctx_count,
            active_scheme_id=act_sid,
            active_scheme_title=act_stitle,
            using_xinput_proxy=using_proxy,
            proxy_app_id=proxy_id,
            input_route_notice=self._input_route_notice,
            input_resume_pending=self._resume_intent is not None,
            hajimi_status=self._hajimi_launcher.status,
        )

    def _notify_subscribers(self, status: Optional[EffectiveStatus] = None) -> None:
        with self._lock:
            if status is None:
                status = self._build_effective_status_locked()
            callbacks = list(self._subscribers)

        for cb in callbacks:
            try:
                cb(status)
            except Exception:
                pass

    def _on_log_snapshot_changed(self, snap: LogSnapshot) -> None:
        with self._lock:
            status = self._build_effective_status_locked(snap)
        # 日志轮换或遗漏 URL 时，实际重新加载原生配置同样表示代理被替换。
        # 忽略手动下发时携带的上一条历史加载记录，避免刚切换就重复发指令。
        if (
            status.proxy_app_id
            and status.target_app_id == "2622380"
            and snap.effective_app_id == "2622380"
            and snap.last_forced_id == status.proxy_app_id
            and not snap.pending_wake
        ):
            self._compat_guard.on_force_url_observed(snap.effective_app_id)
        self._notify_subscribers(status)

    def _on_telemetry_changed(self, _tel_snap: ControllerTelemetrySnapshot) -> None:
        with self._lock:
            status = self._build_effective_status_locked()
        self._notify_subscribers(status)

    def _sync_ingame_locked(self) -> None:
        mode = self._settings.control_mode
        sel_id = self._settings.selected_app_id if mode == "software" else ""
        gname = self._scanner.resolve_game_name(sel_id) if sel_id else ""
        self._ingame_mgr.sync_state(
            control_mode=mode,
            target_app_id=sel_id,
            game_name=gname,
            auto_set_ingame_status=self._settings.auto_set_ingame_status,
            steam_root=self._settings.steam_root,
        )

    # ------------------------------------------------------------------
    # 3.2 节冻结公共契约方法
    # ------------------------------------------------------------------

    def start(self) -> None:
        """启动日志监听与硬件电量监控，按需恢复上一次明确选择的布局。"""
        with self._lock:
            if self._started:
                return
            self._started = True
            self._is_shutdown = False
            if self._settings_dirty:
                self._save_settings_locked()

        self.get_profiles(force_refresh=False)
        self._log_watcher.start()
        self._telemetry_monitor.start()
        self._routing_stop.clear()
        threading.Thread(
            target=self._watch_input_routing, name="SteamInputRouting", daemon=True
        ).start()

        def _warm_library() -> None:
            try:
                self._scanner.get_library_games(force_refresh=False)
                gc.collect()
            except Exception:
                pass

        threading.Thread(
            target=_warm_library, name="SteamLibraryWarmup", daemon=True
        ).start()

        with self._lock:
            saved_mode = self._settings.control_mode
            saved_app = self._settings.selected_app_id
            saved_scheme = self._settings.selected_schemes.get(saved_app, "")

        if saved_mode == "software" and saved_app and saved_app != "0":
            # 恢复已保存的显式副本。原副本已删除时交给 Steam 解析当前布局。
            if saved_scheme and any(
                s.scheme_id == saved_scheme and s.source_type != "active"
                for s in self.get_game_schemes(saved_app)
            ):
                ok, _ = self.activate_game_scheme(saved_app, saved_scheme)
            else:
                ok, _ = self.activate_profile(saved_app)
            if not ok:
                # 恢复失败时未下发任何锁定，不能显示已接管或在退出时误发 /0。
                with self._lock:
                    if not self._active_dispatch_id:
                        self._settings.control_mode = "steam"
                        self._save_settings_locked()
                self._notify_subscribers()
        else:
            self._notify_subscribers()

    def shutdown(self) -> None:
        """优雅关闭兼容守护器、后台线程、ingame_worker 子进程，按设置归还 Steam 控制权并保存配置。"""
        with self._control_lock, self._lock:
            if self._is_shutdown:
                return
            self._is_shutdown = True
            self._routing_stop.set()
            self._resume_intent = None
            self._input_route_notice = ""
            was_started = self._started
            should_release = self._settings.release_on_exit and (
                self._settings.control_mode == "software"
                or self._dispatched_lock_in_session
            )
            steam_root = self._settings.steam_root

        # 1. 停止独立兼容守护器、日志轮询线程与手柄硬件电量监控线程
        self._compat_guard.stop()
        self._log_watcher.stop()
        self._telemetry_monitor.stop()

        # 2. 同步退出「Steam 游戏中」模拟子进程，确保 RunningAppID 归 0
        self._ingame_mgr.close()

        # 3. 按需交还 Steam 自动跟随控制权
        if should_release:
            if self._scanner.account_is_current():
                dispatch_force_input_appid(steam_root, "0", wait_completion=True)
            with self._lock:
                self._settings.control_mode = "steam"
                self._using_xinput_proxy = False
                self._active_proxy_id = ""
                self._active_dispatch_id = ""
                self._settings_dirty = True

        with self._lock:
            if was_started or self._settings_dirty:
                self._save_settings_locked()

    def get_settings(self) -> AppSettings:
        with self._lock:
            return dataclasses.replace(
                self._settings,
                selected_schemes=dict(self._settings.selected_schemes),
                proxy_pool_app_ids=list(self._settings.proxy_pool_app_ids),
            )

    def get_status(self) -> EffectiveStatus:
        with self._lock:
            return self._build_effective_status_locked()

    def get_profiles(self, force_refresh: bool = False) -> list[ControllerProfile]:
        with self._lock:
            aid = self._settings.selected_app_id
            sid = self._explicit_scheme_id_locked(aid)
            sel_map = {aid: sid} if sid else {}
            if force_refresh:
                self._context_scheme_summary_cache.clear()
        return self._scanner.get_profiles(
            force_refresh=force_refresh, selected_schemes=sel_map
        )

    def get_library_games(self, force_refresh: bool = False) -> list[SteamGameItem]:
        return self._scanner.get_library_games(force_refresh=force_refresh)

    def search_library_games(self, query: str) -> list[SteamGameItem]:
        return self._scanner.search_library_games(query)

    def get_game_schemes(
        self, app_id: str, force_refresh: bool = False
    ) -> list[GameSavedScheme]:
        """列出 Steam 当前布局及能明确关联到该游戏的工坊方案。"""
        aid = str(app_id or "").strip()
        if not aid or aid == "0":
            return []
        with self._lock:
            pref_sid = self._explicit_scheme_id_locked(aid)
            if force_refresh:
                self._context_scheme_summary_cache.clear()
        return self._scanner.get_game_schemes(
            aid, selected_scheme_id=pref_sid, force_refresh=force_refresh
        )

    def activate_game_scheme(
        self, app_id: str, scheme_id: str
    ) -> tuple[bool, str]:
        """切换并强制激活指定游戏的指定子方案。"""
        with self._control_lock:
            if self._is_shutdown:
                return (False, "切换器正在退出")
            self._cancel_resume()
            self._release_failed = False
            return self._activate_game_scheme(app_id, scheme_id)

    def _activate_game_scheme(
        self, app_id: str, scheme_id: str, *, route: Optional[_InputRoute] = None
    ) -> tuple[bool, str]:
        aid = str(app_id or "").strip()
        sid = str(scheme_id or "").strip()
        if not aid or aid == "0":
            return self.hand_back_to_steam()
        if not self._scanner.account_is_current():
            return False, _ACCOUNT_NOTICE
        if self._bluetooth_lan_active(aid):
            return self._yield_bluetooth_lan()

        schemes = self.get_game_schemes(aid)
        if sid:
            target = next((s for s in schemes if s.scheme_id == sid), None)
            if target is None:
                return (False, f"未找到游戏 ({aid}) 的方案: {sid}")
        else:
            # 游戏卡片、托盘和重新锁定只选 Steam 当前布局，忽略上次手动选的副本。
            # 没有本地文件时，仍由 Steam 按 AppID 选择云端或默认配置。
            target = next((s for s in schemes if s.source_type == "active"), None)

        route = route or self._input_route(aid)
        if route.enabled is False:
            return self._use_native_input(aid, route.notice)
        if route.original_only:
            target = next((s for s in schemes if s.source_type == "active"), None)
        if target is not None and target.source_type != "active":
            using_proxy = True
            if not target.can_auto_xinput:
                return (
                    False,
                    f"「{_clip_label(target.title, 12)}」含专属SIAPI，暂不支持转通用XInput",
                )
            try:
                dispatch_id, _ = self._allocate_and_deploy_proxy_scheme(aid, target)
            except Exception as exc:
                return (False, f"编译XInput代理失败: {exc}")
        else:
            using_proxy = False
            dispatch_id = self._scanner.resolve_force_id(aid)
            slot_dir = os.path.join(self._scanner.config_root_dir, dispatch_id)
            if os.path.isfile(os.path.join(slot_dir, PROXY_MARKER_FILENAME)) and os.path.isfile(
                os.path.join(slot_dir, "controller_neptune.vdf")
            ):
                return (False, f"#{dispatch_id} 已用作内部代理槽，无法当作原游戏布局锁定")

        with self._lock:
            steam_root = self._settings.steam_root
            cur_ingame_id, _ = self._ingame_mgr.get_active_info()

        if cur_ingame_id and cur_ingame_id != aid:
            self._ingame_mgr.stop(wait=False)

        ok, detail = dispatch_force_input_appid(steam_root, dispatch_id)
        if not ok:
            return (False, detail)
        # 与定时器共用 _control_lock，仅在下发成功后取消原有锁的补发。
        self._compat_guard.notify_self_dispatch(dispatch_id)

        with self._lock:
            self._settings.control_mode = "software"
            self._settings.selected_app_id = aid
            self._input_route_notice = route.notice
            if target is not None:
                self._settings.selected_schemes[aid] = target.scheme_id
            else:
                self._settings.selected_schemes.pop(aid, None)
            self._context_scheme_summary_cache.clear()
            self._using_xinput_proxy = using_proxy
            self._active_proxy_id = dispatch_id if using_proxy else ""
            self._active_dispatch_id = dispatch_id
            self._dispatched_lock_in_session = True
            self._save_settings_locked()
            self._sync_ingame_locked()

        self._log_watcher.notify_force_dispatched(force_id=dispatch_id, app_id=aid)
        self._notify_subscribers()

        if using_proxy and target is not None:
            return (True, f"已下发「{_clip_label(target.title, 14)}」(代理槽位 #{dispatch_id})")
        if route.original_only:
            return True, route.notice
        game_name = self._scanner.resolve_game_name(aid)
        return (True, f"已下发《{_clip_label(game_name, 12)}》Steam 当前布局 (#{dispatch_id})")

    def activate_profile(self, app_id: str) -> tuple[bool, str]:
        """直接锁定游戏当前启用的 Steam 布局，不编译、不改写它。"""
        return self.activate_game_scheme(app_id, "")

    def hand_back_to_steam(self) -> tuple[bool, str]:
        """交还控制权给 Steam（先优雅释放游戏中 IPC 管道，再发送 steam://forceinputappid/0 自动跟随前台窗口）。"""
        with self._control_lock:
            if self._is_shutdown:
                return (False, "切换器正在退出")
            if self._cancel_resume():
                return True, "已取消自动恢复，继续由 Steam 控制。"
            return self._hand_back_to_steam()

    def _hand_back_to_steam(self) -> tuple[bool, str]:
        with self._lock:
            steam_root = self._settings.steam_root

        self._ingame_mgr.stop(wait=False)

        ok, detail = dispatch_force_input_appid(steam_root, "0")
        if not ok:
            return (False, detail)
        self._compat_guard.notify_self_dispatch("0")

        with self._lock:
            self._settings.control_mode = "steam"
            self._input_route_notice = ""
            self._using_xinput_proxy = False
            self._active_proxy_id = ""
            self._active_dispatch_id = ""
            self._dispatched_lock_in_session = False
            self._save_settings_locked()

        self._log_watcher.notify_force_dispatched(force_id="0", app_id="0")
        self._notify_subscribers()
        return (True, "已交还 Steam 控制（自动跟随前台窗口）")

    def set_control_mode(
        self, mode: str, app_id: Optional[str] = None
    ) -> tuple[bool, str]:
        """切换控制权模式 ('steam' | 'software')。"""
        m = str(mode or "").strip().lower()
        if m == "steam":
            return self.hand_back_to_steam()
        if m == "software":
            with self._lock:
                target = (
                    str(app_id).strip()
                    if app_id is not None and str(app_id).strip()
                    else self._settings.selected_app_id
                )
            if not target or target == "0":
                return (False, "请先选择一个要锁定的游戏手柄方案")
            return self.activate_profile(target)
        return (False, f"不支持的控制模式: {mode!r}")

    def apply_sc_xinput_to_game(
        self, target_app_id: str, auto_activate: bool = True
    ) -> tuple[bool, str]:
        """将 2622380「自用SC」无损转换为通用纯 XInput（严格 2 逗号 + 保留 L3 七段宏与背键/瞬发细节）并部署到目标游戏。"""
        tid = str(target_app_id or "").strip()
        if not tid:
            return (False, "目标游戏 AppID 不能为空")

        if tid.casefold() in PROTECTED_APP_IDS:
            return (
                False,
                f"安全红线拦截：严禁修改受保护的核心配置 ({tid})",
            )

        try:
            assert_target_writable(tid)
            if not self._scanner.account_is_current():
                return False, _ACCOUNT_NOTICE
            with self._lock:
                steam_root = self._settings.steam_root
                account_id = self._settings.account_id
                was_in_proxy_pool = tid in self._settings.proxy_pool_app_ids

            dest_vdf, bak_path, _cfgset_updated = convert_and_deploy_sc_xinput(
                steam_root=steam_root,
                account_id=account_id,
                target_app_id=tid,
            )
        except PermissionError as exc:
            return (False, str(exc))
        except Exception as exc:
            return (False, f"转换并写入配置失败: {exc}")

        with self._lock:
            self._vdf_meta_cache.clear()
            self._context_scheme_summary_cache.clear()
            self._settings.selected_schemes[tid] = f"local:{tid}:controller_neptune.vdf"
            if was_in_proxy_pool:
                self._settings.proxy_pool_app_ids = [
                    p for p in self._settings.proxy_pool_app_ids if p != tid
                ]
                old_key = self._session_proxy_to_key.pop(tid, None)
                if old_key is not None:
                    self._session_key_to_proxy.pop(old_key, None)
                self._proxy_slot_info.pop(tid, None)
                self._proxy_file_stats.pop(tid, None)
            self._save_settings_locked()

        if was_in_proxy_pool:
            self._scanner.set_proxy_pool_ids(self._settings.proxy_pool_app_ids)
            self._ensure_proxy_pool_initialized(force_replenish=True)

        self._scanner.invalidate_caches()
        self.get_profiles(force_refresh=True)
        self._scanner.get_library_games(force_refresh=True)

        game_name = _clip_label(self._scanner.resolve_game_name(tid), 12)
        bak_hint = " (已备份旧档)" if bak_path else ""

        if auto_activate:
            act_ok, act_msg = self.activate_profile(tid)
            if act_ok:
                return (True, f"已部署并启用《{game_name}》通用XInput{bak_hint}")
            return (True, f"已写入 {os.path.basename(dest_vdf)}，激活提示：{act_msg}")

        self._notify_subscribers()
        return (True, f"已为《{game_name}》部署「自用SC (通用XInput)」{bak_hint}")

    def preview_hajimi_layout(self, *, start_press: bool = False) -> tuple[bool, str]:
        """预览本次转换。开启开始按压时按当前布局自动选择映射。"""
        return self._hajimi_request(preview=True, start_press=start_press)

    def launch_hajimi_lan_experiment(self, *, start_press: bool = False) -> tuple[bool, str]:
        """确认后重读当前布局，保持现有 AppID 和兼容守护策略。"""
        return self._hajimi_request(preview=False, start_press=start_press)

    def _hajimi_blocker(self) -> str:
        if self._is_shutdown:
            return "切换器正在退出，无法启动基米包。"
        if not self._scanner.account_is_current():
            return _ACCOUNT_NOTICE
        if not self._settings.launcher_compat_mode:
            return "请先开启「基米包手柄方案兼容」。"
        if self._settings.control_mode == "software" and (
            self._settings.selected_app_id != "2622380"
            or self._using_xinput_proxy
            or self._active_dispatch_id not in ("", "2622380")
        ):
            return "请先交还 Steam 控制，或锁定黑夜君临的当前布局。"
        return ""

    def _hajimi_request(self, *, preview: bool, start_press: bool = False) -> tuple[bool, str]:
        if not self._hajimi_launch_lock.acquire(blocking=False):
            return False, "正在准备基米包启动。"
        try:
            with self._control_lock, self._lock:
                if blocker := self._hajimi_blocker():
                    return False, blocker
                snapshot = self._log_watcher.get_snapshot()
                loaded = snapshot.effective_vdf_path if snapshot.effective_app_id == "2622380" else ""
                route = self._input_route("2622380")
                root = self._scanner.config_root_dir
                exe_path = self._settings.hajimi_exe_path

            @contextmanager
            def commit_guard():
                # 读取布局时不占用服务锁，创建启动器前复核退出状态和兼容设置。
                with self._control_lock, self._lock:
                    if blocker := self._hajimi_blocker():
                        raise RuntimeError(blocker)
                    if exe_path != self._settings.hajimi_exe_path:
                        raise RuntimeError("基米包启动器路径已更改，请重新确认后启动。")
                    yield

            third_party = bool(route.families) and route.families.isdisjoint({"steam", "remote", "unknown"})
            result = self._hajimi_launcher.launch(
                root, loaded, exe_path=exe_path, preview=preview, start_press=start_press,
                commit_guard=commit_guard,
                standard_notice=(route.notice or "沿用 Steam 的手柄设置。") if third_party else "",
            )
            if result[0] and preview and not third_party and self._triton_ble_online():
                return True, (
                    f"{result[1]}\n蓝牙手柄进入局域网后，检测到 SDL 映射时将停止强制锁定。"
                    "若按键无响应，请手动交还 Steam。"
                )
            if result[0] and not preview:
                self._notify_subscribers()
            return result
        finally:
            self._hajimi_launch_lock.release()

    def update_settings(
        self,
        *,
        auto_set_ingame_status: Optional[bool] = None,
        release_on_exit: Optional[bool] = None,
        minimize_to_tray_on_close: Optional[bool] = None,
        launcher_compat_mode: Optional[bool] = None,
        hajimi_exe_path: Optional[str] = None,
    ) -> AppSettings:
        """线程安全更新用户偏好设置并持久化到 settings.json，实时热联动游戏中状态与基米包兼容守护。"""
        if hajimi_exe_path is not None:
            hajimi_exe_path = validate_hajimi_exe(hajimi_exe_path)
        compat_toggled_val = None if launcher_compat_mode is None else bool(launcher_compat_mode)
        with self._lock:
            # 选择启动器时，磁盘提交成功后才替换内存中的设置并应用联动。
            settings = dataclasses.replace(self._settings)
            if auto_set_ingame_status is not None:
                settings.auto_set_ingame_status = bool(auto_set_ingame_status)
            ingame_toggled = settings.auto_set_ingame_status != self._settings.auto_set_ingame_status
            if release_on_exit is not None:
                settings.release_on_exit = bool(release_on_exit)
            if minimize_to_tray_on_close is not None:
                settings.minimize_to_tray_on_close = bool(minimize_to_tray_on_close)
            if compat_toggled_val is not None:
                settings.launcher_compat_mode = compat_toggled_val
            if hajimi_exe_path is not None:
                settings.hajimi_exe_path = hajimi_exe_path
                self._save_settings_locked(pending=settings)
                self._settings = settings
            else:
                self._settings = settings
                self._settings_dirty = True
                self._save_settings_locked()
            if ingame_toggled:
                self._sync_ingame_locked()
            updated = dataclasses.replace(
                self._settings,
                selected_schemes=dict(self._settings.selected_schemes),
                proxy_pool_app_ids=list(self._settings.proxy_pool_app_ids),
            )

        if compat_toggled_val is not None:
            with self._control_lock:
                was_enabled = self._compat_guard.enabled
                self._compat_guard.set_enabled(compat_toggled_val)
                if compat_toggled_val and not was_enabled:
                    # 关闭兼容期间已被外部 URL 顶替时，不必再等下一次抢占。
                    self._compat_guard.on_force_url_observed(
                        self._log_watcher.get_snapshot().last_forced_id
                    )

        if compat_toggled_val is False or ingame_toggled:
            self._notify_subscribers()
        return updated

    def refresh_controller_telemetry(self) -> EffectiveStatus:
        """异步触发一次立即重采样并推送最新 EffectiveStatus，立即返回当前快照不阻塞 UI。"""
        self._telemetry_monitor.refresh_now()
        return self.get_status()

    def subscribe_status(
        self, callback: Callable[[EffectiveStatus], None]
    ) -> None:
        """订阅 EffectiveStatus 变更通知；若服务已启动，异步微延迟推送一次最新实时快照确保不丢首帧。"""
        if not callable(callback):
            return
        should_push_initial = False
        with self._lock:
            if callback not in self._subscribers:
                self._subscribers.append(callback)
                should_push_initial = self._started and not self._is_shutdown

        if should_push_initial:
            def _push_initial_snapshot() -> None:
                with self._lock:
                    if self._is_shutdown:
                        return
                    snap = self._build_effective_status_locked()
                try:
                    callback(snap)
                except Exception:
                    pass

            t = threading.Timer(0.015, _push_initial_snapshot)
            t.daemon = True
            t.start()
