"""Pure Win32 API + GDI in-memory antialiased system tray module running on a dedicated background thread.

Features:
- Zero external `.ico` files: 32-bit ARGB per-pixel alpha icons rendered in memory via SDF geometry + DIBSection.
- Automatic status badge palette switching:
  * Slate-Violet ("steam"): Handed back to Steam automatic window-following control
  * Emerald ("xinput"): Software forced lock on a universal XInput / Keyboard-Mouse profile
  * Amber ("siapi"): Software forced lock on an SIAPI game-action profile
- Safe 127-WCHAR UTF-16 code-unit truncation for `NOTIFYICONDATAW.szTip`.
- Left click / double-click raises main window; native right-click popup menu provides quick switching.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import threading
from typing import Any, Callable, Optional

import win32api
import win32con
import win32gui

from ui.m3_theme import hex_to_rgb

WM_TRAY_CALLBACK = win32con.WM_USER + 101
WM_TRAY_REFRESH = win32con.WM_USER + 102
WM_TRAY_STOP = win32con.WM_USER + 103

CMD_OPEN_PANEL = 1001
CMD_HAND_BACK = 1002
CMD_EXIT_APP = 1099
CMD_PROFILE_BASE = 2000


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


def _smin(a: float, b: float, k: float = 0.09) -> float:
    """Polynomial smooth-minimum for organic ergonomic controller curves."""
    h = max(k - abs(a - b), 0.0) / k
    return min(a, b) - h * h * k * 0.25


def _sd_round_box(px: float, py: float, bx: float, by: float, r: float) -> float:
    dx = abs(px) - (bx - r)
    dy = abs(py) - (by - r)
    out_d = math.hypot(max(dx, 0.0), max(dy, 0.0))
    in_d = min(max(dx, dy), 0.0)
    return out_d + in_d - r


def _sd_capsule(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
    r: float,
) -> float:
    pax, pay = px - ax, py - ay
    bax, bay = bx - ax, by - ay
    denom = bax * bax + bay * bay
    h = max(0.0, min(1.0, (pax * bax + pay * bay) / denom)) if denom > 1e-9 else 0.0
    return math.hypot(pax - bax * h, pay - bay * h) - r


def create_gamepad_hicon(state: str = "steam", size: int = 32) -> int:
    """Dynamically render a 32-bit per-pixel alpha antialiased HICON in memory using GDI DIBSection.

    `state`:
    - "steam": M3 Slate-Violet badge (automatic Steam control)
    - "xinput": M3 Emerald badge (forced universal XInput lock)
    - "siapi": M3 Amber badge (forced SIAPI action lock)
    """
    palettes = {
        "steam": ("#615785", "#3E3759", "#B4A5E8", "#F4EFFF"),
        "xinput": ("#179465", "#0D5E40", "#7EE2B8", "#F0FFF9"),
        "siapi": ("#D17F08", "#8A4F00", "#FFD27D", "#FFF9EE"),
    }
    top_hex, bot_hex, rim_hex, glyph_hex = palettes.get(state, palettes["steam"])
    tr, tg, tb = hex_to_rgb(top_hex)
    br, bg_c, bb = hex_to_rgb(bot_hex)
    rr, rg, rb = hex_to_rgb(rim_hex)
    gr, gg, gb = hex_to_rgb(glyph_hex)

    aa = 2.1 / float(size)
    buf = bytearray(size * size * 4)

    for y in range(size):
        # Normalized [-1, 1] coordinates (top=-1, bottom=+1)
        ny = ((y + 0.5) / size) * 2.0 - 1.0
        grad_t = max(0.0, min(1.0, (ny + 0.9) / 1.8))
        base_r = tr + (br - tr) * grad_t
        base_g = tg + (bg_c - tg) * grad_t
        base_b = tb + (bb - tb) * grad_t

        for x in range(size):
            nx = ((x + 0.5) / size) * 2.0 - 1.0

            # 1. Rounded squircle badge container
            d_badge = _sd_round_box(nx, ny, 0.90, 0.90, 0.36)
            badge_alpha = max(0.0, min(1.0, 0.5 - d_badge / aa))
            if badge_alpha <= 0.002:
                continue

            # Subtle inner highlight border
            rim_band = 1.0 - min(1.0, abs(d_badge + aa * 0.85) / (aa * 1.15))
            rim_mix = max(0.0, rim_band * 0.65)
            cr = base_r * (1.0 - rim_mix) + rr * rim_mix
            cg = base_g * (1.0 - rim_mix) + rg * rim_mix
            cb = base_b * (1.0 - rim_mix) + rb * rim_mix

            # 2. Ergonomic gamepad silhouette (bridge + left/right angled grips)
            d_bridge = _sd_capsule(nx, ny, -0.29, -0.09, 0.29, -0.09, 0.235)
            d_grip_l = _sd_capsule(nx, ny, -0.31, -0.07, -0.47, 0.35, 0.175)
            d_grip_r = _sd_capsule(nx, ny, 0.31, -0.07, 0.47, 0.35, 0.175)
            d_pad = _smin(d_bridge, min(d_grip_l, d_grip_r), 0.09)

            # Cutouts: D-pad cross on left + ABXY dots on right
            d_dpad_h = _sd_round_box(nx + 0.28, ny + 0.09, 0.145, 0.048, 0.02)
            d_dpad_v = _sd_round_box(nx + 0.28, ny + 0.09, 0.048, 0.145, 0.02)
            d_dpad = min(d_dpad_h, d_dpad_v)

            d_btn1 = math.hypot(nx - 0.23, ny + 0.16) - 0.056
            d_btn2 = math.hypot(nx - 0.34, ny + 0.05) - 0.056
            d_cutout = min(d_dpad, d_btn1, d_btn2)

            # Subtract cutouts from controller body
            d_glyph = max(d_pad, -d_cutout)
            glyph_cov = max(0.0, min(1.0, 0.5 - d_glyph / aa))

            if glyph_cov > 0.0:
                cr = cr * (1.0 - glyph_cov) + gr * glyph_cov
                cg = cg * (1.0 - glyph_cov) + gg * glyph_cov
                cb = cb * (1.0 - glyph_cov) + gb * glyph_cov

            a_byte = int(round(badge_alpha * 255.0))
            idx = (y * size + x) * 4
            # Win32 32-bpp DIB expects BGRA byte order
            buf[idx] = max(0, min(255, int(round(cb))))
            buf[idx + 1] = max(0, min(255, int(round(cg))))
            buf[idx + 2] = max(0, min(255, int(round(cr))))
            buf[idx + 3] = a_byte

    gdi32 = ctypes.windll.gdi32
    user32 = ctypes.windll.user32

    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL

    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth = size
    bmi.biHeight = -size  # Top-down DIB
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = win32con.BI_RGB
    bmi.biSizeImage = size * size * 4

    ppv_bits = ctypes.c_void_p()
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(BITMAPINFOHEADER),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP

    hdc = user32.GetDC(None)
    hbm_color = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(ppv_bits), None, 0)
    user32.ReleaseDC(None, hdc)

    if not hbm_color or not ppv_bits.value:
        return 0

    ctypes.memmove(ppv_bits.value, bytes(buf), len(buf))

    # 1-bpp mask bitmap (word-aligned scanlines)
    stride_bytes = ((size + 15) // 16) * 2
    mask_bytes = bytes(stride_bytes * size)
    gdi32.CreateBitmap.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
    ]
    gdi32.CreateBitmap.restype = wintypes.HBITMAP
    hbm_mask = gdi32.CreateBitmap(size, size, 1, 1, mask_bytes)

    icon_info = ICONINFO()
    icon_info.fIcon = True
    icon_info.xHotspot = 0
    icon_info.yHotspot = 0
    icon_info.hbmMask = hbm_mask
    icon_info.hbmColor = hbm_color

    user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
    user32.CreateIconIndirect.restype = wintypes.HICON
    hicon = user32.CreateIconIndirect(ctypes.byref(icon_info))

    if hbm_color:
        gdi32.DeleteObject(wintypes.HGDIOBJ(hbm_color))
    if hbm_mask:
        gdi32.DeleteObject(wintypes.HGDIOBJ(hbm_mask))

    return int(hicon) if hicon else 0


def destroy_hicon(hicon: int) -> None:
    """Safely destroy a 64-bit Win32 HICON handle."""
    if not hicon:
        return
    try:
        user32 = ctypes.windll.user32
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        user32.DestroyIcon(wintypes.HICON(hicon))
    except Exception:
        pass


def set_window_hicon(hwnd: int, hicon_small: int, hicon_big: Optional[int] = None) -> None:
    """Apply in-memory HICON to a Win32 top-level window caption & taskbar switcher."""
    if not hwnd or not hicon_small:
        return
    try:
        user32 = ctypes.windll.user32
        user32.SendMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.SendMessageW.restype = wintypes.LPARAM
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        user32.SendMessageW(
            wintypes.HWND(hwnd),
            WM_SETICON,
            wintypes.WPARAM(ICON_SMALL),
            wintypes.LPARAM(hicon_small),
        )
        user32.SendMessageW(
            wintypes.HWND(hwnd),
            WM_SETICON,
            wintypes.WPARAM(ICON_BIG),
            wintypes.LPARAM(hicon_big or hicon_small),
        )
    except Exception:
        pass


def truncate_utf16_units(text: str, max_units: int = 125) -> str:
    """Truncate text so its UTF-16 WCHAR length strictly fits NOTIFYICONDATAW.szTip[128]."""
    units = 0
    out: list[str] = []
    for ch in text:
        cost = 2 if ord(ch) > 0xFFFF else 1
        if units + cost > max_units:
            # Reserve 1 unit for ellipsis U+2026
            while out and units + 1 > max_units:
                popped = out.pop()
                units -= 2 if ord(popped) > 0xFFFF else 1
            out.append("…")
            break
        out.append(ch)
        units += cost
    return "".join(out)


def _format_controller_tray_line(status: Any) -> str:
    """Format concise controller connection & battery line for tray tooltip."""
    conn_state = str(getattr(status, "controller_conn_state", "offline") or "offline").lower()
    is_conn = bool(getattr(status, "controller_is_connected", False)) or (
        conn_state in ("wired", "docked", "wireless", "bluetooth")
    )
    raw_text = str(getattr(status, "controller_status_text", "") or "").strip()
    if raw_text:
        st_text = raw_text
    else:
        fallback_map = {
            "wireless": "2.4G 无线",
            "wired": "USB 有线",
            "docked": "底座充电",
            "bluetooth": "蓝牙已连",
            "sleeping": "休眠待机",
            "offline": "未连接",
        }
        st_text = fallback_map.get(conn_state, "未连接")

    raw_pct = getattr(status, "battery_percent", None)
    pct = max(0, min(100, int(raw_pct))) if isinstance(raw_pct, (int, float)) else None
    charging = bool(getattr(status, "battery_is_charging", False))
    cached = bool(getattr(status, "battery_is_cached", False))

    if is_conn:
        if pct is not None:
            chg_tag = " ⚡充电" if charging else ""
            return f"手柄: {st_text} {pct}%{chg_tag}"
        if charging:
            return f"手柄: {st_text} ⚡充电中"
        return f"手柄: {st_text}"

    if conn_state == "sleeping":
        if cached and pct is not None:
            return f"手柄: {st_text} (上次 {pct}%)"
        return f"手柄: {st_text}"

    return f"手柄: {st_text}"


def format_tray_tooltip(status: Any) -> str:
    """Format multi-line tray hover tooltip within Windows 127-WCHAR limit."""
    if status is None:
        return "Steam手柄切换器 [就绪]"

    mode = getattr(status, "control_mode", "steam")
    target_id = getattr(status, "target_app_id", "")
    is_software = mode == "software" and target_id not in ("", "0")
    ingame_id = getattr(status, "ingame_active_app_id", "")

    mode_badge = "软件控制" if is_software else "Steam自动"
    if ingame_id:
        header = f"Steam手柄切换器 [{mode_badge}·游戏中]"
    else:
        header = f"Steam手柄切换器 [{mode_badge}]"

    eff_id = getattr(status, "effective_app_id", "")
    eff_title = getattr(status, "effective_vdf_title", "") or getattr(status, "effective_game_name", "")
    eff_siapi = bool(getattr(status, "effective_is_siapi", False))
    pending_wake = bool(getattr(status, "pending_wake", False))

    if eff_id:
        kind = "SIAPI" if eff_siapi else "通用XInput"
        title_part = str(eff_title) if eff_title else "默认配置"
        if len(title_part) > 26:
            title_part = title_part[:25] + "…"
        line2 = f"当前生效: [{eff_id}] {title_part} ({kind})"
    elif is_software:
        target_name = str(getattr(status, "target_display_name", "") or target_id)
        if len(target_name) > 28:
            target_name = target_name[:27] + "…"
        line2 = f"已锁定: [{target_id}] {target_name}"
    else:
        line2 = "当前生效: 跟随前台窗口自动切换"

    line3 = _format_controller_tray_line(status)
    if pending_wake and is_software:
        line3 += " · 待唤醒加载"

    tip = f"{header}\n{line2}\n{line3}"
    return truncate_utf16_units(tip, max_units=125)


class TrayIcon:
    """Dedicated background-thread Win32 system tray controller."""

    def __init__(
        self,
        on_show_window: Callable[[], None],
        on_hand_back: Callable[[], None],
        on_activate_profile: Callable[[str], None],
        on_exit: Callable[[], None],
        get_xinput_profiles: Optional[Callable[[], list[Any]]] = None,
    ) -> None:
        self._on_show_window = on_show_window
        self._on_hand_back = on_hand_back
        self._on_activate_profile = on_activate_profile
        self._on_exit = on_exit
        self._get_xinput_profiles = get_xinput_profiles

        self._lock = threading.Lock()
        self._icon_state: str = "steam"
        self._tooltip: str = "Steam手柄切换器 [Steam自动]"
        self._control_mode: str = "steam"
        self._target_app_id: str = ""
        self._all_profiles: list[Any] = []
        self._cached_xinput_profiles: list[Any] = []

        self._hwnd: int = 0
        self._hicons: dict[str, int] = {}
        self._thread: Optional[threading.Thread] = None
        self._ready_event = threading.Event()
        self._running = False
        self._notify_added = False
        self._taskbar_created_msg: int = 0

    def start(self) -> None:
        """Start the background Win32 tray message loop thread."""
        if self._running:
            return
        self._running = True
        self._ready_event.clear()
        self._thread = threading.Thread(target=self._thread_main, name="SteamCtrlTrayThread", daemon=True)
        self._thread.start()
        self._ready_event.wait(timeout=3.0)

    def stop(self) -> None:
        """Cleanly remove tray icon, destroy GDI HICONs, and terminate background loop."""
        if not self._running:
            return
        self._running = False
        hwnd = self._hwnd
        if hwnd:
            try:
                win32gui.PostMessage(hwnd, WM_TRAY_STOP, 0, 0)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=2.0)
        self._thread = None

    def update_status(self, status: Any, profiles: Optional[list[Any]] = None) -> None:
        """Thread-safely update tray badge color, hover tooltip, and quick-switch XInput menu list."""
        with self._lock:
            if profiles is not None:
                self._all_profiles = list(profiles)
                self._cached_xinput_profiles = list(profiles)

            mode = getattr(status, "control_mode", "steam") if status is not None else "steam"
            target_id = getattr(status, "target_app_id", "") if status is not None else ""
            self._control_mode = mode
            self._target_app_id = target_id

            if mode != "software" or target_id in ("", "0"):
                new_state = "steam"
            else:
                # Determine whether locked target is SIAPI or XInput
                is_siapi = False
                eff_id = getattr(status, "effective_app_id", "")
                if eff_id and eff_id == target_id:
                    is_siapi = bool(getattr(status, "effective_is_siapi", False))
                else:
                    for p in self._all_profiles:
                        if target_id in (getattr(p, "app_id", ""), getattr(p, "force_id", "")):
                            is_siapi = bool(getattr(p, "is_siapi", False))
                            break
                new_state = "siapi" if is_siapi else "xinput"

            self._icon_state = new_state
            self._tooltip = format_tray_tooltip(status)

        hwnd = self._hwnd
        if hwnd and self._running:
            try:
                win32gui.PostMessage(hwnd, WM_TRAY_REFRESH, 0, 0)
            except Exception:
                pass

    def _thread_main(self) -> None:
        try:
            self._taskbar_created_msg = win32gui.RegisterWindowMessage("TaskbarCreated")
            icon_px = max(32, min(64, int(ctypes.windll.user32.GetSystemMetrics(win32con.SM_CXSMICON) * 2)))
            for st in ("steam", "xinput", "siapi"):
                self._hicons[st] = create_gamepad_hicon(st, size=icon_px)

            wc = win32gui.WNDCLASS()
            hinst = win32api.GetModuleHandle(None)
            wc.hInstance = hinst
            wc.lpszClassName = f"SteamControllerSwitcherTray_{id(self)}"
            wc.lpfnWndProc = self._wnd_proc

            class_atom = win32gui.RegisterClass(wc)
            self._hwnd = win32gui.CreateWindow(
                class_atom,
                "SteamControllerTrayHiddenWindow",
                0,
                0,
                0,
                0,
                0,
                0,
                0,
                hinst,
                None,
            )
            self._add_or_modify_notify_icon(add=True)
        except Exception:
            self._ready_event.set()
            return

        self._ready_event.set()
        try:
            win32gui.PumpMessages()
        finally:
            self._cleanup_win32()

    def _cleanup_win32(self) -> None:
        if self._notify_added and self._hwnd:
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self._hwnd, 1))
            except Exception:
                pass
            self._notify_added = False

        if self._hwnd:
            try:
                win32gui.DestroyWindow(self._hwnd)
            except Exception:
                pass
            self._hwnd = 0

        for hicon in self._hicons.values():
            destroy_hicon(hicon)
        self._hicons.clear()

    def _add_or_modify_notify_icon(self, *, add: bool = False) -> None:
        if not self._hwnd:
            return
        with self._lock:
            st = self._icon_state
            tip = self._tooltip

        hicon = self._hicons.get(st) or next(iter(self._hicons.values()), 0)
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        nid = (self._hwnd, 1, flags, WM_TRAY_CALLBACK, hicon, tip)
        try:
            if add or not self._notify_added:
                win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
                self._notify_added = True
            else:
                win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
        except Exception:
            if not add:
                try:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
                    self._notify_added = True
                except Exception:
                    pass

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_TRAY_CALLBACK:
            if lparam in (win32con.WM_LBUTTONUP, win32con.WM_LBUTTONDBLCLK):
                self._safe_invoke(self._on_show_window)
            elif lparam in (win32con.WM_RBUTTONUP, win32con.WM_CONTEXTMENU):
                self._show_context_menu()
            return 0

        if msg == WM_TRAY_REFRESH:
            self._add_or_modify_notify_icon(add=False)
            return 0

        if msg == WM_TRAY_STOP:
            win32gui.PostQuitMessage(0)
            return 0

        if self._taskbar_created_msg and msg == self._taskbar_created_msg:
            # Windows Explorer restarted: re-register tray icon seamlessly
            self._notify_added = False
            self._add_or_modify_notify_icon(add=True)
            return 0

        if msg == win32con.WM_DESTROY:
            win32gui.PostQuitMessage(0)
            return 0

        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _show_context_menu(self) -> None:
        if not self._hwnd:
            return

        xinput_list: list[Any] = []
        if self._get_xinput_profiles is not None:
            try:
                all_p = self._get_xinput_profiles()
                xinput_list = list(all_p)
            except Exception:
                xinput_list = []

        with self._lock:
            if not xinput_list:
                xinput_list = list(self._cached_xinput_profiles)
            mode = self._control_mode
            target_id = self._target_app_id

        hmenu = win32gui.CreatePopupMenu()
        try:
            win32gui.AppendMenu(hmenu, win32con.MF_STRING, CMD_OPEN_PANEL, "打开主面板")
            win32gui.SetMenuDefaultItem(hmenu, CMD_OPEN_PANEL, 0)

            steam_flags = win32con.MF_STRING | (
                win32con.MF_CHECKED if (mode != "software" or target_id in ("", "0")) else 0
            )
            win32gui.AppendMenu(hmenu, steam_flags, CMD_HAND_BACK, "交还给 Steam 控制 (自动跟随)")
            win32gui.AppendMenu(hmenu, win32con.MF_SEPARATOR, 0, "")

            cmd_map: dict[int, str] = {}
            if xinput_list:
                # Prioritize core profiles (2622380 / 413080 desktop) first, normal games by mtime, virtual layers last
                def _tray_sort_key(p: Any) -> tuple[int, float]:
                    aid = str(getattr(p, "app_id", ""))
                    if aid == "2622380":
                        tier = 0
                    elif aid == "413080":
                        tier = 1
                    elif aid in ("443510", "769", "241100", "413090"):
                        tier = 3
                    else:
                        tier = 2
                    return (tier, -float(getattr(p, "last_modified", 0.0)))

                sorted_profiles = sorted(xinput_list, key=_tray_sort_key)[:12]

                for idx, prof in enumerate(sorted_profiles):
                    cmd_id = CMD_PROFILE_BASE + idx
                    app_id = str(getattr(prof, "app_id", ""))
                    force_id = str(getattr(prof, "force_id", "") or app_id)
                    gname = str(getattr(prof, "game_name", "") or app_id)
                    vtitle = str(getattr(prof, "vdf_title", "") or "默认方案")
                    label = f"锁定: [{app_id}] {gname} — {vtitle}"
                    if len(label) > 52:
                        label = label[:51] + "…"

                    is_locked = mode == "software" and target_id in (app_id, force_id) and target_id not in ("", "0")
                    p_flags = win32con.MF_STRING | (win32con.MF_CHECKED if is_locked else 0)
                    win32gui.AppendMenu(hmenu, p_flags, cmd_id, label)
                    cmd_map[cmd_id] = app_id
            else:
                win32gui.AppendMenu(
                    hmenu,
                    win32con.MF_STRING | win32con.MF_GRAYED,
                    0,
                    "暂无可用方案",
                )

            win32gui.AppendMenu(hmenu, win32con.MF_SEPARATOR, 0, "")
            win32gui.AppendMenu(hmenu, win32con.MF_STRING, CMD_EXIT_APP, "退出程序")

            pos_x, pos_y = win32gui.GetCursorPos()
            try:
                win32gui.SetForegroundWindow(self._hwnd)
            except Exception:
                pass

            selected_cmd = win32gui.TrackPopupMenu(
                hmenu,
                win32con.TPM_LEFTALIGN
                | win32con.TPM_BOTTOMALIGN
                | win32con.TPM_RIGHTBUTTON
                | win32con.TPM_RETURNCMD
                | win32con.TPM_NONOTIFY,
                pos_x,
                pos_y,
                0,
                self._hwnd,
                None,
            )
            win32gui.PostMessage(self._hwnd, win32con.WM_NULL, 0, 0)

            if selected_cmd == CMD_OPEN_PANEL:
                self._safe_invoke(self._on_show_window)
            elif selected_cmd == CMD_HAND_BACK:
                self._safe_invoke(self._on_hand_back)
            elif selected_cmd == CMD_EXIT_APP:
                self._safe_invoke(self._on_exit)
            elif selected_cmd in cmd_map:
                chosen_app_id = cmd_map[selected_cmd]
                self._safe_invoke(lambda: self._on_activate_profile(chosen_app_id))
        finally:
            try:
                win32gui.DestroyMenu(hmenu)
            except Exception:
                pass

    @staticmethod
    def _safe_invoke(cb: Optional[Callable[[], None]]) -> None:
        if cb is not None:
            try:
                cb()
            except Exception:
                pass
