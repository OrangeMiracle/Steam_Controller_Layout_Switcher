"""通用 SIAPI/多方案 -> 纯 XInput 原地 AST 外科手术转换与安全部署器 (core/vdf_converter.py — v1.2)。

最高安全红线：
严禁向 2622380 或 413080 目录写入、覆盖或删除任何文件！所有写盘入口内置双重硬编码断言拦截。
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import time
from typing import Optional, Union

from core.steam_scanner import (
    _resolve_localized_field,
    detect_vdf_is_siapi,
    parse_text_vdf_dict,
    tokenize_text_vdf,
)

PROTECTED_APP_IDS = frozenset({"2622380", "413080"})
MAX_BACKUP_COUNT = 3
PROXY_MARKER_FILENAME = ".sc_proxy_marker"
DEFAULT_TRITON_CONTROLLER_CAPS = "1096925183"

# 2622380 (ELDEN RING NIGHTREIGN) fnr_controls 及通用标准手柄 SIAPI 动作 -> 纯 XInput 按钮映射表
SIAPI_ACTION_TO_XINPUT: dict[str, str] = {
    # fnr_controls 16 个核心动作
    "pad_r_down": "xinput_button A",
    "pad_r_right": "xinput_button B",
    "pad_r_left": "xinput_button X",
    "pad_r_up": "xinput_button Y",
    "pad_l_up": "xinput_button DPAD_UP",
    "pad_l_down": "xinput_button DPAD_DOWN",
    "pad_l_left": "xinput_button DPAD_LEFT",
    "pad_l_right": "xinput_button DPAD_RIGHT",
    "pad_l_trigger": "xinput_button TRIGGER_LEFT",
    "pad_r_trigger": "xinput_button TRIGGER_RIGHT",
    "pad_c_right": "xinput_button start",
    "pad_c_left": "xinput_button select",
    "pad_l_shoulder": "xinput_button shoulder_left",
    "pad_r_shoulder": "xinput_button shoulder_right",
    "pad_l_thumb": "xinput_button JOYSTICK_LEFT",
    "pad_r_thumb": "xinput_button JOYSTICK_RIGHT",
    # 通用标准手柄 SIAPI 别名
    "button_a": "xinput_button A",
    "south": "xinput_button A",
    "button_b": "xinput_button B",
    "east": "xinput_button B",
    "button_x": "xinput_button X",
    "west": "xinput_button X",
    "button_y": "xinput_button Y",
    "north": "xinput_button Y",
    "dpad_up": "xinput_button DPAD_UP",
    "dpad_down": "xinput_button DPAD_DOWN",
    "dpad_left": "xinput_button DPAD_LEFT",
    "dpad_right": "xinput_button DPAD_RIGHT",
    "left_trigger": "xinput_button TRIGGER_LEFT",
    "ltrigger": "xinput_button TRIGGER_LEFT",
    "lt": "xinput_button TRIGGER_LEFT",
    "l2": "xinput_button TRIGGER_LEFT",
    "ds_left_2": "xinput_button TRIGGER_LEFT",
    "right_trigger": "xinput_button TRIGGER_RIGHT",
    "rtrigger": "xinput_button TRIGGER_RIGHT",
    "rt": "xinput_button TRIGGER_RIGHT",
    "r2": "xinput_button TRIGGER_RIGHT",
    "ds_right_2": "xinput_button TRIGGER_RIGHT",
    "left_bumper": "xinput_button shoulder_left",
    "lbumper": "xinput_button shoulder_left",
    "left_shoulder": "xinput_button shoulder_left",
    "lb": "xinput_button shoulder_left",
    "l1": "xinput_button shoulder_left",
    "right_bumper": "xinput_button shoulder_right",
    "rbumper": "xinput_button shoulder_right",
    "right_shoulder": "xinput_button shoulder_right",
    "rb": "xinput_button shoulder_right",
    "r1": "xinput_button shoulder_right",
    "left_stick_click": "xinput_button JOYSTICK_LEFT",
    "lstick_click": "xinput_button JOYSTICK_LEFT",
    "lthumb": "xinput_button JOYSTICK_LEFT",
    "l3": "xinput_button JOYSTICK_LEFT",
    "right_stick_click": "xinput_button JOYSTICK_RIGHT",
    "rstick_click": "xinput_button JOYSTICK_RIGHT",
    "rthumb": "xinput_button JOYSTICK_RIGHT",
    "r3": "xinput_button JOYSTICK_RIGHT",
    "start": "xinput_button start",
    "select": "xinput_button select",
    "back": "xinput_button select",
    "view": "xinput_button select",
}

VdfNode = list[tuple[str, Union[str, "VdfNode"]]]

_GAME_ACTION_PREFIX_RE = re.compile(
    r"^\s*game_action(?:_analog)?\s+[^,\s]+\s+([^,\s]+)\s*(,.*)?$",
    re.IGNORECASE,
)
_BINDING_STR_RE = re.compile(r'"binding"\s+"([^"]*)"')
_SIAPI_ACTION_SET_SUBTREES = frozenset({"stickpadgyro", "analogtrigger", "button"})
_CONVERTIBLE_GAMEACTION_GROUP_MODES = frozenset({
    "joystick_move",
    "mouse_joystick",
    "joystick_mouse",
    "trigger",
    "dpad",
    "four_buttons",
    "switches",
})


def assert_target_writable(
    target_app_id: str,
    dest_path: str = "",
    source_path: str = "",
) -> None:
    """最高安全红线硬拦截：绝不允许针对 2622380 或 413080 进行任何写操作。"""
    tid = str(target_app_id or "").strip()
    if not tid:
        raise ValueError("目标 AppID 不能为空。")
    if tid.casefold() in PROTECTED_APP_IDS:
        raise PermissionError(
            f"安全红线硬拦截：严禁修改或覆盖受保护的源配置目录 ({tid})！"
        )
    if any(sep in tid for sep in ("/", "\\", "..", ":")):
        raise PermissionError(f"非法目标 AppID 路径字符: {tid}")

    if dest_path:
        norm_dest = os.path.normcase(os.path.abspath(dest_path))
        for pid in PROTECTED_APP_IDS:
            protected_seg = os.path.normcase(f"{os.sep}config{os.sep}{pid}{os.sep}")
            protected_end = os.path.normcase(f"{os.sep}config{os.sep}{pid}")
            if protected_seg in norm_dest or norm_dest.endswith(protected_end):
                raise PermissionError(
                    f"安全红线硬拦截：目标路径命中受保护目录 ({pid}): {dest_path}"
                )
        if source_path:
            norm_src = os.path.normcase(os.path.abspath(source_path))
            if norm_dest == norm_src:
                raise PermissionError("安全红线硬拦截：目标路径不能与源配置文件相同！")


def parse_vdf_ordered_tree(text: str) -> VdfNode:
    """将文本 VDF 解析为保留全部同名节点顺序的有序 AST 树。"""
    tokens = tokenize_text_vdf(text)
    idx = 0
    total = len(tokens)

    def _parse_list() -> VdfNode:
        nonlocal idx
        items: VdfNode = []
        while idx < total:
            tok = tokens[idx]
            idx += 1
            if tok == "}":
                break
            if tok == "{":
                _parse_list()
                continue
            key = tok
            if idx >= total:
                break
            nxt = tokens[idx]
            if nxt == "{":
                idx += 1
                items.append((key, _parse_list()))
            elif nxt == "}":
                break
            else:
                idx += 1
                items.append((key, nxt))
        return items

    return _parse_list()


def _escape_vdf_str(val: str) -> str:
    return val.replace("\\", "\\\\").replace('"', '\\"')


def format_vdf_ordered_tree(tree: VdfNode, indent: int = 0) -> str:
    """将有序 VDF AST 树格式化为标准 Valve Tab 缩进 VDF 文本。"""
    lines: list[str] = []
    prefix = "\t" * indent
    for key, val in tree:
        ek = _escape_vdf_str(key)
        if isinstance(val, list):
            lines.append(f'{prefix}"{ek}"')
            lines.append(f"{prefix}{{")
            if val:
                lines.append(format_vdf_ordered_tree(val, indent + 1))
            lines.append(f"{prefix}}}")
        else:
            ev = _escape_vdf_str(str(val))
            lines.append(f'{prefix}"{ek}"\t\t"{ev}"')
    return "\n".join(lines)


def _find_child_node(node: VdfNode, key: str) -> VdfNode | None:
    k_low = key.casefold()
    for k, v in node:
        if k.casefold() == k_low and isinstance(v, list):
            return v
    return None


def _find_child_str(node: VdfNode, key: str, default: str = "") -> str:
    k_low = key.casefold()
    for k, v in node:
        if k.casefold() == k_low and isinstance(v, str):
            return v
    return default


def normalize_xinput_binding_2commas(raw_binding: str) -> str:
    """将 xinput_button 绑定严格规范化为 Valve 原生 2 逗号 3 段格式。

    例如：
    - "xinput_button JOYSTICK_LEFT, 点击左摇杆, , " -> "xinput_button JOYSTICK_LEFT, , "
    - "xinput_button JOYSTICK_RIGHT" -> "xinput_button JOYSTICK_RIGHT, , "
    - "xinput_button TRIGGER_LEFT, 左扳机键, " -> "xinput_button TRIGGER_LEFT, 左扳机键, "
    绝不允许出现 3 个逗号（会导致 Steam C++ 解析器创建数字绑定失败）。
    """
    stripped = raw_binding.strip()
    if not stripped.casefold().startswith("xinput_button "):
        return raw_binding

    parts = raw_binding.split(",")
    tokens = parts[0].strip().split()
    if len(tokens) < 2:
        return raw_binding
    cmd_part = f"xinput_button {tokens[1]}"

    # 若出现 >=4 段（3 逗号，源自 SIAPI 4 段后缀拼接残留），清空冗余 SIAPI 动作描述段
    if len(parts) >= 4:
        return f"{cmd_part}, , "

    label_part = parts[1].strip() if len(parts) >= 2 else ""
    icon_part = parts[2].strip() if len(parts) >= 3 else ""
    if not label_part and not icon_part:
        return f"{cmd_part}, , "
    return f"{cmd_part}, {label_part}, {icon_part}"


def _convert_binding_value(raw_binding: str) -> str:
    """将单条 binding 字符串中的 SIAPI game_action(_analog) 精确替换为严格 2 逗号 XInput 绑定。"""
    m = _GAME_ACTION_PREFIX_RE.match(raw_binding)
    if not m:
        if "game_action" in raw_binding.casefold():
            raise ValueError(f"检测到无法识别的 SIAPI 动作语法: {raw_binding}")
        return normalize_xinput_binding_2commas(raw_binding)

    act_name = m.group(1).strip().casefold()
    xinput_cmd = SIAPI_ACTION_TO_XINPUT.get(act_name)
    if not xinput_cmd:
        raise ValueError(f"暂不支持无损映射为通用 XInput 的专属 SIAPI 动作名: {act_name}")
    return f"{xinput_cmd}, , "


_NON_EMPTY_GA_CHECK_RE = re.compile(
    r'"gameactions"\s*\{\s*"[^"\r\n]+"', re.IGNORECASE | re.DOTALL
)
_GROUP_MODE_FIELD_RE = re.compile(r'"mode"\s+"([^"]+)"', re.IGNORECASE)


def inspect_vdf_xinput_compat(
    vdf_path_or_text: str, *, is_text: bool = False
) -> tuple[bool, bool]:
    """零 AST 零大对象分配快速探测 VDF 配置文件的 (original_is_siapi, can_auto_xinput)。"""
    if is_text:
        text = vdf_path_or_text
    else:
        if not vdf_path_or_text or not os.path.isfile(vdf_path_or_text):
            return (False, False)
        try:
            with open(vdf_path_or_text, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            return (False, False)

    if '"controller_mappings"' not in text:
        return (False, False)

    orig_siapi = detect_vdf_is_siapi(text)
    if not orig_siapi:
        return (False, True)

    # 1. 检查所有含 game_action 的 binding 是否均在通用 XInput 映射表中
    for m in _BINDING_STR_RE.finditer(text):
        bval = m.group(1)
        if "game_action" in bval.casefold():
            gm = _GAME_ACTION_PREFIX_RE.match(bval)
            if not gm:
                return (True, False)
            act_name = gm.group(1).strip().casefold()
            if act_name not in SIAPI_ACTION_TO_XINPUT:
                return (True, False)

    # 2. 零 AST 正则回溯检查含非空 gameactions 的 group 模式是否均可无损剥离/转为模拟摇杆或扳机
    for ga_m in _NON_EMPTY_GA_CHECK_RE.finditer(text):
        grp_pos = text.rfind('"group"', 0, ga_m.start())
        if grp_pos == -1:
            continue
        m_mode = _GROUP_MODE_FIELD_RE.search(text, grp_pos, ga_m.start())
        if m_mode:
            gmode = m_mode.group(1).strip().casefold()
            if gmode and gmode not in _CONVERTIBLE_GAMEACTION_GROUP_MODES:
                return (True, False)

    return (True, True)


def _clone_tree(node: VdfNode) -> VdfNode:
    out: VdfNode = []
    for k, v in node:
        if isinstance(v, list):
            out.append((k, _clone_tree(v)))
        else:
            out.append((k, v))
    return out


def _convert_inputs_tree(inputs_node: VdfNode, ensure_dpad_haptics: bool = False) -> VdfNode:
    """递归克隆并转换 group -> inputs 子树，保留所有 Start_Press / Full_Press / Long_Press / delay_start。"""
    converted_inputs: VdfNode = []
    for input_name, input_body in inputs_node:
        if not isinstance(input_body, list):
            converted_inputs.append((input_name, input_body))
            continue

        new_input_body: VdfNode = []
        for sub_k, sub_v in input_body:
            if sub_k == "activators" and isinstance(sub_v, list):
                new_activators: VdfNode = []
                for act_type, act_body in sub_v:
                    if not isinstance(act_body, list):
                        new_activators.append((act_type, act_body))
                        continue
                    new_act_body: VdfNode = []
                    has_settings = False
                    for ak, av in act_body:
                        if ak == "bindings" and isinstance(av, list):
                            new_bindings: VdfNode = []
                            for bk, bv in av:
                                if bk == "binding" and isinstance(bv, str):
                                    new_bindings.append((bk, _convert_binding_value(bv)))
                                elif isinstance(bv, list):
                                    new_bindings.append((bk, _clone_tree(bv)))
                                else:
                                    new_bindings.append((bk, bv))
                            new_act_body.append(("bindings", new_bindings))
                        elif ak == "settings" and isinstance(av, list):
                            has_settings = True
                            new_act_body.append(("settings", _clone_tree(av)))
                        elif isinstance(av, list):
                            new_act_body.append((ak, _clone_tree(av)))
                        else:
                            new_act_body.append((ak, av))

                    if ensure_dpad_haptics and not has_settings:
                        new_act_body.append(("settings", [("haptic_intensity", "1")]))
                    new_activators.append((act_type, new_act_body))
                new_input_body.append(("activators", new_activators))
            elif isinstance(sub_v, list):
                new_input_body.append((sub_k, _clone_tree(sub_v)))
            else:
                new_input_body.append((sub_k, sub_v))

        converted_inputs.append((input_name, new_input_body))
    return converted_inputs


def _make_default_trigger_click_input(is_left: bool) -> tuple[str, VdfNode]:
    btn = "TRIGGER_LEFT" if is_left else "TRIGGER_RIGHT"
    return (
        "click",
        [
            (
                "activators",
                [
                    (
                        "Full_Press",
                        [
                            (
                                "bindings",
                                [("binding", f"xinput_button {btn}, , ")],
                            ),
                            ("settings", [("haptic_intensity", "2")]),
                        ],
                    )
                ],
            ),
            ("disabled_activators", []),
        ],
    )


def _infer_trigger_side_is_left(
    group_id: str,
    slot_by_gid: dict[str, str],
    gameactions_node: Optional[VdfNode],
) -> bool:
    """准确推断一个 trigger group 属于左扳机 (True) 还是右扳机 (False)。"""
    slot = slot_by_gid.get(group_id, "").casefold()
    if "left_trigger" in slot:
        return True
    if "right_trigger" in slot:
        return False

    if gameactions_node:
        for _set_name, act_val in gameactions_node:
            if isinstance(act_val, str):
                av = act_val.casefold()
                if "l_trigger" in av or "left" in av or "abackward" in av or "l2" in av:
                    return True
                if "r_trigger" in av or "right" in av or "aforward" in av or "r2" in av:
                    return False
    return True


def _sanitize_legacy_action_sets(sets_node: VdfNode, *, is_layer: bool = False) -> VdfNode:
    """保留动作集/动作层名称以支持 controller_action add_layer/remove_layer，但彻底剥离 SIAPI 动作定义并置 legacy_set=1。"""
    sanitized: VdfNode = []
    for set_name, set_body in sets_node:
        if not isinstance(set_body, list):
            sanitized.append((set_name, set_body))
            continue
        new_body: VdfNode = []
        saw_legacy = False
        saw_set_layer = False
        for k, v in set_body:
            kl = k.casefold()
            if kl in _SIAPI_ACTION_SET_SUBTREES:
                continue
            if kl == "legacy_set":
                new_body.append(("legacy_set", "1"))
                saw_legacy = True
            elif kl == "set_layer":
                new_body.append(("set_layer", str(v) if isinstance(v, str) else "1"))
                saw_set_layer = True
            elif isinstance(v, list):
                new_body.append((k, _clone_tree(v)))
            else:
                new_body.append((k, v))
        if not saw_legacy:
            new_body.append(("legacy_set", "1"))
        if is_layer and not saw_set_layer:
            new_body.append(("set_layer", "1"))
        sanitized.append((set_name, new_body))
    return sanitized


def _convert_group_in_place(
    group_node: VdfNode,
    slot_by_gid: dict[str, str],
    active_gids: set[str],
) -> VdfNode:
    """原地转换单个 group 节点：转换 SIAPI 绑定、规范化 2 逗号 xinput_button、剥离 gameactions/virtual_mode、补齐模拟扳机。"""
    gid = _find_child_str(group_node, "id")
    mode = _find_child_str(group_node, "mode").strip()
    mode_low = mode.casefold()
    gameactions_node = _find_child_node(group_node, "gameactions")
    had_non_empty_gameactions = bool(gameactions_node and len(gameactions_node) > 0)
    is_active = gid in active_gids
    is_dpad_active = mode_low == "dpad" and is_active

    settings_node = _find_child_node(group_node, "settings")
    is_layer_group = bool(
        settings_node and _find_child_str(settings_node, "layer", "0") != "0"
    )

    is_trigger_needing_xinput = (
        mode_low == "trigger"
        and not is_layer_group
        and (
            had_non_empty_gameactions
            or (
                is_active
                and (
                    settings_node is None
                    or not _find_child_str(settings_node, "output_trigger")
                )
            )
        )
    )
    trig_is_left = (
        _infer_trigger_side_is_left(gid, slot_by_gid, gameactions_node)
        if mode_low == "trigger"
        else True
    )
    out_trig_val = "1" if trig_is_left else "2"

    new_group: VdfNode = []
    saw_inputs = False
    saw_settings = False

    for k, v in group_node:
        kl = k.casefold()
        if kl == "gameactions":
            # 彻底剥离所有 gameactions 块
            continue

        if kl == "mode" and isinstance(v, str):
            # 若原 SIAPI 摇杆使用了 joystick_mouse 等配合 SIAPI camera，但无绑定，保持 joystick_move
            if had_non_empty_gameactions and v.strip().casefold() == "mouse_joystick":
                new_group.append((k, "joystick_move"))
            else:
                new_group.append((k, v))
            continue

        if kl == "inputs" and isinstance(v, list):
            saw_inputs = True
            conv_inp = _convert_inputs_tree(
                v, ensure_dpad_haptics=(is_dpad_active and not is_layer_group)
            )
            if is_trigger_needing_xinput and len(conv_inp) == 0:
                conv_inp = [_make_default_trigger_click_input(trig_is_left)]
            new_group.append(("inputs", conv_inp))
            continue

        if kl == "settings" and isinstance(v, list):
            saw_settings = True
            new_settings: VdfNode = []
            saw_output_trigger = False
            saw_req_click = False
            saw_hap_override = False
            for sk, sv in v:
                skl = sk.casefold()
                if skl == "virtual_mode" and had_non_empty_gameactions:
                    continue
                if skl == "output_trigger":
                    saw_output_trigger = True
                elif skl == "requires_click":
                    saw_req_click = True
                elif skl == "haptic_intensity_override":
                    saw_hap_override = True
                new_settings.append(
                    (sk, _clone_tree(sv) if isinstance(sv, list) else sv)
                )

            if is_trigger_needing_xinput and not saw_output_trigger:
                new_settings.append(("output_trigger", out_trig_val))

            if is_dpad_active and not is_layer_group and had_non_empty_gameactions:
                if not saw_req_click:
                    new_settings.append(("requires_click", "0"))
                if not saw_hap_override:
                    new_settings.append(("haptic_intensity_override", "0"))

            if new_settings or is_layer_group:
                new_group.append(("settings", new_settings))
            continue

        if isinstance(v, list):
            new_group.append((k, _clone_tree(v)))
        else:
            new_group.append((k, v))

    if not saw_inputs and is_trigger_needing_xinput:
        new_group.append(("inputs", [_make_default_trigger_click_input(trig_is_left)]))

    if not saw_settings:
        if is_trigger_needing_xinput:
            new_group.append(("settings", [("output_trigger", out_trig_val)]))
        elif is_dpad_active and not is_layer_group:
            new_group.append(
                (
                    "settings",
                    [
                        ("requires_click", "0"),
                        ("haptic_intensity_override", "0"),
                    ],
                )
            )

    return new_group


def _extract_localization_dict(mappings: VdfNode) -> dict[str, dict[str, str]]:
    loc_node = _find_child_node(mappings, "localization")
    if not loc_node:
        return {}
    res: dict[str, dict[str, str]] = {}
    for lang, body in loc_node:
        if isinstance(body, list):
            sub: dict[str, str] = {}
            for k, v in body:
                if isinstance(v, str):
                    sub[k] = v
            res[lang] = sub
    return res


def convert_vdf_to_pure_xinput_text(
    source_vdf_path: str,
    target_vdf_path: str,
    custom_title: Optional[str] = None,
) -> str:
    """通用原地 AST 外科手术转换器：只读读取任意源 VDF（原版自用SC / 局域网模板 / 创意工坊含动作层与键盘宏方案 / 本地另存方案），
    输出零 SIAPI 残留、严格 2 逗号 xinput_button、适配二代 Steam Controller (controller_triton) 的纯 XInput VDF 文本。
    """
    if not os.path.isfile(source_vdf_path):
        raise FileNotFoundError(f"未找到源配置文件: {source_vdf_path}")

    with open(source_vdf_path, "r", encoding="utf-8", errors="replace") as f:
        src_text = f.read()

    ast = parse_vdf_ordered_tree(src_text)
    mappings = _find_child_node(ast, "controller_mappings")
    if mappings is None:
        raise ValueError(f"源 VDF 缺少顶层 controller_mappings 节点: {source_vdf_path}")

    loc_dict = _extract_localization_dict(mappings)
    raw_title = _find_child_str(mappings, "title", "").strip()
    resolved_title = _resolve_localized_field(raw_title, loc_dict, is_description=False).strip()
    final_title = (custom_title or resolved_title or os.path.basename(source_vdf_path)).strip()

    src_ctype = _find_child_str(mappings, "controller_type", "").strip().casefold()
    src_caps = _find_child_str(mappings, "controller_caps", "").strip()
    final_caps = (
        src_caps
        if (src_ctype == "controller_triton" and src_caps)
        else DEFAULT_TRITON_CONTROLLER_CAPS
    )

    # 汇总所有 preset 中的 group -> slot 映射及 active 状态
    slot_by_gid: dict[str, str] = {}
    active_gids: set[str] = set()
    has_active_trackpad = False
    preset_nodes: list[VdfNode] = []

    for k, v in mappings:
        if k == "preset" and isinstance(v, list):
            preset_nodes.append(v)
            gsb = _find_child_node(v, "group_source_bindings")
            if gsb:
                for gid, desc in gsb:
                    if not isinstance(desc, str):
                        continue
                    d_str = desc.strip()
                    if d_str.endswith(" active"):
                        slot_name = d_str[: -len(" active")].strip()
                        slot_by_gid[gid] = slot_name
                        active_gids.add(gid)
                        if "trackpad" in slot_name.casefold():
                            has_active_trackpad = True
                    elif d_str.endswith(" inactive"):
                        slot_name = d_str[: -len(" inactive")].strip()
                        slot_by_gid.setdefault(gid, slot_name)
                    else:
                        slot_by_gid.setdefault(gid, d_str)

    layers_node = _find_child_node(mappings, "action_layers")
    has_layers = bool(layers_node and len(layers_node) > 0)
    keep_legacy_action_sets = has_layers or len(preset_nodes) > 1

    norm_target = os.path.normpath(os.path.abspath(target_vdf_path))
    autosave_url = f"autosave://{norm_target}"
    now_ts = str(int(time.time()))

    out_mappings: VdfNode = []
    saw_title = False
    saw_url = False
    saw_export_type = False
    saw_ctype = False
    saw_caps = False
    saw_timestamp = False
    saw_settings = False

    for k, v in mappings:
        kl = k.casefold()

        if kl == "title" and isinstance(v, str):
            out_mappings.append(("title", final_title))
            saw_title = True
            continue

        if kl == "url" and isinstance(v, str):
            out_mappings.append(("url", autosave_url))
            saw_url = True
            continue

        if kl == "export_type" and isinstance(v, str):
            out_mappings.append(("export_type", "personal_local"))
            saw_export_type = True
            continue

        if kl == "controller_type" and isinstance(v, str):
            out_mappings.append(("controller_type", "controller_triton"))
            saw_ctype = True
            continue

        if kl == "controller_caps" and isinstance(v, str):
            out_mappings.append(("controller_caps", final_caps))
            saw_caps = True
            continue

        if kl == "timestamp" and isinstance(v, str):
            out_mappings.append(("Timestamp", now_ts))
            saw_timestamp = True
            continue

        if kl == "actions" and isinstance(v, list):
            if keep_legacy_action_sets:
                out_mappings.append(
                    ("actions", _sanitize_legacy_action_sets(v, is_layer=False))
                )
            continue

        if kl == "action_layers" and isinstance(v, list):
            if has_layers:
                out_mappings.append(
                    ("action_layers", _sanitize_legacy_action_sets(v, is_layer=True))
                )
            continue

        if kl == "localization" and isinstance(v, list):
            # 若显式指定了 custom_title，同步刷新 localization 中的 title 避免 Steam UI 读取旧 #Title
            if custom_title:
                new_loc: VdfNode = []
                for lang, lbody in v:
                    if isinstance(lbody, list):
                        nl_body: VdfNode = []
                        has_lt = False
                        for lk, lv in lbody:
                            if lk.casefold() == "title" and isinstance(lv, str):
                                nl_body.append((lk, final_title))
                                has_lt = True
                            else:
                                nl_body.append(
                                    (lk, _clone_tree(lv) if isinstance(lv, list) else lv)
                                )
                        if not has_lt:
                            nl_body.insert(0, ("title", final_title))
                        new_loc.append((lang, nl_body))
                    else:
                        new_loc.append((lang, lbody))
                out_mappings.append(("localization", new_loc))
            else:
                out_mappings.append(("localization", _clone_tree(v)))
            continue

        if kl == "group" and isinstance(v, list):
            out_mappings.append(
                ("group", _convert_group_in_place(v, slot_by_gid, active_gids))
            )
            continue

        if kl == "preset" and isinstance(v, list):
            if not keep_legacy_action_sets:
                # 单预设无动作层纯 XInput 模式：统一将 preset 名称设为 Default
                new_preset: VdfNode = []
                for pk, pv in v:
                    if pk.casefold() == "name" and isinstance(pv, str):
                        new_preset.append(("name", "Default"))
                    elif isinstance(pv, list):
                        new_preset.append((pk, _clone_tree(pv)))
                    else:
                        new_preset.append((pk, pv))
                out_mappings.append(("preset", new_preset))
            else:
                out_mappings.append(("preset", _clone_tree(v)))
            continue

        if kl == "settings" and isinstance(v, list):
            saw_settings = True
            new_top_settings = _clone_tree(v)
            if not has_active_trackpad:
                if not _find_child_str(new_top_settings, "left_trackpad_mode"):
                    new_top_settings.append(("left_trackpad_mode", "0"))
                if not _find_child_str(new_top_settings, "right_trackpad_mode"):
                    new_top_settings.append(("right_trackpad_mode", "0"))
            out_mappings.append(("settings", new_top_settings))
            continue

        if isinstance(v, list):
            out_mappings.append((k, _clone_tree(v)))
        else:
            out_mappings.append((k, v))

    # 若源头部缺少关键元数据字段则自动补齐在头部区域
    header_inserts: VdfNode = []
    if not saw_title:
        header_inserts.append(("title", final_title))
    if not saw_url:
        header_inserts.append(("url", autosave_url))
    if not saw_export_type:
        header_inserts.append(("export_type", "personal_local"))
    if not saw_ctype:
        header_inserts.append(("controller_type", "controller_triton"))
    if not saw_caps:
        header_inserts.append(("controller_caps", final_caps))
    if not saw_timestamp:
        header_inserts.append(("Timestamp", now_ts))

    if header_inserts:
        insert_pos = 0
        for idx, (mk, _mv) in enumerate(out_mappings):
            if mk.casefold() in ("actions", "action_layers", "localization", "group", "preset"):
                insert_pos = idx
                break
        else:
            insert_pos = len(out_mappings)
        out_mappings[insert_pos:insert_pos] = header_inserts

    if not saw_settings and not has_active_trackpad:
        out_mappings.append(
            (
                "settings",
                [
                    ("left_trackpad_mode", "0"),
                    ("right_trackpad_mode", "0"),
                ],
            )
        )

    out_tree: VdfNode = [("controller_mappings", out_mappings)]
    vdf_text = format_vdf_ordered_tree(out_tree) + "\n"

    # 输出前严格双重断言：1. 零 SIAPI 残留；2. 零 3 逗号 xinput_button！
    if "game_action" in vdf_text or "gameactions" in vdf_text:
        raise RuntimeError("内部校验失败：转换结果中仍含有 SIAPI game_action 残留！")

    for m in _BINDING_STR_RE.finditer(vdf_text):
        b_str = m.group(1)
        if b_str.lstrip().casefold().startswith("xinput_button ") and b_str.count(",") > 2:
            raise RuntimeError(
                f"内部校验失败：检测到超过 2 个逗号的非法 xinput_button 绑定: {b_str!r}"
            )

    return vdf_text


def build_sc_xinput_vdf_content(source_vdf_path: str, target_vdf_path: str) -> str:
    """只读解析 2622380 原版「自用SC」，生成无损转换后的通用纯 XInput VDF 文本（严格 2 逗号 xinput_button）。"""
    return convert_vdf_to_pure_xinput_text(
        source_vdf_path=source_vdf_path,
        target_vdf_path=target_vdf_path,
        custom_title="自用SC (通用XInput)",
    )


def _backup_existing_vdf(dest_vdf_path: str) -> str:
    """备份已有 controller_neptune.vdf，并在同目录仅保留最近 3 份备份。"""
    if not os.path.isfile(dest_vdf_path):
        return ""

    parent_dir = os.path.dirname(dest_vdf_path)
    ts = time.strftime("%Y%m%d_%H%M%S")
    bak_path = os.path.join(parent_dir, f"controller_neptune.bak_{ts}.vdf")
    if os.path.exists(bak_path):
        bak_path = os.path.join(
            parent_dir, f"controller_neptune.bak_{ts}_{int(time.time() * 1000) % 1000}.vdf"
        )
    shutil.copy2(dest_vdf_path, bak_path)

    all_baks = sorted(
        glob.glob(os.path.join(parent_dir, "controller_neptune.bak_*.vdf")),
        key=lambda p: os.path.getmtime(p),
        reverse=True,
    )
    for old_bak in all_baks[MAX_BACKUP_COUNT:]:
        try:
            os.remove(old_bak)
        except OSError:
            pass

    return bak_path


def _atomic_write_text(dest_path: str, content: str) -> None:
    parent = os.path.dirname(dest_path)
    os.makedirs(parent, exist_ok=True)
    tmp_path = f"{dest_path}.tmp_{os.getpid()}_{threading.get_ident()}"
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, dest_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


import threading  # noqa: E402


def register_multiple_in_configset_neptune(
    config_root_dir: str, target_app_ids: list[str]
) -> int:
    """批量在 config/configset_controller_neptune.vdf 中登记 "<app_id>" { "autosave" "1" }。

    返回本次实际新增写入的条目数量。
    """
    clean_ids: list[str] = []
    seen: set[str] = set()
    for raw_id in target_app_ids:
        tid = str(raw_id or "").strip()
        if not tid or tid in seen:
            continue
        assert_target_writable(tid)
        seen.add(tid)
        clean_ids.append(tid)

    if not clean_ids:
        return 0

    configset_path = os.path.join(config_root_dir, "configset_controller_neptune.vdf")

    if os.path.isfile(configset_path):
        with open(configset_path, "r", encoding="utf-8", errors="replace") as f:
            raw_text = f.read()
        parsed = parse_text_vdf_dict(raw_text)
        ctrl_cfg = parsed.get("controller_config", {})
        existing = ctrl_cfg if isinstance(ctrl_cfg, dict) else {}
        missing = [tid for tid in clean_ids if tid not in existing]
        if not missing:
            return 0

        shutil.copy2(configset_path, f"{configset_path}.bak")
        close_brace_idx = raw_text.rfind("}")
        if close_brace_idx != -1:
            snippets = "".join(
                f'\t"{_escape_vdf_str(tid)}"\n\t{{\n\t\t"autosave"\t\t"1"\n\t}}\n'
                for tid in missing
            )
            prefix = raw_text[:close_brace_idx]
            if prefix and not prefix.endswith("\n"):
                prefix += "\n"
            new_text = prefix + snippets + raw_text[close_brace_idx:]
            _atomic_write_text(configset_path, new_text)
            return len(missing)

    snippets = "".join(
        f'\t"{_escape_vdf_str(tid)}"\n\t{{\n\t\t"autosave"\t\t"1"\n\t}}\n'
        for tid in clean_ids
    )
    fresh_text = f'"controller_config"\n{{\n{snippets}}}\n'
    _atomic_write_text(configset_path, fresh_text)
    return len(clean_ids)


def register_in_configset_neptune(config_root_dir: str, target_app_id: str) -> bool:
    """确保 config/configset_controller_neptune.vdf 中登记了 "<target_app_id>" { "autosave" "1" }。"""
    assert_target_writable(target_app_id)
    return register_multiple_in_configset_neptune(config_root_dir, [target_app_id]) > 0


def write_proxy_slot_marker(
    config_root_dir: str,
    proxy_app_id: str,
    *,
    logical_app_id: str = "",
    scheme_id: str = "",
    scheme_title: str = "",
) -> str:
    """在专用代理槽位目录写入 .sc_proxy_marker 标记文件，防止污染用户的『已有方案』与『游戏库配置状态』。"""
    pid = str(proxy_app_id or "").strip()
    assert_target_writable(pid)
    slot_dir = os.path.join(config_root_dir, pid)
    marker_path = os.path.join(slot_dir, PROXY_MARKER_FILENAME)
    assert_target_writable(pid, dest_path=marker_path)
    payload = {
        "proxy_app_id": pid,
        "logical_app_id": logical_app_id,
        "scheme_id": scheme_id,
        "scheme_title": scheme_title,
        "updated_at": time.time(),
    }
    _atomic_write_text(
        marker_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    )
    return marker_path


def deploy_vdf_to_proxy_slot(
    steam_root: str,
    account_id: str,
    proxy_app_id: str,
    source_vdf_path: str,
    *,
    logical_app_id: str = "",
    scheme_id: str = "",
    custom_title: Optional[str] = None,
) -> str:
    """将指定源 VDF 无损编译为纯 XInput VDF 并原子写入 10 槽位环形代理池中的指定 <proxy_app_id> 槽位。"""
    pid = str(proxy_app_id or "").strip()
    assert_target_writable(pid)

    config_root = os.path.join(
        steam_root,
        "steamapps",
        "common",
        "Steam Controller Configs",
        account_id,
        "config",
    )
    dest_vdf = os.path.join(config_root, pid, "controller_neptune.vdf")
    assert_target_writable(pid, dest_path=dest_vdf, source_path=source_vdf_path)

    vdf_content = convert_vdf_to_pure_xinput_text(
        source_vdf_path=source_vdf_path,
        target_vdf_path=dest_vdf,
        custom_title=custom_title,
    )
    write_proxy_slot_marker(
        config_root,
        pid,
        logical_app_id=logical_app_id,
        scheme_id=scheme_id,
        scheme_title=custom_title or "",
    )
    _atomic_write_text(dest_vdf, vdf_content)
    register_in_configset_neptune(config_root, pid)
    return dest_vdf


def convert_and_deploy_sc_xinput(
    steam_root: str,
    account_id: str,
    target_app_id: str,
) -> tuple[str, str, bool]:
    """将 2622380「自用SC」无损转换为纯 XInput 方案并安全部署到目标游戏配置目录。

    若目标游戏目录曾作为内部代理槽位（含 .sc_proxy_marker），自动移除代理标记转正为用户真实游戏配置。
    返回:
        (dest_vdf_path, backup_path, configset_updated)
    """
    tid = str(target_app_id or "").strip()
    assert_target_writable(tid)

    config_root = os.path.join(
        steam_root,
        "steamapps",
        "common",
        "Steam Controller Configs",
        account_id,
        "config",
    )
    source_vdf = os.path.join(config_root, "2622380", "controller_neptune.vdf")
    if not os.path.isfile(source_vdf):
        scc_parent = os.path.join(
            steam_root, "steamapps", "common", "Steam Controller Configs"
        )
        if os.path.isdir(scc_parent):
            for entry in os.scandir(scc_parent):
                if entry.is_dir() and entry.name.isdigit():
                    cand_src = os.path.join(
                        entry.path, "config", "2622380", "controller_neptune.vdf"
                    )
                    if os.path.isfile(cand_src):
                        source_vdf = cand_src
                        break
        if not os.path.isfile(source_vdf):
            tpl_orig = os.path.join(
                steam_root,
                "controller_base",
                "templates",
                "controller_neptune_nightreign_orig.vdf",
            )
            if os.path.isfile(tpl_orig):
                source_vdf = tpl_orig

    target_dir = os.path.join(config_root, tid)
    marker_path = os.path.join(target_dir, PROXY_MARKER_FILENAME)
    was_proxy_slot = os.path.isfile(marker_path)

    dest_vdf = os.path.join(target_dir, "controller_neptune.vdf")
    assert_target_writable(tid, dest_path=dest_vdf, source_path=source_vdf)

    vdf_content = build_sc_xinput_vdf_content(
        source_vdf_path=source_vdf,
        target_vdf_path=dest_vdf,
    )

    # 若之前只是临时代理目录，则不把代理文件当用户配置备份，并删除 .sc_proxy_marker
    backup_path = "" if was_proxy_slot else _backup_existing_vdf(dest_vdf)
    if was_proxy_slot:
        try:
            os.remove(marker_path)
        except OSError:
            pass

    _atomic_write_text(dest_vdf, vdf_content)
    configset_updated = register_in_configset_neptune(config_root, tid)

    return dest_vdf, backup_path, configset_updated
