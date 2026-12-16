"""从 Steam 有序 VDF 读取单个物理键的激活器，保留重复项及其触发顺序。"""

from __future__ import annotations

from collections.abc import Callable, Iterator

from core.vdf_converter import VdfNode


_KINDS = {
    "full_press": "full", "start_press": "start", "release": "release",
    "release_press": "release", "long_press": "long", "double_press": "double",
    "chord": "chord", "chord_press": "chord", "soft_press": "soft",
}
_TIMES = {
    "delay_start": "delay_start", "delay_end": "delay_end",
    "long_press_time": "long_ms", "double_tap_time": "double_ms",
}
_FLAGS = {
    "toggle": "toggle", "cycle": "cycle",
    # Steam 导出的 VDF 使用 interruptable。
    "interruptable": "interruptible", "interruptible": "interruptible",
}
# Steam 配置面板的 k_eGamepadButtonBitMask，键为位序，不是 SDL 按钮编号。
_CHORD_BITS = {
    0: "right_trigger", 1: "left_trigger", 2: "right_bumper", 3: "left_bumper",
    4: "button_y", 5: "button_b", 6: "button_x", 7: "button_a",
    8: "dpad_north", 9: "dpad_east", 10: "dpad_west", 11: "dpad_south",
    12: "button_menu", 14: "button_escape",
    15: "button_back_left", 16: "button_back_right",
    22: "left_joystick", 26: "right_joystick",
    41: "button_back_left_upper", 42: "button_back_right_upper",
}


def _items(node: VdfNode, name: str) -> Iterator[tuple[str, str | VdfNode]]:
    for key, group in node:
        if key.casefold() == name and isinstance(group, list):
            yield from group


def _chord_source(value: str, resolve_source: Callable[[str], str]) -> str:
    if value.isdecimal():
        mask = int(value)
        if mask.bit_count() != 1:
            return ""
        value = _CHORD_BITS.get(mask.bit_length() - 1, "")
    return resolve_source(value.casefold()) if value else ""


def _settings(kind: str, node: VdfNode, resolve_source: Callable[[str], str]) -> dict:
    settings = {}
    for key, value in _items(node, "settings"):
        key = key.casefold()
        if not isinstance(value, str):
            raise ValueError("激活器设置格式无效")
        settings[key] = value.strip()
    effect = {"kind": kind}
    for key, value in settings.items():
        if key in _TIMES:
            if not value.isdecimal():
                raise ValueError(f"无效的时间参数 {key}")
            effect[_TIMES[key]] = int(value)
        elif key in _FLAGS:
            if value not in {"0", "1"}:
                raise ValueError(f"无效的开关 {key}")
            effect[_FLAGS[key]] = value == "1"
        elif key in {"chord_button", "button_mask"}:
            if kind != "chord" and value not in {"", "0"}:
                raise ValueError("未支持此激活器的修饰键条件")
        elif key in {"hold_repeats", "repeat_rate"}:
            continue
        elif key.startswith("haptic_"):
            continue  # 振动不是手柄按键输出。
        elif value not in {"", "0"}:
            raise ValueError(f"未支持的激活器选项 {key}")
    # 很多普通按压也保存了 repeat_rate，只有开启 hold_repeats 才能连发。
    repeat = settings.get("hold_repeats", "0")
    if repeat not in {"0", "1"}:
        raise ValueError("连发开关无效")
    if repeat == "1":
        rate = settings.get("repeat_rate", "100")
        if not rate.isdecimal() or int(rate) == 0:
            raise ValueError("连发间隔无效")
        effect["repeat_ms"] = int(rate)
    if kind == "chord":
        selector = settings.get("button_mask") or settings.get("chord_button", "")
        chord = _chord_source(selector, resolve_source)
        if not chord:
            raise ValueError("未能识别组合键的单个修饰键")
        effect["chord"] = chord
    return effect


def parse_activators(
    body: VdfNode,
    resolve_target: Callable[[str], str],
    resolve_source: Callable[[str], str],
) -> tuple[tuple[dict, ...], tuple[str, ...]]:
    """解析激活器和提示，供静态转换识别并跳过时序、宏和混合绑定。"""
    effects = []
    warnings = []
    for name, node in _items(body, "activators"):
        kind = _KINDS.get(name.casefold())
        if not kind or not isinstance(node, list):
            warnings.append(f"未支持的激活器 {name}")
            continue
        try:
            effect = _settings(kind, node, resolve_source)
        except ValueError as exc:
            warnings.append(str(exc))
            continue
        targets = []
        for key, binding in _items(node, "bindings"):
            if key.casefold() != "binding" or not isinstance(binding, str):
                warnings.append("无效的按键绑定")
                continue
            parts = binding.partition(",")[0].split()
            command = parts[0].casefold() if parts else ""
            if command in {"game_action", "game_action_analog"} and len(parts) == 3:
                target = resolve_target(parts[2].casefold())
            elif command == "xinput_button" and len(parts) == 2:
                target = resolve_target(parts[1])
            elif command.startswith(("key_", "mouse_")):
                warnings.append("键鼠")
                targets.append("")
                continue
            else:
                target = ""
            if not target:
                warnings.append(f"未支持的按键绑定 {command}")
                if effect.get("cycle"):
                    targets.append("")
                continue
            targets.append(target)
        if targets:
            effect["targets"] = tuple(targets) if effect.get("cycle") else tuple(filter(None, targets))
            effects.append(effect)
    return tuple(effects), tuple(dict.fromkeys(warnings))
