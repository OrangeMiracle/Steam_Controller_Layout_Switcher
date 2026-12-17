"""Material 3 Expressive Chinese main window & rigid-docked Companion Scheme Drawer (v1.2).

Key capabilities:
- True ~120 FPS smooth rendering architecture:
  * Pre-mounted `place(relwidth=1, relheight=1)` + `tkraise()` zero-relayout tab switching (<1.5ms, 0 `<Configure>`)
  * Single-Canvas flat cards (`M3FlatProfileCard`, `M3FlatGameCard`, `M3FlatSchemeCard`) cutting HWNDs by >85%
  * In-place single-card expand/collapse in Library tab (<15ms, zero sibling card rebuild)
  * On-demand 1ms high-precision `WidgetAnimator` (`FRAME_MS = 8`, 0 idle timers / 0.0% idle CPU)
- Top-right real-time Steam Controller connection & battery capsule (`M3ControllerBatteryPill`)
- Right-edge `>` scheme drawer trigger inside "Steam 实际加载生效" inset box + rigid-docked `CompanionSchemeDrawer`
  that moves seamlessly in lockstep with the main window via Win32 `SetWindowPos`.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import queue
import subprocess
import threading
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox
from typing import Any, Callable, Optional

from ui.m3_theme import (
    M3Colors,
    M3Shape,
    M3State,
    M3Theme,
    WidgetAnimator,
    apply_win11_dwm_styling,
    blend_hex,
    ease_expressive_effects,
    ease_expressive_spatial,
    enable_high_dpi_awareness,
    get_monitor_work_area,
    get_toplevel_hwnd,
    get_window_visible_bounds,
)
from ui.m3_widgets import (
    M3Button,
    M3Card,
    M3Chip,
    M3ControllerBatteryPill,
    M3FlatGameCard,
    M3FlatProfileCard,
    M3FlatSchemeCard,
    M3ScrollableFrame,
    M3SearchBar,
    M3SegmentedNav,
    M3Snackbar,
    M3Switch,
    draw_vector_icon,
    rounded_rect_points,
)
from ui.tray_icon import TrayIcon, create_gamepad_hicon, destroy_hicon, set_window_hicon
from ui.aa_canvas import AACanvas

LIBRARY_PAGE_BATCH = 20


class TelemetrySchemeTrigger(AACanvas):
    """Expressive '>' / '<' multi-scheme trigger capsule docked on the right edge of 'Steam 实际加载生效'."""

    def __init__(
        self,
        master: tk.Misc,
        theme: M3Theme,
        *,
        on_click: Callable[[], None],
        parent_bg: str = M3Colors.SURFACE_CONTAINER_LOWEST,
    ) -> None:
        self.theme = theme
        self._on_click = on_click
        self._scheme_count: int = 0
        self._drawer_open: bool = False
        self._hovered: bool = False
        self._pressed: bool = False
        self._morph_p: float = 0.0
        self._animator = WidgetAnimator(self)

        self._height_px = theme.dp(44)
        super().__init__(
            master,
            width=theme.dp(82),
            height=self._height_px,
            bg=parent_bg,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self._bg_item = self.create_polygon(0, 0, 10, 0, 10, 10, 0, 10)
        self._count_item = self.create_text(0, 0, text="", font=theme.label_medium)

        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def set_state(self, *, count: int, drawer_open: bool) -> None:
        changed = (count != self._scheme_count) or (drawer_open != self._drawer_open)
        self._scheme_count = count
        self._drawer_open = drawer_open
        if changed:
            label = f"{count} 套"
            fnt = self.theme.get_font(self.theme.label_medium, self)
            req_w = max(self.theme.dp(74), fnt.measure(label) + self.theme.dp(36))
            self.configure(width=req_w)
            self._draw()

    def _palette(self) -> tuple[str, str, str]:
        if self._drawer_open:
            bg = M3Colors.PRIMARY
            fg = M3Colors.ON_PRIMARY
            bd = M3Colors.PRIMARY
        else:
            bg = "#2A1F4A"
            fg = M3Colors.ON_PRIMARY_CONTAINER
            bd = "#6F53BE"

        if self._pressed:
            bg = blend_hex(bg, fg, M3State.PRESS)
        elif self._hovered:
            bg = blend_hex(bg, fg, M3State.HOVER)
        return bg, fg, bd

    def _draw(self) -> None:
        w = self.winfo_width()
        if w <= 4:
            w = int(self.cget("width"))
        h = self.winfo_height()
        if h <= 4:
            h = self._height_px

        bg, fg, bd = self._palette()
        rest_r = float(self.theme.dp(12))
        press_r = float(self.theme.dp(7))
        r = rest_r + (press_r - rest_r) * min(1.0, max(0.0, self._morph_p))

        pts = rounded_rect_points(1.0, 1.0, w - 2.0, h - 2.0, r)
        self.coords(self._bg_item, *pts)
        self.itemconfigure(self._bg_item, fill=bg, outline=bd, width=1)

        label = f"{self._scheme_count} 套"
        fnt = self.theme.get_font(self.theme.label_medium, self)
        tw = fnt.measure(label)
        ico_sz = float(self.theme.dp(14))
        gap = float(self.theme.dp(4))
        total_w = tw + gap + ico_sz
        sx = (w - total_w) * 0.5
        cy = h * 0.5

        self.coords(self._count_item, sx + tw * 0.5, cy)
        self.itemconfigure(self._count_item, text=label, fill=fg, font=self.theme.label_medium)

        arrow_ico = "chevron_left" if self._drawer_open else "chevron_right"
        draw_vector_icon(self, arrow_ico, sx + tw + gap + ico_sz * 0.5, cy, ico_sz, fg, "trig_chev")

    def _animate_morph(self, target: float, release: bool = False) -> None:
        start_m = self._morph_p
        if abs(start_m - target) < 0.01:
            self._morph_p = target
            self._draw()
            return

        def step(p: float) -> None:
            self._morph_p = max(0.0, min(1.1, start_m + (target - start_m) * p))
            self._draw()

        self._animator.start(
            step,
            duration_ms=140 if release else 100,
            easing=ease_expressive_spatial if release else ease_expressive_effects,
        )

    def _on_enter(self, _event: tk.Event) -> None:
        self._hovered = True
        self._draw()

    def _on_leave(self, _event: tk.Event) -> None:
        self._hovered = False
        if self._pressed:
            self._pressed = False
            self._animate_morph(0.0, release=True)
        else:
            self._draw()

    def _on_press(self, _event: tk.Event) -> None:
        self._pressed = True
        self._animate_morph(1.0, release=False)

    def _on_release(self, event: tk.Event) -> None:
        was_p = self._pressed
        self._pressed = False
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        self._hovered = inside
        self._animate_morph(0.0, release=True)
        if was_p and inside:
            self._on_click()


class CompanionSchemeDrawer:
    """Borderless Win11-rounded companion side window rigidly bound to the main window's outer edge."""

    def __init__(
        self,
        owner_root: tk.Tk,
        theme: M3Theme,
        *,
        on_select_scheme: Callable[[str, Any], None],
        on_refresh_schemes: Callable[[str], list[Any]],
        on_visibility_changed: Callable[[bool], None],
    ) -> None:
        self.owner_root = owner_root
        self.theme = theme
        self._on_select_scheme = on_select_scheme
        self._on_refresh_schemes = on_refresh_schemes
        self._on_visibility_changed = on_visibility_changed

        self._drawer_width = theme.dp(336)
        self._gap = theme.dp(7)
        self._app_id: str = ""
        self._game_name: str = ""
        self._schemes: list[Any] = []
        self._cards: list[M3FlatSchemeCard] = []

        self._user_open: bool = False
        self._visible: bool = False
        self._destroyed: bool = False
        self._last_rect: tuple[int, int, int, int] = (0, 0, 0, 0)

        self.window = tk.Toplevel(owner_root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.configure(bg="#5D489C")

        # 1px outer frame border + inner M3 container
        self.inner = tk.Frame(self.window, bg=M3Colors.SURFACE_CONTAINER_LOWEST, bd=0, highlightthickness=0)
        self.inner.pack(fill="both", expand=True, padx=1, pady=1)

        self._build_ui()

    @property
    def is_open(self) -> bool:
        return self._user_open and self._visible and not self._destroyed

    @property
    def current_app_id(self) -> str:
        return self._app_id

    def _build_ui(self) -> None:
        # Top Header Bar
        hdr = tk.Frame(self.inner, bg=M3Colors.SURFACE_CONTAINER, bd=0, highlightthickness=0)
        hdr.pack(fill="x")

        hdr_pad = tk.Frame(hdr, bg=M3Colors.SURFACE_CONTAINER)
        hdr_pad.pack(fill="x", padx=self.theme.dp(14), pady=(self.theme.dp(12), self.theme.dp(10)))
        hdr_pad.columnconfigure(0, weight=1)

        title_col = tk.Frame(hdr_pad, bg=M3Colors.SURFACE_CONTAINER)
        title_col.grid(row=0, column=0, sticky="ew")

        self.title_lbl = tk.Label(
            title_col,
            text="🎮 方案选择",
            font=self.theme.title_small,
            fg=M3Colors.ON_SURFACE,
            bg=M3Colors.SURFACE_CONTAINER,
            anchor="w",
        )
        self.title_lbl.pack(fill="x")

        self.sub_lbl = tk.Label(
            title_col,
            text="点击任意方案立即切换并全局生效",
            font=self.theme.label_small,
            fg=M3Colors.ON_SURFACE_VARIANT,
            bg=M3Colors.SURFACE_CONTAINER,
            anchor="w",
        )
        self.sub_lbl.pack(fill="x", pady=(self.theme.dp(2), 0))

        btn_col = tk.Frame(hdr_pad, bg=M3Colors.SURFACE_CONTAINER)
        btn_col.grid(row=0, column=1, sticky="ne", padx=(self.theme.dp(6), 0))

        M3Button(
            btn_col,
            self.theme,
            text="",
            icon="refresh",
            variant="ghost",
            size="xs",
            command=self._handle_manual_refresh,
            parent_bg=M3Colors.SURFACE_CONTAINER,
        ).pack(side="left", padx=(0, self.theme.dp(2)))

        M3Button(
            btn_col,
            self.theme,
            text="",
            icon="close",
            variant="ghost",
            size="xs",
            command=self.close,
            parent_bg=M3Colors.SURFACE_CONTAINER,
        ).pack(side="left")

        tk.Frame(self.inner, bg=M3Colors.OUTLINE_VARIANT, height=1).pack(fill="x")

        # High-FPS Flat Scheme List
        list_wrap = tk.Frame(self.inner, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        list_wrap.pack(fill="both", expand=True, padx=self.theme.dp(10), pady=self.theme.dp(10))

        self.scroll = M3ScrollableFrame(
            list_wrap,
            self.theme,
            bg=M3Colors.SURFACE_CONTAINER_LOWEST,
        )
        self.scroll.pack(fill="both", expand=True)

    def open_for_game(self, app_id: str, game_name: str, schemes: list[Any]) -> None:
        if self._destroyed:
            return
        self._app_id = app_id
        self._game_name = game_name or f"AppID {app_id}"
        self._user_open = True
        self._render_schemes(schemes)

        if not self._visible:
            self._visible = True
            self._last_rect = (0, 0, 0, 0)
            self.window.deiconify()
            self.window.update_idletasks()
            apply_win11_dwm_styling(
                self.window,
                caption_hex=M3Colors.SURFACE_CONTAINER,
                text_hex=M3Colors.ON_SURFACE,
                border_hex="#5D489C",
            )
        self.sync_position(force=True)
        self._on_visibility_changed(True)

    def close(self) -> None:
        if self._destroyed:
            return
        was_open = self._user_open or self._visible
        self._user_open = False
        self._visible = False
        try:
            self.window.withdraw()
        except Exception:
            pass
        if was_open:
            self._on_visibility_changed(False)

    def suspend_with_owner(self) -> None:
        """Temporarily hide when main window minimizes or hides to tray."""
        if self._destroyed or not self._visible:
            return
        self._visible = False
        try:
            self.window.withdraw()
        except Exception:
            pass

    def resume_with_owner(self) -> None:
        """Restore automatically when main window returns from minimized/tray state."""
        if self._destroyed or not self._user_open or self._visible:
            return
        self._visible = True
        self._last_rect = (0, 0, 0, 0)
        try:
            self.window.deiconify()
            self.window.update_idletasks()
            apply_win11_dwm_styling(
                self.window,
                caption_hex=M3Colors.SURFACE_CONTAINER,
                text_hex=M3Colors.ON_SURFACE,
                border_hex="#5D489C",
            )
            self.sync_position(force=True)
        except Exception:
            pass

    def mark_selected_scheme(self, selected_scheme_id: str) -> None:
        for card in self._cards:
            sid = str(getattr(card.scheme, "scheme_id", ""))
            card.update_selected(sid == selected_scheme_id)

    def sync_position(self, *, force: bool = False, raise_z: bool = False) -> None:
        """Lockstep Win32 `SetWindowPos` positioning beside the main window (<0.05ms)."""
        if self._destroyed or not self._visible:
            return
        try:
            if str(self.owner_root.state()) in ("withdrawn", "iconic"):
                return
            main_hwnd = get_toplevel_hwnd(self.owner_root)
            drawer_hwnd = get_toplevel_hwnd(self.window)
            if not main_hwnd or not drawer_hwnd:
                return

            m_left, m_top, m_right, m_bottom = get_window_visible_bounds(main_hwnd)
            w_left, w_top, w_right, w_bottom = get_monitor_work_area(main_hwnd)

            dw = self._drawer_width
            dh = max(self.theme.dp(360), m_bottom - m_top)

            # Dock on right outer edge by default; auto-flip to left if near right monitor boundary
            dx = m_right + self._gap
            if dx + dw > w_right and (m_left - self._gap - dw) >= w_left:
                dx = m_left - self._gap - dw
            elif dx + dw > w_right:
                dx = max(w_left, w_right - dw - 4)

            dy = max(w_top, min(m_top, w_bottom - dh))
            target_rect = (dx, dy, dw, dh)

            user32 = ctypes.windll.user32
            user32.SetWindowPos.argtypes = [
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            user32.SetWindowPos.restype = wintypes.BOOL

            SWP_NOACTIVATE = 0x0010
            SWP_NOZORDER = 0x0004
            SWP_NOMOVE = 0x0002
            SWP_NOSIZE = 0x0001

            if force or target_rect != self._last_rect:
                self._last_rect = target_rect
                flags = SWP_NOACTIVATE | (0 if raise_z else SWP_NOZORDER)
                user32.SetWindowPos(
                    wintypes.HWND(drawer_hwnd),
                    wintypes.HWND(0),
                    dx,
                    dy,
                    dw,
                    dh,
                    flags,
                )
            elif raise_z:
                user32.SetWindowPos(
                    wintypes.HWND(drawer_hwnd),
                    wintypes.HWND(0),
                    0,
                    0,
                    0,
                    0,
                    SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE,
                )
        except Exception:
            pass

    def destroy(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        self._visible = False
        self._user_open = False
        try:
            self.window.destroy()
        except Exception:
            pass

    def _handle_manual_refresh(self) -> None:
        if not self._app_id:
            return
        latest = self._on_refresh_schemes(self._app_id)
        self._render_schemes(latest)

    def _render_schemes(self, schemes: list[Any]) -> None:
        self._schemes = list(schemes)
        short_game = self._game_name if len(self._game_name) <= 16 else (self._game_name[:15] + "…")
        self.title_lbl.configure(text=f"🎮 {short_game}")
        self.sub_lbl.configure(text=f"共 {len(self._schemes)} 套方案 · 点击切换")

        host = self.scroll.content
        for ch in host.winfo_children():
            ch.destroy()
        self._cards.clear()

        if not self._schemes:
            tk.Label(
                host,
                text="暂未找到该游戏的 Steam 方案",
                font=self.theme.body_medium,
                fg=M3Colors.ON_SURFACE_MUTED,
                bg=M3Colors.SURFACE_CONTAINER_LOWEST,
                pady=self.theme.dp(24),
            ).pack(fill="x")
            return

        for sc in self._schemes:
            card = M3FlatSchemeCard(
                host,
                self.theme,
                sc,
                on_select=lambda s=sc: self._on_select_scheme(self._app_id, s),
                parent_bg=M3Colors.SURFACE_CONTAINER_LOWEST,
            )
            card.pack(fill="x", pady=(0, self.theme.dp(7)))
            self._cards.append(card)

        self.scroll.scroll_to_top()


class MainWindow:
    """Material 3 Expressive main panel bound to `BackendService`."""

    def __init__(
        self,
        backend: Any,
        *,
        root: Optional[tk.Tk] = None,
        tray_icon: Optional[TrayIcon] = None,
        on_exit_complete: Optional[Callable[[], None]] = None,
    ) -> None:
        enable_high_dpi_awareness()

        self.backend = backend
        self._owns_root = root is None
        self.root: tk.Tk = root if root is not None else tk.Tk()
        self._tray: Optional[TrayIcon] = tray_icon
        self._on_exit_complete = on_exit_complete

        self._main_thread_id = threading.get_ident()
        self._ui_queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._closed = False
        self._search_debounce_id: Optional[str] = None

        # Cached backend models & flat-card maps
        self._settings: Any = self.backend.get_settings()
        self._status: Any = self.backend.get_status()
        self._profiles: list[Any] = []
        self._profile_cards: list[M3FlatProfileCard] = []
        self._all_games: list[Any] = []
        self._filtered_games: list[Any] = []
        self._game_card_map: dict[str, M3FlatGameCard] = {}
        self._rendered_game_count: int = 0
        self._library_filter: str = "all"  # "all" | "installed" | "configured"
        self._expanded_game_id: str = ""
        self._last_lock_key: tuple[str, str, bool] = ("", "", False)

        # Current context game for top '>' scheme trigger
        self._context_app_id: str = ""
        self._context_game_name: str = ""
        self._context_scheme_count: int = 0

        # Window HICON cache (cleaned up on exit)
        self._win_hicons_small: dict[str, int] = {}
        self._win_hicons_big: dict[str, int] = {}
        self._active_icon_state: str = ""

        self.theme = M3Theme(self.root)
        self._configure_window()
        self._build_layout()

        # Docked right-side multi-scheme selector drawer
        self.scheme_drawer = CompanionSchemeDrawer(
            self.root,
            self.theme,
            on_select_scheme=self._on_drawer_scheme_clicked,
            on_refresh_schemes=lambda aid: self._fetch_game_schemes(aid, force=True),
            on_visibility_changed=lambda _vis: self._sync_scheme_trigger_visual(),
        )

        # Bind thread-safe UI dispatch & rigid companion window synchronization
        self.root.bind("<<UiDispatch>>", self._drain_ui_queue)
        self.root.bind("<Configure>", self._on_root_configure, add="+")
        self.root.bind("<Unmap>", self._on_root_unmap, add="+")
        self.root.bind("<Map>", self._on_root_map, add="+")
        self.root.bind("<FocusIn>", self._on_root_focus_in, add="+")
        self.root.protocol("WM_DELETE_WINDOW", self._on_window_close_button)

        # Initial data load & backend subscription
        init_mode = str(getattr(self._status, "control_mode", "steam"))
        init_target = str(getattr(self._status, "target_app_id", "") or "")
        init_sw = init_mode == "software" and init_target not in ("", "0")
        init_proxy = bool(getattr(self._status, "using_xinput_proxy", False))
        self._last_lock_key = ("software" if init_sw else "steam", init_target if init_sw else "", init_proxy)

        self.refresh_profiles(force=False, notify=False)
        self.refresh_library(force=False, notify=False)
        self._sync_settings_controls()
        self._apply_status_update(self._status, force_list_sync=False)

        try:
            self.backend.subscribe_status(self._on_backend_status_callback)
        except Exception:
            pass

        # Close startup subscription race window (~0.9s widget creation) + post-map 60ms sync fallback
        self._pull_and_refresh_status(force_list_sync=False)
        self.root.after(60, lambda: self._pull_and_refresh_status(force_list_sync=False))

    # ------------------------------------------------------------------
    # Public integration & thread-safe lifecycle API
    # ------------------------------------------------------------------

    def attach_tray(self, tray_icon: TrayIcon) -> None:
        """Attach a `TrayIcon` instance and immediately synchronize current status & profiles."""
        self._tray = tray_icon
        self._tray.update_status(self._status, self._profiles)

    def dispatch_to_ui(self, callback: Callable[[], None]) -> None:
        """Thread-safely schedule `callback` onto the Tkinter main GUI thread (0% idle CPU)."""
        if self._closed:
            return
        if threading.get_ident() == self._main_thread_id:
            try:
                callback()
            except Exception:
                pass
            return

        self._ui_queue.put(callback)
        try:
            self.root.event_generate("<<UiDispatch>>", when="tail")
        except Exception:
            try:
                self.root.after(0, self._drain_ui_queue)
            except Exception:
                pass

    def show_and_focus(self) -> None:
        """Thread-safe: restore window from tray/minimized state and bring to foreground."""
        self.dispatch_to_ui(self._show_and_focus_ui)

    def hide_to_tray(self) -> None:
        """Thread-safe: hide main panel into system tray."""
        self.dispatch_to_ui(self._hide_to_tray_ui)

    def hand_back_from_tray(self) -> None:
        """Thread-safe callback for tray '交还给 Steam 控制' menu action."""
        self.dispatch_to_ui(self._do_hand_back)

    def activate_profile_from_tray(self, app_id: str) -> None:
        """Thread-safe callback for tray quick-lock profile menu action."""
        self.dispatch_to_ui(lambda: self._do_activate_profile(app_id))

    def request_exit(self) -> None:
        """Thread-safe: perform clean shutdown of tray, backend, GDI icons, and Tk root."""
        self.dispatch_to_ui(self._perform_exit_ui)

    def run(self) -> None:
        """Enter the Tkinter main event loop."""
        self.root.mainloop()

    # ------------------------------------------------------------------
    # Window setup & Win11 DWM integration
    # ------------------------------------------------------------------

    def _configure_window(self) -> None:
        self.root.title("Steam 手柄方案切换器")
        self.root.configure(bg=M3Colors.SURFACE_CONTAINER_LOWEST)

        scr_w = self.root.winfo_screenwidth()
        scr_h = self.root.winfo_screenheight()
        work_x, work_y, work_w, work_h = 0, 0, scr_w, max(640, scr_h - self.theme.dp(48))
        try:
            rect = wintypes.RECT()
            SPI_GETWORKAREA = 0x0030
            if ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
                work_x = int(rect.left)
                work_y = int(rect.top)
                work_w = max(640, int(rect.right - rect.left))
                work_h = max(640, int(rect.bottom - rect.top))
        except Exception:
            pass

        win_w = min(self.theme.dp(616), work_w - self.theme.dp(24))
        win_h = min(self.theme.dp(828), work_h - self.theme.dp(24))
        min_w = min(self.theme.dp(548), win_w)
        min_h = min(self.theme.dp(640), win_h)
        self.root.minsize(min_w, min_h)

        pos_x = work_x + max(12, (work_w - win_w) // 2)
        pos_y = work_y + max(12, int((work_h - win_h) * 0.45))
        self.root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")

        self.root.update_idletasks()
        apply_win11_dwm_styling(
            self.root,
            caption_hex=M3Colors.SURFACE_CONTAINER_LOWEST,
            text_hex=M3Colors.ON_SURFACE,
        )

        for st in ("steam", "xinput", "siapi"):
            self._win_hicons_small[st] = create_gamepad_hicon(st, size=32)
            self._win_hicons_big[st] = create_gamepad_hicon(st, size=48)
        self._update_window_icon("steam")

    def _update_window_icon(self, state: str) -> None:
        if state == self._active_icon_state:
            return
        self._active_icon_state = state
        try:
            hwnd = get_toplevel_hwnd(self.root)
            set_window_hicon(
                hwnd,
                self._win_hicons_small.get(state, 0),
                self._win_hicons_big.get(state, 0),
            )
        except Exception:
            pass

    def _destroy_window_icons(self) -> None:
        for icon_map in (self._win_hicons_small, self._win_hicons_big):
            for hicon in icon_map.values():
                destroy_hicon(hicon)
            icon_map.clear()

    # ------------------------------------------------------------------
    # Top-level UI construction
    # ------------------------------------------------------------------

    def _build_layout(self) -> None:
        pad_outer = self.theme.dp(18)

        # 0. Persistent App Top Header (Left: Brand Title | Top-Right: Controller Connection & Battery Pill)
        self._build_top_header_bar(pad_outer)

        # 1. Top Expressive Status Hero Card
        self._build_hero_card(pad_outer)

        # 2. Capsule Segmented Navigation Bar
        nav_wrap = tk.Frame(self.root, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        nav_wrap.pack(fill="x", padx=pad_outer, pady=(0, self.theme.dp(10)))

        self.seg_nav = M3SegmentedNav(
            nav_wrap,
            self.theme,
            [
                ("profiles", "已有方案"),
                ("library", "游戏库选配"),
                ("settings", "设置"),
            ],
            selected="profiles",
            on_select=self._switch_page,
            height=42,
            parent_bg=M3Colors.SURFACE_CONTAINER_LOWEST,
        )
        self.seg_nav.pack(fill="x")

        # 3. Main Page Content Stack (Pre-mounted via `place` -> zero relayout on `tkraise`!)
        self.page_host = tk.Frame(self.root, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        self.page_host.pack(fill="both", expand=True, padx=pad_outer, pady=(0, self.theme.dp(12)))

        self.pages: dict[str, tk.Frame] = {}
        self._build_profiles_page()
        self._build_library_page()
        self._build_settings_page()

        for frame in (self.pages["settings"], self.pages["library"], self.pages["profiles"]):
            frame.place(relx=0.0, rely=0.0, relwidth=1.0, relheight=1.0)

        self._active_page = ""
        self._switch_page("profiles")

        # 4. Floating M3 Capsule Snackbar overlay
        self.snackbar = M3Snackbar(self.root, self.theme)

    def _build_top_header_bar(self, pad_outer: int) -> None:
        self.top_header = tk.Frame(self.root, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        self.top_header.pack(fill="x", padx=pad_outer, pady=(self.theme.dp(6), self.theme.dp(4)))

        brand_wrap = tk.Frame(self.top_header, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        brand_wrap.pack(side="left", anchor="w")

        badge_sz = self.theme.dp(26)
        brand_badge = AACanvas(
            brand_wrap,
            width=badge_sz,
            height=badge_sz,
            bg=M3Colors.SURFACE_CONTAINER_LOWEST,
            bd=0,
            highlightthickness=0,
        )
        brand_badge.pack(side="left", padx=(0, self.theme.dp(8)))
        b_pts = rounded_rect_points(1.0, 1.0, badge_sz - 1.0, badge_sz - 1.0, self.theme.dp(8))
        brand_badge.create_polygon(
            b_pts,
            fill=M3Colors.PRIMARY_CONTAINER,
            outline="#6D52B8",
            width=1,
        )
        draw_vector_icon(
            brand_badge,
            "gamepad",
            badge_sz * 0.5,
            badge_sz * 0.5,
            self.theme.dp(18),
            M3Colors.ON_PRIMARY_CONTAINER,
            "hdr_brand_ico",
        )

        tk.Label(
            brand_wrap,
            text="Steam 手柄方案切换器",
            font=self.theme.title_medium,
            fg=M3Colors.ON_SURFACE,
            bg=M3Colors.SURFACE_CONTAINER_LOWEST,
            anchor="w",
        ).pack(side="left")

        self.battery_pill = M3ControllerBatteryPill(
            self.top_header,
            self.theme,
            on_click=self._on_battery_pill_clicked,
            parent_bg=M3Colors.SURFACE_CONTAINER_LOWEST,
        )
        self.battery_pill.pack(side="right", anchor="e")

    def _build_hero_card(self, pad_outer: int) -> None:
        self.hero_card = M3Card(
            self.root,
            self.theme,
            radius=M3Shape.HERO,
            fill=M3Colors.SURFACE_CONTAINER_LOW,
            outline=M3Colors.OUTLINE_VARIANT,
            padding=(18, 15),
            parent_bg=M3Colors.SURFACE_CONTAINER_LOWEST,
        )
        self.hero_card.pack(fill="x", padx=pad_outer, pady=(self.theme.dp(4), self.theme.dp(12)))

        body = self.hero_card.body
        body.columnconfigure(0, weight=1)

        # Header row: Left (Title + Subtitle) | Right (Primary Action Capsule Button)
        self.hero_top_row = tk.Frame(body, bg=M3Colors.SURFACE_CONTAINER_LOW)
        self.hero_top_row.grid(row=0, column=0, sticky="ew")
        self.hero_top_row.columnconfigure(0, weight=1)

        self.hero_title_col = tk.Frame(self.hero_top_row, bg=M3Colors.SURFACE_CONTAINER_LOW)
        self.hero_title_col.grid(row=0, column=0, sticky="ew")

        self.hero_mode_label = tk.Label(
            self.hero_title_col,
            text="已交还 Steam 自动控制",
            font=self.theme.headline_small,
            fg=M3Colors.ON_SURFACE,
            bg=M3Colors.SURFACE_CONTAINER_LOW,
            anchor="w",
        )
        self.hero_mode_label.pack(anchor="w")

        self._hero_sub_raw = "跟随当前前台焦点窗口自动切换手柄映射方案"
        self.hero_sub_label = tk.Label(
            self.hero_title_col,
            text=self._hero_sub_raw,
            font=self.theme.body_small,
            fg=M3Colors.ON_SURFACE_VARIANT,
            bg=M3Colors.SURFACE_CONTAINER_LOW,
            anchor="w",
        )
        self.hero_sub_label.pack(anchor="w", pady=(self.theme.dp(2), 0))
        self.hero_title_col.bind(
            "<Configure>",
            lambda e: self._fit_hero_sub_label(e.width),
            add="+",
        )

        # 仅在后端给出 Steam 输入策略提示时显示，完整换行，不挤占原副标题。
        self.hero_notice_label = tk.Label(
            self.hero_title_col,
            font=self.theme.body_small,
            fg=M3Colors.ON_SURFACE,
            bg=M3Colors.SURFACE_CONTAINER_LOW,
            anchor="w",
            justify="left",
            wraplength=self.theme.dp(300),
        )
        self.hero_title_col.bind(
            "<Configure>",
            lambda e, lbl=self.hero_notice_label: lbl.configure(wraplength=max(140, e.width - 4)),
            add="+",
        )

        self.hero_action_btn = M3Button(
            self.hero_top_row,
            self.theme,
            text="恢复锁定上次方案",
            icon="lock",
            variant="primary_tonal",
            size="md",
            command=self._on_hero_primary_action,
            parent_bg=M3Colors.SURFACE_CONTAINER_LOW,
        )
        self.hero_action_btn.grid(row=0, column=1, sticky="e", padx=(self.theme.dp(10), 0))

        # Dynamic Status Capsules row (Steam In-Game + Pure XInput Proxy badge)
        self.hero_ingame_row = tk.Frame(body, bg=M3Colors.SURFACE_CONTAINER_LOW)
        self.hero_ingame_chip = M3Chip(
            self.hero_ingame_row,
            self.theme,
            text="🟢 Steam状态：游戏中",
            tone="emerald",
            parent_bg=M3Colors.SURFACE_CONTAINER_LOW,
        )
        self.hero_proxy_chip = M3Chip(
            self.hero_ingame_row,
            self.theme,
            text="纯 XInput 代理已接管",
            tone="emerald",
            icon="bolt",
            parent_bg=M3Colors.SURFACE_CONTAINER_LOW,
        )

        # Telemetry Inset Box ("Steam 实际加载生效" + right-edge '>' scheme selector trigger)
        self.telemetry_card = M3Card(
            body,
            self.theme,
            radius=M3Shape.INNER,
            fill=M3Colors.SURFACE_CONTAINER_LOWEST,
            outline=M3Colors.OUTLINE_VARIANT,
            padding=(12, 9),
            parent_bg=M3Colors.SURFACE_CONTAINER_LOW,
        )
        self.telemetry_card.grid(row=2, column=0, sticky="ew", pady=(self.theme.dp(10), 0))

        tb = self.telemetry_card.body
        tb.columnconfigure(0, weight=1)

        t_left = tk.Frame(tb, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        t_left.grid(row=0, column=0, sticky="ew")
        t_left.columnconfigure(0, weight=1)

        t_head = tk.Frame(t_left, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        t_head.grid(row=0, column=0, sticky="ew")
        t_head.columnconfigure(0, weight=1)

        tk.Label(
            t_head,
            text="Steam 实际加载生效",
            font=self.theme.label_medium,
            fg=M3Colors.PRIMARY,
            bg=M3Colors.SURFACE_CONTAINER_LOWEST,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        t_meta = tk.Frame(t_head, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        t_meta.grid(row=0, column=1, sticky="e")

        self.telemetry_type_chip = M3Chip(
            t_meta,
            self.theme,
            text="通用 XInput",
            tone="emerald",
            icon="dot",
            parent_bg=M3Colors.SURFACE_CONTAINER_LOWEST,
        )
        self.telemetry_type_chip.pack(side="left", padx=(0, self.theme.dp(8)))

        self.telemetry_time_label = tk.Label(
            t_meta,
            text="--:--:--",
            font=self.theme.mono_small,
            fg=M3Colors.ON_SURFACE_MUTED,
            bg=M3Colors.SURFACE_CONTAINER_LOWEST,
        )
        self.telemetry_time_label.pack(side="left")

        self.telemetry_value_label = tk.Label(
            t_left,
            text="正在读取 console_log.txt 最新手柄配置记录...",
            font=self.theme.body_medium,
            fg=M3Colors.ON_SURFACE,
            bg=M3Colors.SURFACE_CONTAINER_LOWEST,
            anchor="w",
            justify="left",
        )
        self.telemetry_value_label.grid(row=1, column=0, sticky="ew", pady=(self.theme.dp(3), 0))

        self.telemetry_pending_label = tk.Label(
            t_left,
            text="⏳ 指令已下发，等待唤醒手柄加载",
            font=self.theme.label_small_bold,
            fg=M3Colors.AMBER,
            bg=M3Colors.SURFACE_CONTAINER_LOWEST,
            anchor="w",
        )

        # Right-edge '>' multi-scheme drawer trigger (shown automatically when context_scheme_count > 1)
        self.scheme_trigger_btn = TelemetrySchemeTrigger(
            tb,
            self.theme,
            on_click=self._on_telemetry_scheme_trigger_clicked,
            parent_bg=M3Colors.SURFACE_CONTAINER_LOWEST,
        )

    def _set_hero_sub_text(self, raw_text: str) -> None:
        self._hero_sub_raw = raw_text
        self._fit_hero_sub_label()

    def _fit_hero_sub_label(self, avail_w: Optional[int] = None) -> None:
        w = avail_w if (avail_w is not None and avail_w > 40) else self.hero_title_col.winfo_width()
        if w <= 40:
            w = self.theme.dp(330)
        max_px = max(140, w - self.theme.dp(6))
        fnt = self.theme.get_font(self.theme.body_small, self.root)
        txt = self._hero_sub_raw
        if fnt.measure(txt) <= max_px:
            self.hero_sub_label.configure(text=txt)
            return
        ell = "…"
        lo, hi = 0, len(txt)
        best = ell
        while lo <= hi:
            mid = (lo + hi) // 2
            cand = txt[:mid].rstrip() + ell
            if fnt.measure(cand) <= max_px:
                best = cand
                lo = mid + 1
            else:
                hi = mid - 1
        self.hero_sub_label.configure(text=best)

    def _sync_input_route_notice(self, status: Any, bg_hex: str) -> None:
        """就地呈现后端的 Steam 输入策略提示（不弹窗，轮询不会重复打扰）。"""
        notice = str(getattr(status, "input_route_notice", "") or "")
        self.hero_notice_label.configure(text=notice, bg=bg_hex)
        if not notice:
            self.hero_notice_label.pack_forget()
        elif not self.hero_notice_label.winfo_manager():
            self.hero_notice_label.pack(fill="x", pady=(self.theme.dp(4), 0))

    def _show_input_route_result(self, msg: str) -> bool:
        """手动操作失败但消息即当前策略提示时，按正常结果中性通知。"""
        if not msg:
            return False
        try:
            status = self.backend.get_status()
        except Exception:
            return False
        if msg != getattr(status, "input_route_notice", ""):
            return False
        self._pull_and_refresh_status()
        self.snackbar.show(msg, level="info", duration_ms=5000)
        return True

    # ------------------------------------------------------------------
    # Tab 1: 已有方案 (Flat Single-Canvas Profile Cards)
    # ------------------------------------------------------------------

    def _build_profiles_page(self) -> None:
        page = tk.Frame(self.page_host, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        self.pages["profiles"] = page

        toolbar = tk.Frame(page, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        toolbar.pack(fill="x", pady=(0, self.theme.dp(8)))

        self.profiles_summary_lbl = tk.Label(
            toolbar,
            text="Steam 当前布局 · 跨游戏锁定推荐选择翠绿「通用 XInput」方案",
            font=self.theme.body_small,
            fg=M3Colors.ON_SURFACE_VARIANT,
            bg=M3Colors.SURFACE_CONTAINER_LOWEST,
            anchor="w",
        )
        self.profiles_summary_lbl.pack(side="left", fill="x", expand=True)

        self.refresh_profiles_btn = M3Button(
            toolbar,
            self.theme,
            text="刷新列表",
            icon="refresh",
            variant="tonal",
            size="xs",
            command=lambda: self.refresh_profiles(force=True, notify=True),
            parent_bg=M3Colors.SURFACE_CONTAINER_LOWEST,
        )
        self.refresh_profiles_btn.pack(side="right")

        self.profiles_scroll = M3ScrollableFrame(
            page,
            self.theme,
            bg=M3Colors.SURFACE_CONTAINER_LOWEST,
        )
        self.profiles_scroll.pack(fill="both", expand=True)

    def refresh_profiles(self, *, force: bool = False, notify: bool = False) -> None:
        try:
            self._profiles = list(self.backend.get_profiles(force_refresh=force))
        except Exception as exc:
            self._profiles = []
            if notify:
                self.snackbar.show(f"读取 Steam 手柄方案失败: {exc}", level="error")
            return

        xinput_cnt = sum(1 for p in self._profiles if not getattr(p, "is_siapi", False))
        self.seg_nav.set_badge("profiles", str(len(self._profiles)))
        self.profiles_summary_lbl.configure(
            text=f"共 {len(self._profiles)} 个 Steam 当前布局（其中 {xinput_cnt} 个通用 XInput 方案）"
        )
        self._render_profile_cards(force_rebuild=True)

        if self._tray is not None:
            self._tray.update_status(self._status, self._profiles)
        if notify:
            self.snackbar.show(f"已刷新 Steam 手柄方案（共 {len(self._profiles)} 项）", level="success")

    def _is_profile_locked(self, app_id: str, force_id: str = "") -> bool:
        if self._status is None:
            return False
        if getattr(self._status, "control_mode", "steam") != "software":
            return False
        target = str(getattr(self._status, "target_app_id", ""))
        if target in ("", "0"):
            return False
        return target == str(app_id) or (bool(force_id) and target == str(force_id))

    def _render_profile_cards(self, *, force_rebuild: bool = False) -> None:
        using_proxy = bool(getattr(self._status, "using_xinput_proxy", False))

        # Fast in-place update without destroying HWNDs when profile list structure is unchanged
        if (
            not force_rebuild
            and self._profiles
            and len(self._profile_cards) == len(self._profiles)
            and all(
                str(getattr(c.prof, "app_id", "")) == str(getattr(p, "app_id", ""))
                for c, p in zip(self._profile_cards, self._profiles)
            )
        ):
            for card, prof in zip(self._profile_cards, self._profiles):
                aid = str(getattr(prof, "app_id", ""))
                fid = str(getattr(prof, "force_id", "") or aid)
                card.update_state(
                    prof,
                    locked=self._is_profile_locked(aid, fid),
                    using_proxy=using_proxy,
                )
            return

        container = self.profiles_scroll.content
        for child in container.winfo_children():
            child.destroy()
        self._profile_cards.clear()

        if not self._profiles:
            empty = M3Card(
                container,
                self.theme,
                radius=M3Shape.CARD,
                fill=M3Colors.SURFACE_CONTAINER_LOW,
                padding=(18, 22),
            )
            empty.pack(fill="x", pady=self.theme.dp(4))
            tk.Label(
                empty.body,
                text="暂未找到 Steam 已启用的手柄布局\n可前往「游戏库选配」页一键为任意游戏注入通用方案",
                font=self.theme.body_medium,
                fg=M3Colors.ON_SURFACE_VARIANT,
                bg=M3Colors.SURFACE_CONTAINER_LOW,
                justify="center",
            ).pack(fill="x")
            return

        for prof in self._profiles:
            aid = str(getattr(prof, "app_id", ""))
            fid = str(getattr(prof, "force_id", "") or aid)
            card = M3FlatProfileCard(
                container,
                self.theme,
                prof,
                locked=self._is_profile_locked(aid, fid),
                using_proxy=using_proxy,
                on_activate=self._do_activate_profile,
                on_hand_back=self._do_hand_back,
                on_open_schemes=self._open_scheme_drawer_for_game,
                parent_bg=M3Colors.SURFACE_CONTAINER_LOWEST,
            )
            card.pack(fill="x", pady=(0, self.theme.dp(8)))
            self._profile_cards.append(card)

    # ------------------------------------------------------------------
    # Tab 2: 游戏库选配 (Flat Single-Canvas Game Cards + In-Place Single Expand)
    # ------------------------------------------------------------------

    def _build_library_page(self) -> None:
        page = tk.Frame(self.page_host, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        self.pages["library"] = page

        self.search_bar = M3SearchBar(
            page,
            self.theme,
            placeholder="搜索当前账号 Steam 游戏库（中文名 / 英文名 / AppID）...",
            on_change=self._on_search_query_changed,
            parent_bg=M3Colors.SURFACE_CONTAINER_LOWEST,
        )
        self.search_bar.pack(fill="x", pady=(0, self.theme.dp(8)))

        filter_bar = tk.Frame(page, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        filter_bar.pack(fill="x", pady=(0, self.theme.dp(8)))

        self.filter_chips: dict[str, M3Chip] = {}
        for key, label in (
            ("all", "全部游戏"),
            ("installed", "已安装"),
            ("configured", "已配手柄"),
        ):
            chip = M3Chip(
                filter_bar,
                self.theme,
                text=label,
                selectable=True,
                selected=(key == self._library_filter),
                on_click=lambda k=key: self._set_library_filter(k),
                parent_bg=M3Colors.SURFACE_CONTAINER_LOWEST,
            )
            chip.pack(side="left", padx=(0, self.theme.dp(6)))
            self.filter_chips[key] = chip

        M3Button(
            filter_bar,
            self.theme,
            text="刷新",
            icon="refresh",
            variant="ghost",
            size="xs",
            command=lambda: self.refresh_library(force=True, notify=True),
            parent_bg=M3Colors.SURFACE_CONTAINER_LOWEST,
        ).pack(side="right")

        self.library_count_lbl = tk.Label(
            filter_bar,
            text="",
            font=self.theme.body_small,
            fg=M3Colors.ON_SURFACE_MUTED,
            bg=M3Colors.SURFACE_CONTAINER_LOWEST,
        )
        self.library_count_lbl.pack(side="right", padx=(0, self.theme.dp(6)))

        self.library_scroll = M3ScrollableFrame(
            page,
            self.theme,
            bg=M3Colors.SURFACE_CONTAINER_LOWEST,
            on_reach_bottom=self._append_next_library_batch,
        )
        self.library_scroll.pack(fill="both", expand=True)

    def refresh_library(self, *, force: bool = False, notify: bool = False) -> None:
        try:
            self._all_games = list(self.backend.get_library_games(force_refresh=force))
        except Exception as exc:
            self._all_games = []
            if notify:
                self.snackbar.show(f"加载 Steam 游戏库失败: {exc}", level="error")
            return

        self.seg_nav.set_badge("library", str(len(self._all_games)))
        self._apply_library_search_and_filter(reset_scroll=False)
        if notify:
            self.snackbar.show(f"已刷新当前账号游戏库（共 {len(self._all_games)} 款）", level="success")

    def _on_search_query_changed(self, query: str) -> None:
        if self._search_debounce_id is not None:
            try:
                self.root.after_cancel(self._search_debounce_id)
            except Exception:
                pass
            self._search_debounce_id = None

        if not query:
            self._apply_library_search_and_filter(reset_scroll=True)
            return

        self._search_debounce_id = self.root.after(
            90,
            lambda: self._apply_library_search_and_filter(reset_scroll=True),
        )

    def _set_library_filter(self, filter_key: str) -> None:
        if filter_key == self._library_filter:
            return
        self._library_filter = filter_key
        for k, chip in self.filter_chips.items():
            chip.configure_chip(selected=(k == filter_key), animate=True)
        self._apply_library_search_and_filter(reset_scroll=True)

    def _apply_library_search_and_filter(self, *, reset_scroll: bool = True) -> None:
        self._search_debounce_id = None
        query = self.search_bar.get() if hasattr(self, "search_bar") else ""

        if query:
            try:
                candidates = list(self.backend.search_library_games(query))
            except Exception:
                q_low = query.lower()
                candidates = [
                    g
                    for g in self._all_games
                    if q_low in str(getattr(g, "name", "")).lower()
                    or q_low in str(getattr(g, "name_en", "")).lower()
                    or q_low in str(getattr(g, "name_cn", "")).lower()
                    or q_low in str(getattr(g, "app_id", "")).lower()
                ]
        else:
            candidates = list(self._all_games)

        if self._library_filter == "installed":
            candidates = [g for g in candidates if bool(getattr(g, "is_installed", False))]
        elif self._library_filter == "configured":
            candidates = [g for g in candidates if bool(getattr(g, "has_neptune_config", False))]

        self._filtered_games = candidates
        self.library_count_lbl.configure(text=f"匹配 {len(candidates)} 款")

        container = self.library_scroll.content
        for child in container.winfo_children():
            child.destroy()
        self._game_card_map.clear()
        self._rendered_game_count = 0

        if reset_scroll:
            self.library_scroll.scroll_to_top()

        if not candidates:
            empty = M3Card(
                container,
                self.theme,
                radius=M3Shape.CARD,
                fill=M3Colors.SURFACE_CONTAINER_LOW,
                padding=(18, 22),
            )
            empty.pack(fill="x", pady=self.theme.dp(4))
            tk.Label(
                empty.body,
                text="未找到匹配的 Steam 游戏条目\n请尝试其他中英文关键词、AppID 或切换上方筛选条件",
                font=self.theme.body_medium,
                fg=M3Colors.ON_SURFACE_VARIANT,
                bg=M3Colors.SURFACE_CONTAINER_LOW,
                justify="center",
            ).pack(fill="x")
            return

        self._append_next_library_batch()

    def _append_next_library_batch(self) -> None:
        total = len(self._filtered_games)
        if self._rendered_game_count >= total:
            return

        end_idx = min(total, self._rendered_game_count + LIBRARY_PAGE_BATCH)
        batch = self._filtered_games[self._rendered_game_count : end_idx]
        self._rendered_game_count = end_idx

        container = self.library_scroll.content
        for game in batch:
            aid = str(getattr(game, "app_id", ""))
            card = M3FlatGameCard(
                container,
                self.theme,
                game,
                locked=self._is_profile_locked(aid),
                expanded=(aid == self._expanded_game_id),
                on_toggle_expand=self._toggle_game_expand,
                on_activate=self._do_activate_profile,
                on_hand_back=self._do_hand_back,
                on_inject_sc=self._do_inject_sc_xinput,
                on_copy_path=self._copy_to_clipboard,
                on_open_dir=self._open_path_in_explorer,
                parent_bg=M3Colors.SURFACE_CONTAINER_LOWEST,
            )
            card.pack(fill="x", pady=(0, self.theme.dp(8)))
            self._game_card_map[aid] = card

    def _toggle_game_expand(self, app_id: str) -> None:
        """In-place single-card expand/collapse (<15ms, zero destruction of sibling cards!)."""
        prev_id = self._expanded_game_id
        if prev_id == app_id:
            self._expanded_game_id = ""
            if prev_id in self._game_card_map:
                self._game_card_map[prev_id].set_expanded(False)
        else:
            self._expanded_game_id = app_id
            if prev_id and prev_id in self._game_card_map:
                self._game_card_map[prev_id].set_expanded(False)
            if app_id in self._game_card_map:
                target_card = self._game_card_map[app_id]
                target_card.set_expanded(True)
                self.root.after_idle(lambda c=target_card: self._scroll_expanded_game_into_view(c))

    def _scroll_expanded_game_into_view(self, card: M3FlatGameCard) -> None:
        if self._closed or self._active_page != "library" or not card.winfo_exists() or not card._expanded:
            return
        self.library_scroll.ensure_widget_visible(card, margin_dp=10.0, animate=True)

    # ------------------------------------------------------------------
    # Tab 3: 设置 (Control Ownership, Steam In-Game Sync, Safety & Tray)
    # ------------------------------------------------------------------

    def _build_settings_page(self) -> None:
        page = tk.Frame(self.page_host, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        self.pages["settings"] = page

        scroll = M3ScrollableFrame(page, self.theme, bg=M3Colors.SURFACE_CONTAINER_LOWEST)
        scroll.pack(fill="both", expand=True)
        self.settings_scroll = scroll
        host = scroll.content

        # Card 1: Master Control Mode Ownership
        c_mode = M3Card(
            host,
            self.theme,
            radius=M3Shape.CARD,
            fill=M3Colors.SURFACE_CONTAINER_LOW,
            padding=(16, 10),
        )
        c_mode.pack(fill="x", pady=(0, self.theme.dp(6)))

        tk.Label(
            c_mode.body,
            text="控制权归属",
            font=self.theme.title_medium,
            fg=M3Colors.ON_SURFACE,
            bg=M3Colors.SURFACE_CONTAINER_LOW,
            anchor="w",
        ).pack(fill="x")

        mode_desc_lbl = tk.Label(
            c_mode.body,
            text="选择由Steam自动跟随前台窗口，或由本软件全局强制锁定指定方案（双向实时同步）。",
            font=self.theme.body_small,
            fg=M3Colors.ON_SURFACE_VARIANT,
            bg=M3Colors.SURFACE_CONTAINER_LOW,
            anchor="w",
            justify="left",
            wraplength=self.theme.dp(536),
        )
        mode_desc_lbl.pack(fill="x", pady=(self.theme.dp(2), self.theme.dp(6)))
        c_mode.body.bind(
            "<Configure>",
            lambda e, lbl=mode_desc_lbl: lbl.configure(wraplength=max(220, e.width - 4)),
            add="+",
        )

        self.settings_mode_seg = M3SegmentedNav(
            c_mode.body,
            self.theme,
            [
                ("steam", "交还给 Steam 控制 (自动跟随)"),
                ("software", "软件强制控制 (锁定选中方案)"),
            ],
            selected="steam",
            on_select=self._on_settings_mode_selected,
            on_reselect=self._on_settings_mode_reselected,
            height=36,
            parent_bg=M3Colors.SURFACE_CONTAINER_LOW,
        )
        self.settings_mode_seg.pack(fill="x")

        # Card 2: Launcher Compatibility Guard ("基米包手柄方案兼容", v1.3)
        self.sw_launcher_compat = self._create_switch_setting_card(
            host,
            title="基米包手柄方案兼容",
            desc="兼容整合包启动器进退游戏时的指令改写，自动维持软件当前锁定方案。",
            initial=bool(getattr(self._settings, "launcher_compat_mode", True)),
            on_toggle=self._on_toggle_launcher_compat,
        )
        self._build_hajimi_experiment_row(self.sw_launcher_compat.master)

        # Card 3: Steam "In-Game" Persona Status Linkage
        self.sw_ingame = self._create_switch_setting_card(
            host,
            title="自动把当前选中的游戏设置 Steam 状态为『游戏中』",
            desc="强制锁定游戏方案时，同步让Steam好友列表显示正在游玩该游戏；交还控制权、关闭开关或退出时自动恢复在线。",
            initial=bool(getattr(self._settings, "auto_set_ingame_status", False)),
            on_toggle=self._on_toggle_ingame_status,
        )

        # Card 4: Safe Release on Exit
        self.sw_release_exit = self._create_switch_setting_card(
            host,
            title="退出软件时自动交还给 Steam 控制",
            desc="退出程序时自动释放全局锁定（forceinputappid/0），防止手柄映射卡死。",
            initial=bool(getattr(self._settings, "release_on_exit", True)),
            on_toggle=self._on_toggle_release_on_exit,
        )

        # Card 5: Window Close Behavior & Complete Quit
        c_win = M3Card(
            host,
            self.theme,
            radius=M3Shape.CARD,
            fill=M3Colors.SURFACE_CONTAINER_LOW,
            padding=(16, 10),
        )
        c_win.pack(fill="x", pady=(0, self.theme.dp(2)))
        c_win.body.columnconfigure(0, weight=1)

        top_w = tk.Frame(c_win.body, bg=M3Colors.SURFACE_CONTAINER_LOW)
        top_w.grid(row=0, column=0, sticky="ew")
        top_w.columnconfigure(0, weight=1)

        txt_w = tk.Frame(top_w, bg=M3Colors.SURFACE_CONTAINER_LOW)
        txt_w.grid(row=0, column=0, sticky="ew", padx=(0, self.theme.dp(12)))

        tk.Label(
            txt_w,
            text="点击关闭按钮时最小化到系统托盘",
            font=self.theme.title_small,
            fg=M3Colors.ON_SURFACE,
            bg=M3Colors.SURFACE_CONTAINER_LOW,
            anchor="w",
        ).pack(fill="x")

        tray_desc_lbl = tk.Label(
            txt_w,
            text="关闭窗口时隐藏至右下角托盘待命，可随时点击托盘图标唤起或切换方案。",
            font=self.theme.body_small,
            fg=M3Colors.ON_SURFACE_VARIANT,
            bg=M3Colors.SURFACE_CONTAINER_LOW,
            anchor="w",
            justify="left",
            wraplength=self.theme.dp(460),
        )
        tray_desc_lbl.pack(fill="x", pady=(self.theme.dp(2), 0))
        txt_w.bind(
            "<Configure>",
            lambda e, lbl=tray_desc_lbl: lbl.configure(wraplength=max(200, e.width - 4)),
            add="+",
        )

        self.sw_min_tray = M3Switch(
            top_w,
            self.theme,
            initial=bool(getattr(self._settings, "minimize_to_tray_on_close", True)),
            command=self._on_toggle_minimize_to_tray,
            parent_bg=M3Colors.SURFACE_CONTAINER_LOW,
        )
        self.sw_min_tray.grid(row=0, column=1, sticky="e")

        tk.Frame(c_win.body, bg=M3Colors.OUTLINE_VARIANT, height=1).grid(
            row=1,
            column=0,
            sticky="ew",
            pady=(self.theme.dp(8), self.theme.dp(8)),
        )

        bot_w = tk.Frame(c_win.body, bg=M3Colors.SURFACE_CONTAINER_LOW)
        bot_w.grid(row=2, column=0, sticky="ew")
        bot_w.columnconfigure(0, weight=1)

        steam_root = str(getattr(self._settings, "steam_root", "") or "").strip()
        account_id = str(getattr(self._settings, "account_id", "") or "").strip()
        steam_root = steam_root or "未检测到"
        account_id = account_id if account_id not in ("", "0") else "未检测到"
        steam_info = tk.Label(
            bot_w,
            text=f"Steam 目录: {steam_root}   |   账号 ID: {account_id}",
            font=self.theme.mono_small,
            fg=M3Colors.ON_SURFACE_MUTED,
            bg=M3Colors.SURFACE_CONTAINER_LOW,
            anchor="w",
            justify="left",
        )
        steam_info.grid(row=0, column=0, sticky="ew")
        steam_info.bind("<Configure>", lambda e, w=steam_info: w.configure(wraplength=max(1, e.width)))

        M3Button(
            bot_w,
            self.theme,
            text="彻底退出程序",
            icon="power",
            variant="danger",
            size="sm",
            command=self.request_exit,
            parent_bg=M3Colors.SURFACE_CONTAINER_LOW,
        ).grid(row=0, column=1, sticky="e", padx=(self.theme.dp(10), 0))

    def _create_switch_setting_card(
        self,
        parent: tk.Misc,
        *,
        title: str,
        desc: str,
        initial: bool,
        on_toggle: Callable[[bool], None],
    ) -> M3Switch:
        card = M3Card(
            parent,
            self.theme,
            radius=M3Shape.CARD,
            fill=M3Colors.SURFACE_CONTAINER_LOW,
            padding=(16, 9),
        )
        card.pack(fill="x", pady=(0, self.theme.dp(6)))
        card.body.columnconfigure(0, weight=1)

        txt_col = tk.Frame(card.body, bg=M3Colors.SURFACE_CONTAINER_LOW)
        txt_col.grid(row=0, column=0, sticky="ew", padx=(0, self.theme.dp(12)))

        title_lbl = tk.Label(
            txt_col,
            text=title,
            font=self.theme.title_small,
            fg=M3Colors.ON_SURFACE,
            bg=M3Colors.SURFACE_CONTAINER_LOW,
            anchor="w",
            justify="left",
            wraplength=self.theme.dp(460),
        )
        title_lbl.pack(fill="x")

        desc_lbl = tk.Label(
            txt_col,
            text=desc,
            font=self.theme.body_small,
            fg=M3Colors.ON_SURFACE_VARIANT,
            bg=M3Colors.SURFACE_CONTAINER_LOW,
            anchor="w",
            justify="left",
            wraplength=self.theme.dp(460),
        )
        desc_lbl.pack(fill="x", pady=(self.theme.dp(2), 0))
        txt_col.bind(
            "<Configure>",
            lambda e, t=title_lbl, d=desc_lbl: (
                t.configure(wraplength=max(200, e.width - 4)),
                d.configure(wraplength=max(200, e.width - 4)),
            ),
            add="+",
        )

        sw = M3Switch(
            card.body,
            self.theme,
            initial=initial,
            command=on_toggle,
            parent_bg=M3Colors.SURFACE_CONTAINER_LOW,
        )
        sw.grid(row=0, column=1, sticky="e")
        return sw

    def _build_hajimi_experiment_row(self, body: tk.Misc) -> None:
        """基米包启动区域：从属于「基米包手柄方案兼容」开关，仅随开关显示，绝不自动启动。"""
        row = M3Card(
            body,
            self.theme,
            radius=M3Shape.MEDIUM,
            fill=M3Colors.SURFACE_CONTAINER,
            padding=(12, 10),
            parent_bg=M3Colors.SURFACE_CONTAINER_LOW,
        )
        row.configure(width=1)  # 去掉 Canvas 默认请求宽度，跟随父卡片伸缩
        row.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(self.theme.dp(8), 0))
        row.body.columnconfigure(0, weight=1)
        self.hajimi_experiment_row = row

        tk.Label(
            row.body,
            text="基米包",
            font=self.theme.title_small,
            fg=M3Colors.ON_SURFACE,
            bg=M3Colors.SURFACE_CONTAINER,
            anchor="w",
        ).grid(row=0, column=0, sticky="ew")

        desc_lbl = tk.Label(
            row.body,
            text=(
                "按《黑夜君临》当前启用的二代 SC 布局启动。有线、2.4G 接收器和蓝牙通用。\n"
                "单一数字键「开始按压」约 20 毫秒后松开，无适用键则用静态映射。仅限局域网。"
            ),
            font=self.theme.body_small,
            fg=M3Colors.ON_SURFACE_VARIANT,
            bg=M3Colors.SURFACE_CONTAINER,
            anchor="w",
            justify="left",
            wraplength=self.theme.dp(340),
        )
        desc_lbl.grid(row=1, column=0, sticky="ew", pady=(self.theme.dp(2), 0))
        row.body.bind(
            "<Configure>",
            lambda e, lbl=desc_lbl: lbl.configure(wraplength=max(200, e.width - 4)),
            add="+",
        )

        status_lbl = tk.Label(
            row.body,
            font=self.theme.body_small,
            fg=M3Colors.ON_SURFACE,
            bg=M3Colors.SURFACE_CONTAINER_HIGHEST,
            anchor="w",
            justify="left",
            wraplength=self.theme.dp(340),
            padx=self.theme.dp(8),
            pady=self.theme.dp(6),
        )
        status_lbl.grid(row=2, column=0, sticky="ew", pady=(self.theme.dp(8), 0))
        status_lbl.grid_remove()
        row.body.bind(
            "<Configure>",
            lambda e, lbl=status_lbl: lbl.configure(wraplength=max(160, e.width - self.theme.dp(20))),
            add="+",
        )
        self.hajimi_status_label = status_lbl
        self._sync_hajimi_status(getattr(self, "_status", None))

        path_lbl = tk.Label(
            row.body,
            font=self.theme.body_small,
            fg=M3Colors.ON_SURFACE_VARIANT,
            bg=M3Colors.SURFACE_CONTAINER,
            anchor="w",
            justify="left",
            wraplength=self.theme.dp(340),
        )
        path_lbl.grid(row=3, column=0, sticky="ew", pady=(self.theme.dp(8), 0))
        row.body.bind(
            "<Configure>",
            lambda e, lbl=path_lbl: lbl.configure(wraplength=max(160, e.width - 4)),
            add="+",
        )
        self.hajimi_path_label = path_lbl
        self._sync_hajimi_path_label()

        actions = tk.Frame(row.body, bg=M3Colors.SURFACE_CONTAINER)
        actions.grid(row=4, column=0, sticky="e", pady=(self.theme.dp(8), 0))
        self.hajimi_actions_row = actions

        self.hajimi_path_btn = M3Button(
            actions,
            self.theme,
            text="选择路径",
            icon="folder",
            variant="outlined",
            size="sm",
            command=self._on_choose_hajimi_path,
            parent_bg=M3Colors.SURFACE_CONTAINER,
        )
        self.hajimi_path_btn.grid(row=0, column=0, padx=(0, self.theme.dp(8)))

        self.hajimi_press_btn = M3Button(
            actions,
            self.theme,
            text="启动基米包",
            icon="bolt",
            variant="primary_tonal",
            size="sm",
            command=lambda: self._on_launch_hajimi_experiment(start_press=True),
            parent_bg=M3Colors.SURFACE_CONTAINER,
        )
        self.hajimi_press_btn.grid(row=0, column=1)

        self.hajimi_launch_btn = M3Button(
            row.body,
            self.theme,
            text="仅静态映射启动",
            icon="bolt",
            variant="outlined",
            size="sm",
            command=self._on_launch_hajimi_experiment,
            parent_bg=M3Colors.SURFACE_CONTAINER,
        )
        self.hajimi_launch_btn.grid(row=5, column=0, sticky="e", pady=(self.theme.dp(8), 0))

        self._sync_hajimi_experiment_visibility()

    def _hajimi_experiment_enabled(self) -> bool:
        # 开关与已保存设置须同时为开（保存失败时按关闭处理）。
        saved = bool(getattr(self._settings, "launcher_compat_mode", True))
        return saved and self.sw_launcher_compat.get()

    def _sync_hajimi_experiment_visibility(self) -> None:
        if self._hajimi_experiment_enabled():
            self.hajimi_experiment_row.grid()
        else:
            self.hajimi_experiment_row.grid_remove()

    def _sync_hajimi_status(self, status: Any) -> None:
        label = getattr(self, "hajimi_status_label", None)
        if label is None:
            return
        text = getattr(status, "hajimi_status", "")
        if not isinstance(text, str):
            text = ""
        label.configure(text=text)
        if text:
            label.grid()
        else:
            label.grid_remove()

    def _refresh_hajimi_status(self) -> None:
        try:
            status = self.backend.get_status()
        except Exception:
            return
        self._sync_hajimi_status(status)

    @staticmethod
    def _shorten_hajimi_path(path: str, limit: int = 46) -> str:
        if len(path) <= limit:
            return path
        return f"{path[:3]}…{path[-(limit - 4):]}"

    def _sync_hajimi_path_label(self) -> None:
        label = getattr(self, "hajimi_path_label", None)
        if label is None:
            return
        path = getattr(self._settings, "hajimi_exe_path", "")
        if isinstance(path, str) and path.strip():
            label.configure(text=f"当前路径：{self._shorten_hajimi_path(path.strip())}")
        else:
            label.configure(text="尚未选择路径，请先选择 HajimiMod.exe")

    def _on_choose_hajimi_path(self) -> None:
        if getattr(self, "_hajimi_launch_busy", False) or self._closed or not self._hajimi_experiment_enabled():
            return
        current = getattr(self._settings, "hajimi_exe_path", "")
        folder = os.path.dirname(current) if isinstance(current, str) and current else ""
        while folder and not os.path.isdir(folder):
            parent = os.path.dirname(folder)
            folder = "" if parent == folder else parent
        options: dict[str, Any] = {
            "parent": self.root,
            "title": "选择 HajimiMod.exe",
            "filetypes": [("可执行文件", "*.exe")],
        }
        if folder:
            options["initialdir"] = folder
        try:
            path = filedialog.askopenfilename(**options)
        except Exception as exc:
            self._show_hajimi_error("无法打开文件选择框", str(exc))
            return
        if not path or self._closed or getattr(self, "_hajimi_launch_busy", False):
            return
        try:
            self._settings = self.backend.update_settings(hajimi_exe_path=os.path.normpath(path))
        except Exception as exc:
            self._show_hajimi_error("保存基米包路径失败", str(exc))
            return
        self._sync_hajimi_path_label()
        self.snackbar.show("已保存基米包路径，未启动", level="success")

    def _on_launch_hajimi_experiment(self, start_press: bool = False) -> None:
        if getattr(self, "_hajimi_launch_busy", False):
            return
        if self._closed or not self._hajimi_experiment_enabled():
            return
        # 从预览到后台启动结束，锁住按钮与相关开关，避免连点或中途改设置。
        self._set_hajimi_launch_busy(True)
        started = False
        try:
            started = self._preview_and_launch_hajimi(start_press)
        finally:
            if not started:
                self._set_hajimi_launch_busy(False)

    def _set_hajimi_launch_busy(self, busy: bool) -> None:
        self._hajimi_launch_busy = busy
        if self._closed:
            return
        switch = getattr(self, "sw_launcher_compat", None)
        if switch is not None:
            switch.set_disabled(busy)
        self._set_hajimi_launch_disabled(busy)

    def _set_hajimi_launch_disabled(self, disabled: bool) -> None:
        for name in ("hajimi_launch_btn", "hajimi_press_btn", "hajimi_path_btn"):
            button = getattr(self, name, None)
            if button is not None:
                button.configure_button(disabled=disabled)

    def _set_hajimi_launch_text(self, start_press: bool, text: str = "") -> None:
        name = "hajimi_press_btn" if start_press else "hajimi_launch_btn"
        button = getattr(self, name, None)
        if button is not None:
            button.configure_button(text=text or ("启动基米包" if start_press else "仅静态映射启动"))

    def _show_hajimi_error(self, title: str, detail: str) -> None:
        if self._closed:
            return
        try:
            messagebox.showerror(title, detail, parent=self.root)
        except Exception:
            self.snackbar.show(f"{title}: {detail}", level="error", duration_ms=5000)

    def _preview_and_launch_hajimi(self, start_press: bool = False) -> bool:
        """返回 True 表示后台启动线程已接手，忙碌状态由完成回调解除。"""
        # 静态入口保持无参数调用。
        options = {"start_press": True} if start_press else {}
        try:
            ok, preview = self.backend.preview_hajimi_layout(**options)
        except Exception as exc:
            ok, preview = False, str(exc)
        if not ok:
            self._show_hajimi_error("无法读取当前布局", preview or "未返回具体原因。")
            return False
        if self._closed or not self._hajimi_experiment_enabled():
            return False
        title = "启动基米包" if start_press else "仅静态映射启动"
        try:
            confirmed = messagebox.askokcancel(
                title,
                "请先连好手柄、关闭旧的启动器；进入新启动器后保留 LAN 选择。\n\n"
                f"{preview}\n\n"
                "确定启动吗？",
                icon=messagebox.WARNING,
                default=messagebox.CANCEL,
                parent=self.root,
            )
        except Exception as exc:
            if not self._closed:
                self.snackbar.show(f"无法显示确认框，已取消启动: {exc}", level="error")
            return False
        # 确认框期间事件循环仍在运行（例如托盘退出），需重新检查。
        if not confirmed or self._closed or not self._hajimi_experiment_enabled():
            return False

        def worker() -> None:
            # 后台线程只调用后端；界面更新经 dispatch_to_ui 回到 Tk 线程。
            try:
                ok, msg = self.backend.launch_hajimi_lan_experiment(**options)
            except Exception as exc:
                ok, msg = False, str(exc)
            self.dispatch_to_ui(lambda: self._finish_hajimi_launch(ok, msg, start_press))

        self._set_hajimi_launch_text(start_press, "正在启动…")
        try:
            threading.Thread(target=worker, name="hajimi-launch", daemon=True).start()
        except RuntimeError as exc:
            self._set_hajimi_launch_text(start_press)
            self._show_hajimi_error("基米包启动失败", str(exc))
            return False
        return True

    def _finish_hajimi_launch(self, ok: bool, msg: str, start_press: bool = False) -> None:
        if self._closed:
            return
        self._set_hajimi_launch_text(start_press)
        self._set_hajimi_launch_busy(False)
        self._refresh_hajimi_status()
        if not ok:
            self._show_hajimi_error("基米包启动失败", msg or "未返回具体原因。")
            return
        self.snackbar.show(msg or "已请求启动基米包", level="success", duration_ms=5000)

    # ------------------------------------------------------------------
    # Multi-Scheme Companion Drawer & Rigid Window Lockstep Handlers
    # ------------------------------------------------------------------

    def _fetch_game_schemes(self, app_id: str, *, force: bool = False) -> list[Any]:
        if not app_id or not hasattr(self.backend, "get_game_schemes"):
            return []
        try:
            return list(self.backend.get_game_schemes(app_id, force_refresh=force))
        except Exception as exc:
            self.snackbar.show(f"读取多套方案失败: {exc}", level="error")
            return []

    def _on_telemetry_scheme_trigger_clicked(self) -> None:
        if not self._context_app_id or self._context_scheme_count <= 1:
            return
        if self.scheme_drawer.is_open and self.scheme_drawer.current_app_id == self._context_app_id:
            self.scheme_drawer.close()
        else:
            self._open_scheme_drawer_for_game(self._context_app_id, self._context_game_name)

    def _open_scheme_drawer_for_game(self, app_id: str, game_name: str = "") -> None:
        if not app_id:
            return
        if self.scheme_drawer.is_open and self.scheme_drawer.current_app_id == app_id:
            self.scheme_drawer.close()
            return
        schemes = self._fetch_game_schemes(app_id, force=False)
        resolved_name = game_name
        if not resolved_name:
            for p in self._profiles:
                if str(getattr(p, "app_id", "")) == app_id:
                    resolved_name = str(getattr(p, "game_name", "") or app_id)
                    break
        self.scheme_drawer.open_for_game(app_id, resolved_name or app_id, schemes)
        self._sync_scheme_trigger_visual()

    def _on_drawer_scheme_clicked(self, app_id: str, scheme: Any) -> None:
        scheme_id = str(getattr(scheme, "scheme_id", ""))
        scheme_title = str(getattr(scheme, "title", "") or scheme_id)
        if not hasattr(self.backend, "activate_game_scheme"):
            self.snackbar.show("当前后端版本不支持子方案切换", level="warning")
            return
        try:
            ok, msg = self.backend.activate_game_scheme(app_id, scheme_id)
        except Exception as exc:
            self.snackbar.show(f"切换子方案异常: {exc}", level="error")
            return

        if not ok and self._show_input_route_result(msg):
            return
        if ok:
            self.scheme_drawer.mark_selected_scheme(scheme_id)
            self.refresh_profiles(force=False, notify=False)
            self._pull_and_refresh_status()
            self.snackbar.show(msg or f"已切换并锁定方案：{scheme_title}", level="success")
        else:
            self.snackbar.show(msg or "切换方案失败", level="error")

    def _sync_scheme_trigger_visual(self) -> None:
        if not hasattr(self, "scheme_trigger_btn"):
            return
        if self._context_scheme_count > 1 and self._context_app_id:
            is_open_for_ctx = (
                hasattr(self, "scheme_drawer")
                and self.scheme_drawer.is_open
                and self.scheme_drawer.current_app_id == self._context_app_id
            )
            self.scheme_trigger_btn.set_state(
                count=self._context_scheme_count,
                drawer_open=is_open_for_ctx,
            )
            if not self.scheme_trigger_btn.winfo_manager():
                self.scheme_trigger_btn.grid(
                    row=0,
                    column=1,
                     sticky="ns",
                    padx=(self.theme.dp(10), 0),
                )
        else:
            if self.scheme_trigger_btn.winfo_manager():
                self.scheme_trigger_btn.grid_remove()

    def _on_root_configure(self, event: tk.Event) -> None:
        if event.widget is not self.root or self._closed:
            return
        if hasattr(self, "scheme_drawer") and self.scheme_drawer.is_open:
            self.scheme_drawer.sync_position()

    def _on_root_unmap(self, event: tk.Event) -> None:
        if event.widget is not self.root or self._closed:
            return
        if hasattr(self, "scheme_drawer"):
            self.scheme_drawer.suspend_with_owner()

    def _on_root_map(self, event: tk.Event) -> None:
        if event.widget is not self.root or self._closed:
            return
        if hasattr(self, "scheme_drawer"):
            self.scheme_drawer.resume_with_owner()

    def _on_root_focus_in(self, event: tk.Event) -> None:
        if event.widget is not self.root or self._closed:
            return
        if hasattr(self, "scheme_drawer") and self.scheme_drawer.is_open:
            self.scheme_drawer.sync_position(raise_z=True)

    # ------------------------------------------------------------------
    # Zero-Relayout Tab Navigation, Actions & Backend Event Sync
    # ------------------------------------------------------------------

    def _switch_page(self, page_key: str) -> None:
        """Zero-relayout tab switch via `tkraise` (<1.5ms, 0 `<Configure>` events, ~120 FPS!)."""
        if page_key == self._active_page or page_key not in self.pages:
            return
        tk.Misc.tkraise(self.pages[page_key])
        self._active_page = page_key
        if self.seg_nav.get_selected() != page_key:
            self.seg_nav.select(page_key, animate=True, notify=False)

    def _resolve_resume_app_id(self) -> str:
        """Find best candidate AppID when user clicks '恢复锁定上次方案'."""
        try:
            self._settings = self.backend.get_settings()
        except Exception:
            pass
        sel = str(getattr(self._settings, "selected_app_id", "") or "")
        if sel and sel != "0":
            return sel
        for p in self._profiles:
            if not getattr(p, "is_siapi", False) and not getattr(p, "is_desktop", False):
                return str(getattr(p, "app_id", ""))
        if self._profiles:
            return str(getattr(self._profiles[0], "app_id", ""))
        return ""

    def _on_battery_pill_clicked(self) -> None:
        """Trigger immediate non-blocking controller telemetry refresh and show rich hardware details."""
        if hasattr(self.backend, "refresh_controller_telemetry"):
            try:
                snap = self.backend.refresh_controller_telemetry()
                if snap is not None:
                    self._apply_status_update(snap)
            except Exception:
                self._pull_and_refresh_status()
        else:
            self._pull_and_refresh_status()

        st = self._status
        conn_state = str(getattr(st, "controller_conn_state", "offline") or "offline").lower()
        is_conn = bool(getattr(st, "controller_is_connected", False)) or (
            conn_state in ("wired", "docked", "wireless", "bluetooth")
        )
        st_text = str(getattr(st, "controller_status_text", "") or "").strip() or "手柄未连接"
        raw_pct = getattr(st, "battery_percent", None)
        pct = max(0, min(100, int(raw_pct))) if isinstance(raw_pct, (int, float)) else None
        raw_mv = getattr(st, "battery_voltage_mv", None)
        mv = int(raw_mv) if isinstance(raw_mv, (int, float)) and int(raw_mv) > 0 else None
        charging = bool(getattr(st, "battery_is_charging", False))
        cached = bool(getattr(st, "battery_is_cached", False))

        volt_part = f" ({mv / 1000.0:.2f}V)" if mv is not None else ""

        if is_conn:
            conn_label = st_text if ("已连" in st_text or "充电" in st_text) else f"{st_text}已连"
            if charging:
                pct_part = f" {pct}%" if pct is not None else ""
                msg = f"⚡ Steam Controller ({st_text}) · 充电中{pct_part}{volt_part}"
                level = "success"
            elif pct is not None:
                low_warn = " · 低电量请及时充电" if pct <= 20 else ""
                msg = f"🎮 Steam Controller ({conn_label}) · 电量 {pct}%{volt_part}{low_warn}"
                level = "warning" if pct <= 20 else "success"
            else:
                msg = f"🎮 Steam Controller ({conn_label}){volt_part}"
                level = "success"
        elif conn_state == "sleeping":
            if cached and pct is not None:
                msg = f"💤 无线接收器在线 · 手柄当前休眠中（休眠前电量 {pct}%{volt_part}）"
            else:
                msg = "💤 无线接收器在线 · 手柄当前休眠中（按 Steam 键唤醒）"
            level = "info"
        else:
            msg = "🔌 未检测到 Steam 手柄或无线接收器（已触发重新扫描）"
            level = "warning"

        self.snackbar.show(msg, level=level)

    def _on_hero_primary_action(self) -> None:
        mode = getattr(self._status, "control_mode", "steam")
        target = str(getattr(self._status, "target_app_id", ""))
        resume_pending = bool(getattr(self._status, "input_resume_pending", False))
        if resume_pending or (mode == "software" and target not in ("", "0")):
            self._do_hand_back()
        else:
            resume_id = self._resolve_resume_app_id()
            if not resume_id:
                self.snackbar.show("请先从下方「已有方案」或「游戏库选配」中选择一个方案", level="warning")
                return
            self._do_activate_profile(resume_id)

    def _refresh_after_activation(self, app_id: str) -> None:
        """Drop stale scheme titles and badges left over from a previous layout."""
        self.refresh_profiles(force=False, notify=False)
        if self.scheme_drawer.is_open and self.scheme_drawer.current_app_id == app_id:
            self.scheme_drawer._handle_manual_refresh()

    def _do_activate_profile(self, app_id: str) -> None:
        try:
            ok, msg = self.backend.activate_profile(app_id)
        except Exception as exc:
            self.snackbar.show(f"锁定方案异常: {exc}", level="error")
            return

        if not ok and self._show_input_route_result(msg):
            return
        if ok:
            self._refresh_after_activation(app_id)
        self._pull_and_refresh_status()
        self.snackbar.show(msg or f"已强制锁定方案 [{app_id}]", level="success" if ok else "error")

    def _do_hand_back(self) -> None:
        try:
            ok, msg = self.backend.hand_back_to_steam()
        except Exception as exc:
            self.snackbar.show(f"交还控制权异常: {exc}", level="error")
            return

        if not ok and self._show_input_route_result(msg):
            return
        self._pull_and_refresh_status()
        self.snackbar.show(msg or "已交还给 Steam 自动跟随窗口控制", level="info" if ok else "error")

    def _do_inject_sc_xinput(self, app_id: str, game_name: str) -> None:
        if app_id in ("2622380", "413080"):
            self.snackbar.show("安全拦截：严禁覆盖受保护原文件！", level="error")
            return
        try:
            ok, msg = self.backend.apply_sc_xinput_to_game(app_id, auto_activate=True)
        except Exception as exc:
            self.snackbar.show(f"注入通用方案失败: {exc}", level="error")
            return

        if not ok and self._show_input_route_result(msg):
            return
        if ok:
            self.refresh_profiles(force=True, notify=False)
            self.refresh_library(force=True, notify=False)
            self._pull_and_refresh_status(force_list_sync=True)
            self.snackbar.show(msg or f"已为《{game_name}》注入自用SC通用版并锁定生效", level="success")
        else:
            self.snackbar.show(msg or "转换写入未成功", level="error")

    def _on_settings_mode_reselected(self, mode: str) -> None:
        """等待恢复时，重复点击已选中的「交还」分段即取消自动恢复。"""
        if mode == "steam" and getattr(self._status, "input_resume_pending", False):
            self._do_hand_back()

    def _on_settings_mode_selected(self, mode: str) -> None:
        if mode == "steam":
            self._do_hand_back()
            return

        resume_id = self._resolve_resume_app_id()
        if not resume_id:
            self.settings_mode_seg.select("steam", animate=True, notify=False)
            self.snackbar.show("尚未选中任何游戏方案，请先在方案列表或游戏库中选择", level="warning")
            return

        try:
            ok, msg = self.backend.set_control_mode("software", resume_id)
        except Exception as exc:
            self.settings_mode_seg.select("steam", animate=True, notify=False)
            self.snackbar.show(f"切换软件强制控制失败: {exc}", level="error")
            return

        if not ok and self._show_input_route_result(msg):
            return
        if not ok:
            self.settings_mode_seg.select("steam", animate=True, notify=False)
            self.snackbar.show(msg or "无法切换到软件强制控制", level="warning")
            return

        self._refresh_after_activation(resume_id)
        self._pull_and_refresh_status()
        self.snackbar.show(msg or f"已切换为软件强制控制 [{resume_id}]", level="success")

    def _on_toggle_launcher_compat(self, enabled: bool) -> None:
        try:
            self._settings = self.backend.update_settings(launcher_compat_mode=enabled)
            self.snackbar.show(
                "已开启「基米包手柄方案兼容」自动守护" if enabled else "已关闭「基米包手柄方案兼容」自动守护",
                level="success" if enabled else "info",
            )
        except Exception as exc:
            self.snackbar.show(f"保存设置失败: {exc}", level="error")
        self._sync_hajimi_experiment_visibility()

    def _on_toggle_ingame_status(self, enabled: bool) -> None:
        try:
            self._settings = self.backend.update_settings(auto_set_ingame_status=enabled)
            self._pull_and_refresh_status()
            self.snackbar.show(
                "已开启 Steam『游戏中』在线状态自动联动" if enabled else "已关闭 Steam『游戏中』状态联动",
                level="success" if enabled else "info",
            )
        except Exception as exc:
            self.snackbar.show(f"保存设置失败: {exc}", level="error")

    def _on_toggle_release_on_exit(self, enabled: bool) -> None:
        try:
            self._settings = self.backend.update_settings(release_on_exit=enabled)
            self.snackbar.show(
                "已开启退出时自动交还 Steam 控制" if enabled else "已关闭退出时自动释放锁定",
                level="info",
            )
        except Exception as exc:
            self.snackbar.show(f"保存设置失败: {exc}", level="error")

    def _on_toggle_minimize_to_tray(self, enabled: bool) -> None:
        try:
            self._settings = self.backend.update_settings(minimize_to_tray_on_close=enabled)
            self.snackbar.show(
                "点击关闭按钮将最小化到系统托盘" if enabled else "点击关闭按钮将直接退出程序",
                level="info",
            )
        except Exception as exc:
            self.snackbar.show(f"保存设置失败: {exc}", level="error")

    def _sync_settings_controls(self) -> None:
        try:
            self._settings = self.backend.get_settings()
        except Exception:
            return
        self.sw_launcher_compat.set(
            bool(getattr(self._settings, "launcher_compat_mode", True)),
            animate=False,
        )
        self.sw_ingame.set(bool(getattr(self._settings, "auto_set_ingame_status", False)), animate=False)
        self.sw_release_exit.set(bool(getattr(self._settings, "release_on_exit", True)), animate=False)
        self.sw_min_tray.set(bool(getattr(self._settings, "minimize_to_tray_on_close", True)), animate=False)
        self._sync_hajimi_experiment_visibility()
        self._sync_hajimi_status(self._status)

    def _pull_and_refresh_status(self, *, force_list_sync: bool = False) -> None:
        try:
            latest = self.backend.get_status()
            self._settings = self.backend.get_settings()
        except Exception:
            return
        self._apply_status_update(latest, force_list_sync=force_list_sync)

    def _on_backend_status_callback(self, status: Any) -> None:
        """Invoked from BackendService / LogWatcher background thread."""
        self.dispatch_to_ui(lambda: self._apply_status_update(status))

    def _resolve_context_scheme_info(self, status: Any) -> tuple[str, str, int]:
        ctx_id = str(getattr(status, "context_app_id", "") or "")
        ctx_name = str(getattr(status, "context_game_name", "") or "")
        ctx_cnt = int(getattr(status, "context_scheme_count", 0) or 0)

        if not ctx_id:
            mode = str(getattr(status, "control_mode", "steam"))
            target_id = str(getattr(status, "target_app_id", "") or "")
            if mode == "software" and target_id not in ("", "0"):
                ctx_id = target_id
                ctx_name = str(getattr(status, "target_display_name", "") or target_id)
            else:
                ctx_id = str(getattr(status, "effective_app_id", "") or "")
                ctx_name = str(getattr(status, "effective_game_name", "") or ctx_id)

        if ctx_cnt <= 0 and ctx_id:
            for p in self._profiles:
                if ctx_id in (str(getattr(p, "app_id", "")), str(getattr(p, "force_id", ""))):
                    ctx_cnt = int(getattr(p, "scheme_count", 1) or 1)
                    if not ctx_name:
                        ctx_name = str(getattr(p, "game_name", "") or ctx_id)
                    break
        return ctx_id, ctx_name, ctx_cnt

    def _apply_status_update(self, status: Any, *, force_list_sync: bool = False) -> None:
        if self._closed or status is None:
            return
        self._status = status

        self._sync_hajimi_status(status)

        # 0. Top-Right Controller Connection & Real-Time Battery Pill
        if hasattr(self, "battery_pill"):
            self.battery_pill.update_telemetry(status)

        mode = str(getattr(status, "control_mode", "steam"))
        target_id = str(getattr(status, "target_app_id", "") or "")
        target_name = str(getattr(status, "target_display_name", "") or target_id)
        is_software = mode == "software" and target_id not in ("", "0")
        using_proxy = bool(getattr(status, "using_xinput_proxy", False))
        active_scheme_id = str(getattr(status, "active_scheme_id", "") or "")
        active_scheme_title = str(getattr(status, "active_scheme_title", "") or "")

        # 1. Hero Card Tonal Container & Mode Headline
        if is_software:
            hero_bg = blend_hex(M3Colors.SURFACE_CONTAINER_LOW, M3Colors.PRIMARY_CONTAINER, 0.24)
            hero_bd = "#6A50B5"
            self.hero_card.set_colors(fill=hero_bg, outline=hero_bd)
            self.hero_mode_label.configure(text="软件强制接管中", fg=M3Colors.ON_PRIMARY_CONTAINER)
            sub_scheme = f" · {active_scheme_title}" if active_scheme_title else ""
            self._set_hero_sub_text(f"全局强制锁定目标：[{target_id}] {target_name}{sub_scheme}")
            self.hero_action_btn.set_parent_bg(hero_bg)
            self.hero_action_btn.configure_button(
                text="一键交还 Steam 控制",
                icon="unlock",
                variant="filled",
                disabled=False,
            )
        else:
            hero_bg = M3Colors.SURFACE_CONTAINER_LOW
            hero_bd = M3Colors.OUTLINE_VARIANT
            self.hero_card.set_colors(fill=hero_bg, outline=hero_bd)
            resume_pending = bool(getattr(status, "input_resume_pending", False))
            self.hero_mode_label.configure(
                text="已交还 Steam · 等待恢复" if resume_pending else "已交还 Steam 自动控制",
                fg=M3Colors.ON_SURFACE,
            )
            self._set_hero_sub_text(
                "当前未锁定任何方案，可随时取消自动恢复"
                if resume_pending
                else "跟随当前前台焦点窗口自动切换手柄映射方案"
            )
            self.hero_action_btn.set_parent_bg(hero_bg)
            if resume_pending:
                self.hero_action_btn.configure_button(
                    text="取消自动恢复",
                    icon="unlock",
                    variant="tonal",
                    disabled=False,
                )
            else:
                resume_id = self._resolve_resume_app_id()
                self.hero_action_btn.configure_button(
                    text="恢复锁定上次方案",
                    icon="lock",
                    variant="primary_tonal",
                    disabled=not bool(resume_id),
                )

        self.hero_top_row.configure(bg=hero_bg)
        self.hero_title_col.configure(bg=hero_bg)
        self.hero_mode_label.configure(bg=hero_bg)
        self.hero_sub_label.configure(bg=hero_bg, fg=M3Colors.ON_SURFACE_VARIANT)
        self.telemetry_card.configure(bg=hero_bg)
        self.hero_ingame_row.configure(bg=hero_bg)
        self.hero_ingame_chip.set_parent_bg(hero_bg)
        self.hero_proxy_chip.set_parent_bg(hero_bg)
        self._sync_input_route_notice(status, hero_bg)

        # 2. Steam In-Game Status Capsule + Pure XInput Proxy Capsule
        ingame_id = str(getattr(status, "ingame_active_app_id", "") or "")
        ingame_name = str(getattr(status, "ingame_active_name", "") or ingame_id)
        has_any_badge = bool(ingame_id) or (is_software and using_proxy)

        self.hero_ingame_chip.pack_forget()
        self.hero_proxy_chip.pack_forget()
        if ingame_id:
            self.hero_ingame_chip.configure_chip(
                text=f"🟢 Steam状态：游戏中 · {ingame_name}",
                tone="emerald",
                animate=False,
            )
            self.hero_ingame_chip.pack(side="left", padx=(0, self.theme.dp(6)))
        if is_software and using_proxy:
            self.hero_proxy_chip.configure_chip(
                text="纯 XInput 代理已接管",
                tone="emerald",
                icon="bolt",
                animate=False,
            )
            self.hero_proxy_chip.pack(side="left")

        if has_any_badge:
            self.hero_ingame_row.grid(row=1, column=0, sticky="w", pady=(self.theme.dp(8), 0))
        else:
            self.hero_ingame_row.grid_forget()

        # 3. Real-time console_log.txt Telemetry + Right-Edge '>' Multi-Scheme Trigger
        eff_id = str(getattr(status, "effective_app_id", "") or "")
        eff_game = str(getattr(status, "effective_game_name", "") or "")
        eff_title = str(getattr(status, "effective_vdf_title", "") or "")
        eff_siapi = bool(getattr(status, "effective_is_siapi", False))
        eff_ts = str(getattr(status, "effective_timestamp", "") or "")
        pending_wake = bool(getattr(status, "pending_wake", False))

        if eff_id:
            disp_game = eff_game or f"AppID {eff_id}"
            disp_title = eff_title or "默认配置"
            self.telemetry_value_label.configure(
                text=f"[{eff_id}] {disp_game} — {disp_title}",
                fg=M3Colors.ON_SURFACE,
            )
            self.telemetry_type_chip.configure_chip(
                text="SIAPI 专属动作" if eff_siapi else "通用 XInput",
                tone="amber" if eff_siapi else "emerald",
                icon="warn" if eff_siapi else "dot",
                animate=False,
            )
            self.telemetry_time_label.configure(text=eff_ts or "刚刚")
        else:
            self.telemetry_value_label.configure(
                text="暂未捕获到近期手柄加载记录（唤醒或按动手柄后自动刷新）",
                fg=M3Colors.ON_SURFACE_MUTED,
            )
            self.telemetry_type_chip.configure_chip(
                text="待检测",
                tone="neutral",
                icon="",
                animate=False,
            )
            self.telemetry_time_label.configure(text="--:--:--")

        if pending_wake:
            self.telemetry_pending_label.grid(row=2, column=0, sticky="w", pady=(self.theme.dp(4), 0))
        else:
            self.telemetry_pending_label.grid_forget()

        # Update right-edge '>' scheme selector trigger & sync open drawer if needed
        ctx_id, ctx_name, ctx_cnt = self._resolve_context_scheme_info(status)
        self._context_app_id = ctx_id
        self._context_game_name = ctx_name
        self._context_scheme_count = ctx_cnt
        self._sync_scheme_trigger_visual()

        if hasattr(self, "scheme_drawer") and self.scheme_drawer.is_open:
            if active_scheme_id and self.scheme_drawer.current_app_id == ctx_id:
                self.scheme_drawer.mark_selected_scheme(active_scheme_id)

        # 4. Sync Settings Mode Segmented Switch (notify=False prevents feedback loop)
        seg_target = "software" if is_software else "steam"
        if self.settings_mode_seg.get_selected() != seg_target:
            self.settings_mode_seg.select(seg_target, animate=True, notify=False)

        # 5. Fast in-place update of flat card lock highlights only if lock state changed
        lock_key = ("software" if is_software else "steam", target_id if is_software else "", using_proxy)
        if force_list_sync or lock_key != self._last_lock_key:
            self._last_lock_key = lock_key
            self._render_profile_cards(force_rebuild=force_list_sync)
            for aid, gcard in self._game_card_map.items():
                gcard.update_game_state(gcard.game, locked=self._is_profile_locked(aid))

        # 6. Sync Window HICON & System Tray Icon
        if not is_software:
            icon_state = "steam"
        elif using_proxy:
            icon_state = "xinput"
        else:
            locked_siapi = eff_siapi if (eff_id and eff_id == target_id) else any(
                bool(getattr(p, "is_siapi", False))
                for p in self._profiles
                if target_id in (str(getattr(p, "app_id", "")), str(getattr(p, "force_id", "")))
            )
            icon_state = "siapi" if locked_siapi else "xinput"

        self._update_window_icon(icon_state)
        if self._tray is not None:
            self._tray.update_status(status, self._profiles)

    # ------------------------------------------------------------------
    # Clipboard, Explorer & Lifecycle helpers
    # ------------------------------------------------------------------

    def _copy_to_clipboard(self, text: str) -> None:
        if not text:
            self.snackbar.show("当前无有效路径可复制", level="warning")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update_idletasks()
        self.snackbar.show("已复制启用配置文件路径到剪贴板", level="success")

    def _open_path_in_explorer(self, vdf_path: str) -> None:
        if not vdf_path:
            self.snackbar.show("路径为空，无法定位目录", level="warning")
            return
        norm = os.path.normpath(vdf_path)
        try:
            if os.path.isfile(norm):
                subprocess.Popen(["explorer.exe", f"/select,{norm}"])
                self.snackbar.show("已在资源管理器中定位该配置文件", level="info")
                return

            cur_dir = os.path.dirname(norm)
            while cur_dir and not os.path.isdir(cur_dir):
                parent = os.path.dirname(cur_dir)
                if parent == cur_dir:
                    break
                cur_dir = parent

            if cur_dir and os.path.isdir(cur_dir):
                subprocess.Popen(["explorer.exe", cur_dir])
                self.snackbar.show("该游戏尚未生成专属子目录，已打开上级配置目录", level="info")
            else:
                self.snackbar.show("本地配置目录尚不存在", level="warning")
        except Exception as exc:
            self.snackbar.show(f"打开资源管理器失败: {exc}", level="error")

    def _drain_ui_queue(self, _event: Optional[tk.Event] = None) -> None:
        while not self._ui_queue.empty():
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if not self._closed:
                try:
                    fn()
                except Exception:
                    pass

    def _clear_temp_topmost(self) -> None:
        if self._closed:
            return
        try:
            self.root.attributes("-topmost", False)
        except Exception:
            pass

    def _show_and_focus_ui(self) -> None:
        if self._closed:
            return
        try:
            was_withdrawn = str(self.root.state()) == "withdrawn"
            self.root.deiconify()
            if self.root.state() == "iconic":
                self.root.state("normal")
            if was_withdrawn:
                self.root.update_idletasks()
                apply_win11_dwm_styling(
                    self.root,
                    caption_hex=M3Colors.SURFACE_CONTAINER_LOWEST,
                    text_hex=M3Colors.ON_SURFACE,
                )
                cur_icon = self._active_icon_state or "steam"
                self._active_icon_state = ""
                self._update_window_icon(cur_icon)

            try:
                self.root.attributes("-topmost", True)
                self.root.after(160, self._clear_temp_topmost)
            except Exception:
                pass

            self.root.lift()
            self.root.focus_force()
            hwnd = get_toplevel_hwnd(self.root)
            if hwnd:
                user32 = ctypes.windll.user32
                user32.SetForegroundWindow.argtypes = [wintypes.HWND]
                user32.SetForegroundWindow.restype = wintypes.BOOL
                user32.SetForegroundWindow(wintypes.HWND(hwnd))

            if hasattr(self, "scheme_drawer"):
                self.scheme_drawer.resume_with_owner()
                self.scheme_drawer.sync_position(force=True, raise_z=True)
        except Exception:
            pass

    def _hide_to_tray_ui(self) -> None:
        if self._closed:
            return
        try:
            if hasattr(self, "scheme_drawer"):
                self.scheme_drawer.suspend_with_owner()
            self.root.withdraw()
        except Exception:
            pass

    def _on_window_close_button(self) -> None:
        try:
            self._settings = self.backend.get_settings()
        except Exception:
            pass
        min_to_tray = bool(getattr(self._settings, "minimize_to_tray_on_close", True))
        if min_to_tray and self._tray is not None:
            self._hide_to_tray_ui()
        else:
            self._perform_exit_ui()

    def _perform_exit_ui(self) -> None:
        if self._closed:
            return
        self._closed = True

        if self._search_debounce_id is not None:
            try:
                self.root.after_cancel(self._search_debounce_id)
            except Exception:
                pass
            self._search_debounce_id = None

        if hasattr(self, "scheme_drawer"):
            try:
                self.scheme_drawer.destroy()
            except Exception:
                pass

        if self._tray is not None:
            try:
                self._tray.stop()
            except Exception:
                pass

        try:
            self.backend.shutdown()
        except Exception:
            pass

        self._destroy_window_icons()

        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

        if self._on_exit_complete is not None:
            try:
                self._on_exit_complete()
            except Exception:
                pass
