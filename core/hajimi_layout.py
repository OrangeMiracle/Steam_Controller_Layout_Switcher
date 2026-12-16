"""从 Steam 当前布局的基础预设生成静态 SDL 映射。"""

from __future__ import annotations

from dataclasses import dataclass

from core.hajimi_activators import parse_activators
from core.hajimi_devices import SDL_DEFAULT_BINDINGS, render_sdl_mappings
from core.vdf_converter import (
    SIAPI_ACTION_TO_XINPUT, VdfNode, _find_child_node, _find_child_str, parse_vdf_ordered_tree,
)

STATIC_LIMITS = "切换器无法让按键自动弹起或执行宏。"

# Steam 的输入名描述物理位置。原始按钮编号只由设备描述提供。
_PADDLES = {
    "button_back_left_upper": "paddle2", "button_back_right_upper": "paddle1",
    "button_back_left": "paddle4", "button_back_right": "paddle3",
}
_BUTTONS = {
    "left_joystick": "leftstick", "right_joystick": "rightstick",
    "left_trigger": "lefttrigger", "right_trigger": "righttrigger",
    **_PADDLES, "button_escape": "start", "button_menu": "back",
    "left_bumper": "leftshoulder", "right_bumper": "rightshoulder",
    **{f"button_{key}": key for key in "abxy"},
    "dpad_north": "dpup", "dpad_south": "dpdown",
    "dpad_west": "dpleft", "dpad_east": "dpright",
}
_XINPUT = {
    **{key: key for key in "abxy"},
    "start": "start", "select": "back", "back": "back", "guide": "guide",
    "joystick_left": "leftstick", "joystick_right": "rightstick",
    "shoulder_left": "leftshoulder", "shoulder_right": "rightshoulder",
    "trigger_left": "lefttrigger", "trigger_right": "righttrigger",
    **{f"dpad_{key}": f"dp{key}" for key in ("up", "down", "left", "right")},
}
for _side, _prefix in (("left", "l"), ("right", "r")):
    for _direction, _sign, _axis in (("up", "-", "y"), ("down", "+", "y"),
                                      ("left", "-", "x"), ("right", "+", "x")):
        _XINPUT[f"{_prefix}stick_{_direction}"] = f"{_sign}{_side}{_axis}"

_LABELS = {
    "paddle2": "L4", "paddle1": "R4", "paddle4": "L5", "paddle3": "R5",
    "leftstick": "L3", "rightstick": "R3", "lefttrigger": "LT", "righttrigger": "RT",
    "leftshoulder": "LB", "rightshoulder": "RB", "dpup": "↑", "dpdown": "↓",
    "dpleft": "←", "dpright": "→", "back": "Back", "start": "Start",
}
_STICKS = {"joystick": "left", "left_joystick": "left", "right_joystick": "right"}
_TRIGGERS = {"left_trigger": "lefttrigger", "right_trigger": "righttrigger"}


@dataclass(frozen=True)
class LayoutConversion:
    title: str
    mapping: str
    converted: int
    paddles: tuple[str, ...]
    warnings: tuple[str, ...]
    controller_type: str = ""

    def summary(self) -> str:
        return "\n".join((
            f"「{self.title}」静态 SDL 映射，已转换 {self.converted} 项。",
            "    ".join(self.paddles),
            STATIC_LIMITS,
            *self.warnings,
        ))


def _groups(node: VdfNode, key: str) -> list[VdfNode]:
    return [value for field, value in node if field.casefold() == key and isinstance(value, list)]


def _base_preset(root: VdfNode) -> tuple[VdfNode, bool]:
    presets = _groups(root, "preset")
    if len(presets) == 1:
        return presets[0], False
    # SDL 映射无法随游戏内动作集或模式层切换，绝不将多个预设合并。
    for field, value in (("name", "fnr_controls"), ("id", "0"), ("name", "default")):
        matches = [p for p in presets if _find_child_str(p, field).casefold() == value]
        if len(matches) == 1:
            return matches[0], True
    raise ValueError("无法确定当前布局的基础预设。")


def _target(action: str) -> str:
    command = SIAPI_ACTION_TO_XINPUT.get(action, action)
    return _XINPUT.get(command.removeprefix("xinput_button ").casefold(), "")


def _direct_target(effects: tuple[dict, ...], warnings: tuple[str, ...]) -> str:
    """仅单个普通或开始按压支持静态映射。不得把宏或混合绑定摊平。"""
    if warnings or len(effects) != 1:
        return ""
    effect = effects[0]
    if effect["kind"] not in {"full", "start"} or len(effect["targets"]) != 1:
        return ""
    if any(effect.get(k) for k in ("delay_start", "delay_end", "toggle", "repeat_ms", "cycle")):
        return ""
    return effect["targets"][0]


def _axis_targets(group: VdfNode, slot: str, preset: str) -> dict[str, str]:
    """摇杆和扳机的连续轴只转换方向归属，曲线、死区等仍由设备处理。"""
    actions = _find_child_node(group, "gameactions") or []
    action = _find_child_str(actions, preset).casefold()
    settings = _find_child_node(group, "settings") or []
    if slot in _STICKS:
        side = _STICKS[slot]
        dest = {"left_analog_controls": "left", "right_analog_controls": "right"}.get(action)
        if not actions:
            output = _find_child_str(settings, "output_joystick")
            dest = {"": side, "0": "left", "1": "right"}.get(output)
        return {side + axis: dest + axis for axis in "xy"} if dest else {}
    source = _TRIGGERS[slot]
    target = _target(action) if actions else {
        "1": "lefttrigger", "2": "righttrigger",
    }.get(_find_child_str(settings, "output_trigger"))
    return {source: target} if target in _TRIGGERS.values() else {}


def _bindings(overrides: dict[str, str]) -> list[tuple[str, str]]:
    """普通键替换原输出，背键同时保留原始 paddle 供 SDL 轮询。"""
    pairs = []
    for key, source in SDL_DEFAULT_BINDINGS:
        target = overrides.get(key, key)
        pairs.append((target, source))
        if key in _PADDLES.values() and target != key:
            pairs.append((key, source))
    # SDL 取第一个非零轴值，数字键驱动的轴优先于可能有轻微漂移的摇杆。
    pairs.sort(key=lambda pair: pair[1].startswith("a"))
    return pairs


def convert_layout(text: str) -> LayoutConversion:
    roots = _groups(parse_vdf_ordered_tree(text.lstrip("\ufeff")), "controller_mappings")
    if len(roots) != 1:
        raise ValueError("当前布局不是有效的 Steam 手柄配置。")
    root = roots[0]
    controller_type = _find_child_str(root, "controller_type").casefold()
    if controller_type not in {"controller_triton", "controller_neptune"}:
        raise ValueError("当前布局不适用于二代 Steam Controller。")
    title = " ".join(_find_child_str(root, "title").split()) or "Steam 当前布局"
    preset, multiple = _base_preset(root)
    name = _find_child_str(preset, "name")
    groups = _groups(root, "group")
    changes: dict[str, str] = {}
    notes: dict[str, list[str]] = {}
    seen = set()
    slots = set()
    warnings = ["只转换基础预设，无法动态切换动作集。"] if multiple else []

    def assign(source: str, target: str) -> None:
        if source in seen:
            raise ValueError("当前布局有重复的物理按键绑定。")
        seen.add(source)
        if target:
            changes[source] = target

    for gid, state in _find_child_node(preset, "group_source_bindings") or []:
        spec = state.casefold().split() if isinstance(state, str) else []
        if len(spec) != 2 or spec[1] != "active":
            continue
        slot = spec[0]
        matches = [g for g in groups if _find_child_str(g, "id") == gid]
        if len(matches) != 1 or slot in slots:
            raise ValueError("当前布局的启用组缺失或存在冲突。")
        slots.add(slot)
        group = matches[0]
        mode = _find_child_str(group, "mode").casefold()
        settings = _find_child_node(group, "settings") or []
        if _find_child_str(settings, "layer", "0") != "0":
            notes.setdefault("其他绑定", []).append("动作层")
            continue
        axes = {}
        if (slot in _STICKS and mode == "joystick_move") or (slot in _TRIGGERS and mode == "trigger"):
            axes = _axis_targets(group, slot, name)
            for source, target in axes.items():
                assign(source, target)
        elif (slot, mode) not in {("switch", "switches"), ("button_diamond", "four_buttons"),
                                  ("dpad", "dpad")}:
            notes.setdefault("其他绑定", []).append(slot)
            continue
        for key, body in _find_child_node(group, "inputs") or []:
            if not isinstance(body, list):
                continue
            key = key.casefold()
            source = _BUTTONS.get(key)
            if key == "click" and slot in _STICKS:
                source = _STICKS[slot] + "stick"
            elif key == "click" and slot in _TRIGGERS:
                source = _TRIGGERS[slot]
            if not source:
                notes.setdefault("其他绑定", []).append(key)
                continue
            rules, issues = parse_activators(body, _target, _BUTTONS.get)
            target = _direct_target(rules, issues)
            label = _LABELS.get(source, source.upper())
            if source in axes:
                if target == axes[source] and rules[0]["kind"] == "full":
                    continue
                # 同一扳机可以有连续轴输出及额外按压动作。
                if source not in _TRIGGERS.values():
                    notes.setdefault("其他绑定", []).append(label + " 段落")
                    continue
            elif target:
                assign(source, target)
                if rules[0]["kind"] == "start":
                    notes.setdefault("瞬发", []).append(label)
                continue
            else:
                assign(source, "")
            for issue in issues:
                if issue == "键鼠":
                    notes.setdefault("键鼠", []).append(label)
                else:
                    warnings.append(f"{label} {issue}。")
            if any(any(rule["targets"]) for rule in rules):
                if source in axes:
                    warnings.append(f"{label} 仅转换连续轴，未应用额外按压动作。")
                else:
                    notes.setdefault("复杂绑定", []).append(label)
            elif not issues:
                notes.setdefault("其他绑定", []).append(label)

    if not seen:
        raise ValueError("当前预设没有可识别的启用按键组。")
    paddles = []
    for source in _PADDLES.values():
        key = _LABELS[source]
        dest = changes.get(source, "")
        label = _LABELS.get(dest, dest.upper()) if dest else (
            "未转换" if source in seen else "默认"
        )
        paddles.append(f"{key}→{label}")
    for note, keys in notes.items():
        if note == "瞬发":
            warnings.append("、".join(keys) + " 的瞬发按普通按压映射，松开实体键时释放。")
        elif note == "复杂绑定":
            warnings.append("、".join(keys) + " 的复杂绑定未转换，保留原键。")
        elif note == "键鼠":
            warnings.append("、".join(keys) + " 的键鼠绑定未转换，仍由 Steam 处理。")
        else:
            warnings.append(f"{len(keys)} 项{note}未转换，保留基本操作。")
    mapping = render_sdl_mappings(_bindings(changes))
    return LayoutConversion(title, mapping, len(changes), tuple(paddles), tuple(warnings),
                            controller_type)
