"""Material 3 Expressive Dark Theme tokens, color blending, Win11 DWM styling, and spring motion helpers.

References:
- https://m3.material.io/ (Material 3 Expressive May 2025 / 2026 tokens)
- https://github.com/kyra-labs/m3exp-web (AndroidX Compose Material3 1.5.0-beta01 parity tokens)
- https://github.com/material-foundation/material-theme-builder (Dark HCT tonal surface hierarchy)
"""

from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
import functools
import math
import sys
import time
import tkinter as tk
import tkinter.font as tkfont
from typing import Callable, Optional


class M3Colors:
    """Material 3 Expressive Dark Theme tonal palette & semantic color roles."""

    # Tonal Surface Hierarchy (HCT Neutral Dark Tone 4 -> Tone 24)
    SURFACE_CONTAINER_LOWEST = "#0F0D13"   # Tone 4: Root window & Win11 DWM caption bar
    SURFACE = "#141218"                    # Tone 6: Base surface
    BACKGROUND = "#141218"                 # Tone 6
    SURFACE_DIM = "#141218"                # Tone 6
    SURFACE_CONTAINER_LOW = "#1D1B20"      # Tone 10: Resting cards
    SURFACE_CONTAINER = "#211F26"          # Tone 12: Segmented nav track / structural grouping
    SURFACE_CONTAINER_HIGH = "#2B2930"     # Tone 17: Search bar / expanded drawer / elevated card
    SURFACE_CONTAINER_HIGHEST = "#36343B"  # Tone 22: Switch off-track / highest emphasis container
    SURFACE_BRIGHT = "#3B383E"             # Tone 24

    # Core Expressive Accent Roles
    PRIMARY = "#D0BCFF"
    ON_PRIMARY = "#381E72"
    PRIMARY_CONTAINER = "#4F378B"
    ON_PRIMARY_CONTAINER = "#EADDFF"
    PRIMARY_FIXED_DIM = "#D0BCFF"

    SECONDARY = "#CCC2DC"
    ON_SECONDARY = "#332D41"
    SECONDARY_CONTAINER = "#4A4458"
    ON_SECONDARY_CONTAINER = "#E8DEF8"

    TERTIARY = "#EFB8C8"
    ON_TERTIARY = "#492532"
    TERTIARY_CONTAINER = "#633B48"
    ON_TERTIARY_CONTAINER = "#FFD8E4"

    # Error / Danger Roles
    ERROR = "#F2B8B5"
    ON_ERROR = "#601410"
    ERROR_CONTAINER = "#8C1D18"
    ON_ERROR_CONTAINER = "#F9DEDC"

    # Content & Outline Roles
    ON_SURFACE = "#E6E0E9"
    ON_SURFACE_VARIANT = "#CAC4D0"
    ON_SURFACE_MUTED = "#938F99"
    OUTLINE = "#938F99"
    OUTLINE_VARIANT = "#49454F"

    # Inverse Roles (Snackbar / High-contrast badges)
    INVERSE_SURFACE = "#E6E0E9"
    INVERSE_ON_SURFACE = "#322F35"
    INVERSE_PRIMARY = "#6750A4"

    # Semantic Emerald (Universal XInput / Keyboard-Mouse / Steam In-Game active)
    EMERALD = "#6EE7B7"
    ON_EMERALD = "#003824"
    EMERALD_CONTAINER = "#114B36"
    ON_EMERALD_CONTAINER = "#A7F3D0"
    EMERALD_OUTLINE = "#237A5B"

    # Semantic Amber (SIAPI Game Action warning / Pending wake)
    AMBER = "#FBBF24"
    ON_AMBER = "#452B00"
    AMBER_CONTAINER = "#593A06"
    ON_AMBER_CONTAINER = "#FDE68A"
    AMBER_OUTLINE = "#8C5E12"

    # Semantic Cyan-Violet (Protected original VDF / Installed status)
    CYAN = "#7DD3FC"
    ON_CYAN = "#00344D"
    CYAN_CONTAINER = "#134563"
    ON_CYAN_CONTAINER = "#BAE6FD"
    CYAN_OUTLINE = "#256B94"


class M3State:
    """Material 3 state layer opacity constants."""

    HOVER = 0.08
    FOCUS = 0.10
    PRESS = 0.12
    DRAG = 0.16
    DISABLED_CONTAINER = 0.10
    DISABLED_CONTENT = 0.38


class M3Shape:
    """Material 3 Expressive corner radius tokens (in logical dp/px at 96 DPI)."""

    NONE = 0
    XS = 4
    SMALL = 8
    CHIP_REST = 10
    MEDIUM = 12
    INNER = 14
    LARGE = 16
    CARD = 18
    LARGE_INCREASED = 20
    HERO = 26
    XL = 28


class M3Space:
    """8px-aligned Material 3 spacing grid tokens (in logical dp/px at 96 DPI)."""

    XXS = 4
    XS = 8
    SM = 12
    MD = 16
    LG = 20
    XL = 24


@functools.lru_cache(maxsize=256)
def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    """Convert '#RRGGBB' or '#RGB' string into an (R, G, B) integer tuple."""
    s = hex_color.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return (20, 18, 24)
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def rgb_to_hex(r: int, g: int, b: int) -> str:
    """Convert clamped 0..255 RGB channels into '#RRGGBB'."""
    r_c = max(0, min(255, int(round(r))))
    g_c = max(0, min(255, int(round(g))))
    b_c = max(0, min(255, int(round(b))))
    return f"#{r_c:02X}{g_c:02X}{b_c:02X}"


@functools.lru_cache(maxsize=512)
def _blend_hex_q(c1: str, c2: str, alpha_milli: int) -> str:
    a = alpha_milli * 0.001
    r1, g1, b1 = hex_to_rgb(c1)
    r2, g2, b2 = hex_to_rgb(c2)
    inv = 1.0 - a
    return rgb_to_hex(
        int(round(r1 * inv + r2 * a)),
        int(round(g1 * inv + g2 * a)),
        int(round(b1 * inv + b2 * a)),
    )


def blend_hex(c1: str, c2: str, alpha: float) -> str:
    """Composite `c2` over `c1` with opacity `alpha` (0.0 -> c1, 1.0 -> c2).

    Used to render authentic Material 3 state layers (+8% hover, +12% press)
    and smooth color transitions on Tkinter Canvas items.
    """
    if alpha <= 0.0:
        return c1
    if alpha >= 1.0:
        return c2
    a_milli = max(0, min(1000, int(round(float(alpha) * 1000.0))))
    if a_milli <= 0:
        return c1
    if a_milli >= 1000:
        return c2
    return _blend_hex_q(c1, c2, a_milli)


def hex_to_colorref(hex_color: str) -> int:
    """Convert '#RRGGBB' to Win32 COLORREF (0x00BBGGRR little-endian format)."""
    r, g, b = hex_to_rgb(hex_color)
    return (b << 16) | (g << 8) | r


def ease_expressive_spatial(t: float) -> float:
    """M3 Expressive fastSpatial spring curve (slight tactile overshoot, settles at 1.0)."""
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    # Underdamped spring approximation (zeta ~ 0.66, natural settling over normalized [0, 1])
    zeta = 0.66
    omega = 6.8
    omega_d = omega * math.sqrt(1.0 - zeta * zeta)
    decay = math.exp(-zeta * omega * t)
    raw = 1.0 - decay * (
        math.cos(omega_d * t) + (zeta / math.sqrt(1.0 - zeta * zeta)) * math.sin(omega_d * t)
    )
    # Ensure exact convergence at t=1.0
    end_decay = math.exp(-zeta * omega)
    end_raw = 1.0 - end_decay * (
        math.cos(omega_d) + (zeta / math.sqrt(1.0 - zeta * zeta)) * math.sin(omega_d)
    )
    return raw / end_raw if abs(end_raw) > 1e-6 else t


def ease_expressive_effects(t: float) -> float:
    """M3 Expressive fastEffects critically damped curve (no overshoot, smooth settle)."""
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    inv = 1.0 - t
    return 1.0 - inv * inv * inv


_ACTIVE_HIGH_RES_IDS: set[int] = set()
_WINMM_PERIOD_ACTIVE: bool = False


def _acquire_high_res_timer(token_id: int) -> None:
    """Enable 1ms WinMM scheduler period on-demand only while >=1 animation is active."""
    global _WINMM_PERIOD_ACTIVE
    was_empty = len(_ACTIVE_HIGH_RES_IDS) == 0
    _ACTIVE_HIGH_RES_IDS.add(token_id)
    if was_empty and not _WINMM_PERIOD_ACTIVE and sys.platform == "win32":
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
            _WINMM_PERIOD_ACTIVE = True
        except Exception:
            pass


def _release_high_res_timer(token_id: int) -> None:
    """Idempotently release 1ms WinMM scheduler period immediately when last animation finishes."""
    global _WINMM_PERIOD_ACTIVE
    _ACTIVE_HIGH_RES_IDS.discard(token_id)
    if not _ACTIVE_HIGH_RES_IDS and _WINMM_PERIOD_ACTIVE and sys.platform == "win32":
        _WINMM_PERIOD_ACTIVE = False
        try:
            ctypes.windll.winmm.timeEndPeriod(1)
        except Exception:
            pass


def _release_all_high_res_timers() -> None:
    global _WINMM_PERIOD_ACTIVE
    _ACTIVE_HIGH_RES_IDS.clear()
    if _WINMM_PERIOD_ACTIVE and sys.platform == "win32":
        _WINMM_PERIOD_ACTIVE = False
        try:
            ctypes.windll.winmm.timeEndPeriod(1)
        except Exception:
            pass


atexit.register(_release_all_high_res_timers)


class WidgetAnimator:
    """High-precision (~120 FPS) frame interpolator with zero idle timers / 0.0% idle CPU."""

    FRAME_MS = 8  # ~120 FPS smooth motion; WinMM 1ms period acquired strictly during active motion

    def __init__(self, widget: tk.Misc) -> None:
        self._widget = widget
        self._after_id: Optional[str] = None
        self._start_ts: float = 0.0
        self._duration_s: float = 0.14
        self._easing: Callable[[float], float] = ease_expressive_effects
        self._on_step: Optional[Callable[[float], None]] = None
        self._on_done: Optional[Callable[[], None]] = None

    @property
    def is_running(self) -> bool:
        return self._after_id is not None

    def cancel(self) -> None:
        try:
            if self._after_id is not None:
                try:
                    self._widget.after_cancel(self._after_id)
                except Exception:
                    pass
                self._after_id = None
        finally:
            _release_high_res_timer(id(self))

    def start(
        self,
        on_step: Callable[[float], None],
        duration_ms: int = 140,
        easing: Callable[[float], float] = ease_expressive_effects,
        on_done: Optional[Callable[[], None]] = None,
    ) -> None:
        """Run interpolation `on_step(eased_progress)` from t=0..1, then release all timers."""
        self.cancel()
        if duration_ms <= 0:
            on_step(1.0)
            if on_done is not None:
                on_done()
            return

        self._start_ts = time.perf_counter()
        self._duration_s = duration_ms / 1000.0
        self._easing = easing
        self._on_step = on_step
        self._on_done = on_done
        _acquire_high_res_timer(id(self))
        self._tick()

    def _tick(self) -> None:
        self._after_id = None
        scheduled_next = False
        try:
            try:
                if not self._widget.winfo_exists():
                    return
            except Exception:
                return

            elapsed = time.perf_counter() - self._start_ts
            raw_t = min(1.0, max(0.0, elapsed / self._duration_s))
            eased = self._easing(raw_t)
            if self._on_step is not None:
                self._on_step(eased)

            if raw_t >= 1.0:
                done_cb = self._on_done
                self._on_step = None
                self._on_done = None
                if done_cb is not None:
                    done_cb()
                return

            try:
                self._after_id = self._widget.after(self.FRAME_MS, self._tick)
                scheduled_next = self._after_id is not None
            except Exception:
                self._after_id = None
        finally:
            if not scheduled_next:
                _release_high_res_timer(id(self))


def enable_high_dpi_awareness() -> None:
    """Idempotently enable Windows Per-Monitor v2 DPI awareness before window creation."""
    if sys.platform != "win32":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def get_system_dpi(root: Optional[tk.Misc] = None) -> float:
    """Query physical monitor DPI reliably."""
    if root is not None:
        try:
            dpi = float(root.winfo_fpixels("1i"))
            if 72.0 <= dpi <= 480.0:
                return dpi
        except Exception:
            pass
    if sys.platform == "win32":
        try:
            dpi = float(ctypes.windll.user32.GetDpiForSystem())
            if 72.0 <= dpi <= 480.0:
                return dpi
        except Exception:
            pass
    return 96.0


def get_toplevel_hwnd(widget: tk.Misc) -> int:
    """Resolve the true Win32 top-level frame HWND for a Tkinter root/Toplevel."""
    widget.update_idletasks()
    child_hwnd = int(widget.winfo_id())
    if sys.platform != "win32":
        return child_hwnd
    try:
        # GA_ROOT = 2 retrieves the root window by walking the chain of parent windows
        GA_ROOT = 2
        user32 = ctypes.windll.user32
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        top_hwnd = user32.GetAncestor(wintypes.HWND(child_hwnd), GA_ROOT)
        if top_hwnd:
            return int(top_hwnd)
    except Exception:
        pass
    try:
        parent = ctypes.windll.user32.GetParent(wintypes.HWND(child_hwnd))
        if parent:
            return int(parent)
    except Exception:
        pass
    return child_hwnd


def apply_win11_dwm_styling(
    window: tk.Misc,
    caption_hex: str = M3Colors.SURFACE_CONTAINER_LOWEST,
    text_hex: str = M3Colors.ON_SURFACE,
    border_hex: Optional[str] = None,
) -> bool:
    """Apply Windows 11 native DWM dark mode, rounded window corners, and seamless caption color.

    Attributes applied:
    - DWMWA_USE_IMMERSIVE_DARK_MODE (20) = 1
    - DWMWA_WINDOW_CORNER_PREFERENCE (33) = DWMWCP_ROUND (2)
    - DWMWA_CAPTION_COLOR (35) = COLORREF(surfaceContainerLowest)
    - DWMWA_TEXT_COLOR (36) = COLORREF(onSurface)
    """
    if sys.platform != "win32":
        return False
    try:
        hwnd = get_toplevel_hwnd(window)
        if not hwnd:
            return False

        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        DWMWA_WINDOW_CORNER_PREFERENCE = 33
        DWMWA_BORDER_COLOR = 34
        DWMWA_CAPTION_COLOR = 35
        DWMWA_TEXT_COLOR = 36
        DWMWCP_ROUND = 2

        dark_val = ctypes.c_int(1)
        hr_dark = dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(dark_val),
            ctypes.sizeof(dark_val),
        )
        if hr_dark != 0:
            # Fallback attribute 19 for early Win10 1809/1903 builds
            dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(hwnd),
                19,
                ctypes.byref(dark_val),
                ctypes.sizeof(dark_val),
            )

        corner_val = ctypes.c_int(DWMWCP_ROUND)
        dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(corner_val),
            ctypes.sizeof(corner_val),
        )

        caption_val = ctypes.c_uint32(hex_to_colorref(caption_hex))
        dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            DWMWA_CAPTION_COLOR,
            ctypes.byref(caption_val),
            ctypes.sizeof(caption_val),
        )

        text_val = ctypes.c_uint32(hex_to_colorref(text_hex))
        dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            DWMWA_TEXT_COLOR,
            ctypes.byref(text_val),
            ctypes.sizeof(text_val),
        )

        if border_hex:
            border_val = ctypes.c_uint32(hex_to_colorref(border_hex))
            dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(hwnd),
                DWMWA_BORDER_COLOR,
                ctypes.byref(border_val),
                ctypes.sizeof(border_val),
            )
        return True
    except Exception:
        return False


def get_window_visible_bounds(hwnd: int) -> tuple[int, int, int, int]:
    """Return exact visible outer frame `(left, top, right, bottom)` excluding invisible Win11 DWM shadow."""
    if sys.platform == "win32" and hwnd:
        rect = wintypes.RECT()
        try:
            dwmapi = ctypes.windll.dwmapi
            dwmapi.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
            DWMWA_EXTENDED_FRAME_BOUNDS = 9
            hr = dwmapi.DwmGetWindowAttribute(
                wintypes.HWND(hwnd),
                DWMWA_EXTENDED_FRAME_BOUNDS,
                ctypes.byref(rect),
                ctypes.sizeof(rect),
            )
            if hr == 0 and rect.right > rect.left:
                return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        except Exception:
            pass
        try:
            if ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
                return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        except Exception:
            pass
    return 0, 0, 616, 804


def get_monitor_work_area(hwnd: int) -> tuple[int, int, int, int]:
    """Return `(left, top, right, bottom)` work area of the monitor containing `hwnd`."""
    if sys.platform == "win32":
        try:
            class MONITORINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD),
                ]

            user32 = ctypes.windll.user32
            user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            user32.MonitorFromWindow.restype = wintypes.HMONITOR
            user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
            user32.GetMonitorInfoW.restype = wintypes.BOOL

            MONITOR_DEFAULTTONEAREST = 2
            hmon = user32.MonitorFromWindow(wintypes.HWND(hwnd), MONITOR_DEFAULTTONEAREST)
            if hmon:
                mi = MONITORINFO()
                mi.cbSize = ctypes.sizeof(MONITORINFO)
                if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    return (
                        int(mi.rcWork.left),
                        int(mi.rcWork.top),
                        int(mi.rcWork.right),
                        int(mi.rcWork.bottom),
                    )
        except Exception:
            pass
        try:
            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
                return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        except Exception:
            pass
    return 0, 0, 1920, 1040


class M3Theme:
    """DPI-aware Material 3 Expressive typography and geometry helper bound to a root window."""

    def __init__(self, root: Optional[tk.Misc] = None) -> None:
        self._root = root
        self._font_obj_cache: dict[tuple[str, int, str], tkfont.Font] = {}
        self.dpi: float = get_system_dpi(root)
        self.scale: float = max(1.0, min(3.0, self.dpi / 96.0))

        available: set[str] = set()
        if root is not None:
            try:
                available = set(tkfont.families(root))
            except Exception:
                available = set()

        self.font_display = self._pick_font(
            available,
            ("Segoe UI Variable Display", "Microsoft YaHei UI", "Segoe UI"),
            "Microsoft YaHei UI",
        )
        self.font_ui = self._pick_font(
            available,
            ("Microsoft YaHei UI", "Segoe UI Variable Text", "Segoe UI"),
            "Microsoft YaHei UI",
        )
        self.font_mono = self._pick_font(
            available,
            ("Cascadia Mono", "Consolas", "Courier New"),
            "Consolas",
        )

    @staticmethod
    def _pick_font(available: set[str], candidates: tuple[str, ...], fallback: str) -> str:
        if not available:
            return candidates[0]
        for name in candidates:
            if name in available:
                return name
        return fallback

    def dp(self, value: float) -> int:
        """Convert logical dp/px (at 96 DPI) to physical screen pixels."""
        if value == 0:
            return 0
        scaled = int(round(value * self.scale))
        return max(1, scaled) if value > 0 else scaled

    def font(
        self,
        px_size: float,
        weight: str = "normal",
        *,
        display: bool = False,
        mono: bool = False,
    ) -> tuple[str, int, str]:
        """Return a Tkinter font tuple using exact negative pixel size to prevent double DPI scaling."""
        family = self.font_mono if mono else (self.font_display if display else self.font_ui)
        pixel_height = -max(9, int(round(px_size * self.scale)))
        return (family, pixel_height, weight)

    def get_font(self, font_spec: tuple[str, int, str], widget: Optional[tk.Misc] = None) -> tkfont.Font:
        """Return a cached `tkfont.Font` object with explicit family/size/weight (safe for multi-word font names)."""
        cached = self._font_obj_cache.get(font_spec)
        if cached is not None:
            return cached
        host = self._root if self._root is not None else widget
        fnt = tkfont.Font(
            root=host,
            family=font_spec[0],
            size=font_spec[1],
            weight=font_spec[2] if len(font_spec) > 2 else "normal",
        )
        self._font_obj_cache[font_spec] = fnt
        return fnt

    # Pre-configured Material 3 Expressive Type Scale helpers
    @property
    def headline_small(self) -> tuple[str, int, str]:
        return self.font(21, "bold", display=True)

    @property
    def title_large(self) -> tuple[str, int, str]:
        return self.font(18, "bold", display=True)

    @property
    def title_medium(self) -> tuple[str, int, str]:
        return self.font(15, "bold")

    @property
    def title_small(self) -> tuple[str, int, str]:
        return self.font(13.5, "bold")

    @property
    def body_large(self) -> tuple[str, int, str]:
        return self.font(14, "normal")

    @property
    def body_medium(self) -> tuple[str, int, str]:
        return self.font(13, "normal")

    @property
    def body_small(self) -> tuple[str, int, str]:
        return self.font(12, "normal")

    @property
    def label_large(self) -> tuple[str, int, str]:
        return self.font(13, "bold")

    @property
    def label_medium(self) -> tuple[str, int, str]:
        return self.font(12, "bold")

    @property
    def label_small(self) -> tuple[str, int, str]:
        return self.font(11, "normal")

    @property
    def label_small_bold(self) -> tuple[str, int, str]:
        return self.font(11, "bold")

    @property
    def mono_medium(self) -> tuple[str, int, str]:
        return self.font(12, "normal", mono=True)

    @property
    def mono_small(self) -> tuple[str, int, str]:
        return self.font(11, "normal", mono=True)
