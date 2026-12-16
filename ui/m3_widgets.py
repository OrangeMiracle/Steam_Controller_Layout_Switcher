"""Material 3 Expressive custom Canvas widgets for pure Python + Tkinter.

Implements smooth antialiased-look polygon rounded geometry, authentic M3 state layers
(+8% hover / +12% press), shape morphing micro-interactions (pill <-> 12dp),
and zero-idle-CPU animations.
"""

from __future__ import annotations

import functools
import math
import tkinter as tk
import tkinter.font as tkfont
from typing import Any, Callable, Optional, Sequence

from ui.aa_canvas import AACanvas
from ui.m3_theme import (
    M3Colors,
    M3Shape,
    M3State,
    M3Theme,
    WidgetAnimator,
    blend_hex,
    ease_expressive_effects,
    ease_expressive_spatial,
)

# Precompute 90-degree arc cosine/sine table (12 segments -> 13 vertices per corner)
_ARC_STEPS = 12
_ARC_ANGLES = [i * (math.pi / 2.0) / _ARC_STEPS for i in range(_ARC_STEPS + 1)]
_ARC_COS = [math.cos(a) for a in _ARC_ANGLES]
_ARC_SIN = [math.sin(a) for a in _ARC_ANGLES]


@functools.lru_cache(maxsize=384)
def _cached_rounded_rect_q(x1_q: int, y1_q: int, x2_q: int, y2_q: int, r_q: int) -> tuple[float, ...]:
    x1 = x1_q * 0.25
    y1 = y1_q * 0.25
    x2 = x2_q * 0.25
    y2 = y2_q * 0.25
    radius = r_q * 0.25

    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1

    w = x2 - x1
    h = y2 - y1
    if w <= 1.0 or h <= 1.0:
        return (x1, y1, x2, y1, x2, y2, x1, y2)

    r = max(0.0, min(radius, w * 0.5, h * 0.5))
    if r < 1.0:
        return (x1, y1, x2, y1, x2, y2, x1, y2)

    pts: list[float] = []

    cx, cy = x2 - r, y1 + r
    for i in range(_ARC_STEPS + 1):
        pts.append(cx + r * _ARC_SIN[i])
        pts.append(cy - r * _ARC_COS[i])

    cx, cy = x2 - r, y2 - r
    for i in range(_ARC_STEPS + 1):
        pts.append(cx + r * _ARC_COS[i])
        pts.append(cy + r * _ARC_SIN[i])

    cx, cy = x1 + r, y2 - r
    for i in range(_ARC_STEPS + 1):
        pts.append(cx - r * _ARC_SIN[i])
        pts.append(cy + r * _ARC_COS[i])

    cx, cy = x1 + r, y1 + r
    for i in range(_ARC_STEPS + 1):
        pts.append(cx - r * _ARC_COS[i])
        pts.append(cy - r * _ARC_SIN[i])

    return tuple(pts)


def rounded_rect_points(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    radius: float,
) -> tuple[float, ...]:
    """Generate exact cached polygon vertices for a rounded rectangle or true pill (0.25px precision)."""
    return _cached_rounded_rect_q(
        int(round(x1 * 4.0)),
        int(round(y1 * 4.0)),
        int(round(x2 * 4.0)),
        int(round(y2 * 4.0)),
        int(round(radius * 4.0)),
    )


def resolve_parent_bg(widget: tk.Misc, default: str = M3Colors.SURFACE_CONTAINER_LOWEST) -> str:
    """Safely inspect parent widget background color for seamless corner blending."""
    try:
        bg = str(widget.cget("bg"))
        if bg.startswith("#"):
            return bg
    except Exception:
        pass
    return default


def draw_vector_icon(
    canvas: tk.Canvas,
    icon_name: str,
    cx: float,
    cy: float,
    size: float,
    color: str,
    tag: str,
) -> None:
    """Draw crisp vector icons directly on a Tkinter Canvas without external images or font dependencies."""
    canvas.delete(tag)
    if not icon_name:
        return

    r = size * 0.45
    lw = max(1.5, size * 0.115)

    if icon_name == "check":
        canvas.create_line(
            cx - r * 0.72,
            cy + r * 0.04,
            cx - r * 0.18,
            cy + r * 0.58,
            cx + r * 0.78,
            cy - r * 0.52,
            fill=color,
            width=lw * 1.15,
            capstyle="round",
            joinstyle="round",
            tags=(tag,),
        )
    elif icon_name == "dot":
        dr = max(2.5, size * 0.24)
        canvas.create_oval(
            cx - dr,
            cy - dr,
            cx + dr,
            cy + dr,
            fill=color,
            outline="",
            tags=(tag,),
        )
    elif icon_name == "warn":
        pts = [
            cx,
            cy - r * 0.85,
            cx + r * 0.90,
            cy + r * 0.75,
            cx - r * 0.90,
            cy + r * 0.75,
        ]
        canvas.create_polygon(
            pts,
            fill="",
            outline=color,
            width=max(1.3, lw * 0.9),
            joinstyle="round",
            tags=(tag,),
        )
        canvas.create_line(
            cx,
            cy - r * 0.25,
            cx,
            cy + r * 0.25,
            fill=color,
            width=max(1.3, lw * 0.9),
            capstyle="round",
            tags=(tag,),
        )
        canvas.create_oval(
            cx - lw * 0.45,
            cy + r * 0.44,
            cx + lw * 0.45,
            cy + r * 0.44 + lw * 0.9,
            fill=color,
            outline="",
            tags=(tag,),
        )
    elif icon_name in ("lock", "shield"):
        # Padlock body + shackle
        bw, bh = r * 0.68, r * 0.52
        by1 = cy - r * 0.06
        by2 = by1 + bh * 1.45
        canvas.create_arc(
            cx - bw * 0.65,
            cy - r * 0.85,
            cx + bw * 0.65,
            by1 + bh * 0.55,
            start=0,
            extent=180,
            style="arc",
            outline=color,
            width=max(1.4, lw * 0.95),
            tags=(tag,),
        )
        body_pts = rounded_rect_points(cx - bw, by1, cx + bw, by2, max(2.0, size * 0.12))
        canvas.create_polygon(
            body_pts,
            fill="",
            outline=color,
            width=max(1.4, lw * 0.95),
            tags=(tag,),
        )
    elif icon_name == "unlock":
        bw, bh = r * 0.68, r * 0.52
        by1 = cy - r * 0.02
        by2 = by1 + bh * 1.42
        canvas.create_arc(
            cx - bw * 0.85,
            cy - r * 0.88,
            cx + bw * 0.42,
            by1 + bh * 0.45,
            start=25,
            extent=155,
            style="arc",
            outline=color,
            width=max(1.4, lw * 0.95),
            tags=(tag,),
        )
        body_pts = rounded_rect_points(cx - bw, by1, cx + bw, by2, max(2.0, size * 0.12))
        canvas.create_polygon(
            body_pts,
            fill="",
            outline=color,
            width=max(1.4, lw * 0.95),
            tags=(tag,),
        )
    elif icon_name == "refresh":
        ar = r * 0.78
        canvas.create_arc(
            cx - ar,
            cy - ar,
            cx + ar,
            cy + ar,
            start=35,
            extent=285,
            style="arc",
            outline=color,
            width=lw,
            tags=(tag,),
        )
        # Arrowhead at top-right (~35 deg)
        ax = cx + ar * math.cos(math.radians(35))
        ay = cy - ar * math.sin(math.radians(35))
        ah = r * 0.42
        canvas.create_line(
            ax - ah,
            ay - ah * 0.15,
            ax + ah * 0.15,
            ay - ah * 0.15,
            ax + ah * 0.15,
            ay + ah * 0.95,
            fill=color,
            width=lw,
            capstyle="round",
            joinstyle="round",
            tags=(tag,),
        )
    elif icon_name == "search":
        sr = r * 0.62
        ox, oy = cx - r * 0.14, cy - r * 0.14
        canvas.create_oval(
            ox - sr,
            oy - sr,
            ox + sr,
            oy + sr,
            outline=color,
            width=lw,
            tags=(tag,),
        )
        hx1 = ox + sr * 0.70
        hy1 = oy + sr * 0.70
        canvas.create_line(
            hx1,
            hy1,
            cx + r * 0.80,
            cy + r * 0.80,
            fill=color,
            width=lw * 1.1,
            capstyle="round",
            tags=(tag,),
        )
    elif icon_name == "close":
        cr = r * 0.55
        canvas.create_line(
            cx - cr,
            cy - cr,
            cx + cr,
            cy + cr,
            fill=color,
            width=lw,
            capstyle="round",
            tags=(tag,),
        )
        canvas.create_line(
            cx + cr,
            cy - cr,
            cx - cr,
            cy + cr,
            fill=color,
            width=lw,
            capstyle="round",
            tags=(tag,),
        )
    elif icon_name == "bolt":
        pts = [
            cx + r * 0.12,
            cy - r * 0.92,
            cx - r * 0.62,
            cy + r * 0.08,
            cx - r * 0.04,
            cy + r * 0.08,
            cx - r * 0.16,
            cy + r * 0.92,
            cx + r * 0.64,
            cy - r * 0.10,
            cx + r * 0.05,
            cy - r * 0.10,
        ]
        canvas.create_polygon(
            pts,
            fill=color,
            outline=color,
            width=1.0,
            joinstyle="round",
            tags=(tag,),
        )
    elif icon_name == "copy":
        w1, h1 = r * 0.56, r * 0.66
        back_pts = rounded_rect_points(
            cx - w1 - r * 0.18,
            cy - h1 - r * 0.16,
            cx + w1 - r * 0.18,
            cy + h1 - r * 0.16,
            max(1.8, size * 0.1),
        )
        front_pts = rounded_rect_points(
            cx - w1 + r * 0.20,
            cy - h1 + r * 0.18,
            cx + w1 + r * 0.20,
            cy + h1 + r * 0.18,
            max(1.8, size * 0.1),
        )
        canvas.create_polygon(back_pts, fill="", outline=color, width=max(1.2, lw * 0.85), tags=(tag,))
        canvas.create_polygon(
            front_pts,
            fill=resolve_parent_bg(canvas, M3Colors.SURFACE_CONTAINER_HIGH),
            outline=color,
            width=max(1.2, lw * 0.85),
            tags=(tag,),
        )
    elif icon_name == "folder":
        pts = [
            cx - r * 0.85,
            cy - r * 0.58,
            cx - r * 0.20,
            cy - r * 0.58,
            cx + r * 0.02,
            cy - r * 0.34,
            cx + r * 0.85,
            cy - r * 0.34,
            cx + r * 0.85,
            cy + r * 0.66,
            cx - r * 0.85,
            cy + r * 0.66,
        ]
        canvas.create_polygon(
            pts,
            fill="",
            outline=color,
            width=max(1.3, lw * 0.9),
            joinstyle="round",
            tags=(tag,),
        )
    elif icon_name == "power":
        ar = r * 0.72
        canvas.create_arc(
            cx - ar,
            cy - ar + r * 0.08,
            cx + ar,
            cy + ar + r * 0.08,
            start=125,
            extent=290,
            style="arc",
            outline=color,
            width=lw,
            tags=(tag,),
        )
        canvas.create_line(
            cx,
            cy - r * 0.84,
            cx,
            cy + r * 0.04,
            fill=color,
            width=lw,
            capstyle="round",
            tags=(tag,),
        )
    elif icon_name == "gamepad":
        # Stylized controller outline
        pts = rounded_rect_points(
            cx - r * 0.88,
            cy - r * 0.54,
            cx + r * 0.88,
            cy + r * 0.54,
            r * 0.48,
        )
        canvas.create_polygon(pts, fill="", outline=color, width=max(1.3, lw * 0.9), tags=(tag,))
        # D-pad cross on left
        dx = cx - r * 0.36
        canvas.create_line(dx - r * 0.18, cy, dx + r * 0.18, cy, fill=color, width=max(1.2, lw * 0.8), tags=(tag,))
        canvas.create_line(dx, cy - r * 0.18, dx, cy + r * 0.18, fill=color, width=max(1.2, lw * 0.8), tags=(tag,))
        # Two buttons on right
        bx = cx + r * 0.36
        br = max(1.2, r * 0.12)
        canvas.create_oval(bx - br, cy - r * 0.22 - br, bx + br, cy - r * 0.22 + br, fill=color, outline="", tags=(tag,))
        canvas.create_oval(bx + r * 0.18 - br, cy + r * 0.08 - br, bx + r * 0.18 + br, cy + r * 0.08 + br, fill=color, outline="", tags=(tag,))
    elif icon_name == "chevron_right":
        canvas.create_line(
            cx - r * 0.32,
            cy - r * 0.66,
            cx + r * 0.38,
            cy,
            cx - r * 0.32,
            cy + r * 0.66,
            fill=color,
            width=lw * 1.15,
            capstyle="round",
            joinstyle="round",
            tags=(tag,),
        )
    elif icon_name == "chevron_left":
        canvas.create_line(
            cx + r * 0.32,
            cy - r * 0.66,
            cx - r * 0.38,
            cy,
            cx + r * 0.32,
            cy + r * 0.66,
            fill=color,
            width=lw * 1.15,
            capstyle="round",
            joinstyle="round",
            tags=(tag,),
        )
    elif icon_name == "layers":
        top_pts = [cx, cy - r * 0.78, cx + r * 0.82, cy - r * 0.22, cx, cy + r * 0.30, cx - r * 0.82, cy - r * 0.22]
        canvas.create_polygon(top_pts, fill="", outline=color, width=max(1.2, lw * 0.9), joinstyle="round", tags=(tag,))
        canvas.create_line(
            cx - r * 0.78,
            cy + r * 0.22,
            cx,
            cy + r * 0.76,
            cx + r * 0.78,
            cy + r * 0.22,
            fill=color,
            width=max(1.2, lw * 0.9),
            capstyle="round",
            joinstyle="round",
            tags=(tag,),
        )


class M3Card(AACanvas):
    """Material 3 Expressive rounded tonal card with dynamic child layout & optional state-layer hover."""

    def __init__(
        self,
        master: tk.Misc,
        theme: M3Theme,
        *,
        radius: float = M3Shape.CARD,
        fill: str = M3Colors.SURFACE_CONTAINER_LOW,
        outline: str = M3Colors.OUTLINE_VARIANT,
        outline_width: float = 1.0,
        padding: tuple[float, float] | float = (16, 14),
        clickable: bool = False,
        on_click: Optional[Callable[[], None]] = None,
        state_tint: str = M3Colors.ON_SURFACE,
        parent_bg: Optional[str] = None,
    ) -> None:
        outer_bg = parent_bg or resolve_parent_bg(master)
        super().__init__(
            master,
            bg=outer_bg,
            bd=0,
            highlightthickness=0,
            relief="flat",
            cursor="hand2" if (clickable or on_click is not None) else "",
        )
        self.theme = theme
        self._radius_px = float(theme.dp(radius))
        self._base_fill = fill
        self._current_fill = fill
        self._outline = outline
        self._outline_width = max(1, theme.dp(outline_width)) if outline else 0
        self._clickable = clickable or (on_click is not None)
        self._on_click = on_click
        self._state_tint = state_tint

        if isinstance(padding, (int, float)):
            px_dp, py_dp = float(padding), float(padding)
        else:
            px_dp, py_dp = float(padding[0]), float(padding[1])
        self._pad_x = theme.dp(px_dp)
        self._pad_y = theme.dp(py_dp)

        self._hovered = False
        self._pressed = False
        self._animator = WidgetAnimator(self)

        self._bg_item = self.create_polygon(
            0,
            0,
            10,
            0,
            10,
            10,
            0,
            10,
            fill=self._current_fill,
            outline=self._outline if self._outline else self._current_fill,
            width=self._outline_width,
        )

        self.body = tk.Frame(self, bg=self._current_fill, bd=0, highlightthickness=0)
        self._win_item = self.create_window(
            self._pad_x,
            self._pad_y,
            window=self.body,
            anchor="nw",
        )

        self.bind("<Configure>", self._on_canvas_configure)
        self.body.bind("<Configure>", self._on_body_configure)

        if self._clickable:
            self.bind("<Enter>", self._on_enter)
            self.bind("<Leave>", self._on_leave)
            self.bind("<ButtonPress-1>", self._on_press)
            self.bind("<ButtonRelease-1>", self._on_release)
            self.bind_interactive_child(self.body)

    def bind_interactive_child(self, widget: tk.Misc) -> None:
        """Forward hover/click events from passive child labels/frames while skipping buttons/inputs."""
        if not self._clickable:
            return
        if isinstance(widget, (M3Button, M3Switch, M3Chip, M3SearchBar, tk.Entry, tk.Button)):
            return
        try:
            widget.configure(cursor="hand2")
        except Exception:
            pass
        widget.bind("<Enter>", self._on_enter, add="+")
        widget.bind("<Leave>", self._on_leave, add="+")
        widget.bind("<ButtonPress-1>", self._on_press, add="+")
        widget.bind("<ButtonRelease-1>", self._on_release, add="+")
        for child in widget.winfo_children():
            self.bind_interactive_child(child)

    def set_colors(
        self,
        *,
        fill: Optional[str] = None,
        outline: Optional[str] = None,
        outline_width: Optional[float] = None,
    ) -> None:
        """Update card tonal fill and outline dynamically."""
        old_fill = self._current_fill
        if fill is not None:
            self._base_fill = fill
        if outline is not None:
            self._outline = outline
        if outline_width is not None:
            self._outline_width = max(1, self.theme.dp(outline_width)) if self._outline else 0

        target = self._target_fill()
        self._apply_fill(old_fill, target)
        self._redraw_bg()

    def _target_fill(self) -> str:
        if not self._clickable:
            return self._base_fill
        if self._pressed:
            return blend_hex(self._base_fill, self._state_tint, M3State.PRESS)
        if self._hovered:
            return blend_hex(self._base_fill, self._state_tint, M3State.HOVER)
        return self._base_fill

    def _animate_to_state(self) -> None:
        start_c = self._current_fill
        end_c = self._target_fill()
        if start_c == end_c:
            return

        def step(p: float) -> None:
            prev = self._current_fill
            cur = blend_hex(start_c, end_c, p)
            self._apply_fill(prev, cur)

        self._animator.start(step, duration_ms=120, easing=ease_expressive_effects)

    def _apply_fill(self, old_fill: str, new_fill: str) -> None:
        self._current_fill = new_fill
        self.itemconfigure(
            self._bg_item,
            fill=new_fill,
            outline=self._outline if self._outline else new_fill,
            width=self._outline_width,
        )
        self._sync_bg_recursive(self.body, old_fill, new_fill)

    def _sync_bg_recursive(self, widget: tk.Misc, old_bg: str, new_bg: str) -> None:
        if isinstance(widget, (M3Card, M3Button, M3Switch, M3Chip, M3SearchBar, M3SegmentedNav)):
            return
        try:
            cur_bg = str(widget.cget("bg"))
            if cur_bg.upper() in (old_bg.upper(), self._base_fill.upper()):
                widget.configure(bg=new_bg)
        except Exception:
            pass
        for child in widget.winfo_children():
            self._sync_bg_recursive(child, old_bg, new_bg)

    def _pointer_inside_self(self) -> bool:
        try:
            px, py = self.winfo_pointerxy()
            rx, ry = self.winfo_rootx(), self.winfo_rooty()
            return rx <= px < rx + self.winfo_width() and ry <= py < ry + self.winfo_height()
        except Exception:
            return False

    def _on_enter(self, _event: tk.Event) -> None:
        if not self._hovered:
            self._hovered = True
            self._animate_to_state()

    def _on_leave(self, _event: tk.Event) -> None:
        if self._pointer_inside_self():
            return
        if self._hovered or self._pressed:
            self._hovered = False
            self._pressed = False
            self._animate_to_state()

    def _on_press(self, _event: tk.Event) -> None:
        self._pressed = True
        self._animate_to_state()

    def _on_release(self, _event: tk.Event) -> None:
        was_pressed = self._pressed
        self._pressed = False
        inside = self._pointer_inside_self()
        self._hovered = inside
        self._animate_to_state()
        if was_pressed and inside and self._on_click is not None:
            self._on_click()

    def _on_canvas_configure(self, event: tk.Event) -> None:
        inner_w = max(20, event.width - 2 * self._pad_x)
        self.itemconfigure(self._win_item, width=inner_w)
        self._redraw_bg(width=event.width, height=event.height)

    def _on_body_configure(self, _event: tk.Event) -> None:
        req_h = max(24, self.body.winfo_reqheight() + 2 * self._pad_y)
        if abs(int(self.cget("height")) - req_h) > 1:
            self.configure(height=req_h)
            self._redraw_bg(height=req_h)

    def _redraw_bg(self, width: Optional[int] = None, height: Optional[int] = None) -> None:
        w = width if width is not None else self.winfo_width()
        h = height if height is not None else self.winfo_height()
        if w <= 4 or h <= 4:
            return
        # Note: Canvas valid pixels are [0 .. w-1]; (1.0 .. w-2.0) gives symmetric 1px margin on both sides
        x1 = 1.0 if self._outline else 0.5
        y1 = 1.0 if self._outline else 0.5
        x2 = (w - 2.0) if self._outline else (w - 1.0)
        y2 = (h - 2.0) if self._outline else (h - 1.0)
        pts = rounded_rect_points(x1, y1, x2, y2, self._radius_px)
        self.coords(self._bg_item, *pts)


class M3Button(AACanvas):
    """Material 3 Expressive button with press shape morphing (full pill -> 11dp) & state layers."""

    def __init__(
        self,
        master: tk.Misc,
        theme: M3Theme,
        text: str = "",
        *,
        command: Optional[Callable[[], None]] = None,
        variant: str = "filled",
        size: str = "md",
        icon: str = "",
        disabled: bool = False,
        min_width: int = 0,
        parent_bg: Optional[str] = None,
    ) -> None:
        outer_bg = parent_bg or resolve_parent_bg(master)
        super().__init__(
            master,
            bg=outer_bg,
            bd=0,
            highlightthickness=0,
            relief="flat",
        )
        self.theme = theme
        self._text = text
        self._command = command
        self._variant = variant
        self._size = size
        self._icon = icon
        self._disabled = disabled
        self._min_width_dp = min_width
        self._parent_bg = outer_bg

        self._hovered = False
        self._pressed = False
        self._morph_progress = 0.0  # 0.0 = pill, 1.0 = pressed medium radius
        self._shape_anim = WidgetAnimator(self)
        self._color_anim = WidgetAnimator(self)

        height_map = {"xs": 28, "sm": 34, "md": 38, "lg": 44}
        pad_map = {"xs": 10, "sm": 14, "md": 18, "lg": 22}
        self._height_px = theme.dp(height_map.get(size, 38))
        self._hpad_px = theme.dp(pad_map.get(size, 18))
        self._font_spec = theme.label_medium if size in ("xs", "sm") else theme.label_large
        self._icon_px = theme.dp(15 if size in ("xs", "sm") else 17)

        self._bg_fill, self._fg_color, self._border_color = self._resolve_palette()
        self._display_fill = self._bg_fill

        self._bg_item = self.create_polygon(0, 0, 10, 0, 10, 10, 0, 10)
        self._text_item = self.create_text(0, 0, text=self._text, font=self._font_spec, fill=self._fg_color)

        self._update_cursor()
        self._recompute_size_and_draw()

        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def set_parent_bg(self, bg_hex: str) -> None:
        self._parent_bg = bg_hex
        self.configure(bg=bg_hex)
        self._refresh_visual_state(animate=False)

    def configure_button(
        self,
        *,
        text: Optional[str] = None,
        variant: Optional[str] = None,
        icon: Optional[str] = None,
        disabled: Optional[bool] = None,
        command: Optional[Callable[[], None]] = None,
    ) -> None:
        size_changed = False
        if text is not None and text != self._text:
            self._text = text
            size_changed = True
        if variant is not None and variant != self._variant:
            self._variant = variant
        if icon is not None and icon != self._icon:
            self._icon = icon
            size_changed = True
        if disabled is not None and disabled != self._disabled:
            self._disabled = disabled
            if self._disabled:
                self._hovered = False
                self._pressed = False
            self._update_cursor()
        if command is not None:
            self._command = command

        if size_changed:
            self._recompute_size_and_draw()
        else:
            self._refresh_visual_state(animate=False)

    def _update_cursor(self) -> None:
        self.configure(cursor="" if self._disabled else "hand2")

    def _resolve_palette(self) -> tuple[str, str, str]:
        """Return (container_fill, content_fg, border_outline) for current variant & state."""
        if self._disabled:
            dis_bg = blend_hex(self._parent_bg, M3Colors.ON_SURFACE, M3State.DISABLED_CONTAINER)
            dis_fg = blend_hex(self._parent_bg, M3Colors.ON_SURFACE, M3State.DISABLED_CONTENT)
            dis_bd = (
                blend_hex(self._parent_bg, M3Colors.OUTLINE, 0.22)
                if self._variant == "outlined"
                else ""
            )
            return dis_bg, dis_fg, dis_bd

        v = self._variant
        if v == "filled":
            base_bg, fg, bd = M3Colors.PRIMARY, M3Colors.ON_PRIMARY, ""
        elif v == "primary_tonal":
            base_bg, fg, bd = M3Colors.PRIMARY_CONTAINER, M3Colors.ON_PRIMARY_CONTAINER, "#6D52B8"
        elif v == "tonal":
            base_bg, fg, bd = M3Colors.SECONDARY_CONTAINER, M3Colors.ON_SECONDARY_CONTAINER, ""
        elif v in ("emerald", "success"):
            base_bg, fg, bd = M3Colors.EMERALD_CONTAINER, M3Colors.ON_EMERALD_CONTAINER, M3Colors.EMERALD_OUTLINE
        elif v in ("amber", "warning"):
            base_bg, fg, bd = M3Colors.AMBER_CONTAINER, M3Colors.ON_AMBER_CONTAINER, M3Colors.AMBER_OUTLINE
        elif v == "danger":
            base_bg, fg, bd = M3Colors.ERROR_CONTAINER, M3Colors.ON_ERROR_CONTAINER, "#B3362E"
        elif v == "outlined":
            base_bg, fg, bd = self._parent_bg, M3Colors.PRIMARY, M3Colors.OUTLINE
        else:  # "ghost" / "text"
            base_bg, fg, bd = self._parent_bg, M3Colors.ON_SURFACE_VARIANT, ""

        if self._pressed:
            bg = blend_hex(base_bg, fg, M3State.PRESS)
        elif self._hovered:
            bg = blend_hex(base_bg, fg, M3State.HOVER)
        else:
            bg = base_bg
        return bg, fg, bd

    def _recompute_size_and_draw(self) -> None:
        fnt = self.theme.get_font(self._font_spec, self)
        text_w = fnt.measure(self._text) if self._text else 0
        gap = self.theme.dp(7) if (self._icon and self._text) else 0
        icon_w = self._icon_px if self._icon else 0

        if not self._text and self._icon:
            req_w = self._height_px
        else:
            req_w = text_w + icon_w + gap + 2 * self._hpad_px

        min_w = self.theme.dp(self._min_width_dp) if self._min_width_dp > 0 else self._height_px
        final_w = max(min_w, req_w)
        self.configure(width=final_w, height=self._height_px)
        self._refresh_visual_state(animate=False)

    def _refresh_visual_state(self, animate: bool = True) -> None:
        target_bg, fg, bd = self._resolve_palette()
        self._fg_color = fg
        self._border_color = bd

        if not animate or self._display_fill == target_bg:
            self._display_fill = target_bg
            self._draw()
            return

        start_bg = self._display_fill

        def step(p: float) -> None:
            self._display_fill = blend_hex(start_bg, target_bg, p)
            self._draw()

        self._color_anim.start(step, duration_ms=120, easing=ease_expressive_effects)

    def _animate_morph(self, target: float, expressive_release: bool = False) -> None:
        start_m = self._morph_progress
        if abs(start_m - target) < 0.01:
            self._morph_progress = target
            self._draw()
            return

        def step(p: float) -> None:
            self._morph_progress = max(0.0, min(1.15, start_m + (target - start_m) * p))
            self._draw()

        self._shape_anim.start(
            step,
            duration_ms=150 if expressive_release else 110,
            easing=ease_expressive_spatial if expressive_release else ease_expressive_effects,
        )

    def _draw(self) -> None:
        w = self.winfo_width()
        h = self.winfo_height()
        if w <= 2:
            w = int(self.cget("width"))
        if h <= 2:
            h = int(self.cget("height"))

        pill_r = h * 0.5
        pressed_r = float(self.theme.dp(10 if self._size in ("xs", "sm") else 11))
        cur_r = pill_r + (pressed_r - pill_r) * min(1.0, max(0.0, self._morph_progress))

        inset = 1.0 if self._border_color else 0.5
        pts = rounded_rect_points(inset, inset, w - inset, h - inset, cur_r)
        self.coords(self._bg_item, *pts)
        self.itemconfigure(
            self._bg_item,
            fill=self._display_fill,
            outline=self._border_color if self._border_color else self._display_fill,
            width=1,
        )

        cy = h * 0.5
        if self._icon and self._text:
            fnt = self.theme.get_font(self._font_spec, self)
            tw = fnt.measure(self._text)
            gap = self.theme.dp(7)
            total = self._icon_px + gap + tw
            start_x = (w - total) * 0.5
            icon_cx = start_x + self._icon_px * 0.5
            draw_vector_icon(self, self._icon, icon_cx, cy, self._icon_px, self._fg_color, "btn_icon")
            self.coords(self._text_item, start_x + self._icon_px + gap + tw * 0.5, cy)
            self.itemconfigure(self._text_item, text=self._text, fill=self._fg_color, font=self._font_spec)
        elif self._icon:
            self.itemconfigure(self._text_item, text="")
            draw_vector_icon(self, self._icon, w * 0.5, cy, self._icon_px, self._fg_color, "btn_icon")
        else:
            self.delete("btn_icon")
            self.coords(self._text_item, w * 0.5, cy)
            self.itemconfigure(self._text_item, text=self._text, fill=self._fg_color, font=self._font_spec)

    def _on_enter(self, _event: tk.Event) -> None:
        if self._disabled:
            return
        self._hovered = True
        self._refresh_visual_state(animate=True)

    def _on_leave(self, _event: tk.Event) -> None:
        if self._disabled:
            return
        self._hovered = False
        if self._pressed:
            self._pressed = False
            self._animate_morph(0.0, expressive_release=True)
        self._refresh_visual_state(animate=True)

    def _on_press(self, _event: tk.Event) -> None:
        if self._disabled:
            return
        self._pressed = True
        self._refresh_visual_state(animate=False)
        self._animate_morph(1.0, expressive_release=False)

    def _on_release(self, event: tk.Event) -> None:
        if self._disabled:
            return
        was_pressed = self._pressed
        self._pressed = False
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        self._hovered = inside
        self._animate_morph(0.0, expressive_release=True)
        self._refresh_visual_state(animate=True)
        if was_pressed and inside and self._command is not None:
            self._command()


class M3Switch(AACanvas):
    """Authentic Material 3 Expressive capsule Switch (52x32dp track, 140ms spring & wide press thumb)."""

    def __init__(
        self,
        master: tk.Misc,
        theme: M3Theme,
        *,
        initial: bool = False,
        command: Optional[Callable[[bool], None]] = None,
        disabled: bool = False,
        parent_bg: Optional[str] = None,
    ) -> None:
        outer_bg = parent_bg or resolve_parent_bg(master)
        self.theme = theme
        self._pad = theme.dp(4)
        self._track_w = theme.dp(52)
        self._track_h = theme.dp(32)
        total_w = self._track_w + 2 * self._pad
        total_h = self._track_h + 2 * self._pad

        super().__init__(
            master,
            width=total_w,
            height=total_h,
            bg=outer_bg,
            bd=0,
            highlightthickness=0,
            cursor="" if disabled else "hand2",
        )
        self._checked = bool(initial)
        self._progress = 1.0 if self._checked else 0.0
        self._command = command
        self._disabled = disabled
        self._hovered = False
        self._pressed = False
        self._animator = WidgetAnimator(self)

        self._halo_item = self.create_oval(0, 0, 0, 0, fill="", outline="", state="hidden")
        self._track_item = self.create_polygon(0, 0, 10, 0, 10, 10, 0, 10)
        self._thumb_item = self.create_polygon(0, 0, 10, 0, 10, 10, 0, 10)

        self._draw()

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def set_parent_bg(self, bg_hex: str) -> None:
        self.configure(bg=bg_hex)
        self._draw()

    def set_disabled(self, disabled: bool) -> None:
        """Enable / disable at runtime (muted colors, no hover or click)."""
        if bool(disabled) == self._disabled:
            return
        self._disabled = bool(disabled)
        self._hovered = False
        self._pressed = False
        self.configure(cursor="" if self._disabled else "hand2")
        self._draw()

    def get(self) -> bool:
        return self._checked

    def set(self, value: bool, *, animate: bool = False) -> None:
        """Programmatically set switch state without firing user callback."""
        target_bool = bool(value)
        if target_bool == self._checked and not self._animator.is_running:
            return
        self._checked = target_bool
        target_p = 1.0 if self._checked else 0.0
        if not animate:
            self._animator.cancel()
            self._progress = target_p
            self._draw()
            return

        start_p = self._progress

        def step(eased: float) -> None:
            self._progress = start_p + (target_p - start_p) * eased
            self._draw()

        self._animator.start(step, duration_ms=140, easing=ease_expressive_spatial)

    def _draw(self) -> None:
        p = max(-0.08, min(1.08, self._progress))
        clamped_p = max(0.0, min(1.0, p))

        tx1 = float(self._pad)
        ty1 = float(self._pad)
        tx2 = tx1 + self._track_w
        ty2 = ty1 + self._track_h
        cy = (ty1 + ty2) * 0.5

        track_fill = blend_hex(M3Colors.SURFACE_CONTAINER_HIGHEST, M3Colors.PRIMARY, clamped_p)
        track_outline = blend_hex(M3Colors.OUTLINE, M3Colors.PRIMARY, clamped_p)
        outline_w = 2 if clamped_p < 0.85 else 1
        if self._disabled:
            surface = resolve_parent_bg(self)
            track_fill = blend_hex(surface, track_fill, M3State.DISABLED_CONTENT)
            track_outline = blend_hex(surface, track_outline, M3State.DISABLED_CONTENT)

        track_pts = rounded_rect_points(tx1, ty1, tx2, ty2, self._track_h * 0.5)
        self.coords(self._track_item, *track_pts)
        self.itemconfigure(
            self._track_item,
            fill=track_fill,
            outline=track_outline,
            width=outline_w,
        )

        # M3 Expressive Thumb geometry:
        # Unchecked = 16dp circle at offset 16dp; Checked = 24dp circle at offset 36dp;
        # Pressed = 28x24dp capsule handle!
        off_cx = tx1 + self.theme.dp(16)
        on_cx = tx2 - self.theme.dp(16)
        thumb_cx = off_cx + (on_cx - off_cx) * p

        rest_d = self.theme.dp(16) + (self.theme.dp(24) - self.theme.dp(16)) * clamped_p
        if self._pressed:
            thumb_w = float(self.theme.dp(28))
            thumb_h = float(self.theme.dp(24))
        else:
            thumb_w = rest_d
            thumb_h = rest_d

        thumb_color = blend_hex(M3Colors.OUTLINE, M3Colors.ON_PRIMARY, clamped_p)
        if self._hovered or self._pressed:
            thumb_color = blend_hex(
                thumb_color,
                M3Colors.ON_PRIMARY_CONTAINER if self._checked else M3Colors.ON_SURFACE,
                0.15,
            )

        if self._disabled:
            thumb_color = blend_hex(resolve_parent_bg(self), thumb_color, M3State.DISABLED_CONTENT)

        # Halo state layer around thumb
        if (self._hovered or self._pressed) and not self._disabled:
            halo_r = self.theme.dp(19)
            parent_bg = resolve_parent_bg(self)
            halo_tint = M3Colors.PRIMARY if self._checked else M3Colors.ON_SURFACE
            halo_fill = blend_hex(
                parent_bg,
                halo_tint,
                M3State.PRESS if self._pressed else M3State.HOVER,
            )
            self.coords(
                self._halo_item,
                thumb_cx - halo_r,
                cy - halo_r,
                thumb_cx + halo_r,
                cy + halo_r,
            )
            self.itemconfigure(self._halo_item, fill=halo_fill, state="normal")
        else:
            self.itemconfigure(self._halo_item, state="hidden")

        thumb_pts = rounded_rect_points(
            thumb_cx - thumb_w * 0.5,
            cy - thumb_h * 0.5,
            thumb_cx + thumb_w * 0.5,
            cy + thumb_h * 0.5,
            thumb_h * 0.5,
        )
        self.coords(self._thumb_item, *thumb_pts)
        self.itemconfigure(self._thumb_item, fill=thumb_color, outline=thumb_color, width=1)

        # Checkmark inside active thumb
        self.delete("sw_check")
        if clamped_p > 0.45:
            icon_scale = (clamped_p - 0.45) / 0.55
            icon_sz = self.theme.dp(14) * icon_scale
            check_color = blend_hex(thumb_color, M3Colors.ON_PRIMARY_CONTAINER, icon_scale)
            if self._disabled:
                check_color = blend_hex(thumb_color, check_color, M3State.DISABLED_CONTENT)
            draw_vector_icon(self, "check", thumb_cx, cy, icon_sz, check_color, "sw_check")

    def _on_enter(self, _event: tk.Event) -> None:
        if not self._disabled:
            self._hovered = True
            self._draw()

    def _on_leave(self, _event: tk.Event) -> None:
        if not self._disabled:
            self._hovered = False
            self._pressed = False
            self._draw()

    def _on_press(self, _event: tk.Event) -> None:
        if not self._disabled:
            self._pressed = True
            self._draw()

    def _on_release(self, event: tk.Event) -> None:
        if self._disabled:
            return
        was_pressed = self._pressed
        self._pressed = False
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        self._hovered = inside
        if was_pressed and inside:
            self.set(not self._checked, animate=True)
            if self._command is not None:
                self._command(self._checked)
        else:
            self._draw()


class M3SegmentedNav(AACanvas):
    """Material 3 Expressive capsule segmented navigation / toggle bar with sliding pill indicator."""

    def __init__(
        self,
        master: tk.Misc,
        theme: M3Theme,
        items: Sequence[tuple[str, str]],
        *,
        selected: Optional[str] = None,
        on_select: Optional[Callable[[str], None]] = None,
        on_reselect: Optional[Callable[[str], None]] = None,
        height: float = 44,
        parent_bg: Optional[str] = None,
    ) -> None:
        outer_bg = parent_bg or resolve_parent_bg(master)
        self.theme = theme
        self._height_px = theme.dp(height)
        super().__init__(
            master,
            height=self._height_px,
            bg=outer_bg,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self._items: list[tuple[str, str]] = list(items)
        self._badges: dict[str, str] = {}
        self._selected_key: str = selected if selected is not None else (items[0][0] if items else "")
        self._on_select = on_select
        self._on_reselect = on_reselect

        self._hover_idx: int = -1
        self._pressed_idx: int = -1
        self._ind_pos: float = float(self._selected_index())
        self._animator = WidgetAnimator(self)

        self._track_item = self.create_polygon(0, 0, 10, 0, 10, 10, 0, 10)
        self._hover_item = self.create_polygon(0, 0, 0, 0, state="hidden")
        self._indicator_item = self.create_polygon(0, 0, 10, 0, 10, 10, 0, 10)
        self._label_items: list[int] = [
            self.create_text(0, 0, text=label, font=theme.label_large)
            for _k, label in self._items
        ]

        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def set_parent_bg(self, bg_hex: str) -> None:
        self.configure(bg=bg_hex)

    def get_selected(self) -> str:
        return self._selected_key

    def set_badge(self, key: str, badge_text: str) -> None:
        if self._badges.get(key, "") != badge_text:
            self._badges[key] = badge_text
            self._draw()

    def select(self, key: str, *, animate: bool = True, notify: bool = False) -> None:
        if key == self._selected_key and not self._animator.is_running:
            return
        idx = self._index_of(key)
        if idx < 0:
            return
        self._selected_key = key
        target_pos = float(idx)
        if not animate:
            self._animator.cancel()
            self._ind_pos = target_pos
            self._draw()
        else:
            start_pos = self._ind_pos

            def step(eased: float) -> None:
                self._ind_pos = start_pos + (target_pos - start_pos) * eased
                self._draw()

            self._animator.start(step, duration_ms=160, easing=ease_expressive_spatial)

        if notify and self._on_select is not None:
            self._on_select(key)

    def _index_of(self, key: str) -> int:
        for i, (k, _lbl) in enumerate(self._items):
            if k == key:
                return i
        return -1

    def _selected_index(self) -> int:
        idx = self._index_of(self._selected_key)
        return max(0, idx)

    def _hit_index(self, x: float) -> int:
        n = len(self._items)
        w = self.winfo_width()
        if n == 0 or w <= 1:
            return -1
        pad = self.theme.dp(4)
        seg_w = (w - 2 * pad) / n
        if seg_w <= 0:
            return -1
        idx = int((x - pad) / seg_w)
        return max(0, min(n - 1, idx))

    def _draw(self) -> None:
        w = self.winfo_width()
        h = self.winfo_height()
        n = len(self._items)
        if w <= 8 or h <= 8 or n == 0:
            return

        track_pts = rounded_rect_points(1, 1, w - 1, h - 1, h * 0.5)
        self.coords(self._track_item, *track_pts)
        self.itemconfigure(
            self._track_item,
            fill=M3Colors.SURFACE_CONTAINER,
            outline=M3Colors.OUTLINE_VARIANT,
            width=1,
        )

        inset = float(self.theme.dp(4))
        inner_h = h - 2 * inset
        seg_w = (w - 2 * inset) / n
        sel_idx = self._selected_index()

        # Hover pill on non-selected item
        if 0 <= self._hover_idx < n and self._hover_idx != sel_idx:
            hx1 = inset + self._hover_idx * seg_w + 1
            hx2 = hx1 + seg_w - 2
            hover_fill = blend_hex(M3Colors.SURFACE_CONTAINER, M3Colors.ON_SURFACE, M3State.HOVER)
            h_pts = rounded_rect_points(hx1, inset, hx2, h - inset, inner_h * 0.5)
            self.coords(self._hover_item, *h_pts)
            self.itemconfigure(self._hover_item, fill=hover_fill, outline="", state="normal")
        else:
            self.itemconfigure(self._hover_item, state="hidden")

        # Sliding active capsule indicator
        ix1 = inset + self._ind_pos * seg_w
        ix2 = ix1 + seg_w
        ind_r = float(self.theme.dp(11)) if self._pressed_idx == sel_idx else inner_h * 0.5
        ind_fill = (
            blend_hex(M3Colors.PRIMARY_CONTAINER, M3Colors.ON_PRIMARY_CONTAINER, M3State.PRESS)
            if self._pressed_idx == sel_idx
            else M3Colors.PRIMARY_CONTAINER
        )
        ind_pts = rounded_rect_points(ix1, inset, ix2, h - inset, ind_r)
        self.coords(self._indicator_item, *ind_pts)
        self.itemconfigure(
            self._indicator_item,
            fill=ind_fill,
            outline="#6D52B8",
            width=1,
        )

        cy = h * 0.5
        for i, (key, label) in enumerate(self._items):
            cx = inset + (i + 0.5) * seg_w
            badge = self._badges.get(key, "")
            full_text = f"{label} ({badge})" if badge else label
            is_sel = i == sel_idx
            fg = M3Colors.ON_PRIMARY_CONTAINER if is_sel else M3Colors.ON_SURFACE_VARIANT
            self.coords(self._label_items[i], cx, cy)
            self.itemconfigure(
                self._label_items[i],
                text=full_text,
                fill=fg,
                font=self.theme.label_large if is_sel else self.theme.body_medium,
            )

    def _on_motion(self, event: tk.Event) -> None:
        idx = self._hit_index(event.x)
        if idx != self._hover_idx:
            self._hover_idx = idx
            self._draw()

    def _on_leave(self, _event: tk.Event) -> None:
        if self._hover_idx != -1 or self._pressed_idx != -1:
            self._hover_idx = -1
            self._pressed_idx = -1
            self._draw()

    def _on_press(self, event: tk.Event) -> None:
        self._pressed_idx = self._hit_index(event.x)
        self._draw()

    def _on_release(self, event: tk.Event) -> None:
        pressed = self._pressed_idx
        self._pressed_idx = -1
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        idx = self._hit_index(event.x) if inside else -1
        self._hover_idx = idx
        if inside and idx == pressed and 0 <= idx < len(self._items):
            key = self._items[idx][0]
            if key == self._selected_key and self._on_reselect is not None:
                self._draw()
                self._on_reselect(key)
            else:
                self.select(key, animate=True, notify=True)
        else:
            self._draw()


class M3Chip(AACanvas):
    """Material 3 Expressive semantic status badge & interactive morphing FilterChip."""

    def __init__(
        self,
        master: tk.Misc,
        theme: M3Theme,
        text: str,
        *,
        tone: str = "neutral",
        icon: str = "",
        selectable: bool = False,
        selected: bool = False,
        on_click: Optional[Callable[[], None]] = None,
        parent_bg: Optional[str] = None,
    ) -> None:
        outer_bg = parent_bg or resolve_parent_bg(master)
        self.theme = theme
        self._height_px = theme.dp(30 if selectable else 24)
        super().__init__(
            master,
            height=self._height_px,
            bg=outer_bg,
            bd=0,
            highlightthickness=0,
            cursor="hand2" if (selectable or on_click is not None) else "",
        )
        self._text = text
        self._tone = tone
        self._icon = icon
        self._selectable = selectable
        self._selected = selected
        self._on_click = on_click
        self._parent_bg = outer_bg

        self._hovered = False
        self._pressed = False
        self._morph_p = 1.0 if (not selectable or selected) else 0.0
        self._animator = WidgetAnimator(self)

        self._bg_item = self.create_polygon(0, 0, 10, 0, 10, 10, 0, 10)
        self._text_item = self.create_text(0, 0, text=self._text)

        self._recompute_and_draw()

        if self._selectable or self._on_click is not None:
            self.bind("<Enter>", self._on_enter)
            self.bind("<Leave>", self._on_leave)
            self.bind("<ButtonPress-1>", self._on_press)
            self.bind("<ButtonRelease-1>", self._on_release)

    def set_parent_bg(self, bg_hex: str) -> None:
        self._parent_bg = bg_hex
        self.configure(bg=bg_hex)
        self._draw()

    def configure_chip(
        self,
        *,
        text: Optional[str] = None,
        tone: Optional[str] = None,
        icon: Optional[str] = None,
        selected: Optional[bool] = None,
        animate: bool = True,
    ) -> None:
        recomp = False
        if text is not None and text != self._text:
            self._text = text
            recomp = True
        if tone is not None and tone != self._tone:
            self._tone = tone
        if icon is not None and icon != self._icon:
            self._icon = icon
            recomp = True
        if selected is not None and selected != self._selected:
            self._selected = selected
            recomp = True
            target = 1.0 if self._selected else 0.0
            if animate and self._selectable:
                start_p = self._morph_p

                def step(eased: float) -> None:
                    self._morph_p = max(0.0, min(1.0, start_p + (target - start_p) * eased))
                    self._draw()

                self._animator.start(step, duration_ms=140, easing=ease_expressive_spatial)
            else:
                self._morph_p = target

        if recomp:
            self._recompute_and_draw()
        else:
            self._draw()

    def _palette(self) -> tuple[str, str, str]:
        if self._selectable:
            if self._selected:
                bg, fg, bd = M3Colors.SECONDARY_CONTAINER, M3Colors.ON_SECONDARY_CONTAINER, "#675F7A"
            else:
                bg, fg, bd = M3Colors.SURFACE_CONTAINER_LOW, M3Colors.ON_SURFACE_VARIANT, M3Colors.OUTLINE_VARIANT
        else:
            t = self._tone
            if t in ("emerald", "xinput", "ingame"):
                bg, fg, bd = M3Colors.EMERALD_CONTAINER, M3Colors.ON_EMERALD_CONTAINER, M3Colors.EMERALD_OUTLINE
            elif t in ("amber", "siapi", "warning"):
                bg, fg, bd = M3Colors.AMBER_CONTAINER, M3Colors.ON_AMBER_CONTAINER, M3Colors.AMBER_OUTLINE
            elif t in ("cyan", "protected"):
                bg, fg, bd = M3Colors.CYAN_CONTAINER, M3Colors.ON_CYAN_CONTAINER, M3Colors.CYAN_OUTLINE
            elif t == "primary":
                bg, fg, bd = M3Colors.PRIMARY_CONTAINER, M3Colors.ON_PRIMARY_CONTAINER, "#6D52B8"
            elif t in ("tonal", "installed"):
                bg, fg, bd = M3Colors.SECONDARY_CONTAINER, M3Colors.ON_SECONDARY_CONTAINER, ""
            else:
                bg, fg, bd = M3Colors.SURFACE_CONTAINER_HIGH, M3Colors.ON_SURFACE_VARIANT, M3Colors.OUTLINE_VARIANT

        if self._selectable or self._on_click is not None:
            if self._pressed:
                bg = blend_hex(bg, fg, M3State.PRESS)
            elif self._hovered:
                bg = blend_hex(bg, fg, M3State.HOVER)
        return bg, fg, bd

    def _active_icon(self) -> str:
        if self._selectable and self._selected:
            return "check"
        return self._icon

    def _recompute_and_draw(self) -> None:
        font_spec = self.theme.label_medium if self._selectable else self.theme.label_small_bold
        fnt = self.theme.get_font(font_spec, self)
        tw = fnt.measure(self._text)
        ico = self._active_icon()
        icon_sz = self.theme.dp(14 if self._selectable else 12)
        gap = self.theme.dp(5) if ico else 0
        hpad = self.theme.dp(12 if self._selectable else 9)
        req_w = tw + (icon_sz if ico else 0) + gap + 2 * hpad
        self.configure(width=max(self._height_px, req_w), height=self._height_px)
        self._draw()

    def _draw(self) -> None:
        w = int(self.cget("width"))
        h = self._height_px
        bg, fg, bd = self._palette()

        if self._selectable:
            rest_r = float(self.theme.dp(M3Shape.CHIP_REST))
            pill_r = h * 0.5
            r = rest_r + (pill_r - rest_r) * self._morph_p
            if self._pressed:
                r = float(self.theme.dp(7))
        else:
            r = h * 0.5

        pts = rounded_rect_points(1.0, 1.0, w - 1.0, h - 1.0, r)
        self.coords(self._bg_item, *pts)
        self.itemconfigure(
            self._bg_item,
            fill=bg,
            outline=bd if bd else bg,
            width=1,
        )

        font_spec = self.theme.label_medium if self._selectable else self.theme.label_small_bold
        ico = self._active_icon()
        cy = h * 0.5
        if ico:
            fnt = self.theme.get_font(font_spec, self)
            tw = fnt.measure(self._text)
            icon_sz = self.theme.dp(14 if self._selectable else 12)
            gap = self.theme.dp(5)
            total = icon_sz + gap + tw
            sx = (w - total) * 0.5
            draw_vector_icon(self, ico, sx + icon_sz * 0.5, cy, icon_sz, fg, "chip_ico")
            self.coords(self._text_item, sx + icon_sz + gap + tw * 0.5, cy)
        else:
            self.delete("chip_ico")
            self.coords(self._text_item, w * 0.5, cy)

        self.itemconfigure(self._text_item, text=self._text, fill=fg, font=font_spec)

    def _on_enter(self, _event: tk.Event) -> None:
        self._hovered = True
        self._draw()

    def _on_leave(self, _event: tk.Event) -> None:
        self._hovered = False
        self._pressed = False
        self._draw()

    def _on_press(self, _event: tk.Event) -> None:
        self._pressed = True
        self._draw()

    def _on_release(self, event: tk.Event) -> None:
        was_pressed = self._pressed
        self._pressed = False
        inside = 0 <= event.x <= int(self.cget("width")) and 0 <= event.y <= self._height_px
        self._hovered = inside
        self._draw()
        if was_pressed and inside and self._on_click is not None:
            self._on_click()


class M3SearchBar(AACanvas):
    """Material 3 Expressive capsule SearchBar with vector magnifying glass, dark Entry, and clear button."""

    def __init__(
        self,
        master: tk.Misc,
        theme: M3Theme,
        *,
        placeholder: str = "搜索...",
        on_change: Optional[Callable[[str], None]] = None,
        parent_bg: Optional[str] = None,
    ) -> None:
        outer_bg = parent_bg or resolve_parent_bg(master)
        self.theme = theme
        self._height_px = theme.dp(44)
        super().__init__(
            master,
            height=self._height_px,
            bg=outer_bg,
            bd=0,
            highlightthickness=0,
        )
        self._placeholder = placeholder
        self._on_change = on_change
        self._focused = False
        self._showing_placeholder = True
        self._clear_hovered = False
        self._suppress_trace = False

        self._bg_item = self.create_polygon(0, 0, 10, 0, 10, 10, 0, 10)
        self._clear_bg_item = self.create_oval(0, 0, 0, 0, fill="", outline="", state="hidden")

        self._var = tk.StringVar()
        self.entry = tk.Entry(
            self,
            textvariable=self._var,
            bg=M3Colors.SURFACE_CONTAINER_HIGH,
            fg=M3Colors.ON_SURFACE_MUTED,
            insertbackground=M3Colors.PRIMARY,
            selectbackground=M3Colors.PRIMARY_CONTAINER,
            selectforeground=M3Colors.ON_PRIMARY_CONTAINER,
            bd=0,
            highlightthickness=0,
            relief="flat",
            font=theme.body_large,
        )
        self._entry_win = self.create_window(0, 0, window=self.entry, anchor="w")

        self._show_placeholder()
        self._var.trace_add("write", self._on_var_write)

        self.entry.bind("<FocusIn>", self._on_focus_in)
        self.entry.bind("<FocusOut>", self._on_focus_out)
        self.entry.bind("<Escape>", lambda _e: self.clear())

        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Button-1>", self._on_canvas_click)
        self.bind("<Motion>", self._on_canvas_motion)
        self.bind("<Leave>", self._on_canvas_leave)

    def get(self) -> str:
        if self._showing_placeholder:
            return ""
        return self._var.get().strip()

    def set_query(self, query: str, *, notify: bool = True) -> None:
        """Programmatically set or clear the search query string."""
        q = str(query or "")
        self._suppress_trace = True
        if q:
            self._showing_placeholder = False
            self._var.set(q)
            self.entry.configure(fg=M3Colors.ON_SURFACE)
        elif self._focused:
            self._showing_placeholder = False
            self._var.set("")
            self.entry.configure(fg=M3Colors.ON_SURFACE)
        else:
            self._showing_placeholder = True
            self._var.set(self._placeholder)
            self.entry.configure(fg=M3Colors.ON_SURFACE_MUTED)
        self._suppress_trace = False
        self._draw()
        if notify and self._on_change is not None:
            self._on_change(q.strip())

    def clear(self) -> None:
        was_empty = self.get() == ""
        self._suppress_trace = True
        if self._focused:
            self._showing_placeholder = False
            self._var.set("")
            self.entry.configure(fg=M3Colors.ON_SURFACE)
        else:
            self._show_placeholder()
        self._suppress_trace = False
        self._draw()
        if not was_empty and self._on_change is not None:
            self._on_change("")

    def _show_placeholder(self) -> None:
        self._suppress_trace = True
        self._showing_placeholder = True
        self._var.set(self._placeholder)
        self.entry.configure(fg=M3Colors.ON_SURFACE_MUTED)
        self._suppress_trace = False

    def _on_focus_in(self, _event: tk.Event) -> None:
        self._focused = True
        if self._showing_placeholder:
            self._suppress_trace = True
            self._showing_placeholder = False
            self._var.set("")
            self.entry.configure(fg=M3Colors.ON_SURFACE)
            self._suppress_trace = False
        self._draw()

    def _on_focus_out(self, _event: tk.Event) -> None:
        self._focused = False
        if not self._var.get():
            self._show_placeholder()
        self._draw()

    def _on_var_write(self, *_args: object) -> None:
        if self._suppress_trace:
            return
        if self._showing_placeholder:
            raw_val = self._var.get()
            if raw_val == self._placeholder:
                return
            # Handle programmatic entry.insert() / _var.set() while unfocused
            cleaned = raw_val.replace(self._placeholder, "")
            self._suppress_trace = True
            self._showing_placeholder = False
            self._var.set(cleaned)
            self.entry.configure(fg=M3Colors.ON_SURFACE)
            self._suppress_trace = False
        self._draw()
        if self._on_change is not None:
            self._on_change(self._var.get().strip())

    def _clear_btn_bounds(self) -> tuple[float, float, float]:
        w = self.winfo_width()
        cy = self._height_px * 0.5
        cx = w - self.theme.dp(22)
        r = float(self.theme.dp(13))
        return cx, cy, r

    def _in_clear_btn(self, x: float, y: float) -> bool:
        if self.get() == "":
            return False
        cx, cy, r = self._clear_btn_bounds()
        return (x - cx) ** 2 + (y - cy) ** 2 <= (r + 3) ** 2

    def _on_canvas_click(self, event: tk.Event) -> None:
        if self._in_clear_btn(event.x, event.y):
            self.clear()
            self.entry.focus_set()
        else:
            self.entry.focus_set()

    def _on_canvas_motion(self, event: tk.Event) -> None:
        hov = self._in_clear_btn(event.x, event.y)
        if hov != self._clear_hovered:
            self._clear_hovered = hov
            self.configure(cursor="hand2" if hov else "xterm")
            self._draw()

    def _on_canvas_leave(self, _event: tk.Event) -> None:
        if self._clear_hovered:
            self._clear_hovered = False
            self.configure(cursor="")
            self._draw()

    def _draw(self) -> None:
        w = self.winfo_width()
        h = self._height_px
        if w <= 20:
            return

        border = M3Colors.PRIMARY if self._focused else M3Colors.OUTLINE_VARIANT
        pts = rounded_rect_points(1.0, 1.0, w - 1.0, h - 1.0, h * 0.5)
        self.coords(self._bg_item, *pts)
        self.itemconfigure(
            self._bg_item,
            fill=M3Colors.SURFACE_CONTAINER_HIGH,
            outline=border,
            width=1,
        )

        cy = h * 0.5
        icon_cx = float(self.theme.dp(22))
        icon_color = M3Colors.PRIMARY if self._focused else M3Colors.ON_SURFACE_VARIANT
        draw_vector_icon(self, "search", icon_cx, cy, self.theme.dp(18), icon_color, "sb_search")

        has_text = (not self._showing_placeholder) and bool(self._var.get())
        left_x = self.theme.dp(42)
        right_pad = self.theme.dp(44 if has_text else 18)
        entry_w = max(40, w - left_x - right_pad)
        self.coords(self._entry_win, left_x, cy)
        self.itemconfigure(self._entry_win, width=entry_w)

        self.delete("sb_clear")
        if has_text:
            cx, ccy, cr = self._clear_btn_bounds()
            if self._clear_hovered:
                hov_bg = blend_hex(M3Colors.SURFACE_CONTAINER_HIGH, M3Colors.ON_SURFACE, M3State.PRESS)
                self.coords(self._clear_bg_item, cx - cr, ccy - cr, cx + cr, ccy + cr)
                self.itemconfigure(self._clear_bg_item, fill=hov_bg, state="normal")
            else:
                self.itemconfigure(self._clear_bg_item, state="hidden")
            draw_vector_icon(
                self,
                "close",
                cx,
                ccy,
                self.theme.dp(14),
                M3Colors.ON_SURFACE if self._clear_hovered else M3Colors.ON_SURFACE_VARIANT,
                "sb_clear",
            )
        else:
            self.itemconfigure(self._clear_bg_item, state="hidden")


class M3ScrollableFrame(tk.Frame):
    """Smooth mouse-wheel scrollable container with ultra-minimal custom capsule scrollbar."""

    _router_installed_roots: set[int] = set()

    def __init__(
        self,
        master: tk.Misc,
        theme: M3Theme,
        *,
        bg: str = M3Colors.SURFACE_CONTAINER_LOWEST,
        on_reach_bottom: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(master, bg=bg, bd=0, highlightthickness=0)
        self.theme = theme
        self._bg = bg
        self._on_reach_bottom = on_reach_bottom
        self._bar_visible = False
        self._bar_hovered = False
        self._dragging = False
        self._drag_start_y = 0.0
        self._drag_start_frac = 0.0
        self._lo = 0.0
        self._hi = 1.0
        self._scroll_anim = WidgetAnimator(self)

        self.viewport = tk.Canvas(
            self,
            bg=bg,
            bd=0,
            highlightthickness=0,
            yscrollincrement=theme.dp(12),
        )
        self.viewport.pack(side="left", fill="both", expand=True)

        self._bar_w = theme.dp(7)
        self.scrollbar_canvas = AACanvas(
            self,
            width=self._bar_w,
            bg=bg,
            bd=0,
            highlightthickness=0,
        )
        self._thumb_item = self.scrollbar_canvas.create_polygon(0, 0, 0, 0)

        self._pad_left = theme.dp(2)
        self._pad_right = theme.dp(4)
        self.content = tk.Frame(self.viewport, bg=bg, bd=0, highlightthickness=0)
        self._win_id = self.viewport.create_window(self._pad_left, 0, window=self.content, anchor="nw")

        self.viewport.configure(yscrollcommand=self._on_yscroll)
        self.viewport.bind("<Configure>", self._on_viewport_configure)
        self.content.bind("<Configure>", self._on_content_configure)

        self.scrollbar_canvas.bind("<Enter>", self._on_bar_enter)
        self.scrollbar_canvas.bind("<Leave>", self._on_bar_leave)
        self.scrollbar_canvas.bind("<ButtonPress-1>", self._on_bar_press)
        self.scrollbar_canvas.bind("<B1-Motion>", self._on_bar_drag)
        self.scrollbar_canvas.bind("<ButtonRelease-1>", self._on_bar_release)

        self._ensure_wheel_router()

    def scroll_to_top(self) -> None:
        self._scroll_anim.cancel()
        self.viewport.yview_moveto(0.0)

    def ensure_widget_visible(
        self,
        widget: tk.Misc,
        *,
        margin_dp: float = 10.0,
        animate: bool = True,
    ) -> None:
        """Gently scroll viewport if `widget`'s bottom (or top) overflows current visible bounds."""
        if not widget.winfo_exists():
            return
        self._update_scrollregion()
        vp_h = self.viewport.winfo_height()
        total_h = max(self.content.winfo_reqheight(), vp_h)
        if vp_h <= 20 or total_h <= vp_h:
            return

        lo_frac, _hi_frac = self.viewport.yview()
        vis_top = lo_frac * float(total_h)
        vis_bot = vis_top + float(vp_h)

        margin_px = float(self.theme.dp(margin_dp))
        w_top = float(widget.winfo_y())
        w_h = float(max(widget.winfo_height(), widget.winfo_reqheight()))
        w_bot = w_top + w_h + margin_px

        if w_bot > vis_bot:
            target_top = min(max(0.0, w_top - margin_px), w_bot - float(vp_h))
        elif w_top - margin_px < vis_top:
            target_top = max(0.0, w_top - margin_px)
        else:
            return

        max_top = max(1.0, float(total_h - vp_h))
        target_top = max(0.0, min(max_top, target_top))
        if abs(target_top - vis_top) < 1.5:
            return

        target_frac = max(0.0, min(1.0, target_top / float(total_h)))
        if not animate:
            self._scroll_anim.cancel()
            self.viewport.yview_moveto(target_frac)
            return

        start_frac = lo_frac

        def step(eased: float) -> None:
            self.viewport.yview_moveto(start_frac + (target_frac - start_frac) * eased)

        self._scroll_anim.start(step, duration_ms=120, easing=ease_expressive_effects)

    def _ensure_wheel_router(self) -> None:
        top = self.winfo_toplevel()
        top_id = int(top.winfo_id())
        if top_id in M3ScrollableFrame._router_installed_roots:
            return
        M3ScrollableFrame._router_installed_roots.add(top_id)

        def _route_wheel(event: tk.Event) -> None:
            try:
                target = top.winfo_containing(event.x_root, event.y_root)
            except Exception:
                target = None
            cur = target
            while cur is not None:
                if isinstance(cur, M3ScrollableFrame) and cur.winfo_ismapped():
                    cur._handle_mousewheel(event)
                    break
                parent_name = cur.winfo_parent()
                if not parent_name:
                    break
                try:
                    cur = cur.nametowidget(parent_name)
                except Exception:
                    break

        top.bind_all("<MouseWheel>", _route_wheel, add="+")

    def _handle_mousewheel(self, event: tk.Event) -> None:
        if not self._bar_visible:
            return
        self._scroll_anim.cancel()
        # Smooth multi-notch wheel step (3 increments of 12dp = 36dp per standard 120 delta)
        steps = int(round(-(event.delta / 120.0) * 3))
        if steps == 0:
            steps = -1 if event.delta > 0 else 1
        self.viewport.yview_scroll(steps, "units")

    def _on_viewport_configure(self, event: tk.Event) -> None:
        inner_w = max(20, event.width - self._pad_left - self._pad_right)
        self.viewport.itemconfigure(self._win_id, width=inner_w)
        self._update_scrollregion()

    def _on_content_configure(self, _event: tk.Event) -> None:
        self._update_scrollregion()

    def _update_scrollregion(self) -> None:
        req_h = self.content.winfo_reqheight()
        vp_w = max(20, self.viewport.winfo_width())
        vp_h = max(20, self.viewport.winfo_height())
        self.viewport.configure(scrollregion=(0, 0, vp_w, max(req_h, vp_h)))

        needs_bar = req_h > vp_h + 3
        if needs_bar and not self._bar_visible:
            self._bar_visible = True
            self.scrollbar_canvas.pack(side="right", fill="y", padx=(self.theme.dp(4), 0))
        elif not needs_bar and self._bar_visible:
            self._bar_visible = False
            self.scrollbar_canvas.pack_forget()
            self.viewport.yview_moveto(0.0)

        self._draw_thumb()

    def _on_yscroll(self, lo_str: str, hi_str: str) -> None:
        self._lo = float(lo_str)
        self._hi = float(hi_str)
        self._draw_thumb()
        if self._bar_visible and self._hi >= 0.86 and self._on_reach_bottom is not None:
            self._on_reach_bottom()

    def _draw_thumb(self) -> None:
        if not self._bar_visible:
            return
        h = self.scrollbar_canvas.winfo_height()
        w = self._bar_w
        if h <= 10:
            return

        min_thumb = float(self.theme.dp(28))
        y1 = self._lo * h
        y2 = self._hi * h
        if y2 - y1 < min_thumb:
            span = max(1e-6, 1.0 - (self._hi - self._lo))
            ratio = self._lo / span if span > 0 else 0.0
            y1 = ratio * (h - min_thumb)
            y2 = y1 + min_thumb

        pad_x = 1.0
        pts = rounded_rect_points(pad_x, max(2.0, y1), w - pad_x, min(h - 2.0, y2), (w - 2 * pad_x) * 0.5)
        color = (
            M3Colors.PRIMARY
            if self._dragging
            else (M3Colors.OUTLINE if self._bar_hovered else M3Colors.OUTLINE_VARIANT)
        )
        self.scrollbar_canvas.coords(self._thumb_item, *pts)
        self.scrollbar_canvas.itemconfigure(self._thumb_item, fill=color, outline="")

    def _on_bar_enter(self, _event: tk.Event) -> None:
        self._bar_hovered = True
        self._draw_thumb()

    def _on_bar_leave(self, _event: tk.Event) -> None:
        self._bar_hovered = False
        if not self._dragging:
            self._draw_thumb()

    def _on_bar_press(self, event: tk.Event) -> None:
        self._scroll_anim.cancel()
        h = max(1, self.scrollbar_canvas.winfo_height())
        y1 = self._lo * h
        y2 = self._hi * h
        if y1 <= event.y <= y2:
            self._dragging = True
            self._drag_start_y = float(event.y)
            self._drag_start_frac = self._lo
        else:
            # Click on track jumps centered to click point
            span = self._hi - self._lo
            target = max(0.0, min(1.0 - span, (event.y / h) - span * 0.5))
            self.viewport.yview_moveto(target)
            self._dragging = True
            self._drag_start_y = float(event.y)
            self._drag_start_frac = target
        self._draw_thumb()

    def _on_bar_drag(self, event: tk.Event) -> None:
        if not self._dragging:
            return
        h = max(1, self.scrollbar_canvas.winfo_height())
        delta_frac = (event.y - self._drag_start_y) / h
        target = max(0.0, min(1.0, self._drag_start_frac + delta_frac))
        self.viewport.yview_moveto(target)

    def _on_bar_release(self, _event: tk.Event) -> None:
        self._dragging = False
        self._draw_thumb()


class M3Snackbar(AACanvas):
    """Floating bottom Material 3 Expressive capsule Snackbar (auto-dismiss in 2.5s, pauses on hover)."""

    def __init__(self, master: tk.Misc, theme: M3Theme) -> None:
        self.theme = theme
        self._height_px = theme.dp(42)
        super().__init__(
            master,
            height=self._height_px,
            bg=resolve_parent_bg(master),
            bd=0,
            highlightthickness=0,
        )
        self._animator = WidgetAnimator(self)
        self._hide_after_id: Optional[str] = None
        self._remaining_ms: int = 2500
        self._hovered = False
        self._visible = False
        self._level = "info"
        self._message = ""

        self._bg_item = self.create_polygon(0, 0, 10, 0, 10, 10, 0, 10)
        self._text_item = self.create_text(0, 0, text="", font=theme.body_medium)

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", lambda _e: self.dismiss())

    def show(self, message: str, *, level: str = "info", duration_ms: int = 2500) -> None:
        """Display floating capsule snackbar with smooth bottom slide-in."""
        self._cancel_hide_timer()
        self._message = message
        self._level = level
        self._remaining_ms = duration_ms

        bg, fg, bd, ico = self._resolve_style(level)
        fnt = self.theme.get_font(self.theme.label_large, self)
        max_w = max(240, self.master.winfo_width() - self.theme.dp(48))
        display_msg = self._truncate_to_width(message, fnt, max_w - self.theme.dp(64))

        tw = fnt.measure(display_msg)
        icon_sz = self.theme.dp(16)
        gap = self.theme.dp(8)
        hpad = self.theme.dp(18)
        w = min(max_w, max(self.theme.dp(180), tw + icon_sz + gap + 2 * hpad))
        h = self._height_px
        self.configure(width=w, height=h)

        pts = rounded_rect_points(1.0, 1.0, w - 1.0, h - 1.0, h * 0.5)
        self.coords(self._bg_item, *pts)
        self.itemconfigure(self._bg_item, fill=bg, outline=bd, width=1)

        total_content = icon_sz + gap + tw
        sx = (w - total_content) * 0.5
        cy = h * 0.5
        draw_vector_icon(self, ico, sx + icon_sz * 0.5, cy, icon_sz, fg, "snack_ico")
        self.coords(self._text_item, sx + icon_sz + gap + tw * 0.5, cy)
        self.itemconfigure(self._text_item, text=display_msg, fill=fg, font=self.theme.label_large)

        target_y = -self.theme.dp(16)
        start_y = self.theme.dp(32) if not self._visible else -self.theme.dp(10)
        self._visible = True
        tk.Misc.tkraise(self)

        def step(eased: float) -> None:
            cur_y = int(round(start_y + (target_y - start_y) * eased))
            self.place(relx=0.5, rely=1.0, y=cur_y, anchor="s")

        self._animator.start(
            step,
            duration_ms=150,
            easing=ease_expressive_spatial,
            on_done=self._schedule_hide,
        )

    def dismiss(self) -> None:
        self._cancel_hide_timer()
        if not self._visible:
            return
        start_y = -self.theme.dp(16)
        end_y = self.theme.dp(36)

        def step(eased: float) -> None:
            cur_y = int(round(start_y + (end_y - start_y) * eased))
            self.place(relx=0.5, rely=1.0, y=cur_y, anchor="s")

        def done() -> None:
            self._visible = False
            self.place_forget()

        self._animator.start(step, duration_ms=130, easing=ease_expressive_effects, on_done=done)

    @staticmethod
    def _truncate_to_width(text: str, fnt: tkfont.Font, limit_px: int) -> str:
        clean = text.replace("\n", " · ").strip()
        if fnt.measure(clean) <= limit_px:
            return clean
        ell = "..."
        lo, hi = 0, len(clean)
        best = ell
        while lo <= hi:
            mid = (lo + hi) // 2
            cand = clean[:mid] + ell
            if fnt.measure(cand) <= limit_px:
                best = cand
                lo = mid + 1
            else:
                hi = mid - 1
        return best

    @staticmethod
    def _resolve_style(level: str) -> tuple[str, str, str, str]:
        if level in ("success", "emerald"):
            return (
                "#133F2E",
                M3Colors.ON_EMERALD_CONTAINER,
                M3Colors.EMERALD_OUTLINE,
                "check",
            )
        if level in ("warning", "amber"):
            return (
                "#4B3105",
                M3Colors.ON_AMBER_CONTAINER,
                M3Colors.AMBER_OUTLINE,
                "warn",
            )
        if level == "error":
            return (
                M3Colors.ERROR_CONTAINER,
                M3Colors.ON_ERROR_CONTAINER,
                "#C64940",
                "warn",
            )
        return (
            "#31294B",
            M3Colors.ON_PRIMARY_CONTAINER,
            "#6D52B8",
            "bolt",
        )

    def _schedule_hide(self) -> None:
        self._cancel_hide_timer()
        if not self._hovered and self._visible:
            try:
                self._hide_after_id = self.after(self._remaining_ms, self.dismiss)
            except Exception:
                self._hide_after_id = None

    def _cancel_hide_timer(self) -> None:
        if self._hide_after_id is not None:
            try:
                self.after_cancel(self._hide_after_id)
            except Exception:
                pass
            self._hide_after_id = None

    def _on_enter(self, _event: tk.Event) -> None:
        self._hovered = True
        self._cancel_hide_timer()

    def _on_leave(self, _event: tk.Event) -> None:
        self._hovered = False
        if self._visible:
            self._remaining_ms = 1400
            self._schedule_hide()


class M3ControllerBatteryPill(AACanvas):
    """Material 3 Expressive top-right hardware status & real-time battery capsule pill.

    Pure Canvas vector rendering:
    - Left connection indicator icon (2.4G wireless waves / wired dot / bluetooth / sleeping arc / offline ring)
    - Short connection state label ("2.4G 无线" / "USB 有线" / "底座充电" / "休眠待机" / "手柄未连接")
    - Proportional rounded battery vector icon (body + positive terminal nub + 0..100% dynamic fill bar)
    - Charging lightning vector glyph + battery percentage label
    - M3 Expressive +8% hover / +12% press state layer & press corner morphing (pill -> 9dp)
    """

    def __init__(
        self,
        master: tk.Misc,
        theme: M3Theme,
        *,
        on_click: Optional[Callable[[], None]] = None,
        parent_bg: Optional[str] = None,
    ) -> None:
        outer_bg = parent_bg or resolve_parent_bg(master)
        self.theme = theme
        self._height_px = theme.dp(32)
        super().__init__(
            master,
            height=self._height_px,
            bg=outer_bg,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self._on_click = on_click
        self._parent_bg = outer_bg

        # Telemetry state fields
        self._conn_state: str = "offline"
        self._is_connected: bool = False
        self._status_text: str = "手柄未连接"
        self._battery_pct: Optional[int] = None
        self._voltage_mv: Optional[int] = None
        self._is_charging: bool = False
        self._is_cached: bool = False

        # Interaction & animation state
        self._hovered = False
        self._pressed = False
        self._morph_p = 0.0
        self._shape_anim = WidgetAnimator(self)
        self._color_anim = WidgetAnimator(self)

        base_bg, _fg, _bd, _acc, _bfill = self._resolve_palette()
        self._display_fill = base_bg

        self._bg_item = self.create_polygon(0, 0, 10, 0, 10, 10, 0, 10)
        self._status_text_item = self.create_text(0, 0, text=self._status_text, font=theme.label_medium)
        self._pct_text_item = self.create_text(0, 0, text="", font=theme.label_medium)

        self._recompute_and_draw()

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def set_parent_bg(self, bg_hex: str) -> None:
        self._parent_bg = bg_hex
        self.configure(bg=bg_hex)
        self._draw()

    def update_telemetry(self, status: Any) -> None:
        """Update pill visuals from an `EffectiveStatus` instance (100% backward-compatible)."""
        if status is None:
            conn_state = "offline"
            is_conn = False
            st_text = "手柄未连接"
            pct: Optional[int] = None
            mv: Optional[int] = None
            charging = False
            cached = False
        else:
            conn_state = str(getattr(status, "controller_conn_state", "offline") or "offline").lower()
            is_conn = bool(getattr(status, "controller_is_connected", False)) or (
                conn_state in ("wired", "docked", "wireless", "bluetooth")
            )
            raw_text = str(getattr(status, "controller_status_text", "") or "").strip()
            if raw_text:
                st_text = raw_text
            else:
                default_labels = {
                    "wireless": "2.4G 无线",
                    "wired": "USB 有线",
                    "docked": "底座充电",
                    "bluetooth": "蓝牙已连",
                    "sleeping": "休眠待机",
                    "offline": "手柄未连接",
                }
                st_text = default_labels.get(conn_state, "手柄未连接")

            raw_pct = getattr(status, "battery_percent", None)
            pct = max(0, min(100, int(raw_pct))) if isinstance(raw_pct, (int, float)) else None
            raw_mv = getattr(status, "battery_voltage_mv", None)
            mv = int(raw_mv) if isinstance(raw_mv, (int, float)) else None
            charging = bool(getattr(status, "battery_is_charging", False))
            cached = bool(getattr(status, "battery_is_cached", False))

        changed = (
            conn_state != self._conn_state
            or is_conn != self._is_connected
            or st_text != self._status_text
            or pct != self._battery_pct
            or mv != self._voltage_mv
            or charging != self._is_charging
            or cached != self._is_cached
        )
        if not changed:
            return

        self._conn_state = conn_state
        self._is_connected = is_conn
        self._status_text = st_text
        self._battery_pct = pct
        self._voltage_mv = mv
        self._is_charging = charging
        self._is_cached = cached

        self._recompute_and_draw()

    def _has_battery_section(self) -> bool:
        if self._is_connected and (self._battery_pct is not None or self._is_charging):
            return True
        if self._conn_state == "sleeping" and self._is_cached and self._battery_pct is not None:
            return True
        return False

    def _battery_label_text(self) -> str:
        if not self._has_battery_section():
            return ""
        if self._conn_state == "sleeping" and self._is_cached and self._battery_pct is not None:
            return f"(上次 {self._battery_pct}%)"
        if self._battery_pct is not None:
            return f"{self._battery_pct}%"
        if self._is_charging:
            return "充电中"
        return ""

    def _resolve_palette(self) -> tuple[str, str, str, str, str]:
        """Return (container_bg, text_fg, border_hex, icon_accent_hex, battery_fill_hex)."""
        if self._is_connected:
            low_bat = (
                not self._is_charging
                and self._battery_pct is not None
                and self._battery_pct <= 20
            )
            if low_bat:
                if self._battery_pct is not None and self._battery_pct <= 10:
                    # Critical <=10% coral-red alert
                    base_bg = "#5E1916"
                    fg = M3Colors.ON_ERROR_CONTAINER
                    bd = "#B83B33"
                    acc = "#FF897D"
                    bfill = "#FF897D"
                else:
                    # Low <=20% amber warning
                    base_bg = M3Colors.AMBER_CONTAINER
                    fg = M3Colors.ON_AMBER_CONTAINER
                    bd = M3Colors.AMBER_OUTLINE
                    acc = M3Colors.AMBER
                    bfill = M3Colors.AMBER
            else:
                # Healthy or charging -> vibrant M3 Emerald tonal
                base_bg = M3Colors.EMERALD_CONTAINER
                fg = M3Colors.ON_EMERALD_CONTAINER
                bd = M3Colors.EMERALD_OUTLINE
                acc = M3Colors.EMERALD
                bfill = M3Colors.EMERALD
        elif self._conn_state == "sleeping":
            # Receiver online, controller sleeping -> soft slate-violet secondary tonal
            base_bg = "#2A2538"
            fg = M3Colors.ON_SECONDARY_CONTAINER
            bd = "#5A5175"
            acc = M3Colors.SECONDARY
            bfill = "#9E94BC"
        else:
            # Offline -> subtle low-emphasis outlined pill
            base_bg = M3Colors.SURFACE_CONTAINER_LOW
            fg = M3Colors.ON_SURFACE_MUTED
            bd = M3Colors.OUTLINE_VARIANT
            acc = M3Colors.OUTLINE
            bfill = M3Colors.OUTLINE_VARIANT

        if self._pressed:
            bg = blend_hex(base_bg, fg, M3State.PRESS)
        elif self._hovered:
            bg = blend_hex(base_bg, fg, M3State.HOVER)
        else:
            bg = base_bg
        return bg, fg, bd, acc, bfill

    def _recompute_and_draw(self) -> None:
        fnt_main = self.theme.get_font(self.theme.label_medium, self)
        st_w = fnt_main.measure(self._status_text)

        hpad = self.theme.dp(12)
        conn_ico_w = self.theme.dp(14)
        gap_ico_text = self.theme.dp(6)

        total_w = hpad + conn_ico_w + gap_ico_text + st_w + hpad

        if self._has_battery_section():
            pct_str = self._battery_label_text()
            pct_font = (
                self.theme.label_small
                if (self._conn_state == "sleeping" and self._is_cached)
                else self.theme.label_medium
            )
            fnt_pct = self.theme.get_font(pct_font, self)
            pct_w = fnt_pct.measure(pct_str) if pct_str else 0

            sep_space = self.theme.dp(15)  # gap + 1px divider + gap
            bat_icon_w = self.theme.dp(25)  # 22dp body + 3dp positive terminal cap
            bolt_w = self.theme.dp(11) if (self._is_charging and self._is_connected) else 0
            gap_bat_pct = self.theme.dp(5) if pct_w > 0 else 0

            total_w += sep_space + bat_icon_w + bolt_w + gap_bat_pct + pct_w

        target_bg, _fg, _bd, _acc, _bfill = self._resolve_palette()
        self._display_fill = target_bg
        self.configure(width=max(self.theme.dp(96), total_w), height=self._height_px)
        self._draw()

    def _refresh_state_layer(self, animate: bool = True) -> None:
        target_bg, _fg, _bd, _acc, _bfill = self._resolve_palette()
        if not animate or self._display_fill == target_bg:
            self._display_fill = target_bg
            self._draw()
            return

        start_bg = self._display_fill

        def step(p: float) -> None:
            self._display_fill = blend_hex(start_bg, target_bg, p)
            self._draw()

        self._color_anim.start(step, duration_ms=115, easing=ease_expressive_effects)

    def _animate_morph(self, target: float, expressive_release: bool = False) -> None:
        start_m = self._morph_p
        if abs(start_m - target) < 0.01:
            self._morph_p = target
            self._draw()
            return

        def step(p: float) -> None:
            self._morph_p = max(0.0, min(1.12, start_m + (target - start_m) * p))
            self._draw()

        self._shape_anim.start(
            step,
            duration_ms=145 if expressive_release else 105,
            easing=ease_expressive_spatial if expressive_release else ease_expressive_effects,
        )

    def _draw_connection_glyph(self, cx: float, cy: float, color: str) -> None:
        self.delete("pill_conn_ico")
        s = float(self.theme.dp(13))
        lw = max(1.3, s * 0.12)

        if self._conn_state == "wireless" and self._is_connected:
            # Wireless dot + dual signal waves
            dr = max(1.8, s * 0.14)
            by = cy + s * 0.24
            self.create_oval(cx - dr, by - dr, cx + dr, by + dr, fill=color, outline="", tags=("pill_conn_ico",))
            r1 = s * 0.34
            r2 = s * 0.56
            self.create_arc(
                cx - r1,
                by - r1,
                cx + r1,
                by + r1,
                start=45,
                extent=90,
                style="arc",
                outline=color,
                width=lw,
                tags=("pill_conn_ico",),
            )
            self.create_arc(
                cx - r2,
                by - r2,
                cx + r2,
                by + r2,
                start=45,
                extent=90,
                style="arc",
                outline=color,
                width=lw,
                tags=("pill_conn_ico",),
            )
        elif self._conn_state == "bluetooth" and self._is_connected:
            # Bluetooth rune polyline
            r = s * 0.42
            self.create_line(
                cx - r * 0.55,
                cy - r * 0.48,
                cx + r * 0.52,
                cy + r * 0.48,
                cx,
                cy + r * 0.92,
                cx,
                cy - r * 0.92,
                cx + r * 0.52,
                cy - r * 0.48,
                cx - r * 0.55,
                cy + r * 0.48,
                fill=color,
                width=max(1.2, lw * 0.92),
                capstyle="round",
                joinstyle="round",
                tags=("pill_conn_ico",),
            )
        elif self._is_connected:
            # Wired / Docked active glowing double-dot
            r_outer = s * 0.36
            r_inner = s * 0.20
            halo = blend_hex(self._display_fill, color, 0.32)
            self.create_oval(
                cx - r_outer,
                cy - r_outer,
                cx + r_outer,
                cy + r_outer,
                fill=halo,
                outline="",
                tags=("pill_conn_ico",),
            )
            self.create_oval(
                cx - r_inner,
                cy - r_inner,
                cx + r_inner,
                cy + r_inner,
                fill=color,
                outline="",
                tags=("pill_conn_ico",),
            )
        elif self._conn_state == "sleeping":
            # Crescent standby arc
            ar = s * 0.34
            self.create_arc(
                cx - ar,
                cy - ar,
                cx + ar,
                cy + ar,
                start=45,
                extent=255,
                style="arc",
                outline=color,
                width=lw,
                tags=("pill_conn_ico",),
            )
        else:
            # Offline hollow ring
            ar = s * 0.30
            self.create_oval(
                cx - ar,
                cy - ar,
                cx + ar,
                cy + ar,
                fill="",
                outline=color,
                width=max(1.2, lw * 0.9),
                tags=("pill_conn_ico",),
            )

    def _draw_battery_vector(
        self,
        bx1: float,
        cy: float,
        outline_color: str,
        fill_color: str,
    ) -> float:
        """Draw rounded battery icon with terminal nub & dynamic 0..100% fill; return right X coordinate."""
        self.delete("pill_bat_vec")
        bw = float(self.theme.dp(21))
        bh = float(self.theme.dp(12))
        by1 = cy - bh * 0.5
        by2 = cy + bh * 0.5
        bx2 = bx1 + bw

        # Outer rounded battery shell
        shell_bg = blend_hex(self._display_fill, "#000000", 0.28)
        shell_outline = blend_hex(self._display_fill, outline_color, 0.82)
        shell_pts = rounded_rect_points(bx1, by1, bx2, by2, self.theme.dp(3))
        self.create_polygon(
            shell_pts,
            fill=shell_bg,
            outline=shell_outline,
            width=1,
            tags=("pill_bat_vec",),
        )

        # Positive terminal cap on right
        cap_w = float(self.theme.dp(2.4))
        cap_h = float(self.theme.dp(5.4))
        cap_pts = rounded_rect_points(
            bx2 + 0.8,
            cy - cap_h * 0.5,
            bx2 + 0.8 + cap_w,
            cy + cap_h * 0.5,
            self.theme.dp(1.2),
        )
        self.create_polygon(
            cap_pts,
            fill=shell_outline,
            outline=shell_outline,
            width=1,
            tags=("pill_bat_vec",),
        )

        # Proportional internal fill block
        pct = self._battery_pct
        if pct is None and self._is_charging:
            pct = 65
        if pct is not None and pct > 0:
            pad = float(max(2, self.theme.dp(2)))
            max_inner_w = max(2.0, bw - 2.0 * pad)
            cur_w = max(2.0, max_inner_w * (max(0, min(100, pct)) / 100.0))
            inner_pts = rounded_rect_points(
                bx1 + pad,
                by1 + pad,
                bx1 + pad + cur_w,
                by2 - pad,
                self.theme.dp(1.5),
            )
            self.create_polygon(
                inner_pts,
                fill=fill_color,
                outline="",
                tags=("pill_bat_vec",),
            )

        cur_x = bx2 + 0.8 + cap_w

        # Charging lightning bolt vector next to battery
        if self._is_charging and self._is_connected:
            bolt_cx = cur_x + self.theme.dp(6)
            bsz = float(self.theme.dp(12))
            r = bsz * 0.45
            bolt_pts = [
                bolt_cx + r * 0.14,
                cy - r * 0.95,
                bolt_cx - r * 0.65,
                cy + r * 0.08,
                bolt_cx - r * 0.04,
                cy + r * 0.08,
                bolt_cx - r * 0.18,
                cy + r * 0.95,
                bolt_cx + r * 0.66,
                cy - r * 0.10,
                bolt_cx + r * 0.05,
                cy - r * 0.10,
            ]
            self.create_polygon(
                bolt_pts,
                fill="#FDE68A",
                outline="#FBBF24",
                width=1,
                joinstyle="round",
                tags=("pill_bat_vec",),
            )
            cur_x += self.theme.dp(11)

        return cur_x

    def _draw(self) -> None:
        w = int(self.cget("width"))
        h = self._height_px
        if w <= 10 or h <= 8:
            return

        _bg, fg, bd, acc, bfill = self._resolve_palette()

        pill_r = h * 0.5
        press_r = float(self.theme.dp(9))
        cur_r = pill_r + (press_r - pill_r) * min(1.0, max(0.0, self._morph_p))

        pts = rounded_rect_points(1.5, 1.5, w - 1.5, h - 1.5, cur_r)
        self.coords(self._bg_item, *pts)
        self.itemconfigure(
            self._bg_item,
            fill=self._display_fill,
            outline=bd if bd else self._display_fill,
            width=1,
        )

        cy = h * 0.5
        hpad = float(self.theme.dp(12))
        conn_ico_w = float(self.theme.dp(14))
        gap_ico_text = float(self.theme.dp(6))

        # 1. Left connection icon
        self._draw_connection_glyph(hpad + conn_ico_w * 0.5, cy, acc)

        # 2. Connection status label
        fnt_main = self.theme.get_font(self.theme.label_medium, self)
        st_w = fnt_main.measure(self._status_text)
        st_x = hpad + conn_ico_w + gap_ico_text
        self.coords(self._status_text_item, st_x + st_w * 0.5, cy)
        self.itemconfigure(
            self._status_text_item,
            text=self._status_text,
            fill=fg,
            font=self.theme.label_medium,
        )

        # 3. Optional right battery vector + percentage
        self.delete("pill_sep")
        if self._has_battery_section():
            sep_x = st_x + st_w + self.theme.dp(7)
            sep_color = blend_hex(self._display_fill, fg, 0.25)
            self.create_line(
                sep_x,
                cy - self.theme.dp(6),
                sep_x,
                cy + self.theme.dp(6),
                fill=sep_color,
                width=1,
                tags=("pill_sep",),
            )

            bat_x = sep_x + self.theme.dp(8)
            after_bat_x = self._draw_battery_vector(bat_x, cy, fg, bfill)

            pct_str = self._battery_label_text()
            if pct_str:
                is_sleep_cached = self._conn_state == "sleeping" and self._is_cached
                pct_font = self.theme.label_small if is_sleep_cached else self.theme.label_medium
                pct_fg = blend_hex(self._display_fill, fg, 0.80) if is_sleep_cached else fg
                fnt_pct = self.theme.get_font(pct_font, self)
                pw = fnt_pct.measure(pct_str)
                px = after_bat_x + self.theme.dp(5) + pw * 0.5
                self.coords(self._pct_text_item, px, cy)
                self.itemconfigure(
                    self._pct_text_item,
                    text=pct_str,
                    fill=pct_fg,
                    font=pct_font,
                    state="normal",
                )
            else:
                self.itemconfigure(self._pct_text_item, text="", state="hidden")
        else:
            self.delete("pill_bat_vec")
            self.itemconfigure(self._pct_text_item, text="", state="hidden")

    def _on_enter(self, _event: tk.Event) -> None:
        self._hovered = True
        self._refresh_state_layer(animate=True)

    def _on_leave(self, _event: tk.Event) -> None:
        self._hovered = False
        if self._pressed:
            self._pressed = False
            self._animate_morph(0.0, expressive_release=True)
        self._refresh_state_layer(animate=True)

    def _on_press(self, _event: tk.Event) -> None:
        self._pressed = True
        self._refresh_state_layer(animate=False)
        self._animate_morph(1.0, expressive_release=False)

    def _on_release(self, event: tk.Event) -> None:
        was_pressed = self._pressed
        self._pressed = False
        inside = 0 <= event.x <= int(self.cget("width")) and 0 <= event.y <= self._height_px
        self._hovered = inside
        self._animate_morph(0.0, expressive_release=True)
        self._refresh_state_layer(animate=True)
        if was_pressed and inside and self._on_click is not None:
            self._on_click()


# ---------------------------------------------------------------------------
# High-FPS Single-Canvas Flat Card Widgets (1 HWND per card, ~120 FPS)
# ---------------------------------------------------------------------------


def _fit_text_px(text: str, fnt: tkfont.Font, max_px: float) -> str:
    if max_px <= 24 or not text:
        return ""
    if fnt.measure(text) <= max_px:
        return text
    ell = "…"
    lo, hi = 0, len(text)
    best = ell
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = text[:mid] + ell
        if fnt.measure(cand) <= max_px:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _flat_chip_palette(tone: str) -> tuple[str, str, str]:
    if tone in ("emerald", "xinput", "ingame"):
        return M3Colors.EMERALD_CONTAINER, M3Colors.ON_EMERALD_CONTAINER, M3Colors.EMERALD_OUTLINE
    if tone in ("amber", "siapi", "warning"):
        return M3Colors.AMBER_CONTAINER, M3Colors.ON_AMBER_CONTAINER, M3Colors.AMBER_OUTLINE
    if tone in ("cyan", "protected"):
        return M3Colors.CYAN_CONTAINER, M3Colors.ON_CYAN_CONTAINER, M3Colors.CYAN_OUTLINE
    if tone == "primary":
        return M3Colors.PRIMARY_CONTAINER, M3Colors.ON_PRIMARY_CONTAINER, "#6D52B8"
    if tone == "tertiary":
        return M3Colors.TERTIARY_CONTAINER, M3Colors.ON_TERTIARY_CONTAINER, "#875364"
    if tone in ("tonal", "installed"):
        return M3Colors.SECONDARY_CONTAINER, M3Colors.ON_SECONDARY_CONTAINER, ""
    return M3Colors.SURFACE_CONTAINER_HIGH, M3Colors.ON_SURFACE_VARIANT, M3Colors.OUTLINE_VARIANT


def _draw_flat_chip(
    canvas: tk.Canvas,
    theme: M3Theme,
    x: float,
    cy: float,
    text: str,
    *,
    tone: str = "neutral",
    icon: str = "",
    trailing_icon: str = "",
    hover_state: str = "",  # "" | "hover" | "press"
    tag: str = "flat_fg",
) -> tuple[float, tuple[float, float, float, float]]:
    """Draw a capsule chip directly onto `canvas` (zero child HWND) and return `(next_x, bbox)`."""
    bg, fg, bd = _flat_chip_palette(tone)
    if hover_state == "press":
        bg = blend_hex(bg, fg, M3State.PRESS)
    elif hover_state == "hover":
        bg = blend_hex(bg, fg, M3State.HOVER)

    fnt = theme.get_font(theme.label_small_bold, canvas)
    tw = fnt.measure(text)
    h = float(theme.dp(23))
    ico_sz = float(theme.dp(12))
    trail_sz = float(theme.dp(11))
    hpad = float(theme.dp(9))
    gap = float(theme.dp(4))

    lead_w = (ico_sz + gap) if icon else 0.0
    trail_w = (gap + trail_sz) if trailing_icon else 0.0
    w = hpad + lead_w + tw + trail_w + hpad

    y1 = cy - h * 0.5
    y2 = cy + h * 0.5
    x2 = x + w
    r = float(theme.dp(7)) if hover_state == "press" else h * 0.5

    pts = rounded_rect_points(x, y1, x2, y2, r)
    canvas.create_polygon(
        pts,
        fill=bg,
        outline=bd if bd else bg,
        width=1,
        tags=(tag,),
    )

    cur_x = x + hpad
    if icon:
        ico_tag = f"{tag}_li_{int(x)}_{int(cy)}"
        draw_vector_icon(canvas, icon, cur_x + ico_sz * 0.5, cy, ico_sz, fg, ico_tag)
        canvas.addtag_withtag(tag, ico_tag)
        cur_x += ico_sz + gap

    canvas.create_text(
        cur_x + tw * 0.5,
        cy,
        text=text,
        fill=fg,
        font=theme.label_small_bold,
        tags=(tag,),
    )
    cur_x += tw

    if trailing_icon:
        cur_x += gap
        tr_tag = f"{tag}_ti_{int(x)}_{int(cy)}"
        draw_vector_icon(canvas, trailing_icon, cur_x + trail_sz * 0.5, cy, trail_sz, fg, tr_tag)
        canvas.addtag_withtag(tag, tr_tag)

    return x2 + theme.dp(6), (x, y1, x2, y2)


class M3FlatProfileCard(AACanvas):
    """Single-Canvas flat profile card for `已有方案` tab (1 HWND per card, supports multi-scheme trigger)."""

    def __init__(
        self,
        master: tk.Misc,
        theme: M3Theme,
        prof: Any,
        *,
        locked: bool = False,
        using_proxy: bool = False,
        on_activate: Callable[[str], None],
        on_hand_back: Callable[[], None],
        on_open_schemes: Optional[Callable[[str, str], None]] = None,
        parent_bg: str = M3Colors.SURFACE_CONTAINER_LOWEST,
    ) -> None:
        self.theme = theme
        self.prof = prof
        self._locked = locked
        self._using_proxy = using_proxy
        self._on_activate = on_activate
        self._on_hand_back = on_hand_back
        self._on_open_schemes = on_open_schemes

        self._btn_hover = False
        self._btn_press = False
        self._scheme_hover = False
        self._scheme_press = False
        self._btn_rect: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self._scheme_rect: Optional[tuple[float, float, float, float]] = None

        init_h = self._compute_height()
        super().__init__(
            master,
            height=init_h,
            bg=parent_bg,
            bd=0,
            highlightthickness=0,
        )
        self._bg_item = self.create_polygon(0, 0, 10, 0, 10, 10, 0, 10)
        self._last_cfg_size: tuple[int, int] = (0, 0)

        self.bind("<Configure>", self._on_configure)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def _compute_height(self) -> int:
        is_siapi = bool(getattr(self.prof, "is_siapi", False))
        show_warn = is_siapi and not (self._locked and self._using_proxy)
        return self.theme.dp(124 if show_warn else 102)

    def update_state(self, prof: Any, *, locked: bool, using_proxy: bool = False) -> None:
        self.prof = prof
        self._locked = locked
        self._using_proxy = using_proxy
        req_h = self._compute_height()
        if int(self.cget("height")) != req_h:
            self.configure(height=req_h)
        self._draw()

    def _on_configure(self, event: tk.Event) -> None:
        sz = (event.width, event.height)
        if sz != self._last_cfg_size:
            self._last_cfg_size = sz
            self._draw()

    @staticmethod
    def _hit(rect: Optional[tuple[float, float, float, float]], x: float, y: float) -> bool:
        if rect is None:
            return False
        return rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]

    def _draw(self) -> None:
        w = self.winfo_width()
        h = int(self.cget("height"))
        if w <= 30:
            return

        app_id = str(getattr(self.prof, "app_id", ""))
        game_name = str(getattr(self.prof, "game_name", "") or app_id)
        vdf_title = str(getattr(self.prof, "vdf_title", "") or "未命名手柄配置")
        sel_scheme_title = str(getattr(self.prof, "selected_scheme_title", "") or "")
        scheme_cnt = int(getattr(self.prof, "scheme_count", 1) or 1)
        is_siapi = bool(getattr(self.prof, "is_siapi", False))
        is_protected = bool(getattr(self.prof, "is_protected", False))
        is_desktop = bool(getattr(self.prof, "is_desktop", False))
        is_shortcut = bool(getattr(self.prof, "is_shortcut", False))

        card_bg = "#162620" if self._locked else M3Colors.SURFACE_CONTAINER_LOW
        card_bd = M3Colors.EMERALD_OUTLINE if self._locked else M3Colors.OUTLINE_VARIANT

        pts = rounded_rect_points(1.0, 1.0, w - 2.0, h - 2.0, self.theme.dp(M3Shape.CARD))
        self.coords(self._bg_item, *pts)
        self.itemconfigure(self._bg_item, fill=card_bg, outline=card_bd, width=1)

        self.delete("flat_fg")

        # Right Action Capsule Button geometry
        btn_text = "已锁定 · 点击交还" if self._locked else "强制锁定此方案"
        btn_ico = "check" if self._locked else "lock"
        fnt_btn = self.theme.get_font(self.theme.label_medium, self)
        btn_tw = fnt_btn.measure(btn_text)
        btn_ico_sz = float(self.theme.dp(14))
        btn_gap = float(self.theme.dp(6))
        btn_hpad = float(self.theme.dp(14))
        btn_w = btn_tw + btn_ico_sz + btn_gap + 2 * btn_hpad
        btn_h = float(self.theme.dp(34))
        btn_x2 = w - float(self.theme.dp(15))
        btn_x1 = btn_x2 - btn_w
        btn_cy = h * 0.5
        btn_y1 = btn_cy - btn_h * 0.5
        btn_y2 = btn_cy + btn_h * 0.5
        self._btn_rect = (btn_x1, btn_y1, btn_x2, btn_y2)

        if self._locked:
            bbg, bfg, bbd = M3Colors.EMERALD_CONTAINER, M3Colors.ON_EMERALD_CONTAINER, M3Colors.EMERALD_OUTLINE
        elif not is_siapi or scheme_cnt > 1:
            bbg, bfg, bbd = M3Colors.PRIMARY, M3Colors.ON_PRIMARY, ""
        else:
            bbg, bfg, bbd = M3Colors.SECONDARY_CONTAINER, M3Colors.ON_SECONDARY_CONTAINER, ""

        if self._btn_press:
            bbg = blend_hex(bbg, bfg, M3State.PRESS)
            btn_r = float(self.theme.dp(10))
        elif self._btn_hover:
            bbg = blend_hex(bbg, bfg, M3State.HOVER)
            btn_r = btn_h * 0.5
        else:
            btn_r = btn_h * 0.5

        self.create_polygon(
            rounded_rect_points(btn_x1, btn_y1, btn_x2, btn_y2, btn_r),
            fill=bbg,
            outline=bbd if bbd else bbg,
            width=1,
            tags=("flat_fg",),
        )
        bsx = btn_x1 + (btn_w - (btn_ico_sz + btn_gap + btn_tw)) * 0.5
        draw_vector_icon(self, btn_ico, bsx + btn_ico_sz * 0.5, btn_cy, btn_ico_sz, bfg, "pcard_btn_ico")
        self.addtag_withtag("flat_fg", "pcard_btn_ico")
        self.create_text(
            bsx + btn_ico_sz + btn_gap + btn_tw * 0.5,
            btn_cy,
            text=btn_text,
            fill=bfg,
            font=self.theme.label_medium,
            tags=("flat_fg",),
        )

        # Left column layout (clipped safely before right button)
        lx = float(self.theme.dp(16))
        avail_w = max(120.0, btn_x1 - lx - self.theme.dp(14))

        # Row 1: Game Name + #AppID
        y_row1 = float(self.theme.dp(23))
        fnt_title = self.theme.get_font(self.theme.title_medium, self)
        fnt_id = self.theme.get_font(self.theme.mono_small, self)
        id_str = f"#{app_id}" if not is_shortcut else f"非Steam快捷 · {app_id}"
        id_w = fnt_id.measure(id_str)
        disp_gname = _fit_text_px(game_name, fnt_title, avail_w - id_w - self.theme.dp(10))
        gw = fnt_title.measure(disp_gname)
        g_item = self.create_text(
            lx,
            y_row1,
            text=disp_gname,
            fill=M3Colors.ON_SURFACE,
            font=self.theme.title_medium,
            anchor="w",
            tags=("flat_fg",),
        )
        g_bbox = self.bbox(g_item)
        id_x = (float(g_bbox[2]) if g_bbox else (lx + gw)) + self.theme.dp(8)
        self.create_text(
            id_x,
            y_row1 + 1,
            text=id_str,
            fill=M3Colors.ON_SURFACE_MUTED,
            font=self.theme.mono_small,
            anchor="w",
            tags=("flat_fg",),
        )

        # Row 2: Active/Selected VDF Title
        y_row2 = float(self.theme.dp(47))
        shown_title = sel_scheme_title if (scheme_cnt > 1 and sel_scheme_title) else vdf_title
        fnt_sub = self.theme.get_font(self.theme.body_medium, self)
        disp_sub = _fit_text_px(f"方案名称：{shown_title}", fnt_sub, avail_w)
        self.create_text(
            lx,
            y_row2,
            text=disp_sub,
            fill=M3Colors.ON_SURFACE_VARIANT,
            font=self.theme.body_medium,
            anchor="w",
            tags=("flat_fg",),
        )

        # Row 3: Semantic Chips + Multi-Scheme Trigger Chip
        y_row3 = float(self.theme.dp(75))
        cx = lx
        if self._locked and self._using_proxy:
            cx, _ = _draw_flat_chip(
                self,
                self.theme,
                cx,
                y_row3,
                "纯 XInput 代理已接管",
                tone="emerald",
                icon="bolt",
                tag="flat_fg",
            )
        elif not is_siapi:
            cx, _ = _draw_flat_chip(
                self,
                self.theme,
                cx,
                y_row3,
                "通用 XInput / 键鼠",
                tone="emerald",
                icon="dot",
                tag="flat_fg",
            )
        else:
            cx, _ = _draw_flat_chip(
                self,
                self.theme,
                cx,
                y_row3,
                "SIAPI 专属动作",
                tone="amber",
                icon="warn",
                tag="flat_fg",
            )

        if is_protected:
            cx, _ = _draw_flat_chip(
                self,
                self.theme,
                cx,
                y_row3,
                "🔒 原文件受保护",
                tone="cyan",
                tag="flat_fg",
            )
        elif is_desktop:
            cx, _ = _draw_flat_chip(
                self,
                self.theme,
                cx,
                y_row3,
                "桌面配置",
                tone="neutral",
                tag="flat_fg",
            )

        self._scheme_rect = None
        if scheme_cnt > 1 and self._on_open_schemes is not None:
            hov_st = "press" if self._scheme_press else ("hover" if self._scheme_hover else "")
            cx, srect = _draw_flat_chip(
                self,
                self.theme,
                cx,
                y_row3,
                f"含 {scheme_cnt} 套方案",
                tone="primary",
                icon="layers",
                trailing_icon="chevron_right",
                hover_state=hov_st,
                tag="flat_fg",
            )
            self._scheme_rect = srect

        # Row 4: SIAPI warning caption (when not proxied)
        if is_siapi and not (self._locked and self._using_proxy):
            y_row4 = float(self.theme.dp(103))
            warn_msg = (
                "⚡ 默认用当前布局；侧栏其他布局可走代理"
                if scheme_cnt > 1
                else "⚠ SIAPI 可锁定；局域网直读时可能无输出"
            )
            fnt_w = self.theme.get_font(self.theme.label_small, self)
            self.create_text(
                lx,
                y_row4,
                text=_fit_text_px(warn_msg, fnt_w, avail_w),
                fill=M3Colors.ON_PRIMARY_CONTAINER if scheme_cnt > 1 else M3Colors.AMBER,
                font=self.theme.label_small,
                anchor="w",
                tags=("flat_fg",),
            )

    def _on_motion(self, event: tk.Event) -> None:
        bh = self._hit(self._btn_rect, event.x, event.y)
        sh = self._hit(self._scheme_rect, event.x, event.y)
        if bh != self._btn_hover or sh != self._scheme_hover:
            self._btn_hover = bh
            self._scheme_hover = sh
            self.configure(cursor="hand2" if (bh or sh) else "")
            self._draw()

    def _on_leave(self, _event: tk.Event) -> None:
        if self._btn_hover or self._btn_press or self._scheme_hover or self._scheme_press:
            self._btn_hover = False
            self._btn_press = False
            self._scheme_hover = False
            self._scheme_press = False
            self.configure(cursor="")
            self._draw()

    def _on_press(self, event: tk.Event) -> None:
        bp = self._hit(self._btn_rect, event.x, event.y)
        sp = self._hit(self._scheme_rect, event.x, event.y)
        if bp or sp:
            self._btn_press = bp
            self._scheme_press = sp
            self._draw()

    def _on_release(self, event: tk.Event) -> None:
        was_bp = self._btn_press
        was_sp = self._scheme_press
        self._btn_press = False
        self._scheme_press = False
        bh = self._hit(self._btn_rect, event.x, event.y)
        sh = self._hit(self._scheme_rect, event.x, event.y)
        self._btn_hover = bh
        self._scheme_hover = sh
        self._draw()

        app_id = str(getattr(self.prof, "app_id", ""))
        gname = str(getattr(self.prof, "game_name", "") or app_id)
        if was_bp and bh:
            if self._locked:
                self._on_hand_back()
            else:
                self._on_activate(app_id)
        elif was_sp and sh and self._on_open_schemes is not None:
            self._on_open_schemes(app_id, gname)


class VirtualCanvasButton:
    """Zero-HWND virtual M3 button descriptor rendered directly inside a flat Canvas card."""

    def __init__(
        self,
        key: str,
        text: str,
        *,
        variant: str,
        icon: str = "",
        size: str = "sm",
        disabled: bool = False,
        rect: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0),
        command: Optional[Callable[[], None]] = None,
    ) -> None:
        self.key = key
        self._text = text
        self.variant = variant
        self.icon = icon
        self.size = size
        self._disabled = disabled
        self.rect = rect
        self.command = command


class M3FlatGameCard(AACanvas):
    """Pure Single-Canvas flat game card for `游戏库选配` tab (1 HWND both collapsed AND expanded!)."""

    def __init__(
        self,
        master: tk.Misc,
        theme: M3Theme,
        game: Any,
        *,
        locked: bool = False,
        expanded: bool = False,
        on_toggle_expand: Callable[[str], None],
        on_activate: Callable[[str], None],
        on_hand_back: Callable[[], None],
        on_inject_sc: Callable[[str, str], None],
        on_copy_path: Callable[[str], None],
        on_open_dir: Callable[[str], None],
        parent_bg: str = M3Colors.SURFACE_CONTAINER_LOWEST,
    ) -> None:
        self.theme = theme
        self.game = game
        self._locked = locked
        self._expanded = bool(expanded)
        self._on_toggle_expand = on_toggle_expand
        self._on_activate = on_activate
        self._on_hand_back = on_hand_back
        self._on_inject_sc = on_inject_sc
        self._on_copy_path = on_copy_path
        self._on_open_dir = on_open_dir

        self._collapsed_h = theme.dp(88)
        self._expanded_h = theme.dp(196)
        self._hovered = False
        self._pressed_header = False
        self._hover_vbtn: str = ""
        self._press_vbtn: str = ""
        self.virtual_buttons: list[VirtualCanvasButton] = []

        super().__init__(
            master,
            height=self._expanded_h if self._expanded else self._collapsed_h,
            bg=parent_bg,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self._base_fill, self._outline_color = self._resolve_card_colors()
        self._current_fill = self._base_fill
        self._bg_item = self.create_polygon(0, 0, 10, 0, 10, 10, 0, 10)
        self._exp_label_item: int = 0
        self._header_drawn_w: int = 0
        self._last_cfg_size: tuple[int, int] = (0, 0)

        self.bind("<Configure>", self._on_configure)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

        if self._expanded:
            init_w = max(theme.dp(520), master.winfo_width())
            self._draw(width=init_w)

    @property
    def app_id(self) -> str:
        return str(getattr(self.game, "app_id", ""))

    def _resolve_card_colors(self) -> tuple[str, str]:
        if self._locked:
            return "#162620", M3Colors.EMERALD_OUTLINE
        if self._expanded:
            return M3Colors.SURFACE_CONTAINER, M3Colors.PRIMARY_CONTAINER
        return M3Colors.SURFACE_CONTAINER_LOW, M3Colors.OUTLINE_VARIANT

    def _target_fill(self) -> str:
        if self._pressed_header:
            return blend_hex(self._base_fill, M3Colors.ON_SURFACE, M3State.PRESS)
        if self._hovered and not self._hover_vbtn:
            return blend_hex(self._base_fill, M3Colors.ON_SURFACE, M3State.HOVER)
        return self._base_fill

    def update_game_state(self, game: Any, *, locked: bool) -> None:
        self.game = game
        self._locked = locked
        self._base_fill, self._outline_color = self._resolve_card_colors()
        self._current_fill = self._target_fill()
        self._header_drawn_w = 0
        self._draw()

    def set_expanded(self, expanded: bool) -> None:
        """Zero-HWND in-place single-card expand/collapse (preserves header items intact!)."""
        if expanded == self._expanded:
            return
        self._expanded = expanded
        self._hover_vbtn = ""
        self._press_vbtn = ""
        self._base_fill, self._outline_color = self._resolve_card_colors()
        self._current_fill = self._target_fill()
        w = self.winfo_width()
        target_h = self._expanded_h if self._expanded else self._collapsed_h
        self._last_cfg_size = (w, target_h)
        self.configure(height=target_h)
        if w > 30 and self._header_drawn_w == w:
            self._update_bg_and_exp_label(w, target_h)
            if self._expanded:
                self._draw_drawer(w)
            else:
                self.delete("flat_drawer")
                self.delete("flat_vbtns")
                self.virtual_buttons.clear()
        else:
            self._draw(width=w)

    def _on_configure(self, event: tk.Event) -> None:
        sz = (event.width, event.height)
        if sz == self._last_cfg_size:
            return
        self._last_cfg_size = sz
        self._draw(width=event.width)

    def _update_bg_and_exp_label(self, w: int, h: int) -> None:
        pts = rounded_rect_points(1.0, 1.0, w - 2.0, h - 2.0, self.theme.dp(M3Shape.CARD))
        self.coords(self._bg_item, *pts)
        self.itemconfigure(self._bg_item, fill=self._current_fill, outline=self._outline_color, width=1)
        if self._exp_label_item:
            self.itemconfigure(
                self._exp_label_item,
                text="▴ 收起操作" if self._expanded else "▾ 选配操作",
                fill=M3Colors.PRIMARY if self._expanded else M3Colors.ON_SURFACE_MUTED,
            )

    def _draw_virtual_btn(self, vbtn: VirtualCanvasButton) -> None:
        x1, y1, x2, y2 = vbtn.rect
        h = y2 - y1
        w = x2 - x1
        cy = (y1 + y2) * 0.5

        if vbtn._disabled:
            bg = blend_hex(self._current_fill, M3Colors.ON_SURFACE, M3State.DISABLED_CONTAINER)
            fg = blend_hex(self._current_fill, M3Colors.ON_SURFACE, M3State.DISABLED_CONTENT)
            bd = ""
        else:
            v = vbtn.variant
            if v == "filled":
                bg, fg, bd = M3Colors.PRIMARY, M3Colors.ON_PRIMARY, ""
            elif v == "emerald":
                bg, fg, bd = M3Colors.EMERALD_CONTAINER, M3Colors.ON_EMERALD_CONTAINER, M3Colors.EMERALD_OUTLINE
            elif v == "tonal":
                bg, fg, bd = M3Colors.SECONDARY_CONTAINER, M3Colors.ON_SECONDARY_CONTAINER, ""
            else:  # ghost
                bg, fg, bd = self._current_fill, M3Colors.ON_SURFACE_VARIANT, ""

            if self._press_vbtn == vbtn.key:
                bg = blend_hex(bg, fg, M3State.PRESS)
            elif self._hover_vbtn == vbtn.key:
                bg = blend_hex(bg, fg, M3State.HOVER)

        r = float(self.theme.dp(9)) if (self._press_vbtn == vbtn.key and not vbtn._disabled) else h * 0.5
        if bg != self._current_fill or bd:
            self.create_polygon(
                rounded_rect_points(x1, y1, x2, y2, r),
                fill=bg,
                outline=bd if bd else bg,
                width=1,
                tags=("flat_vbtns",),
            )

        font_spec = self.theme.label_small_bold if vbtn.size == "xs" else self.theme.label_medium
        fnt = self.theme.get_font(font_spec, self)
        tw = fnt.measure(vbtn._text)
        ico_sz = float(self.theme.dp(13 if vbtn.size == "xs" else 15))
        gap = float(self.theme.dp(5)) if (vbtn.icon and vbtn._text) else 0.0
        content_w = (ico_sz if vbtn.icon else 0.0) + gap + tw
        sx = x1 + (w - content_w) * 0.5

        if vbtn.icon:
            itag = f"gcard_vico_{vbtn.key}"
            draw_vector_icon(self, vbtn.icon, sx + ico_sz * 0.5, cy, ico_sz, fg, itag)
            self.addtag_withtag("flat_vbtns", itag)
            sx += ico_sz + gap

        self.create_text(
            sx + tw * 0.5,
            cy,
            text=vbtn._text,
            fill=fg,
            font=font_spec,
            tags=("flat_vbtns",),
        )

    def _redraw_virtual_btns(self) -> None:
        self.itemconfigure(self._bg_item, fill=self._current_fill)
        self.delete("flat_vbtns")
        if self._expanded:
            for vb in self.virtual_buttons:
                self._draw_virtual_btn(vb)

    def _draw(self, width: Optional[int] = None) -> None:
        w = width if width is not None else self.winfo_width()
        h = int(self.cget("height"))
        if w <= 30:
            return

        self._update_bg_and_exp_label(w, h)
        if self._header_drawn_w != w:
            self._draw_header(w)
            self._header_drawn_w = w
        else:
            self._update_bg_and_exp_label(w, h)

        if self._expanded:
            self._draw_drawer(w)
        else:
            self.delete("flat_drawer")
            self.delete("flat_vbtns")
            self.virtual_buttons.clear()

    def _draw_header(self, w: int) -> None:
        self.delete("flat_hdr")
        app_id = self.app_id
        name = str(getattr(self.game, "name", "") or app_id)
        name_en = str(getattr(self.game, "name_en", "") or "")
        is_installed = bool(getattr(self.game, "is_installed", False))
        has_cfg = bool(getattr(self.game, "has_neptune_config", False))
        cur_title = str(getattr(self.game, "current_vdf_title", ""))
        cur_siapi = bool(getattr(self.game, "current_is_siapi", False))
        is_protected = bool(getattr(self.game, "is_protected", False))

        lx = float(self.theme.dp(15))
        rx = w - float(self.theme.dp(15))

        # Top-right expand indicator
        exp_text = "▴ 收起操作" if self._expanded else "▾ 选配操作"
        fnt_exp = self.theme.get_font(self.theme.label_medium, self)
        exp_w = fnt_exp.measure(exp_text)
        self._exp_label_item = self.create_text(
            rx,
            float(self.theme.dp(20)),
            text=exp_text,
            fill=M3Colors.PRIMARY if self._expanded else M3Colors.ON_SURFACE_MUTED,
            font=self.theme.label_medium,
            anchor="e",
            tags=("flat_hdr",),
        )

        # Row 1: Game Name + English Subtitle
        y1 = float(self.theme.dp(20))
        avail_r1 = max(100.0, rx - exp_w - lx - self.theme.dp(12))
        fnt_name = self.theme.get_font(self.theme.title_small, self)
        disp_name = _fit_text_px(name, fnt_name, avail_r1)
        nw = fnt_name.measure(disp_name)
        n_item = self.create_text(
            lx,
            y1,
            text=disp_name,
            fill=M3Colors.ON_SURFACE,
            font=self.theme.title_small,
            anchor="w",
            tags=("flat_hdr",),
        )
        if name_en and name_en.lower() != name.lower():
            n_bbox = self.bbox(n_item)
            en_x = (float(n_bbox[2]) if n_bbox else (lx + nw)) + self.theme.dp(8)
            rem_en = (lx + avail_r1) - en_x
            if rem_en >= 48:
                fnt_en = self.theme.get_font(self.theme.body_small, self)
                self.create_text(
                    en_x,
                    y1 + 1,
                    text=_fit_text_px(name_en, fnt_en, rem_en),
                    fill=M3Colors.ON_SURFACE_MUTED,
                    font=self.theme.body_small,
                    anchor="w",
                    tags=("flat_hdr",),
                )

        # Row 2: AppID + Inline Semantic Chips
        y2 = float(self.theme.dp(45))
        fnt_mono = self.theme.get_font(self.theme.mono_small, self)
        aid_txt = f"AppID: {app_id}"
        self.create_text(
            lx,
            y2,
            text=aid_txt,
            fill=M3Colors.ON_SURFACE_MUTED,
            font=self.theme.mono_small,
            anchor="w",
            tags=("flat_hdr",),
        )
        cx = lx + fnt_mono.measure(aid_txt) + self.theme.dp(10)

        if is_installed:
            cx, _ = _draw_flat_chip(self, self.theme, cx, y2, "已安装", tone="installed", tag="flat_hdr")
        if has_cfg:
            cx, _ = _draw_flat_chip(
                self,
                self.theme,
                cx,
                y2,
                "SIAPI 动作" if cur_siapi else "通用 XInput",
                tone="amber" if cur_siapi else "emerald",
                icon="warn" if cur_siapi else "dot",
                tag="flat_hdr",
            )
        if is_protected:
            cx, _ = _draw_flat_chip(self, self.theme, cx, y2, "🔒 原文件保护", tone="cyan", tag="flat_hdr")
        if self._locked:
            cx, _ = _draw_flat_chip(
                self,
                self.theme,
                cx,
                y2,
                "锁定生效中",
                tone="emerald",
                icon="check",
                tag="flat_hdr",
            )

        # Row 3: Active neptune config caption
        y3 = float(self.theme.dp(69))
        if has_cfg:
            kind_str = "SIAPI 专属动作" if cur_siapi else "通用 XInput"
            cfg_desc = f"Steam 当前布局：{cur_title or '自定义手柄配置'} ({kind_str})"
            cfg_fg = M3Colors.ON_SURFACE_VARIANT
        else:
            cfg_desc = "本机暂无启用配置文件（Steam 可能使用云端或默认布局）"
            cfg_fg = M3Colors.ON_SURFACE_MUTED

        fnt_desc = self.theme.get_font(self.theme.body_small, self)
        self.create_text(
            lx,
            y3,
            text=_fit_text_px(cfg_desc, fnt_desc, rx - lx),
            fill=cfg_fg,
            font=self.theme.body_small,
            anchor="w",
            tags=("flat_hdr",),
        )

    def _draw_drawer(self, w: int) -> None:
        self.delete("flat_drawer")
        self.delete("flat_vbtns")
        self.virtual_buttons.clear()

        app_id = self.app_id
        name = str(getattr(self.game, "name", "") or app_id)
        vdf_path = str(getattr(self.game, "active_vdf_path", ""))
        is_protected = bool(getattr(self.game, "is_protected", False))
        lx = float(self.theme.dp(15))
        rx = w - float(self.theme.dp(15))
        fnt_mono = self.theme.get_font(self.theme.mono_small, self)

        # Expanded Inline Drawer (100% pure Canvas items, 0 child HWNDs!)
        sep_y = float(self.theme.dp(90))
        self.create_line(lx, sep_y, rx, sep_y, fill=M3Colors.OUTLINE_VARIANT, width=1, tags=("flat_drawer",))

        p_head_cy = float(self.theme.dp(107))
        self.create_text(
            lx,
            p_head_cy,
            text="直连启用配置路径 (controller_neptune.vdf)：",
            fill=M3Colors.ON_SURFACE_VARIANT,
            font=self.theme.label_small_bold,
            anchor="w",
            tags=("flat_drawer",),
        )

        # Top-right mini tools: 定位目录 & 复制路径
        fnt_xs = self.theme.get_font(self.theme.label_small_bold, self)
        xs_h = float(self.theme.dp(26))
        dir_w = fnt_xs.measure("定位目录") + self.theme.dp(34)
        cpy_w = fnt_xs.measure("复制路径") + self.theme.dp(34)

        dir_rect = (rx - dir_w, p_head_cy - xs_h * 0.5, rx, p_head_cy + xs_h * 0.5)
        cpy_rect = (
            dir_rect[0] - self.theme.dp(4) - cpy_w,
            p_head_cy - xs_h * 0.5,
            dir_rect[0] - self.theme.dp(4),
            p_head_cy + xs_h * 0.5,
        )

        vb_copy = VirtualCanvasButton(
            "copy",
            "复制路径",
            variant="ghost",
            icon="copy",
            size="xs",
            rect=cpy_rect,
            command=lambda p=vdf_path: self._on_copy_path(p),
        )
        vb_dir = VirtualCanvasButton(
            "dir",
            "定位目录",
            variant="ghost",
            icon="folder",
            size="xs",
            rect=dir_rect,
            command=lambda p=vdf_path: self._on_open_dir(p),
        )

        # Middle-ellipsize long path cleanly on 1~2 lines
        disp_path = vdf_path or "(未解析到配置路径)"
        avail_pw = rx - lx
        if fnt_mono.measure(disp_path) <= avail_pw:
            self.create_text(
                lx,
                float(self.theme.dp(131)),
                text=disp_path,
                fill=M3Colors.ON_SURFACE_MUTED,
                font=self.theme.mono_small,
                anchor="w",
                tags=("flat_drawer",),
            )
        else:
            split_idx = max(1, int(len(disp_path) * 0.58))
            slash_pos = disp_path.rfind("\\", 0, split_idx + 12)
            if slash_pos > 15:
                split_idx = slash_pos + 1
            self.create_text(
                lx,
                float(self.theme.dp(126)),
                text=disp_path[:split_idx],
                fill=M3Colors.ON_SURFACE_MUTED,
                font=self.theme.mono_small,
                anchor="w",
                tags=("flat_drawer",),
            )
            self.create_text(
                lx,
                float(self.theme.dp(141)),
                text=_fit_text_px(disp_path[split_idx:], fnt_mono, avail_pw),
                fill=M3Colors.ON_SURFACE_MUTED,
                font=self.theme.mono_small,
                anchor="w",
                tags=("flat_drawer",),
            )

        # Dual Primary Action Capsule Buttons
        act_cy = float(self.theme.dp(171))
        sm_h = float(self.theme.dp(34))
        fnt_sm = self.theme.get_font(self.theme.label_medium, self)

        if self._locked:
            b1_txt, b1_ico, b1_var = "已锁定此游戏 · 点击交还", "unlock", "emerald"
            b1_cmd: Callable[[], None] = self._on_hand_back
        else:
            b1_txt, b1_ico, b1_var = "直接锁定此游戏方案", "lock", "tonal"
            b1_cmd = lambda aid=app_id: self._on_activate(aid)

        b1_w = fnt_sm.measure(b1_txt) + self.theme.dp(46)
        b1_rect = (lx, act_cy - sm_h * 0.5, lx + b1_w, act_cy + sm_h * 0.5)
        vb_lock = VirtualCanvasButton(
            "lock",
            b1_txt,
            variant=b1_var,
            icon=b1_ico,
            size="sm",
            rect=b1_rect,
            command=b1_cmd,
        )

        b2_x1 = b1_rect[2] + self.theme.dp(8)
        if is_protected:
            b2_txt = "🔒 原文件受保护 (禁止写入)"
            b2_w = fnt_sm.measure(b2_txt) + self.theme.dp(28)
            vb_inject = VirtualCanvasButton(
                "inject",
                b2_txt,
                variant="tonal",
                icon="",
                size="sm",
                disabled=True,
                rect=(b2_x1, act_cy - sm_h * 0.5, b2_x1 + b2_w, act_cy + sm_h * 0.5),
                command=None,
            )
        else:
            b2_txt = "注入『自用SC』通用版并锁定"
            b2_w = fnt_sm.measure(b2_txt) + self.theme.dp(46)
            vb_inject = VirtualCanvasButton(
                "inject",
                b2_txt,
                variant="filled",
                icon="bolt",
                size="sm",
                disabled=False,
                rect=(b2_x1, act_cy - sm_h * 0.5, b2_x1 + b2_w, act_cy + sm_h * 0.5),
                command=lambda aid=app_id, gname=name: self._on_inject_sc(aid, gname),
            )

        self.virtual_buttons = [vb_copy, vb_dir, vb_lock, vb_inject]
        self._redraw_virtual_btns()

    def _hit_vbtn(self, x: float, y: float) -> Optional[VirtualCanvasButton]:
        if not self._expanded:
            return None
        for vb in self.virtual_buttons:
            rx1, ry1, rx2, ry2 = vb.rect
            if rx1 <= x <= rx2 and ry1 <= y <= ry2:
                return vb
        return None

    def _apply_hover_fill(self) -> None:
        new_fill = self._target_fill()
        if new_fill != self._current_fill:
            self._current_fill = new_fill
            self.itemconfigure(self._bg_item, fill=new_fill)

    def _on_motion(self, event: tk.Event) -> None:
        vb = self._hit_vbtn(event.x, event.y)
        new_key = vb.key if (vb is not None and not vb._disabled) else ""
        cursor = "" if (vb is not None and vb._disabled) else "hand2"
        self.configure(cursor=cursor)
        if new_key != self._hover_vbtn:
            self._hover_vbtn = new_key
            self._current_fill = self._target_fill()
            self._redraw_virtual_btns()
        else:
            self._apply_hover_fill()

    def _on_enter(self, _event: tk.Event) -> None:
        if not self._hovered:
            self._hovered = True
            self._apply_hover_fill()

    def _on_leave(self, _event: tk.Event) -> None:
        if self._hovered or self._pressed_header or self._hover_vbtn or self._press_vbtn:
            self._hovered = False
            self._pressed_header = False
            was_vbtn = bool(self._hover_vbtn or self._press_vbtn)
            self._hover_vbtn = ""
            self._press_vbtn = ""
            self._current_fill = self._target_fill()
            if was_vbtn:
                self._redraw_virtual_btns()
            else:
                self.itemconfigure(self._bg_item, fill=self._current_fill)

    def _on_press(self, event: tk.Event) -> None:
        vb = self._hit_vbtn(event.x, event.y)
        if vb is not None:
            if not vb._disabled:
                self._press_vbtn = vb.key
                self._redraw_virtual_btns()
            return
        if event.y <= self._collapsed_h:
            self._pressed_header = True
            self._apply_hover_fill()

    def _on_release(self, event: tk.Event) -> None:
        was_vbtn = self._press_vbtn
        was_hdr = self._pressed_header
        self._press_vbtn = ""
        self._pressed_header = False

        vb = self._hit_vbtn(event.x, event.y)
        self._hover_vbtn = vb.key if (vb is not None and not vb._disabled) else ""
        self._hovered = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= int(self.cget("height"))

        if was_vbtn:
            self._redraw_virtual_btns()
            if vb is not None and vb.key == was_vbtn and not vb._disabled and vb.command is not None:
                vb.command()
            return

        inside_header = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self._collapsed_h
        self._apply_hover_fill()
        if was_hdr and inside_header:
            self._on_toggle_expand(self.app_id)


class M3FlatSchemeCard(AACanvas):
    """Single-Canvas flat scheme card for the docked right-side `CompanionSchemeDrawer`."""

    def __init__(
        self,
        master: tk.Misc,
        theme: M3Theme,
        scheme: Any,
        *,
        on_select: Callable[[Any], None],
        parent_bg: str = M3Colors.SURFACE_CONTAINER_LOWEST,
    ) -> None:
        self.theme = theme
        self.scheme = scheme
        self._on_select = on_select
        self._hovered = False
        self._pressed = False

        desc = str(getattr(scheme, "description", "") or "").strip()
        self._height_px = theme.dp(88 if desc else 68)

        super().__init__(
            master,
            height=self._height_px,
            bg=parent_bg,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self._bg_item = self.create_polygon(0, 0, 10, 0, 10, 10, 0, 10)
        self._last_cfg_size: tuple[int, int] = (0, 0)

        self.bind("<Configure>", self._on_configure)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def update_selected(self, is_selected: bool) -> None:
        try:
            self.scheme.is_selected = is_selected
        except Exception:
            pass
        self._draw()

    def _on_configure(self, event: tk.Event) -> None:
        sz = (event.width, event.height)
        if sz != self._last_cfg_size:
            self._last_cfg_size = sz
            self._draw()

    def _resolve_colors(self) -> tuple[str, str]:
        is_sel = bool(getattr(self.scheme, "is_selected", False))
        if is_sel:
            base = blend_hex(M3Colors.SURFACE_CONTAINER_LOW, M3Colors.PRIMARY_CONTAINER, 0.30)
            bd = "#8064D6"
        else:
            base = M3Colors.SURFACE_CONTAINER_LOW
            bd = M3Colors.OUTLINE_VARIANT

        if self._pressed:
            base = blend_hex(base, M3Colors.ON_SURFACE, M3State.PRESS)
        elif self._hovered:
            base = blend_hex(base, M3Colors.ON_SURFACE, M3State.HOVER)
        return base, bd

    def _draw(self) -> None:
        w = self.winfo_width()
        h = self._height_px
        if w <= 30:
            return

        bg, bd = self._resolve_colors()
        is_sel = bool(getattr(self.scheme, "is_selected", False))
        pts = rounded_rect_points(1.0, 1.0, w - 2.0, h - 2.0, self.theme.dp(15))
        self.coords(self._bg_item, *pts)
        self.itemconfigure(self._bg_item, fill=bg, outline=bd, width=1)

        self.delete("flat_fg")

        title = str(getattr(self.scheme, "title", "") or "未命名方案")
        desc = str(getattr(self.scheme, "description", "") or "").strip()
        src_type = str(getattr(self.scheme, "source_type", "") or "")
        src_label = (
            "Steam 当前布局"
            if src_type == "active"
            else str(getattr(self.scheme, "source_label", "") or "Steam 方案")
        )
        orig_siapi = bool(getattr(self.scheme, "original_is_siapi", False))
        can_xinput = bool(getattr(self.scheme, "can_auto_xinput", True))

        lx = float(self.theme.dp(13))
        rx = w - float(self.theme.dp(13))

        # Top-right selected badge
        badge_reserve = 0.0
        if is_sel:
            fnt_b = self.theme.get_font(self.theme.label_small_bold, self)
            bt = "当前使用"
            btw = fnt_b.measure(bt) + self.theme.dp(32)
            _draw_flat_chip(
                self,
                self.theme,
                rx - btw,
                float(self.theme.dp(19)),
                bt,
                tone="emerald",
                icon="check",
                tag="flat_fg",
            )
            badge_reserve = btw + self.theme.dp(8)

        # Line 1: Scheme Title
        fnt_t = self.theme.get_font(self.theme.title_small, self)
        self.create_text(
            lx,
            float(self.theme.dp(19)),
            text=_fit_text_px(title, fnt_t, max(60.0, (rx - lx) - badge_reserve)),
            fill=M3Colors.ON_PRIMARY_CONTAINER if is_sel else M3Colors.ON_SURFACE,
            font=self.theme.title_small,
            anchor="w",
            tags=("flat_fg",),
        )

        # Line 2: Source & Compatibility Chips
        y2 = float(self.theme.dp(45))
        src_tone_map = {
            "active": "primary",
            "workshop": "tertiary",
        }
        cx, _ = _draw_flat_chip(
            self,
            self.theme,
            lx,
            y2,
            src_label,
            tone=src_tone_map.get(src_type, "neutral"),
            tag="flat_fg",
        )
        if not orig_siapi:
            _draw_flat_chip(
                self,
                self.theme,
                cx,
                y2,
                "原生纯 XInput",
                tone="emerald",
                icon="dot",
                tag="flat_fg",
            )
        elif can_xinput and src_type != "active":
            _draw_flat_chip(
                self,
                self.theme,
                cx,
                y2,
                "纯 XInput 就绪",
                tone="emerald",
                icon="bolt",
                tag="flat_fg",
            )
        else:
            _draw_flat_chip(
                self,
                self.theme,
                cx,
                y2,
                "SIAPI 动作",
                tone="amber",
                icon="warn",
                tag="flat_fg",
            )

        # Line 3: Optional Description
        if desc:
            fnt_d = self.theme.get_font(self.theme.label_small, self)
            self.create_text(
                lx,
                float(self.theme.dp(70)),
                text=_fit_text_px(desc, fnt_d, rx - lx),
                fill=M3Colors.ON_SURFACE_MUTED,
                font=self.theme.label_small,
                anchor="w",
                tags=("flat_fg",),
            )

    def _on_enter(self, _event: tk.Event) -> None:
        self._hovered = True
        bg, _bd = self._resolve_colors()
        self.itemconfigure(self._bg_item, fill=bg)

    def _on_leave(self, _event: tk.Event) -> None:
        self._hovered = False
        self._pressed = False
        bg, _bd = self._resolve_colors()
        self.itemconfigure(self._bg_item, fill=bg)

    def _on_press(self, _event: tk.Event) -> None:
        self._pressed = True
        bg, _bd = self._resolve_colors()
        self.itemconfigure(self._bg_item, fill=bg)

    def _on_release(self, event: tk.Event) -> None:
        was_p = self._pressed
        self._pressed = False
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self._height_px
        self._hovered = inside
        bg, _bd = self._resolve_colors()
        self.itemconfigure(self._bg_item, fill=bg)
        if was_p and inside:
            self._on_select(self.scheme)
