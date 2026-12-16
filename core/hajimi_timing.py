"""以未重映射的 SDL 游戏手柄快照为输入，先对每个物理来源计时，再合并目标。"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass


# 对应 SDL_GamepadButton / SDL_GamepadAxis 的逻辑顺序。这里不是 HID 编号。
SDL_BUTTON_NAMES = (
    "a", "b", "x", "y", "back", "guide", "start", "leftstick", "rightstick",
    "leftshoulder", "rightshoulder", "dpup", "dpdown", "dpleft", "dpright",
    "misc1", "paddle1", "paddle2", "paddle3", "paddle4", "touchpad",
    "misc2", "misc3", "misc4", "misc5", "misc6",
)
SDL_AXIS_NAMES = ("leftx", "lefty", "rightx", "righty", "lefttrigger", "righttrigger")
_AXIS = {key: i for i, key in enumerate(SDL_AXIS_NAMES)}
_DIRECTIONS = {sign + name for sign in ("+", "-") for name in SDL_AXIS_NAMES[:4]}
_TARGETS = set(SDL_BUTTON_NAMES) | set(SDL_AXIS_NAMES[4:]) | _DIRECTIONS
_NEUTRAL = (0, 0, 0, 0, 0, 0)

# Valve 没有公布固定脉宽。仅在配置未声明结束延迟时使用可调默认值。
DEFAULT_PULSE_MS = 20
RELEASE_MS = 33
_MS = 1_000_000
_SOURCES = set(SDL_BUTTON_NAMES) | set(SDL_AXIS_NAMES[4:])
_KINDS = {"full", "soft", "start", "release", "long", "double", "chord"}


@dataclass(slots=True)
class _Interval:
    start: int
    end: int | None = None
    cycle: int = 0


class _Track:
    """单个激活器的输出队列。按下和抬起都应用起始延迟。"""

    def __init__(self, rule: dict, pulse_ms: int):
        self.rule = rule
        self.kind = rule["kind"]
        self.targets = tuple(rule["targets"])
        self.delay = rule.get("delay_start", 0) * _MS
        self.extra = rule.get("delay_end", 0) * _MS
        self.repeat = rule.get("repeat_ms", 0) * _MS
        self.width = self.extra or pulse_ms * _MS
        self.cycle = rule.get("cycle", False)
        self.toggle = rule.get("toggle", False)
        self.interruptible = rule.get("interruptible", True)
        self.active = False
        self.intervals: deque[_Interval] = deque()
        self.pending: deque[int] = deque()
        self.until = self.ready = self.index = 0
        self.chord = False

    def tap(self, now: int) -> None:
        if self.toggle:
            self._change(now)
        else:
            self.pending.append(now + self.delay)

    def hold(self, active: bool, now: int) -> None:
        if active != self.active:
            self.active = active
            if active or not self.toggle:
                self._change(now)

    def _change(self, now: int) -> None:
        due = now + self.delay
        if self.intervals and self.intervals[-1].end is None:
            self.intervals[-1].end = due + self.extra
        else:
            self.intervals.append(_Interval(due, cycle=self.index))
            self.index += 1

    def _emit(self, output: set[str], index: int) -> None:
        if self.cycle and self.targets:
            # 混合序列的键鼠动作占用一个位置，但只由 Steam 发送。
            key = self.targets[index % len(self.targets)]
            if key:
                output.add(key)
        else:
            output.update(self.targets)

    def sample(self, output: set[str], now: int) -> None:
        if self.until and now >= self.until:
            self.until = 0
            # 以实际发出释放状态的时刻为准，跳帧也要隔开相邻短按。
            self.ready = now + RELEASE_MS * _MS
        if self.pending and not self.until and now >= max(self.pending[0], self.ready):
            self.pending.popleft()
            self.until = now + self.width
            self.index += 1
        if self.until:
            self._emit(output, self.index - 1)
        while self.intervals and self.intervals[0].end is not None and now >= self.intervals[0].end:
            self.intervals.popleft()
        for interval in self.intervals:
            if interval.start > now:
                break
            index = interval.cycle
            if self.repeat:
                count, offset = divmod(now - interval.start, self.repeat)
                index += count
                self.index = max(self.index, index + 1)
                if 2 * offset >= self.repeat:
                    continue
            self._emit(output, index)


class _Source:
    """按同一实体来源判定长按、双击和互斥关系，不能用已合并的目标键判断。"""

    def __init__(self, rules: list[dict], pulse_ms: int):
        self.tracks = [_Track(r, pulse_ms) for r in rules]
        self.double_window = max((r.get("double_ms", 200) * _MS for r in rules
                                  if r["kind"] == "double"), default=0)
        self.has_long = any(r["kind"] == "long" for r in rules)
        self.down = False
        self.pressed = 0
        self.second: int | None = None
        self.deadline: int | None = None
        self.interrupted = False

    def _deferred_tap(self, now: int) -> None:
        for track in self.tracks:
            if track.interruptible and track.kind in {"full", "soft", "release"}:
                track.tap(now)

    def update(self, down: bool, buttons: set[str], now: int, output: set[str]) -> None:
        rising, falling = down and not self.down, self.down and not down
        if self.deadline is not None and now >= self.deadline:
            self._deferred_tap(now)
            self.deadline = None
        if rising:
            self.second = now - self.pressed if self.deadline is not None else None
            self.deadline = None
            self.pressed = now
            self.interrupted = self.second is not None
        self.down = down
        elapsed = now - self.pressed

        for track in self.tracks:
            rule = track.rule
            if track.kind == "start" and rising:
                track.tap(now)
            elif track.kind == "chord":
                if rising:
                    track.chord = rule["chord"] in buttons
                track.chord = track.chord and down and rule["chord"] in buttons
                track.hold(track.chord, now)
            elif track.kind == "long":
                threshold = rule.get("long_ms", 500) * _MS
                if (down or falling) and elapsed >= threshold:
                    # 阈值可能恰好落在最后两个采样之间，此时也不能误发短按。
                    self.interrupted = True
                    track.hold(True, self.pressed + threshold)
                if falling:
                    track.hold(False, now)
            elif track.kind == "double":
                active = self.second is not None and self.second < rule.get("double_ms", 200) * _MS
                track.hold(down and active, now)

        # 双击判定从第一次按下开始；短击先松开时，等窗口关闭再发单击。
        if falling and not self.interrupted and elapsed < self.double_window:
            self.deadline = self.pressed + self.double_window
        for track in self.tracks:
            wait = track.interruptible and (self.interrupted or self.deadline is not None)
            if track.kind == "release" and falling and not wait:
                track.tap(now)
            elif track.kind in {"full", "soft"}:
                defer = track.interruptible and (self.has_long or elapsed < self.double_window)
                if falling and not wait and track.interruptible and not track.active:
                    track.tap(now)
                track.hold(down and not wait and not defer, now)
            track.sample(output, now)


class PulseMapper:
    """单个设备的运行时状态。更换设备、断开或退出时调用 reset 并发送中性帧。"""

    def __init__(self, bindings: Iterable[tuple[str, str, bool]], *,
                 effects: Iterable[dict] = (), pulse_ms: int = DEFAULT_PULSE_MS) -> None:
        if type(pulse_ms) is not int or not 20 <= pulse_ms <= 500:
            raise ValueError("瞬发时长应为 20 到 500 毫秒")
        self._pulse_ms = pulse_ms
        self._targets: dict[str, str] = {}
        self._rules: dict[str, list[dict]] = {}
        for source, target, start_press in bindings:
            if source in self._targets or source in self._rules or type(start_press) is not bool:
                raise ValueError("重复的按键来源或无效的触发方式")
            if source in SDL_AXIS_NAMES[:4]:
                if start_press or target not in SDL_AXIS_NAMES[:4]:
                    raise ValueError("无效的摇杆轴映射")
            elif source not in _SOURCES or target not in _TARGETS:
                raise ValueError("无效的按键映射")
            if start_press:
                self._rules[source] = [{"kind": "start", "targets": (target,)}]
            else:
                self._targets[source] = target
        for rule in effects:
            source = rule["source"]
            if (source not in _SOURCES or rule["kind"] not in _KINDS
                    or any(t and t not in _TARGETS for t in rule["targets"])
                    or (rule["kind"] == "chord" and rule.get("chord") not in _SOURCES)):
                raise ValueError("无效的激活器映射")
            self._rules.setdefault(source, []).append(rule)
        self.reset()

    def reset(self, *, wait_release: bool = False) -> tuple[frozenset[str], tuple[int, ...]]:
        """清空所有状态。连接时可等待首帧按住的动作键松开，防止误触宏。"""
        self._sources = {src: _Source(rules, self._pulse_ms) for src, rules in self._rules.items()}
        self._waiting = set(self._sources) if wait_release else set()
        return frozenset(), _NEUTRAL

    def update(
        self, buttons: frozenset[str], axes: tuple[int, ...], now: float | None = None,
    ) -> tuple[frozenset[str], tuple[int, ...]]:
        """时间为单调时钟秒数。摇杆为有符号 16 位，扳机为 SDL 的 0..32767。"""
        if len(axes) != len(SDL_AXIS_NAMES):
            raise ValueError("需要六个 SDL 手柄轴")
        now_ns = time.monotonic_ns() if now is None else round(now * 1_000_000_000)
        down = set(buttons)
        output = {key for key in buttons if key.startswith("paddle")}
        values = [0] * len(SDL_AXIS_NAMES)
        for i, source in enumerate(SDL_AXIS_NAMES):
            target = self._targets.get(source, source)
            if i < 4:
                values[_AXIS[target]] = axes[i]
                continue
            if axes[i] >= 16384:
                down.add(source)
            if target in SDL_AXIS_NAMES[4:] and (source in self._targets or source not in self._sources):
                j = _AXIS[target]
                values[j] = max(values[j], axes[i])
            elif source not in self._sources and source in down:
                output.add(target)

        for source in buttons:
            if source not in self._sources:
                output.add(self._targets.get(source, source))
        self._waiting.intersection_update(down)
        for source, group in self._sources.items():
            if source not in self._waiting:
                group.update(source in down, down, now_ns, output)

        # 在所有来源合并后再投影到轴，避免数字方向取决于集合遍历顺序。
        for i, axis in enumerate(SDL_AXIS_NAMES):
            if i >= 4:
                if axis in output:
                    output.remove(axis)
                    values[i] = 32767
            else:
                positive, negative = "+" + axis, "-" + axis
                if positive in output or negative in output:
                    values[i] = (0 if positive in output and negative in output else
                                 32767 if positive in output else -32768)
                    output.discard(positive)
                    output.discard(negative)
        return frozenset(output), tuple(values)
