"""Anti-aliased vector shapes for `tkinter.Canvas` (Pillow 4x supersampling).

Tk on Windows rasterises polygons, ovals, arcs and lines without anti-aliasing.
`AACanvas` keeps each native item as an invisible anchor (same id, tags, coords and
state, so callers keep their usual semantics) and paints it with items stacked
directly above that anchor. Rounded rectangles are sliced: only the curved ends are
images and straight runs stay native rectangles, so large cards cost a few small
shared tiles. Text, embedded windows and hairlines stay native. Without Pillow,
`AACanvas` is `tkinter.Canvas` itself.
"""

from __future__ import annotations

import collections
import math
import tkinter as tk
from typing import Any, Callable, Optional

from ui.m3_theme import hex_to_rgb

try:
    from PIL import Image, ImageDraw, ImageTk
except ImportError:  # native (aliased) drawing fallback
    Image = ImageDraw = ImageTk = None

_SS = 4
# Area averaging: pixel-aligned straight edges stay exact (Lanczos rings and would seam).
_BOX = getattr(Image, "Resampling", Image).BOX if Image is not None else None
_ROUNDED_RECT_COORDS = 4 * (12 + 1) * 2  # layout of m3_widgets.rounded_rect_points
_GLYPH_MAX_PX = 64
_MAX_IMAGE_PIXELS = 256 * 256
_CACHE_ENTRIES = 512
_CACHE_PIXELS = 1_000_000
_CLEAR = (0, 0, 0, 0)
_DEFAULTS: dict[str, dict[str, Any]] = {
    "polygon": {"fill": "#000000", "outline": "", "width": 1.0},
    "oval": {"fill": "", "outline": "#000000", "width": 1.0},
    "arc": {"fill": "", "outline": "#000000", "width": 1.0, "start": 0.0, "extent": 90.0},
    "line": {"fill": "#000000", "width": 1.0, "capstyle": "butt"},
}
_SHAPE_OPTIONS = ("fill", "outline", "width", "capstyle", "start", "extent")
_NATIVE_ONLY = ("smooth", "stipple", "outlinestipple", "dash", "arrow")


class _PhotoCache:
    """Per-root LRU. Items on screen keep their own references, so eviction is safe."""

    def __init__(self) -> None:
        self._entries: collections.OrderedDict[tuple, tuple[tuple, int]] = collections.OrderedDict()
        self._pixels = 0

    def get(self, root: tk.Misc, key: tuple, render: Callable[[], list]) -> tuple:
        entry = self._entries.get(key)
        if entry is not None:
            self._entries.move_to_end(key)
            return entry[0]
        images = render()
        photos = tuple(ImageTk.PhotoImage(image=im, master=root) for im in images)
        size = sum(im.width * im.height for im in images)
        self._entries[key] = (photos, size)
        self._pixels += size
        while len(self._entries) > _CACHE_ENTRIES or self._pixels > _CACHE_PIXELS:
            _key, (_photos_old, old_size) = self._entries.popitem(last=False)
            self._pixels -= old_size
        return photos


def _px(value: float) -> int:
    return int(math.floor(value + 0.5))


def _box(*values: float) -> tuple[int, ...]:
    return tuple(_px(v * _SS) for v in values)


def _bounds(x1: float, y1: float, x2: float, y2: float, pad: float) -> tuple[int, int, int, int]:
    left, top = math.floor(x1 - pad), math.floor(y1 - pad)
    return left, top, math.ceil(x2 + pad) - left, math.ceil(y2 + pad) - top


def _rgba(canvas: tk.Canvas, color: Any) -> Optional[tuple[int, ...]]:
    if not color:
        return None
    color = str(color)
    if color.startswith("#") and len(color) in (4, 7):
        return (*hex_to_rgb(color), 255)
    r, g, b = canvas.winfo_rgb(color)
    return (r >> 8, g >> 8, b >> 8, 255)


def _new_image(width: int, height: int) -> tuple[Any, Any]:
    image = Image.new("RGBA", (width * _SS, height * _SS), _CLEAR)
    return image, ImageDraw.Draw(image)


def _downsample(image: Any) -> Any:
    return image.resize((image.width // _SS, image.height // _SS), _BOX)


def _fill_round_rect(draw: Any, box: tuple, radius: int, color: tuple) -> None:
    x0, y0, x1, y1 = box  # half-open, supersampled pixels
    if x1 <= x0 or y1 <= y0:
        return
    r = max(0, min(radius, (x1 - x0) // 2, (y1 - y0) // 2))
    if r == 0:
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=color)
        return
    d = 2 * r
    if x1 - x0 > d:
        draw.rectangle((x0 + r, y0, x1 - r - 1, y1 - 1), fill=color)
    if y1 - y0 > d:
        draw.rectangle((x0, y0 + r, x1 - 1, y1 - r - 1), fill=color)
    for ex in (x0, x1 - d):
        for ey in (y0, y1 - d):
            draw.ellipse((ex, ey, ex + d - 1, ey + d - 1), fill=color)


def _round_rect_image(
    width: int, height: int, box: tuple, radius: int, stroke: int, fill: Any, line: Any
) -> Any:
    image, draw = _new_image(width, height)
    x0, y0, x1, y1 = box
    if line is not None and stroke > 0:
        _fill_round_rect(draw, box, radius, line)
        inner = (x0 + stroke, y0 + stroke, x1 - stroke, y1 - stroke)
        _fill_round_rect(draw, inner, radius - stroke, fill or _CLEAR)
    elif fill is not None:
        _fill_round_rect(draw, box, radius, fill)
    return _downsample(image)


def _oval_image(width: int, height: int, box: tuple, stroke: int, fill: Any, line: Any) -> Any:
    image, draw = _new_image(width, height)
    x0, y0, x1, y1 = box
    if line is not None and stroke > 0:
        draw.ellipse((x0, y0, x1 - 1, y1 - 1), fill=line)
        if x1 - x0 > 2 * stroke and y1 - y0 > 2 * stroke:
            inner = (x0 + stroke, y0 + stroke, x1 - stroke - 1, y1 - stroke - 1)
            draw.ellipse(inner, fill=fill or _CLEAR)
    elif fill is not None:
        draw.ellipse((x0, y0, x1 - 1, y1 - 1), fill=fill)
    return _downsample(image)


def _path_image(
    width: int,
    height: int,
    points: tuple,
    stroke: int,
    fill: Any,
    line: Any,
    closed: bool,
    round_caps: bool,
) -> Any:
    image, draw = _new_image(width, height)
    if fill is not None:
        draw.polygon(points, fill=fill)
    if line is not None and stroke > 0:
        half = stroke * 0.5
        count = len(points)
        for i in range(count if closed else count - 1):
            (ax, ay), (bx, by) = points[i], points[(i + 1) % count]
            length = math.hypot(bx - ax, by - ay)
            if length <= 0:
                continue
            nx, ny = (ay - by) / length * half, (bx - ax) / length * half
            quad = [(ax + nx, ay + ny), (bx + nx, by + ny), (bx - nx, by - ny), (ax - nx, ay - ny)]
            draw.polygon(quad, fill=line)
        # Round joins everywhere; end discs only for round caps.
        for x, y in points if (closed or round_caps) else points[1:-1]:
            draw.ellipse((x - half, y - half, x + half - 1, y + half - 1), fill=line)
    return _downsample(image)


def _photos(canvas: tk.Canvas, key: tuple, width: int, height: int, render: Callable[[], list]) -> tuple:
    if width * height > _MAX_IMAGE_PIXELS:
        raise ValueError("shape too large to rasterise")
    root = canvas._root()
    cache = getattr(root, "_aa_photo_cache", None)
    if cache is None:
        cache = root._aa_photo_cache = _PhotoCache()
    return cache.get(root, key, render)


def _single(
    canvas: tk.Canvas,
    bounds: tuple[int, int, int, int],
    key: tuple,
    render: Callable[[], Any],
) -> list:
    left, top, width, height = bounds
    if width <= 0 or height <= 0:
        return []
    photo = _photos(canvas, (width, height) + key, width, height, lambda: [render()])[0]
    return [("image", (left, top), photo)]


def _round_rect_spec(c: list) -> Optional[tuple[float, float, float, float, float]]:
    """Recognise rectangles and `rounded_rect_points` output as (x1, y1, x2, y2, r)."""
    if len(c) not in (8, _ROUNDED_RECT_COORDS):
        return None
    xs, ys = c[0::2], c[1::2]
    x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
    if len(c) == 8:
        corners = {(x1, y1), (x2, y1), (x2, y2), (x1, y2)}
        return (x1, y1, x2, y2, 0.0) if set(zip(xs, ys)) == corners else None
    if abs(c[1] - y1) > 0.01:
        return None
    return x1, y1, x2, y2, max(0.0, x2 - c[0])


def _round_rect_parts(
    canvas: tk.Canvas,
    spec: tuple[float, float, float, float, float],
    fill: str,
    outline: str,
    fill_rgba: Any,
    line_rgba: Any,
    width: float,
) -> list:
    x1, y1, x2, y2, radius = spec
    if x2 <= x1 or y2 <= y1 or (fill_rgba is None and line_rgba is None):
        return []

    # Small outline-only glyph bodies keep exact sub-pixel geometry.
    if fill_rgba is None and max(x2 - x1, y2 - y1) <= _GLYPH_MAX_PX:
        half = width * 0.5
        left, top, w, h = _bounds(x1, y1, x2, y2, half)
        box = _box(x1 - half - left, y1 - half - top, x2 + half - left, y2 + half - top)
        r_ss = _px((radius + half) * _SS) if radius > 0 else 0
        s_ss = _px(width * _SS)
        return _single(
            canvas,
            (left, top, w, h),
            ("glyph", box, r_ss, s_ss, line_rgba),
            lambda: _round_rect_image(w, h, box, r_ss, s_ss, None, line_rgba),
        )

    # Containers snap to the pixel grid so 1px borders stay crisp.
    stroke = max(1, _px(width)) if line_rgba is not None else 0
    left, top = _px(x1 - stroke * 0.5), _px(y1 - stroke * 0.5)
    w, h = _px(x2 - x1 + stroke), _px(y2 - y1 + stroke)
    if w <= 0 or h <= 0:
        return []
    border = line_rgba is not None and line_rgba != fill_rgba
    if radius <= 0 and not border:
        return [("rect", (left, top, left + w, top + h), fill or outline)]

    r = min(radius + stroke * 0.5, w * 0.5, h * 0.5) if radius > 0 else 0.0
    cs = max(math.ceil(r - 1e-6), stroke, 1)  # curved tile size
    sx, sy = w > 2 * cs, h > 2 * cs  # whether a straight run exists per axis
    mw, mh = (2 * cs + 2 if sx else w), (2 * cs + 2 if sy else h)
    r_ss = _px(r * _SS)

    def render() -> list:
        image = _round_rect_image(
            mw, mh, (0, 0, mw * _SS, mh * _SS), r_ss, stroke * _SS, fill_rgba, line_rgba
        )
        return [
            image.crop((a, c, b, d))
            for c, d in (((0, cs), (mh - cs, mh)) if sy else ((0, mh),))
            for a, b in (((0, cs), (mw - cs, mw)) if sx else ((0, mw),))
        ]

    key = ("slice", mw, mh, cs, sx, sy, r_ss, stroke, fill_rgba, line_rgba)
    photos = iter(_photos(canvas, key, mw, mh, render))
    right, bottom = left + w, top + h
    parts: list = [
        ("image", (x, y), next(photos))
        for y in ((top, bottom - cs) if sy else (top,))
        for x in ((left, right - cs) if sx else (left,))
    ]
    xa, xb = (left + cs, right - cs) if sx else (left, right)
    ya, yb = (top + cs, bottom - cs) if sy else (top, bottom)
    if fill_rgba is not None:
        if sx:
            parts.append(("rect", (xa, top, xb, bottom), fill))
            if sy:
                parts.append(("rect", (left, ya, xa, yb), fill))
                parts.append(("rect", (xb, ya, right, yb), fill))
        elif sy:
            parts.append(("rect", (left, ya, right, yb), fill))
    if border:
        if sx:
            parts.append(("rect", (xa, top, xb, top + stroke), outline))
            parts.append(("rect", (xa, bottom - stroke, xb, bottom), outline))
        if sy:
            parts.append(("rect", (left, ya, left + stroke, yb), outline))
            parts.append(("rect", (right - stroke, ya, right, yb), outline))
    return parts


def _build(canvas: tk.Canvas, kind: str, c: list, opts: dict[str, Any]) -> list:
    """Describe the visible parts of one shape: ("image"|"rect", position, value)."""
    fill = str(opts.get("fill") or "")
    outline = str(opts.get("outline") or "")
    if kind == "line":
        fill, outline = "", fill
    width = float(opts.get("width") or 0.0)
    if not outline or width <= 0:
        outline, width = "", 0.0
    fill_rgba = None if kind == "arc" else _rgba(canvas, fill)
    line_rgba = _rgba(canvas, outline)

    if kind == "polygon":
        spec = _round_rect_spec(c)
        if spec is not None:
            return _round_rect_parts(canvas, spec, fill, outline, fill_rgba, line_rgba, width)
    if fill_rgba is None and line_rgba is None:
        return []
    stroke = _px(width * _SS)
    half = width * 0.5

    if kind == "oval":
        x1, y1, x2, y2 = c
        if x2 - x1 < 0.5 or y2 - y1 < 0.5:
            return []
        left, top, w, h = _bounds(x1, y1, x2, y2, half)
        box = _box(x1 - half - left, y1 - half - top, x2 + half - left, y2 + half - top)
        return _single(
            canvas,
            (left, top, w, h),
            ("oval", box, stroke, fill_rgba, line_rgba),
            lambda: _oval_image(w, h, box, stroke, fill_rgba, line_rgba),
        )

    if kind == "arc":
        x1, y1, x2, y2 = c
        cx, cy, rx, ry = (x1 + x2) * 0.5, (y1 + y2) * 0.5, (x2 - x1) * 0.5, (y2 - y1) * 0.5
        start, extent = float(opts["start"]), float(opts["extent"])
        steps = max(8, int(abs(extent) / 6.0) + 1)
        angles = [math.radians(start + extent * i / steps) for i in range(steps + 1)]
        points = [(cx + rx * math.cos(a), cy - ry * math.sin(a)) for a in angles]
    else:
        points = list(zip(c[0::2], c[1::2]))
    closed = kind == "polygon"
    round_caps = opts.get("capstyle") == "round"
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    left, top, w, h = _bounds(min(xs), min(ys), max(xs), max(ys), half)
    rel = tuple((_px((x - left) * _SS), _px((y - top) * _SS)) for x, y in points)
    return _single(
        canvas,
        (left, top, w, h),
        ("path", rel, stroke, fill_rgba, line_rgba, closed, round_caps),
        lambda: _path_image(w, h, rel, stroke, fill_rgba, line_rgba, closed, round_caps),
    )


class _Shape:
    __slots__ = ("kind", "opts", "state", "parts", "descs")

    def __init__(self, kind: str, opts: dict[str, Any], state: str) -> None:
        self.kind = kind
        self.opts = opts
        self.state = state
        self.parts: list[tuple[str, int]] = []
        self.descs: Optional[list] = None


class _SmoothCanvas(tk.Canvas):
    """`tk.Canvas` whose vector items are anchors for anti-aliased overlays."""

    def __init__(self, master: Optional[tk.Misc] = None, cnf: Any = None, **kw: Any) -> None:
        self._aa_shapes: dict[int, _Shape] = {}
        self._aa_part_ids: set[int] = set()
        super().__init__(master, cnf or {}, **kw)

    def create_polygon(self, *args: Any, **kw: Any) -> int:
        return self._aa_create("polygon", args, kw)

    def create_oval(self, *args: Any, **kw: Any) -> int:
        return self._aa_create("oval", args, kw)

    def create_arc(self, *args: Any, **kw: Any) -> int:
        return self._aa_create("arc", args, kw)

    def create_line(self, *args: Any, **kw: Any) -> int:
        return self._aa_create("line", args, kw)

    def coords(self, *args: Any) -> Any:
        result = super().coords(*args)
        if len(args) > 1 and args[0] in self._aa_shapes:
            self._aa_sync(args[0])
        return result

    def itemconfigure(self, tagOrId: Any, cnf: Any = None, **kw: Any) -> Any:
        if isinstance(cnf, dict):
            kw, cnf = {**cnf, **kw}, None
        if not kw:
            return super().itemconfigure(tagOrId, cnf)
        items = self.find_withtag(tagOrId)
        if not any(item in self._aa_shapes for item in items):
            return super().itemconfigure(tagOrId, **kw)
        for item in items:
            shape = self._aa_shapes.get(item)
            if shape is not None:
                native = {k: v for k, v in kw.items() if k not in _SHAPE_OPTIONS}
                shape.opts.update((k, v) for k, v in kw.items() if k in _SHAPE_OPTIONS)
                if "state" in native:
                    shape.state = str(native["state"])
                if native:
                    super().itemconfigure(item, **native)
                self._aa_sync(item)
            elif item not in self._aa_part_ids:
                super().itemconfigure(item, **kw)
        return None

    itemconfig = itemconfigure

    def itemcget(self, tagOrId: Any, option: str) -> Any:
        shape = self._aa_shapes.get(tagOrId)
        if shape is not None and option in shape.opts:
            return str(shape.opts[option])
        return super().itemcget(tagOrId, option)

    def addtag_withtag(self, newtag: str, tagOrId: Any) -> None:
        shapes = [self._aa_shapes[i] for i in self.find_withtag(tagOrId) if i in self._aa_shapes]
        super().addtag_withtag(newtag, tagOrId)
        for shape in shapes:
            for _type, part in shape.parts:
                super().addtag_withtag(newtag, part)

    def delete(self, *tags: Any) -> None:
        for tag in tags:
            for item in self.find_withtag(tag):
                shape = self._aa_shapes.pop(item, None)
                if shape is not None:
                    self._aa_drop(shape)
        super().delete(*tags)

    def destroy(self) -> None:
        self._aa_shapes.clear()
        self._aa_part_ids.clear()
        super().destroy()

    def _aa_create(self, kind: str, args: tuple, kw: dict[str, Any]) -> int:
        native = getattr(super(), f"create_{kind}")
        args_list = list(args)
        if args_list and isinstance(args_list[-1], dict):
            kw = {**args_list.pop(), **kw}
        if any(kw.get(name) for name in _NATIVE_ONLY) or (kind == "arc" and kw.get("style") != "arc"):
            return native(*args_list, **kw)
        opts = dict(_DEFAULTS[kind])
        opts.update((k, kw[k]) for k in _SHAPE_OPTIONS if k in kw)
        blank = {**kw, "fill": ""}
        if kind != "line":
            blank["outline"] = ""
        item = native(*args_list, **blank)
        if kind == "line":
            c = super().coords(item)
            if len(c) == 4 and (c[0] == c[2] or c[1] == c[3]) and float(opts["width"]) <= 1.0:
                super().itemconfigure(item, fill=opts["fill"])  # hairline: already crisp
                return item
        self._aa_shapes[item] = _Shape(kind, opts, str(kw.get("state", "")))
        self._aa_sync(item)
        return item

    def _aa_sync(self, item: int) -> None:
        shape = self._aa_shapes.get(item)
        if shape is None:
            return
        try:
            if shape.state == "hidden":
                for _type, part in shape.parts:
                    super().itemconfigure(part, state="hidden")
                shape.descs = None
                return
            descs = _build(self, shape.kind, super().coords(item), shape.opts)
            if descs != shape.descs:
                self._aa_paint(item, shape, descs)
        except Exception:
            self._aa_fallback(item)

    def _aa_paint(self, item: int, shape: _Shape, descs: list) -> None:
        if [d[0] for d in descs] == [p[0] for p in shape.parts]:
            for (_type, part), (kind, position, value) in zip(shape.parts, descs):
                super().coords(part, *position)
                option = "image" if kind == "image" else "fill"
                super().itemconfigure(part, state="normal", **{option: value})
        else:
            self._aa_drop(shape)
            tags = self.gettags(item)
            below = item
            for kind, position, value in descs:
                if kind == "image":
                    part = super().create_image(*position, image=value, anchor="nw", tags=tags)
                else:
                    part = super().create_rectangle(
                        *position, fill=value, outline="", width=0, tags=tags
                    )
                self.tk.call(self._w, "raise", part, below)
                shape.parts.append((kind, part))
                self._aa_part_ids.add(part)
                below = part
        shape.descs = descs

    def _aa_drop(self, shape: _Shape) -> None:
        for _type, part in shape.parts:
            super().delete(part)
            self._aa_part_ids.discard(part)
        shape.parts.clear()
        shape.descs = None

    def _aa_fallback(self, item: int) -> None:
        """Rendering failed (e.g. broken Pillow/Tk bridge): restore the native shape."""
        shape = self._aa_shapes.pop(item, None)
        if shape is None:
            return
        try:
            self._aa_drop(shape)
            native = {k: v for k, v in shape.opts.items() if k in ("fill", "outline", "width")}
            super().itemconfigure(item, **native)
        except tk.TclError:
            pass


AACanvas: type[tk.Canvas] = tk.Canvas if ImageTk is None else _SmoothCanvas
