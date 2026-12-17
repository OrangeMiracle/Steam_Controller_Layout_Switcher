"""Steam console_log.txt 尾部共享只读增量监听器 (core/log_watcher.py — v1.3)。

严格遵守红线约束：
1. 首次启动仅定位到文件末尾往前 65536 字节 (64KB) 处读取，后续每 0.7s 仅增量读取新增字节。
2. 共享只读二进制打开 (open(..., "rb"))，绝不锁文件，用 .replace(b"\\x00", b"").decode("utf-8", errors="replace") 容错。
3. 自动过滤 empty.vdf (Controller 3/0 Local Override 干扰行)、Controller 4294967295 伪句柄覆盖及后台内置层干扰，
   精确计算实时生效配置与 pending_wake 状态；同时向外提供解耦的通用 on_force_url_observed(forced_arg) 回调。
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

INITIAL_TAIL_BYTES = 65536  # 64 KB
POLL_INTERVAL_SECONDS = 0.7
FORCE_URL_SAME_ARG_DEBOUNCE_SECONDS = 0.45

_TIMESTAMP_RE = re.compile(r"^\[(?:\d{4}-\d{2}-\d{2}\s+)?(\d{2}:\d{2}:\d{2})\]")
_LOADED_CONFIG_RE = re.compile(
    r"Loaded Config for (.*?) for App ID (\S+), Controller (\d+):\s*(.+)$"
)
_FORCE_URL_RE = re.compile(
    r'(?:ExecuteSteamURL|ExecCommandLine):.*?(steam://forceinputappid/([^"\s]+))',
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class LogSnapshot:
    effective_app_id: str = ""
    effective_vdf_path: str = ""
    effective_timestamp: str = ""
    last_url_cmd: str = ""
    last_forced_id: str = ""
    pending_wake: bool = False
    last_force_via_shell: bool = False


class ConsoleLogWatcher:
    """后台守护线程：每 0.7s 增量解析当前 Steam 目录下 logs/console_log.txt 尾部状态。"""

    def __init__(
        self,
        steam_root: str,
        on_change: Optional[Callable[[LogSnapshot], None]] = None,
        match_id_fn: Optional[Callable[[str, str, str], bool]] = None,
        on_force_url_observed: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.steam_root = steam_root
        self.log_path = os.path.join(steam_root, "logs", "console_log.txt") if steam_root else ""
        self._on_change = on_change
        self._match_id_fn = match_id_fn
        self._on_force_url_observed = on_force_url_observed

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._offset: int = -1
        self._effective_app_id: str = ""
        self._effective_vdf_path: str = ""
        self._effective_timestamp: str = ""
        self._last_url_cmd: str = ""
        self._last_forced_id: str = ""
        self._last_force_via_shell = False
        self._pending_target_id: str = ""
        self._software_expected_id: str = ""

        # 同参数去抖（合并同一条指令产生的 ExecCommandLine + ExecuteSteamURL 双日志行，但不同参数立即放行）
        self._last_emitted_arg: str = ""
        self._last_emitted_ts: float = 0.0

    def _ids_match(self, target_id: str, loaded_id: str, vdf_path: str = "") -> bool:
        if not target_id or not loaded_id:
            return False
        if target_id.casefold() == loaded_id.casefold():
            return True
        if self._match_id_fn is not None:
            try:
                return bool(self._match_id_fn(target_id, loaded_id, vdf_path))
            except Exception:
                return False
        return False

    def _normalize_vdf_path(self, raw_path: str) -> str:
        p = raw_path.strip().strip('"')
        if not p:
            return ""
        if not os.path.isabs(p):
            p = os.path.join(self.steam_root, p)
        norm = os.path.normpath(p)
        if len(norm) >= 2 and norm[1] == ":":
            norm = norm[0].upper() + norm[1:]
        return norm

    def get_snapshot(self) -> LogSnapshot:
        with self._lock:
            return LogSnapshot(
                effective_app_id=self._effective_app_id,
                effective_vdf_path=self._effective_vdf_path,
                effective_timestamp=self._effective_timestamp,
                last_url_cmd=self._last_url_cmd,
                last_forced_id=self._last_forced_id,
                pending_wake=bool(self._pending_target_id),
                last_force_via_shell=self._last_force_via_shell,
            )

    def notify_force_dispatched(self, force_id: str, app_id: str = "") -> LogSnapshot:
        """当本软件主动下发 steam://forceinputappid/<force_id> 时同步更新预期状态。"""
        fid = str(force_id or "").strip()
        changed = False
        with self._lock:
            new_url = f"steam://forceinputappid/{fid}"
            if self._last_url_cmd != new_url:
                self._last_url_cmd = new_url
                changed = True
            self._last_forced_id = fid
            self._last_force_via_shell = False
            # 用户刚重新锁定后，即便外部 /0 与先前的 /0 很近也属新命令。
            if self._last_emitted_arg != fid.casefold():
                self._last_emitted_arg = ""
                self._last_emitted_ts = 0.0
            if fid in ("", "0"):
                self._software_expected_id = ""
                if self._pending_target_id:
                    self._pending_target_id = ""
                    changed = True
            else:
                # 代理与原方案可共用逻辑游戏 ID。确认加载时只对照实际下发的槽。
                self._software_expected_id = fid
                if self._pending_target_id != fid:
                    self._pending_target_id = fid
                    changed = True
            snap = self.get_snapshot()

        if changed and self._on_change is not None:
            try:
                self._on_change(snap)
            except Exception:
                pass
        return snap

    def poll_once(self) -> bool:
        """执行单次非阻塞尾部增量检查；若解析后状态发生变更则返回 True。"""
        if not os.path.isfile(self.log_path):
            return False

        try:
            file_size = os.stat(self.log_path).st_size
        except OSError:
            return False

        args_to_emit: list[str] = []
        with self._lock:
            is_initial = self._offset < 0 or file_size < self._offset
            if not is_initial and file_size == self._offset:
                return False

            read_pos = max(0, file_size - INITIAL_TAIL_BYTES) if is_initial else self._offset
            to_read = file_size - read_pos
            if to_read <= 0:
                self._offset = file_size
                return False

            try:
                with open(self.log_path, "rb") as f:
                    f.seek(read_pos)
                    raw_chunk = f.read(to_read)
            except OSError:
                return False

            if not raw_chunk:
                return False

            if is_initial and read_pos > 0:
                first_nl = raw_chunk.find(b"\n")
                if first_nl != -1 and first_nl + 1 < len(raw_chunk):
                    read_pos += first_nl + 1
                    raw_chunk = raw_chunk[first_nl + 1 :]

            last_nl = raw_chunk.rfind(b"\n")
            if last_nl == -1:
                if is_initial:
                    consumed = raw_chunk
                    self._offset = read_pos + len(raw_chunk)
                else:
                    return False
            else:
                consumed = raw_chunk[: last_nl + 1]
                self._offset = read_pos + last_nl + 1

            before_snap = self.get_snapshot()
            text = consumed.replace(b"\x00", b"").decode("utf-8", errors="replace")
            observed_args = self._process_lines_locked(text.splitlines())
            after_snap = self.get_snapshot()

            if (
                not is_initial
                and observed_args
                and self._on_force_url_observed is not None
            ):
                now = time.monotonic()
                for arg in observed_args:
                    arg_low = arg.casefold()
                    if (
                        arg_low == self._last_emitted_arg
                        and (now - self._last_emitted_ts)
                        < FORCE_URL_SAME_ARG_DEBOUNCE_SECONDS
                    ):
                        continue
                    self._last_emitted_arg = arg_low
                    self._last_emitted_ts = now
                    args_to_emit.append(arg)

        changed = after_snap != before_snap
        if changed and self._on_change is not None:
            try:
                self._on_change(after_snap)
            except Exception:
                pass

        if args_to_emit and self._on_force_url_observed is not None:
            for arg in args_to_emit:
                try:
                    self._on_force_url_observed(arg)
                except Exception:
                    pass

        return changed

    def _process_lines_locked(self, lines: list[str]) -> list[str]:
        """解析日志行列表，返回本批日志中依次出现的全部 forceinputappid 参数列表。"""
        observed_args: list[str] = []
        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue

            # 1. 检测 ExecuteSteamURL / ExecCommandLine forceinputappid/<arg>
            if "forceinputappid/" in line or "forceinputappid" in line.casefold():
                m_url = _FORCE_URL_RE.search(line)
                if m_url:
                    url_cmd = m_url.group(1).strip()
                    forced_id = m_url.group(2).strip()
                    # 启动器的 URL 经系统协议处理程序传入，日志有 "--" 分隔符。
                    # 切换器直接调用 steam.exe。紧跟的 ExecuteSteamURL 保留前者的来源。
                    if line[m_url.start():].casefold().startswith("execcommandline:"):
                        self._last_force_via_shell = line[:m_url.start(1)].rstrip().endswith(" --")
                    elif forced_id != self._last_forced_id:
                        self._last_force_via_shell = False
                    self._last_url_cmd = url_cmd
                    self._last_forced_id = forced_id
                    if forced_id == "0":
                        self._pending_target_id = ""
                    else:
                        self._pending_target_id = forced_id
                    if not observed_args or observed_args[-1].casefold() != forced_id.casefold():
                        observed_args.append(forced_id)
                    continue

            # 2. 检测 Loaded Config
            if "Loaded Config for " not in line:
                continue

            m_cfg = _LOADED_CONFIG_RE.search(line)
            if not m_cfg:
                continue

            _path_kind = m_cfg.group(1).strip()
            loaded_app_id = m_cfg.group(2).strip()
            ctrl_idx = m_cfg.group(3).strip()
            raw_vdf_path = m_cfg.group(4).strip()
            vdf_low = raw_vdf_path.casefold()

            if (
                vdf_low.endswith("empty.vdf")
                or vdf_low.endswith("/empty.vdf")
                or vdf_low.endswith("\\empty.vdf")
            ):
                continue

            active_expected = self._pending_target_id or self._software_expected_id
            if loaded_app_id == "769" and active_expected != "769":
                continue

            if (
                loaded_app_id == "443510"
                and active_expected != "443510"
                and self._effective_app_id
                and self._effective_app_id != "443510"
            ):
                continue

            norm_vdf = self._normalize_vdf_path(raw_vdf_path)

            if (
                ctrl_idx == "4294967295"
                and self._effective_app_id == loaded_app_id
                and "steam controller configs" in self._effective_vdf_path.casefold()
                and "steam controller configs" not in norm_vdf.casefold()
            ):
                continue

            m_ts = _TIMESTAMP_RE.match(line)
            ts_str = m_ts.group(1) if m_ts else self._effective_timestamp

            self._effective_app_id = loaded_app_id
            self._effective_vdf_path = norm_vdf
            self._effective_timestamp = ts_str

            if self._pending_target_id and self._ids_match(
                self._pending_target_id, loaded_app_id, norm_vdf
            ):
                self._pending_target_id = ""

        return observed_args

    def start(self) -> None:
        """首次同步解析末尾 64KB 并启动后台 0.7s 守护轮询线程。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()

        self.poll_once()

        def _loop() -> None:
            while not self._stop_event.wait(POLL_INTERVAL_SECONDS):
                try:
                    self.poll_once()
                except Exception:
                    pass

        with self._lock:
            self._thread = threading.Thread(
                target=_loop, name="SteamConsoleLogWatcher", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            t = self._thread
            self._thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
