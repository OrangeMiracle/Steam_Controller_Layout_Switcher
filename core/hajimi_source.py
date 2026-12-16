"""点击预览和启动时分别解析当前账号的 Steam 手柄布局，不使用方案列表缓存。"""

from __future__ import annotations

from pathlib import Path

from core.hajimi_layout import LayoutConversion, convert_layout
from core.steam_scanner import parse_text_vdf_dict


APP_ID = "2622380"
_SLOTS = ("controller_neptune", "controller_triton")


def _selection(path: Path) -> dict:
    if not path.is_file():
        return {}
    data = parse_text_vdf_dict(path.read_text(encoding="utf-8-sig"))
    root = data.get("controller_config")
    if not isinstance(root, dict) or not isinstance(root.get(APP_ID, {}), dict):
        raise ValueError("Steam 的当前布局索引无法识别。")
    return root.get(APP_ID, {})


def _reference(root: Path, entry: dict, slot: str = "") -> Path:
    """只接受已知 Steam 目录内的引用，不将配置值直接用作任意文件路径。"""
    folder = root / APP_ID
    template = str(entry.get("template", "")).replace("\\", "/")
    workshop = str(entry.get("workshop", ""))
    if workshop.isdecimal() and len(root.parents) >= 4:
        content = root.parents[3] / "workshop" / "content" / "241100" / workshop
        choices = [f for f in content.glob("*") if f.suffix.casefold() in {".bin", ".vdf"}]
        if len(choices) == 1:
            return choices[0]
    elif template:
        section, _, name = template.partition("/")
        if (section.casefold() == f"cloud_{APP_ID}" and name and
                name not in {".", ".."} and not any(c in name for c in "/:")):
            return folder / (name if name.casefold().endswith(".vdf") else name + ".vdf")
    elif slot and entry.get("autosave") == "1":
        return folder / (slot + ".vdf")
    raise ValueError("无法确认 Steam 当前选择的模板或工坊文件，请在 Steam 中重新应用布局。")


def _layout_path(root: Path, loaded: str) -> Path:
    # 此代手柄的设备索引可能指向 controller_neptune，即使 VDF 内 controller_type 为 triton。
    device = {
        _reference(root, entry)
        for path in root.glob("configset_FX*.vdf")
        if (entry := _selection(path))
    }
    choices = device or {
        _reference(root, entry, slot)
        for slot in _SLOTS
        if (entry := _selection(root / f"configset_{slot}.vdf"))
    }
    if len(choices) == 1:
        return next(iter(choices))
    # 只用本账号、该游戏已知槽位消除歧义。旧日志、其他控制器和其他 AppID 不覆盖索引。
    candidates = [root / APP_ID / (slot + ".vdf") for slot in _SLOTS]
    current = Path(loaded)
    if current in (choices or candidates) and current.is_file():
        return current
    if choices:
        raise ValueError("检测到多个不同的当前布局，请先在 Steam 中确认手柄方案。")
    return next((p for p in candidates if p.is_file()), candidates[0])


def read_current_layout(config_root: str, loaded: str = "") -> LayoutConversion:
    try:
        path = _layout_path(Path(config_root), loaded)
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise ValueError("无法读取 2622380 的 Steam 当前布局，请先在 Steam 中应用方案。") from exc
    return convert_layout(text)
