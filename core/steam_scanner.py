"""Steam 本地配置方案扫描器、单游戏多套方案聚合器与离线全量游戏库解析器 (core/steam_scanner.py — v1.2)。

支持：
1. 自动探测 Steam 根目录与当前活跃 Steam3 AccountID。
2. 扫描 Steam Controller Configs/<account_id>/config/* 下的手柄方案，自动解引用 #Title 本地化标题，
   识别 SIAPI 原生动作锁死风险 (is_siapi) 与核心保护配置 (is_protected)，自动过滤内部纯 XInput 代理池槽位 (.sc_proxy_marker)。
3. 仅展示 Steam 当前选择及明确关联当前账号与游戏的工坊、云端布局。
4. 为 10 槽位环形纯 XInput 代理池确定性挑选账号下干净空闲自有数字 AppID。
5. 解析二进制 shortcuts.vdf 建立非 Steam 快捷方式目录名 (如 minecraft) 与 u32 AppID 的双向映射。
6. 聚合 libraryfolders.vdf + appmanifest_*.acf + localconfig.vdf + 256 分片二进制 appinfo_00..ff.vdf
   (magic 0x0756442A)，毫秒级离线构建并检索当前账号完整 Steam 游戏库。
"""

from __future__ import annotations

import ctypes
import gc
import glob
import os
import re
import struct
import threading
import winreg
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from core.models import ControllerProfile, GameSavedScheme, SteamGameItem

STEAMID64_BASE = 76561197960265728
PROTECTED_APP_IDS = frozenset({"2622380", "413080"})
PROXY_MARKER_FILENAME = ".sc_proxy_marker"

SYSTEM_SPECIAL_NAMES: dict[str, str] = {
    "413080": "Steam 桌面布局",
    "443510": "Guide 组合键 (Chord)",
    "769": "Steam 大屏幕基础界面",
    "241100": "Steam 手柄配置中心",
    "413090": "Steam 大屏幕旧版布局",
}
SYSTEM_VIRTUAL_APP_IDS = frozenset({"413080", "443510", "769", "241100", "413090"})
INTERNAL_NON_PROXY_APP_IDS = frozenset({"0", "7", "760", "228980"})

# 过滤非游戏运行时组件关键字 (小写匹配)
RUNTIME_NAME_BLACKLIST = (
    "steamworks common redistributables",
    "steam linux runtime",
    "proton ",
    "proton-",
    "steam controller configs",
    "steamvr",
    "directx",
    "vcredist",
)

EXCLUDED_APP_TYPES = frozenset({
    "tool",
    "config",
    "dlc",
    "driver",
    "music",
    "series",
    "video",
    "hardware",
    "beta",
    "advertising",
    "guide",
    "media",
})

_NON_EMPTY_GAMEACTIONS_RE = re.compile(
    r'"gameactions"\s*\{\s*"[^"\r\n]+"', re.IGNORECASE | re.DOTALL
)
_NORMALIZE_SEARCH_RE = re.compile(r"[\s®™©:：\-_·—–'\"《》()（）\[\]]+")
_URL_CONFIG_APPID_RE = re.compile(
    r"[\\/]config[\\/]([0-9]+)(?:-[^\\/\"\s]*)?[\\/]", re.IGNORECASE
)
_URL_USERCLOUD_APPID_RE = re.compile(
    r"usercloud://([0-9]+)(?:-[^/\"\s]*)?/", re.IGNORECASE
)
_URL_CLOUD_PREFIX_RE = re.compile(
    r"CLOUD_([0-9]+)[\\/]", re.IGNORECASE
)

_CONTROLLER_TYPE_SHORT_LABELS: dict[str, str] = {
    "controller_triton": "SC2",
    "controller_neptune": "Deck/SC2",
    "controller_xboxone": "XboxOne",
    "controller_xbox360": "Xbox360",
    "controller_ps4": "PS4",
    "controller_ps5": "PS5",
    "controller_switch_pro": "SwitchPro",
    "controller_generic": "Generic",
    "controller_steamcontroller_gordon": "SC1",
}


@dataclass(frozen=True, slots=True)
class ShortcutInfo:
    u32_app_id: str
    app_name: str
    dir_key: str
    exe_path: str = ""


@dataclass(frozen=True, slots=True)
class AppCatalogEntry:
    app_id: str
    app_type: str
    name_en: str
    name_cn: str


@dataclass(frozen=True, slots=True)
class VdfMetadata:
    title: str
    description: str
    controller_type: str
    is_siapi: bool


def _normalize_win_path(path: str) -> str:
    norm = os.path.normpath(path.strip().strip('"'))
    if os.path.exists(norm):
        try:
            norm = os.path.realpath(norm)
        except OSError:
            pass
    if len(norm) >= 2 and norm[1] == ":":
        norm = norm[0].upper() + norm[1:]
    return norm


def is_valid_steam_root(path: str, *, require_exe: bool = False) -> bool:
    """校验给定路径是否为有效的 Steam 根目录。"""
    if not path or not Path(path.strip().strip('"')).is_absolute():
        return False
    norm = _normalize_win_path(path)
    if os.path.isfile(os.path.join(norm, "steam.exe")):
        return True
    if require_exe:
        return False
    return os.path.isdir(os.path.join(norm, "steamapps")) or os.path.isdir(
        os.path.join(norm, "userdata")
    )


def _is_account_id(value: str) -> bool:
    return bool(re.fullmatch(r"[1-9][0-9]{0,9}", value)) and int(value) <= 0xFFFFFFFF


def steam_library_folders(steam_root: str) -> list[str]:
    """读取新旧格式的本机库清单。忽略离线盘、相对路径和重复项。"""
    if not steam_root or not Path(steam_root).is_absolute() or not os.path.isdir(steam_root):
        return []
    libraries = [_normalize_win_path(steam_root)]
    for subdir in ("steamapps", "config"):
        path = Path(steam_root) / subdir / "libraryfolders.vdf"
        try:
            data = parse_text_vdf_dict(path.read_text(encoding="utf-8-sig"), strict=True)
        except (OSError, ValueError, RecursionError):
            continue
        entries = next((v for k, v in data.items() if k.casefold() == "libraryfolders"), data)
        if not isinstance(entries, dict):
            continue
        for key, entry in entries.items():
            if not key.isdecimal():
                continue
            raw = _casefold_lookup(entry, "path") if isinstance(entry, dict) else entry
            if not raw or not Path(raw).is_absolute():
                continue
            library = _normalize_win_path(raw)
            if os.path.isdir(library) and library not in libraries:
                libraries.append(library)
        break
    return libraries


def _controller_dirs(steam_root: str) -> list[Path]:
    apps = [Path(lib) / "steamapps" for lib in steam_library_folders(steam_root)]
    # 移库后旧目录可能还在，优先使用有控制器配置清单的库。
    apps.sort(key=lambda folder: not (folder / "appmanifest_241100.acf").is_file())
    return [folder / "common" / "Steam Controller Configs" for folder in apps]


def is_valid_account_for_steam_root(steam_root: str, account_id: str) -> bool:
    """仅接受本机确有用户数据或配置的 Steam3 AccountID。"""
    if not _is_account_id(account_id or "") or not steam_root or not Path(steam_root).is_absolute():
        return False
    return (Path(steam_root) / "userdata" / account_id).is_dir() or any(
        (base / account_id).is_dir() for base in _controller_dirs(steam_root)
    )


def require_account_config_root(steam_root: str, account_id: str) -> str:
    """扫描器和部署器使用相同的库，未识别账号时禁止拼接相对路径或账号 0。"""
    if not is_valid_account_for_steam_root(steam_root, account_id):
        raise PermissionError("未确认当前 Steam 账号，请先登录 Steam 后重启切换器。")
    bases = _controller_dirs(steam_root)
    if not bases:
        raise PermissionError("Steam 安装目录不可用。")
    base = next((p for p in bases if (p / account_id / "config").is_dir()), None)
    if base is None:
        base = next((p for p in bases if (p / account_id).is_dir()), bases[0])
    return str(base / account_id / "config")


def _fixed_drive_roots() -> list[str]:
    """仅补查本机固定盘，避免尝试网络映射和可移动介质。"""
    kernel32 = ctypes.windll.kernel32
    mask = kernel32.GetLogicalDrives()
    roots = [f"{chr(65 + i)}:\\" for i in range(26) if mask & (1 << i)]
    return [root for root in roots if kernel32.GetDriveTypeW(root) == 3]  # DRIVE_FIXED


def detect_steam_root(fallback: str = "") -> str:
    """优先当前用户注册的客户端。只有包含 steam.exe 的绝对路径可作安装目录。"""
    reg_targets = (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamExe"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
    )
    for hive, subkey, val_name in reg_targets:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                value, _ = winreg.QueryValueEx(key, val_name)
            if not isinstance(value, str):
                continue
            candidate = os.path.expandvars(value.strip().strip('"'))
            if os.path.basename(candidate).casefold() == "steam.exe":
                candidate = os.path.dirname(candidate)
            if is_valid_steam_root(candidate, require_exe=True):
                return _normalize_win_path(candidate)
        except (OSError, ValueError):
            continue

    candidates = [fallback]
    for name in ("ProgramFiles(x86)", "ProgramFiles", "ProgramW6432"):
        if folder := os.environ.get(name):
            candidates.append(os.path.join(folder, "Steam"))
    for candidate in candidates:
        if is_valid_steam_root(candidate, require_exe=True):
            return _normalize_win_path(candidate)
    for drive in _fixed_drive_roots():
        candidate = os.path.join(drive, "Steam")
        if is_valid_steam_root(candidate, require_exe=True):
            return _normalize_win_path(candidate)
    return ""


def tokenize_text_vdf(text: str) -> list[str]:
    """轻量级 Valve 文本 VDF 词法分析器，完整处理 \\\\ 与 \\\" 转义及 // 注释。"""
    tokens: list[str] = []
    n = len(text)
    i = 0
    if n > 0 and text[0] == "\ufeff":
        i = 1

    while i < n:
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i + 2)
            if nl == -1:
                break
            i = nl + 1
            continue
        if ch in "{}":
            tokens.append(ch)
            i += 1
            continue
        if ch == '"':
            i += 1
            buf: list[str] = []
            while i < n:
                c = text[i]
                if c == "\\":
                    if i + 1 < n:
                        nxt = text[i + 1]
                        if nxt == "n":
                            buf.append("\n")
                        elif nxt == "t":
                            buf.append("\t")
                        elif nxt in ('"', "\\"):
                            buf.append(nxt)
                        else:
                            buf.append("\\")
                            buf.append(nxt)
                        i += 2
                        continue
                    buf.append("\\")
                    i += 1
                elif c == '"':
                    i += 1
                    break
                else:
                    buf.append(c)
                    i += 1
            tokens.append("".join(buf))
            continue

        start = i
        while i < n and text[i] not in " \t\r\n{}\"":
            if text[i] == "/" and i + 1 < n and text[i + 1] == "/":
                break
            i += 1
        tokens.append(text[start:i])

    return tokens


def parse_text_vdf_dict(text: str, *, strict: bool = False) -> dict[str, Any]:
    """将文本 VDF 解析为嵌套字典 (同名字典块自动合并，同名标量保留首次出现值)。"""
    tokens = tokenize_text_vdf(text)
    idx = 0
    total = len(tokens)

    def _parse_block(nested: bool = False) -> dict[str, Any]:
        nonlocal idx
        node: dict[str, Any] = {}
        while idx < total:
            tok = tokens[idx]
            idx += 1
            if tok == "}":
                if strict and not nested:
                    raise ValueError("VDF 多余的闭合括号")
                return node
            if tok == "{":
                if strict:
                    raise ValueError("VDF 缺失字段名")
                _parse_block(True)
                continue
            key = tok
            if idx >= total:
                if strict:
                    raise ValueError("VDF 缺失字段值")
                break
            nxt = tokens[idx]
            if nxt == "{":
                idx += 1
                child = _parse_block(True)
                existing = node.get(key)
                if isinstance(existing, dict):
                    existing.update(child)
                elif key not in node:
                    node[key] = child
            elif nxt == "}":
                if strict:
                    raise ValueError("VDF 缺失字段值")
                break
            else:
                idx += 1
                if key not in node:
                    node[key] = nxt
        if strict and nested:
            raise ValueError("VDF 尚未写完")
        return node

    return _parse_block()


def detect_active_account_id(steam_root: str, fallback: str = "0") -> str:
    """优先 ActiveUser，其次最近登录记录。证据不足时只接受唯一的本地账号。"""
    unknown = "" if fallback == "" else "0"
    if not steam_root or not Path(steam_root).is_absolute():
        return unknown
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\ActiveProcess"
        ) as key:
            active, _ = winreg.QueryValueEx(key, "ActiveUser")
        account = str(active).strip()
        if _is_account_id(account):
            # 首次登录时本地文件可能尚未生成，不能退回另一个旧账号。
            return account if is_valid_account_for_steam_root(steam_root, account) else unknown
    except OSError:
        pass

    login_vdf = Path(steam_root) / "config" / "loginusers.vdf"
    try:
        data = parse_text_vdf_dict(login_vdf.read_text(encoding="utf-8-sig"), strict=True)
    except (OSError, ValueError, RecursionError):
        data = {}
    users = next((v for k, v in data.items() if k.casefold() == "users"), {})
    ranked: dict[str, tuple[bool, int, bool]] = {}
    if isinstance(users, dict):
        for sid, info in users.items():
            if not isinstance(info, dict) or not re.fullmatch(r"[0-9]{17}", sid):
                continue
            account = str(int(sid) - STEAMID64_BASE)
            if not _is_account_id(account):
                continue
            ts = _casefold_lookup(info, "timestamp") or ""
            ranked[account] = (
                _casefold_lookup(info, "MostRecent") == "1",
                int(ts) if re.fullmatch(r"[0-9]{1,20}", ts) else 0,
                _casefold_lookup(info, "AutoLogin") == "1",
            )
    if ranked:
        best = max(ranked.values())
        matches = [account for account, score in ranked.items() if score == best]
        if len(matches) == 1 and is_valid_account_for_steam_root(steam_root, matches[0]):
            return matches[0]
        return unknown

    accounts: set[str] = set()
    for folder in [Path(steam_root) / "userdata", *_controller_dirs(steam_root)]:
        try:
            accounts.update(p.name for p in folder.iterdir() if _is_account_id(p.name) and p.is_dir())
        except OSError:
            continue
    return next(iter(accounts)) if len(accounts) == 1 else unknown


def _casefold_lookup(mapping: dict[str, Any], target_key: str) -> Optional[str]:
    """在字典中忽略大小写查找非空白字符串值。"""
    tk = target_key.casefold()
    for k, v in mapping.items():
        if k.casefold() == tk and isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _resolve_localized_field(
    raw_val: str, localization: dict[str, Any], is_description: bool = False
) -> str:
    val = (raw_val or "").strip()
    if not val:
        return ""
    if not val.startswith("#"):
        return val

    loc_key = val[1:].strip()
    if not loc_key:
        return val

    preferred_langs = ("schinese", "tchinese", "english")
    if isinstance(localization, dict):
        lang_map_ci: dict[str, dict[str, Any]] = {
            k.casefold(): v for k, v in localization.items() if isinstance(v, dict)
        }
        for lang in preferred_langs:
            lang_dict = lang_map_ci.get(lang)
            if lang_dict:
                found = _casefold_lookup(lang_dict, loc_key)
                if found:
                    return found
        for lang_dict in lang_map_ci.values():
            found = _casefold_lookup(lang_dict, loc_key)
            if found:
                return found

    if is_description and loc_key.casefold() == "settingscontroller_autosavedescription":
        return "个人本地自动保存配置"
    if not is_description and loc_key.casefold() == "library_controllersavedefaulttitle":
        return "社区默认手柄布局"
    return val


def detect_vdf_is_siapi(vdf_text: str) -> bool:
    """智能避坑检测：检查 VDF 原文是否包含 SIAPI 动作绑定或非空 gameactions 块。"""
    if '"game_action ' in vdf_text or '"game_action_analog ' in vdf_text:
        return True
    if "game_action " in vdf_text or "game_action_analog " in vdf_text:
        return True
    if _NON_EMPTY_GAMEACTIONS_RE.search(vdf_text):
        return True
    return False


_HEADER_STOP_GROUP_RE = re.compile(r'^\s*"(?:group|preset)"\s*[\r\n{]', re.MULTILINE)
_HEADER_LOC_RE = re.compile(r'^\s*"localization"\s*[\r\n{]', re.MULTILINE)
_FAST_SCALAR_FIELD_RE = re.compile(
    r'^\s*"(title|description|controller_type|url|progenitor)"\s+"([^"]*)"',
    re.MULTILINE | re.IGNORECASE,
)


def _parse_vdf_header_root(text: str, *, need_actions: bool = True) -> dict[str, Any]:
    """轻量解析 VDF 头部元数据，自动截断庞大的 group 块及无关的 28 国语言 localization 块。"""
    m_grp = _HEADER_STOP_GROUP_RE.search(text)
    header_text = text[: m_grp.start()] if m_grp else text

    # 先用零分配正则快速检查 title/description 是否包含 '#' 本地化引用
    has_hash_ref = False
    for fm in _FAST_SCALAR_FIELD_RE.finditer(header_text):
        fk = fm.group(1).casefold()
        if fk in ("title", "description") and fm.group(2).strip().startswith("#"):
            has_hash_ref = True
            break

    if not has_hash_ref:
        # 无需解引用 #Title：直接截断跳过整个 28 国语言 localization 块，省去上千个无用字典分配
        m_loc = _HEADER_LOC_RE.search(header_text)
        if m_loc and not need_actions:
            header_text = header_text[: m_loc.start()]
        elif m_loc and need_actions:
            # actions 一定位于 localization 之前，截断 localization 即可同时保留顶层字段与 actions
            act_pos = header_text.find('"actions"')
            if act_pos == -1 or act_pos < m_loc.start():
                header_text = header_text[: m_loc.start()]

    parsed = parse_text_vdf_dict(header_text + "\n}\n")
    root = parsed.get("controller_mappings", parsed)
    return root if isinstance(root, dict) else {}


def inspect_controller_vdf(vdf_path: str) -> VdfMetadata:
    """解析单个手柄 VDF 配置文件（含工坊文本 *_legacy.bin）的标题、描述、控制器类型与 SIAPI 标记。"""
    try:
        with open(vdf_path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return VdfMetadata(
            title="",
            description="",
            controller_type="",
            is_siapi=False,
        )

    if '"controller_mappings"' not in text:
        if vdf_path.casefold().endswith(".bin"):
            return VdfMetadata(
                title=f"工坊二进制配置 ({os.path.basename(vdf_path)})",
                description="",
                controller_type="legacy_bin",
                is_siapi=False,
            )
        return VdfMetadata(
            title=os.path.basename(vdf_path),
            description="",
            controller_type="",
            is_siapi=False,
        )

    is_siapi = detect_vdf_is_siapi(text)
    root = _parse_vdf_header_root(text)

    raw_title = str(root.get("title", "")).strip()
    raw_desc = str(root.get("description", "")).strip()
    ctrl_type = str(root.get("controller_type", "")).strip()
    localization = root.get("localization", {})
    if not isinstance(localization, dict):
        localization = {}

    title = _resolve_localized_field(raw_title, localization, is_description=False).strip()
    if not title:
        title = os.path.basename(vdf_path)
    description = _resolve_localized_field(raw_desc, localization, is_description=True).strip()

    return VdfMetadata(
        title=title,
        description=description,
        controller_type=ctrl_type,
        is_siapi=is_siapi,
    )


def _extract_app_id_from_vdf_urls(url_str: str, prog_str: str) -> str:
    """从 VDF 顶层 url 或 progenitor 字段提取关联的数字游戏 AppID。"""
    for s in (url_str, prog_str):
        if not s:
            continue
        m = _URL_CONFIG_APPID_RE.search(s)
        if m:
            return m.group(1)
        m = _URL_USERCLOUD_APPID_RE.search(s)
        if m:
            return m.group(1)
        m = _URL_CLOUD_PREFIX_RE.search(s)
        if m:
            return m.group(1)
    return ""


def _parse_binary_kv_stream(buf: bytes, pos: int = 0) -> tuple[dict[str, Any], int]:
    """解析传统无字符串表索引的二进制 VDF (如 shortcuts.vdf)。"""
    res: dict[str, Any] = {}
    n = len(buf)
    while pos < n:
        val_type = buf[pos]
        pos += 1
        if val_type in (0x08, 0x0B):
            break
        key_end = buf.find(b"\x00", pos)
        if key_end == -1:
            break
        key = buf[pos:key_end].decode("utf-8", errors="replace")
        pos = key_end + 1

        if val_type == 0x00:
            sub, pos = _parse_binary_kv_stream(buf, pos)
            res[key] = sub
        elif val_type == 0x01:
            val_end = buf.find(b"\x00", pos)
            if val_end == -1:
                break
            res[key] = buf[pos:val_end].decode("utf-8", errors="replace")
            pos = val_end + 1
        elif val_type in (0x02, 0x03, 0x04, 0x06):
            if pos + 4 > n:
                break
            res[key] = struct.unpack_from("<I", buf, pos)[0]
            pos += 4
        elif val_type in (0x07, 0x0A):
            if pos + 8 > n:
                break
            res[key] = struct.unpack_from("<Q", buf, pos)[0]
            pos += 8
        elif val_type == 0x05:
            end = pos
            while end + 1 < n and (buf[end] != 0 or buf[end + 1] != 0):
                end += 2
            res[key] = buf[pos:end].decode("utf-16-le", errors="replace")
            pos = end + 2
        else:
            break
    return res, pos


def parse_shortcuts_vdf(shortcuts_path: str) -> list[ShortcutInfo]:
    """解析 userdata/<account_id>/config/shortcuts.vdf，提取非 Steam 游戏快捷方式。"""
    if not os.path.isfile(shortcuts_path):
        return []
    try:
        with open(shortcuts_path, "rb") as f:
            raw = f.read()
    except OSError:
        return []

    parsed, _ = _parse_binary_kv_stream(raw, 0)
    shortcuts_root = None
    for k, v in parsed.items():
        if k.casefold() == "shortcuts" and isinstance(v, dict):
            shortcuts_root = v
            break
    if not shortcuts_root:
        return []

    results: list[ShortcutInfo] = []
    for item in shortcuts_root.values():
        if not isinstance(item, dict):
            continue
        ci = {k.casefold(): v for k, v in item.items()}
        appid_num = ci.get("appid")
        app_name = str(ci.get("appname", "")).strip()
        exe_path = str(ci.get("exe", "")).strip().strip('"')
        if appid_num is None or not app_name:
            continue
        u32_str = str(int(appid_num) & 0xFFFFFFFF)
        dir_key = app_name.casefold()
        results.append(
            ShortcutInfo(
                u32_app_id=u32_str,
                app_name=app_name,
                dir_key=dir_key,
                exe_path=exe_path,
            )
        )
    return results


def _parse_indexed_binary_kv(
    buf: bytes, pos: int, strs: list[str], stop_after_common: bool = False
) -> tuple[dict[str, Any], int]:
    """解析带字符串表索引的二进制 KV 树 (appinfo 0x07564429 / 0x0756442A 格式)。"""
    res: dict[str, Any] = {}
    n = len(buf)
    n_strs = len(strs)
    while pos < n:
        val_type = buf[pos]
        pos += 1
        if val_type in (0x08, 0x0B):
            return res, pos
        if pos + 4 > n:
            break
        key_idx = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        key = strs[key_idx] if key_idx < n_strs else str(key_idx)

        if val_type == 0x00:
            sub, pos = _parse_indexed_binary_kv(buf, pos, strs, False)
            res[key] = sub
            if stop_after_common and key == "common":
                return res, pos
        elif val_type == 0x01:
            end = buf.find(b"\x00", pos)
            if end == -1:
                break
            res[key] = buf[pos:end].decode("utf-8", errors="replace")
            pos = end + 1
        elif val_type in (0x02, 0x03, 0x04, 0x06):
            if pos + 4 > n:
                break
            res[key] = struct.unpack_from("<I", buf, pos)[0]
            pos += 4
        elif val_type in (0x07, 0x0A):
            if pos + 8 > n:
                break
            res[key] = struct.unpack_from("<Q", buf, pos)[0]
            pos += 8
        elif val_type == 0x05:
            end = pos
            while end + 1 < n and (buf[end] != 0 or buf[end + 1] != 0):
                end += 2
            res[key] = buf[pos:end].decode("utf-16-le", errors="replace")
            pos = end + 2
        else:
            break
    return res, pos


@lru_cache(maxsize=512)
def _shard_index(path: str, mtime_ns: int, size: int) -> tuple[int, int, dict[str, tuple[int, int]]]:
    """按文件版本复用分片的小索引，不缓存游戏内容。"""
    with open(path, "rb") as f:
        hdr = f.read(44)
        if len(hdr) != 44:
            return 0, 0, {}
        magic, _, _, _, count, idx_bytes, _, str_bytes, _ = struct.unpack_from("<9I", hdr)
        if magic != 0x0756442A or 44 + idx_bytes + str_bytes > size:
            return 0, 0, {}
        index = f.read(idx_bytes)
    entries = {}
    pos = 0
    for _ in range(count):
        if pos + 16 > len(index):
            break
        aid, offset, length, meta = struct.unpack_from("<4I", index, pos)
        pos += 16 + meta
        if length > 20:
            entries[str(aid)] = (offset, length)
    return 44 + idx_bytes, str_bytes, entries


@lru_cache(maxsize=128)
def _game_input_mask(path: str, mtime_ns: int, size: int, app_id: str) -> int | None:
    start, strings_size, entries = _shard_index(path, mtime_ns, size)
    offset, length = entries[app_id]
    if start + strings_size + offset + length > size:
        return None
    with open(path, "rb") as f:
        f.seek(start)
        strings = f.read(strings_size).decode("utf-8", errors="replace").split("\x00")
        f.seek(start + strings_size + offset)
        record = f.read(length)
    if len(record) != length or record[20] != 0:
        return None
    game, end = _parse_indexed_binary_kv(record, 25, strings)
    if end != length - 1 or str(game.get("appid")) != app_id:
        return None
    config = game.get("config")
    if not isinstance(config, dict):
        return None
    mask = config.get("steamconfigurator3rdpartynative", 0)
    return mask if isinstance(mask, int) and 0 <= mask <= 0xFFFF else None


@lru_cache(maxsize=128)
def _find_appinfo_shard(directory: str, app_id: str, directory_mtime_ns: int) -> str:
    """首次从分片索引定位游戏。已找到的游戏下次只需查对应文件的版本。"""
    with os.scandir(directory) as files:
        for entry in files:
            if not entry.name.startswith("appinfo_") or not entry.name.endswith(".vdf"):
                continue
            stat = entry.stat()
            if app_id in _shard_index(entry.path, stat.st_mtime_ns, stat.st_size)[2]:
                return entry.path
    # 不缓存缺失结果，允许 Steam 在已有分片中补入新游戏。
    raise KeyError(app_id)


def read_steam_input_mask(steam_root: str, app_id: str) -> int | None:
    """仅读取目标游戏开发者的 Steam Input 掩码。分片缺失或无效时保留未知。"""
    try:
        directory = os.path.join(steam_root, "appcache", "appinfo")
        path = _find_appinfo_shard(directory, app_id, os.stat(directory).st_mtime_ns)
        stat = os.stat(path)
        return _game_input_mask(path, stat.st_mtime_ns, stat.st_size, app_id)
    except (OSError, ValueError, KeyError, RecursionError):
        return None


def parse_sharded_appinfo_catalog(
    steam_root: str, filter_app_ids: Optional[set[str]] = None
) -> dict[str, AppCatalogEntry]:
    """按需按索引解析 appcache/appinfo/appinfo_00.vdf .. appinfo_ff.vdf (magic 0x0756442A)。

    当传入 filter_app_ids 时，先仅读取 44B 头部 + 几百字节索引表，未命中的分片直接跳过字符串表与 KV 主体读取，
    既省去数千个无关商店条目的常驻内存，又大幅降低初始化峰值内存。
    """
    catalog: dict[str, AppCatalogEntry] = {}
    if filter_app_ids is not None and not filter_app_ids:
        return catalog

    shard_dir = os.path.join(steam_root, "appcache", "appinfo")
    if not os.path.isdir(shard_dir):
        return catalog

    shard_files = sorted(glob.glob(os.path.join(glob.escape(shard_dir), "appinfo_*.vdf")))
    for fn in shard_files:
        try:
            stat = os.stat(fn)
            start, str_bytes, entries = _shard_index(fn, stat.st_mtime_ns, stat.st_size)
            matched_entries = [
                (app_id, offset, length)
                for app_id, (offset, length) in entries.items()
                if filter_app_ids is None or app_id in filter_app_ids
            ]
            if not matched_entries:
                continue
            with open(fn, "rb") as f:
                f.seek(start)
                rest_buf = f.read()
        except OSError:
            continue

        rest_len = len(rest_buf)
        if str_bytes > rest_len:
            continue

        strs = (
            rest_buf[: str_bytes - 1].decode("utf-8", errors="replace").split("\x00")
            if str_bytes > 1
            else []
        )

        for aid_str, rel_off, _kv_sz in matched_entries:
            p = str_bytes + rel_off + 20
            if p + 5 >= rest_len or rest_buf[p] != 0x00:
                continue
            root_dict, _ = _parse_indexed_binary_kv(
                rest_buf, p + 5, strs, stop_after_common=True
            )
            common = root_dict.get("common")
            if not isinstance(common, dict):
                continue
            ci_common = {k.casefold(): v for k, v in common.items()}
            app_type = str(ci_common.get("type", "")).strip()
            name_en = str(ci_common.get("name", "")).strip()
            name_cn = ""
            nl = ci_common.get("name_localized")
            if isinstance(nl, dict):
                ci_nl = {k.casefold(): v for k, v in nl.items()}
                name_cn = str(
                    ci_nl.get("schinese") or ci_nl.get("tchinese") or ""
                ).strip()
            catalog[aid_str] = AppCatalogEntry(
                app_id=aid_str,
                app_type=app_type,
                name_en=name_en,
                name_cn=name_cn,
            )

        del rest_buf
        del strs

    return catalog


def _extract_localconfig_app_ids(localconfig_path: str) -> set[str]:
    """从 userdata/<account_id>/config/localconfig.vdf 快速提取账号下所有数字 AppID。"""
    app_ids: set[str] = set()
    if not os.path.isfile(localconfig_path):
        return app_ids
    try:
        with open(localconfig_path, "r", encoding="utf-8", errors="replace") as f:
            txt = f.read()
    except OSError:
        return app_ids

    for m in re.finditer(r'"apps"\s*\{', txt, re.IGNORECASE):
        i = m.end()
        n = len(txt)
        depth = 1
        while i < n and depth > 0:
            c = txt[i]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            elif c == '"':
                j = i + 1
                while j < n:
                    if txt[j] == "\\":
                        j += 2
                        continue
                    if txt[j] == '"':
                        break
                    j += 1
                if depth == 1:
                    key = txt[i + 1 : j]
                    if key.isdigit():
                        app_ids.add(key)
                i = j
            i += 1
    return app_ids


def _is_runtime_or_non_game(
    app_id: str,
    app_type: str,
    name_en: str,
    name_cn: str,
    has_user_neptune_vdf: bool,
) -> bool:
    """判断一个条目是否应当从用户「Steam 游戏库」中过滤掉。"""
    if app_id in SYSTEM_VIRTUAL_APP_IDS:
        return True
    if app_id == "228980":
        return True

    display = (name_cn or name_en).strip()
    if not display:
        return not has_user_neptune_vdf

    if has_user_neptune_vdf:
        return False

    t_low = app_type.strip().casefold()
    if t_low in EXCLUDED_APP_TYPES:
        return True

    en_low = name_en.strip().casefold()
    for kw in RUNTIME_NAME_BLACKLIST:
        if kw in en_low:
            return True

    if t_low and t_low not in ("game", "application", "demo"):
        return True

    return False


class SteamScanner:
    """线程安全的 Steam 手柄方案、多方案聚合与离线游戏库扫描器。"""

    def __init__(self, steam_root: Optional[str] = None, account_id: Optional[str] = None) -> None:
        self._lock = threading.RLock()
        if steam_root is None:
            self.steam_root = detect_steam_root()
        else:
            self.steam_root = _normalize_win_path(steam_root) if is_valid_steam_root(steam_root) else ""

        req_acc = (account_id or "").strip()
        if is_valid_account_for_steam_root(self.steam_root, req_acc):
            self.account_id = req_acc
        else:
            self.account_id = detect_active_account_id(self.steam_root)
        try:
            self._config_root = require_account_config_root(self.steam_root, self.account_id)
        except PermissionError:
            self.account_id = "0"
            self._config_root = ""

        self._catalog_cache: dict[str, AppCatalogEntry] = {}
        self._catalog_loaded: bool = False
        self._queried_missing_catalog_ids: set[str] = set()
        self._installed_apps: dict[str, str] = {}
        self._library_folders: list[str] = []
        self._shortcuts_by_dir: dict[str, ShortcutInfo] = {}
        self._shortcuts_by_u32: dict[str, ShortcutInfo] = {}

        self._proxy_pool_ids: set[str] = set()
        self._external_schemes_index: Optional[dict[str, list[GameSavedScheme]]] = None
        self._active_paths: dict[str, Path] = {}
        self._merged_schemes_cache: dict[str, list[GameSavedScheme]] = {}
        self._profiles_cache: Optional[list[ControllerProfile]] = None
        self._library_cache: Optional[list[SteamGameItem]] = None

    @property
    def config_root_dir(self) -> str:
        return self._config_root

    def account_is_current(self) -> bool:
        """在写入前复核登录账号和配置库，防止程序运行期间换号、移库。"""
        if not self._config_root or detect_active_account_id(self.steam_root) != self.account_id:
            return False
        try:
            return require_account_config_root(self.steam_root, self.account_id) == self._config_root
        except PermissionError:
            return False

    def set_proxy_pool_ids(self, proxy_ids: set[str] | list[str]) -> None:
        """登记内部 10 槽位纯 XInput 代理池 AppID 集合，确保不污染用户方案列表与游戏库状态。"""
        clean = {str(x).strip() for x in proxy_ids if str(x).strip()}
        with self._lock:
            if clean != self._proxy_pool_ids:
                self._proxy_pool_ids = clean
                self.invalidate_caches()

    def is_proxy_slot_dir(self, app_id: str, dir_path: Optional[str] = None) -> bool:
        aid = str(app_id or "").strip()
        if not aid or not self._config_root:
            return False
        with self._lock:
            if aid in self._proxy_pool_ids:
                return True
        dp = dir_path or os.path.join(self.config_root_dir, aid)
        return os.path.isfile(os.path.join(dp, PROXY_MARKER_FILENAME))

    def get_library_folders(self) -> list[str]:
        with self._lock:
            if not self._library_folders:
                self._scan_installed_manifests()
            return list(self._library_folders)

    def _refresh_shortcuts(self) -> None:
        if not self._config_root:
            return
        sc_path = os.path.join(
            self.steam_root, "userdata", self.account_id, "config", "shortcuts.vdf"
        )
        shortcuts = parse_shortcuts_vdf(sc_path)
        by_dir: dict[str, ShortcutInfo] = {}
        by_u32: dict[str, ShortcutInfo] = {}
        for sc in shortcuts:
            by_dir[sc.dir_key] = sc
            by_u32[sc.u32_app_id] = sc
        self._shortcuts_by_dir = by_dir
        self._shortcuts_by_u32 = by_u32

    def _scan_installed_manifests(self) -> None:
        libs = steam_library_folders(self.steam_root)

        installed: dict[str, str] = {}
        for lib in libs:
            steamapps_dir = os.path.join(lib, "steamapps")
            if not os.path.isdir(steamapps_dir):
                continue
            for acf_path in glob.glob(os.path.join(glob.escape(steamapps_dir), "appmanifest_*.acf")):
                try:
                    with open(acf_path, "r", encoding="utf-8", errors="replace") as f:
                        acf_data = parse_text_vdf_dict(f.read())
                    state = acf_data.get("AppState", acf_data)
                    if not isinstance(state, dict):
                        continue
                    ci_state = {k.casefold(): v for k, v in state.items()}
                    aid = str(ci_state.get("appid", "")).strip()
                    name = str(ci_state.get("name", "")).strip()
                    if aid.isdigit():
                        installed[aid] = name
                except OSError:
                    continue

        self._library_folders = libs
        self._installed_apps = installed

    def _collect_relevant_account_app_ids_locked(self) -> set[str]:
        """仅聚合当前账号真正相关的数字 AppID (owned | installed | config)，避免缓存数千条无关商店条目。"""
        if not self._installed_apps and not self._library_folders:
            self._scan_installed_manifests()

        lc_path = os.path.join(
            self.steam_root, "userdata", self.account_id, "config", "localconfig.vdf"
        )
        relevant = _extract_localconfig_app_ids(lc_path)
        relevant.update(self._installed_apps.keys())

        cfg_root = self.config_root_dir
        if os.path.isdir(cfg_root):
            try:
                for entry in os.scandir(cfg_root):
                    if entry.is_dir() and entry.name.isdigit():
                        relevant.add(entry.name)
            except OSError:
                pass
        return relevant

    def _ensure_catalog_loaded(self, extra_ids: Optional[set[str]] = None) -> None:
        if not self._catalog_loaded:
            target_ids = self._collect_relevant_account_app_ids_locked()
            if extra_ids:
                target_ids.update(x for x in extra_ids if x.isdigit())
            self._catalog_cache = parse_sharded_appinfo_catalog(
                self.steam_root, filter_app_ids=target_ids
            )
            self._queried_missing_catalog_ids.update(target_ids)
            self._catalog_loaded = True
        elif extra_ids:
            missing = {
                x
                for x in extra_ids
                if x.isdigit()
                and x not in self._catalog_cache
                and x not in self._queried_missing_catalog_ids
            }
            if missing:
                self._queried_missing_catalog_ids.update(missing)
                more = parse_sharded_appinfo_catalog(
                    self.steam_root, filter_app_ids=missing
                )
                self._catalog_cache.update(more)

    def select_clean_proxy_candidates(
        self,
        count: int = 10,
        preferred_existing: Optional[list[str]] = None,
    ) -> list[str]:
        """从账号 localconfig.vdf 自有游戏中确定性挑选 count 个干净空闲数字 AppID 作为纯 XInput 代理槽位池。

        严格排除：
        - 任何已存在真实用户 config/<appid> 目录（无 .sc_proxy_marker）的 AppID
        - configset_FX*.vdf 等任何非 neptune configset 中已有云端/工坊覆盖绑定的 AppID
        - 受保护 AppID (2622380, 413080) 与系统虚拟/运行时 AppID
        优先挑选未安装的自有正版游戏，保证零冲突与跨会话稳定性。
        """
        if not self._config_root:
            return []
        with self._lock:
            self._scan_installed_manifests()
            self._ensure_catalog_loaded()

            cfg_root = self.config_root_dir
            real_user_dirs: set[str] = set()
            if os.path.isdir(cfg_root):
                try:
                    for entry in os.scandir(cfg_root):
                        if entry.is_dir():
                            if not os.path.isfile(
                                os.path.join(entry.path, PROXY_MARKER_FILENAME)
                            ):
                                real_user_dirs.add(entry.name)
                except OSError:
                    pass

            configset_occupied: set[str] = set()
            if os.path.isdir(cfg_root):
                for cf in glob.glob(os.path.join(glob.escape(cfg_root), "configset_*.vdf")):
                    bname = os.path.basename(cf).casefold()
                    if bname == "configset_controller_neptune.vdf":
                        continue
                    try:
                        with open(cf, "r", encoding="utf-8", errors="replace") as f:
                            parsed = parse_text_vdf_dict(f.read())
                        cc = parsed.get("controller_config", {})
                        if isinstance(cc, dict):
                            for k in cc.keys():
                                configset_occupied.add(str(k).strip())
                    except OSError:
                        continue

            forbidden = (
                set(PROTECTED_APP_IDS)
                | set(SYSTEM_VIRTUAL_APP_IDS)
                | set(INTERNAL_NON_PROXY_APP_IDS)
                | real_user_dirs
                | configset_occupied
            )

            lc_path = os.path.join(
                self.steam_root, "userdata", self.account_id, "config", "localconfig.vdf"
            )
            owned_ids = _extract_localconfig_app_ids(lc_path)

            def _is_valid_candidate(aid: str) -> bool:
                return (
                    aid.isdigit()
                    and int(aid) >= 10
                    and aid not in forbidden
                    and aid in owned_ids
                )

            selected: list[str] = []
            seen: set[str] = set()

            if preferred_existing:
                for raw in preferred_existing:
                    cand = str(raw or "").strip()
                    if _is_valid_candidate(cand) and cand not in seen:
                        selected.append(cand)
                        seen.add(cand)
                        if len(selected) >= count:
                            return selected

            pool_candidates: list[tuple[tuple[int, int, int], str]] = []
            for aid in owned_ids:
                if not _is_valid_candidate(aid) or aid in seen:
                    continue
                cat = self._catalog_cache.get(aid)
                app_type = (cat.app_type.strip().casefold() if cat else "")
                name_en = (cat.name_en.strip().casefold() if cat else "")
                if any(kw in name_en for kw in RUNTIME_NAME_BLACKLIST):
                    continue
                # 优先级 0: appinfo 确认为 game 且未安装 -> 优先级 1: application/未知且未安装 -> 优先级 2: 已安装游戏
                type_rank = 0 if app_type == "game" else (1 if app_type in ("application", "demo", "") else 2)
                if type_rank == 2:
                    continue
                inst_rank = 0 if aid not in self._installed_apps else 1
                pool_candidates.append(((inst_rank, type_rank, int(aid)), aid))

            pool_candidates.sort(key=lambda item: item[0])
            for _score, aid in pool_candidates:
                selected.append(aid)
                seen.add(aid)
                if len(selected) >= count:
                    break

            return selected

    def _build_scheme_from_vdf_file(
        self,
        *,
        scheme_id: str,
        app_id: str,
        source_type: str,
        source_label: str,
        vdf_path: str,
        preloaded_text: Optional[str] = None,
    ) -> Optional[GameSavedScheme]:
        from core.vdf_converter import inspect_vdf_xinput_compat

        try:
            if preloaded_text is None:
                with open(vdf_path, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read()
            else:
                text = preloaded_text
        except OSError:
            return None

        if '"controller_mappings"' not in text:
            return None

        root = _parse_vdf_header_root(text)
        ctrl_type = str(root.get("controller_type", "")).strip()
        if ctrl_type.casefold() == "controller_mobile_touch":
            return None

        raw_title = str(root.get("title", "")).strip()
        raw_desc = str(root.get("description", "")).strip()
        loc = root.get("localization", {})
        if not isinstance(loc, dict):
            loc = {}

        title = _resolve_localized_field(raw_title, loc, is_description=False).strip()
        if not title:
            title = os.path.basename(vdf_path)
        desc = _resolve_localized_field(raw_desc, loc, is_description=True).strip()

        orig_siapi, can_xinput = inspect_vdf_xinput_compat(text, is_text=True)
        try:
            mtime = os.path.getmtime(vdf_path)
        except OSError:
            mtime = 0.0

        return GameSavedScheme(
            scheme_id=scheme_id,
            app_id=app_id,
            title=title,
            description=desc,
            source_type=source_type,
            source_label=source_label,
            vdf_path=vdf_path,
            original_is_siapi=orig_siapi,
            can_auto_xinput=can_xinput,
            is_selected=False,
            last_modified=mtime,
        )

    @staticmethod
    def _read_index(path: Path, key: str) -> dict:
        try:
            root = parse_text_vdf_dict(path.read_text(encoding="utf-8-sig"), strict=True)
            value = root.get(key)
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError, RecursionError):
            return {}

    def _selected_template(self, aid: str, reference: str) -> Path | None:
        """只解析 Steam 明确选中的单个文件，拒绝跨游戏引用和任意磁盘路径。"""
        section, _, name = reference.replace("\\", "/").rpartition("/")
        if not name or name in {".", ".."} or ":" in name or "\x00" in name:
            return None
        if section.casefold() == f"cloud_{aid}".casefold():
            folder = Path(self.config_root_dir) / aid
        elif section.casefold() in {"", "templates", "controller_base/templates"}:
            folder = Path(self.steam_root) / "controller_base" / "templates"
        else:
            return None
        return folder / (name if name.casefold().endswith(".vdf") else name + ".vdf")

    def _index_selections(self, workshop_roots: list[Path]) -> dict[str, set[str]]:
        """设备索引优先，随后才是 Neptune、Triton。其他设备只提供工坊绑定证据。"""
        cfg = Path(self.config_root_dir)
        bound: dict[str, set[str]] = {}
        slots = ("controller_neptune", "controller_triton")
        files = sorted(cfg.glob("configset_*.vdf"),
                       key=lambda p: (not p.name.casefold().startswith("configset_fx"), p.name))
        for path in files:
            slot = path.stem[len("configset_"):].casefold()
            for aid, entry in self._read_index(path, "controller_config").items():
                if (not isinstance(entry, dict) or not aid or aid in {".", "..", "0"}
                        or any(c in aid for c in "/\\:\x00")):
                    continue
                pub = str(entry.get("workshop", ""))
                if pub.isdecimal() and pub != "0":
                    bound.setdefault(pub, set()).add(aid)
                if aid in self._active_paths or not (slot.startswith("fx") or slot in slots):
                    continue
                if pub.isdecimal() and pub != "0":
                    files_in_item = self._workshop_files(workshop_roots, pub)
                    if len(files_in_item) == 1:
                        self._active_paths[aid] = files_in_item[0]
                elif entry.get("template"):
                    selected = self._selected_template(aid, str(entry["template"]))
                    if selected:
                        self._active_paths[aid] = selected
                elif entry.get("autosave") == "1" and slot in slots:
                    self._active_paths[aid] = cfg / aid / (slot + ".vdf")
        return bound

    @staticmethod
    def _workshop_files(roots: list[Path], pub: str) -> list[Path]:
        for root in roots:
            try:
                files = sorted(p for p in (root / pub).iterdir()
                               if p.is_file() and p.suffix.casefold() in {".vdf", ".bin"})
                if files:
                    return files
            except OSError:
                continue
        return []

    def _active_path(self, aid: str) -> Path | None:
        folder = Path(self.config_root_dir) / aid
        if aid in self._active_paths:
            path = self._active_paths[aid]
            return path if path.is_file() else None
        # 旧版 Steam 或快捷方式没有 configset，仅认可两种标准默认槽。
        return next((folder / name for name in ("controller_neptune.vdf", "controller_triton.vdf")
                     if (folder / name).is_file()), None)

    @staticmethod
    def _current_workshop_id(active: Path) -> str:
        # 已应用的工坊方案也可能落在本地默认槽。progenitor 只代表来源，
        # 经过编辑另存的布局不能仅因祖先相同就被当作同一份。
        try:
            with active.open(encoding="utf-8-sig", errors="replace") as f:
                url = _parse_vdf_header_root(f.read(8192)).get("url", "")
        except OSError:
            return ""
        item = re.fullmatch(r"workshop://([0-9]+)/?", str(url), re.IGNORECASE)
        return f"workshop:{item[1]}" if item else ""

    def _ensure_external_schemes_indexed_locked(self) -> dict[str, list[GameSavedScheme]]:
        """工坊缓存是多账号共享的。订阅、保存或绑定证据与游戏归属须同时成立。"""
        if self._external_schemes_index is not None:
            return self._external_schemes_index

        index: dict[str, list[GameSavedScheme]] = {}
        steam = Path(self.steam_root)
        # 工坊和手柄配置不一定在同一个库，移库残留时优先读取当前配置所在的库。
        workshops = [Path(lib) / "steamapps" / "workshop" for lib in steam_library_folders(self.steam_root)]
        config_apps = Path(self.config_root_dir).parents[3]
        workshops.sort(key=lambda folder: folder.parent != config_apps)
        contents = [folder / "content" / "241100" for folder in workshops]
        bound = self._index_selections(contents)
        account = steam / "userdata" / self.account_id
        subscriptions = account / "ugc" / "241100_subscriptions.vdf"
        subscribed = {
            str(info["publishedfileid"])
            for info in self._read_index(subscriptions, "subscribedfiles").values()
            if isinstance(info, dict) and info.get("disabled_locally", "0") == "0"
            and str(info.get("publishedfileid", "")).isdecimal()
        }
        installed: set[str] = set()
        has_install_index = False
        has_subscriptions = subscriptions.is_file()
        for workshop in workshops:
            details = self._read_index(workshop / "appworkshop_241100.acf", "AppWorkshop")
            items = details.get("WorkshopItemDetails")
            if not has_subscriptions and isinstance(items, dict):
                subscribed.update(pub for pub, info in items.items()
                                  if isinstance(info, dict) and info.get("subscribedby") == self.account_id)
            local = details.get("WorkshopItemsInstalled")
            if isinstance(local, dict):
                installed.update(local)
                has_install_index = True
        if has_install_index:
            subscribed.intersection_update(installed)

        # 只打开已登记的条目，不遍历全局模板或依据动作名推测游戏归属。
        registered = sorted(pub for pub in subscribed.union(bound) if pub.isdecimal())
        sources = [(f"workshop:{pub}", bound.get(pub), self._workshop_files(contents, pub))
                   for pub in registered]
        remote = account / "241100" / "remote"
        sources.extend((f"cloud:{path.name}", None, [path])
                       for path in sorted(remote.glob("*_controller_config.vdf")))
        for scheme_id, apps, files in sources:
            for path in files:
                try:
                    if path.stat().st_size > 2 * 1024 * 1024:
                        continue
                    text = path.read_text(encoding="utf-8-sig", errors="replace")
                except OSError:
                    continue
                if not apps:
                    header = _parse_vdf_header_root(text)
                    aid = _extract_app_id_from_vdf_urls(
                        str(header.get("url", "")), str(header.get("progenitor", ""))
                    )
                    if not aid or aid == "0":
                        continue
                    targets = {aid}
                else:
                    targets = apps
                scheme = self._build_scheme_from_vdf_file(
                    scheme_id=scheme_id,
                    app_id=next(iter(targets)),
                    source_type="workshop",
                    source_label="创意工坊·云端",
                    vdf_path=str(path),
                    preloaded_text=text,
                )
                if scheme:
                    for aid in targets:
                        if path != self._active_paths.get(aid):
                            index.setdefault(aid, []).append(replace(scheme, app_id=aid))
                    break

        self._external_schemes_index = index
        return index

    def get_game_schemes(
        self,
        app_id: str,
        selected_scheme_id: str = "",
        force_refresh: bool = False,
    ) -> list[GameSavedScheme]:
        """只列出 Steam 当前布局与当前账号登记的该游戏工坊或云端布局。"""
        if not self._config_root:
            return []
        aid = str(app_id or "").strip()
        if not aid or aid in {"0", ".", ".."} or any(c in aid for c in "/\\:\x00"):
            return []

        with self._lock:
            if force_refresh:
                self.invalidate_caches()
            if self.is_proxy_slot_dir(aid):
                return []
            base_schemes = self._merged_schemes_cache.get(aid)
            if base_schemes is None:
                ext_index = self._ensure_external_schemes_indexed_locked()
                built: list[GameSavedScheme] = []
                active = self._active_path(aid)
                if active:
                    scheme = self._build_scheme_from_vdf_file(
                        scheme_id=f"local:{aid}:{active.name}",
                        app_id=aid,
                        source_type="active",
                        source_label="Steam 当前布局",
                        vdf_path=str(active),
                    )
                    if scheme:
                        built.append(scheme)
                extras = ext_index.get(aid, [])
                current_id = self._current_workshop_id(active) if active and built and extras else ""
                built.extend(s for s in extras if s.scheme_id != current_id)

                title_counts: dict[str, int] = {}
                for s in built:
                    tk = s.title.casefold()
                    title_counts[tk] = title_counts.get(tk, 0) + 1

                for idx, s in enumerate(built):
                    if (
                        title_counts.get(s.title.casefold(), 0) > 1
                        and s.source_type != "active"
                    ):
                        meta = inspect_controller_vdf(s.vdf_path)
                        short_ct = _CONTROLLER_TYPE_SHORT_LABELS.get(
                            meta.controller_type.casefold(), ""
                        )
                        tag = (
                            short_ct
                            or os.path.splitext(os.path.basename(s.vdf_path))[0]
                        )
                        built[idx] = replace(s, title=f"{s.title} [{tag}]")

                self._merged_schemes_cache[aid] = built
                base_schemes = built

            if not base_schemes:
                return []

            schemes = [replace(s, is_selected=False) for s in base_schemes]
            sel_clean = (selected_scheme_id or "").strip()
            # 旧的本地副本和模板 ID 不再有效，回退到 Steam 当前布局。
            matched_idx = next((i for i, s in enumerate(schemes) if s.scheme_id == sel_clean), None)
            if matched_idx is None:
                matched_idx = next((i for i, s in enumerate(schemes) if s.source_type == "active"), None)
            if matched_idx is not None:
                schemes[matched_idx] = replace(schemes[matched_idx], is_selected=True)
            return schemes

    def resolve_game_name(self, app_id_or_dir: str) -> str:
        """根据 AppID、目录名或非 Steam 快捷方式 u32 ID 解析最易读的中文/原版游戏名称。"""
        key = (app_id_or_dir or "").strip()
        if not key or key == "0":
            return "Steam 自动跟随"
        if key in SYSTEM_SPECIAL_NAMES:
            return SYSTEM_SPECIAL_NAMES[key]
        if not self._config_root:
            return f"AppID {key}" if key.isdigit() else key

        with self._lock:
            if not self._shortcuts_by_dir:
                self._refresh_shortcuts()
            sc_dir = self._shortcuts_by_dir.get(key.casefold())
            if sc_dir:
                return sc_dir.app_name
            sc_u32 = self._shortcuts_by_u32.get(key)
            if sc_u32:
                return sc_u32.app_name

            self._ensure_catalog_loaded(extra_ids={key} if key.isdigit() else None)
            if not self._installed_apps and not self._library_folders:
                self._scan_installed_manifests()

            entry = self._catalog_cache.get(key)
            if entry:
                if entry.name_cn:
                    return entry.name_cn
                if entry.name_en:
                    return entry.name_en

            acf_name = self._installed_apps.get(key)
            if acf_name:
                return acf_name

            if not key.isdigit():
                return key
            return f"AppID {key}"

    def resolve_force_id(self, app_id_or_dir: str) -> str:
        """获取下发给 steam://forceinputappid/<force_id> 的目标 ID。"""
        key = (app_id_or_dir or "").strip()
        if not key:
            return "0"
        if key.isdigit():
            return key
        with self._lock:
            if not self._shortcuts_by_dir:
                self._refresh_shortcuts()
            sc = self._shortcuts_by_dir.get(key.casefold())
            if sc:
                return sc.u32_app_id
        return key

    def matches_app_or_force_id(self, target_id: str, loaded_id: str, loaded_vdf_path: str = "") -> bool:
        """判断日志刷出的 loaded_id / loaded_vdf_path 是否与锁定的 target_id 匹配 (兼容非 Steam 快捷方式)。"""
        t = (target_id or "").strip()
        l = (loaded_id or "").strip()
        if not t or not l:
            return False
        if t.casefold() == l.casefold():
            return True

        with self._lock:
            if not self._shortcuts_by_dir:
                self._refresh_shortcuts()
            sc_by_dir = self._shortcuts_by_dir.get(t.casefold())
            if sc_by_dir and l == sc_by_dir.u32_app_id:
                return True
            sc_by_u32 = self._shortcuts_by_u32.get(t)
            if sc_by_u32 and l.casefold() == sc_by_u32.dir_key:
                return True

        if loaded_vdf_path:
            norm_p = os.path.normpath(loaded_vdf_path).casefold()
            marker = os.path.join("config", t.casefold(), "").casefold()
            if marker in norm_p:
                return True
        return False

    def get_profiles(
        self,
        force_refresh: bool = False,
        selected_schemes: Optional[dict[str, str]] = None,
    ) -> list[ControllerProfile]:
        """扫描 Steam Controller Configs/<account_id>/config/* 下的全部已有用户手柄方案（自动过滤内部代理槽位）。"""
        if not self._config_root:
            return []
        with self._lock:
            if self._profiles_cache is None or force_refresh:
                self._refresh_shortcuts()
                self._scan_installed_manifests()
                self._ensure_catalog_loaded()
                if force_refresh:
                    self.invalidate_caches()
                self._ensure_external_schemes_indexed_locked()

                cfg_root = self.config_root_dir
                profiles: list[ControllerProfile] = []
                if os.path.isdir(cfg_root):
                    try:
                        subdirs = [e for e in os.scandir(cfg_root) if e.is_dir()]
                    except OSError:
                        subdirs = []

                    for app_id in sorted({entry.name for entry in subdirs}.union(self._active_paths)):
                        if self.is_proxy_slot_dir(app_id):
                            continue
                        schemes = self.get_game_schemes(app_id)
                        current = next((s for s in schemes if s.source_type == "active"), None)
                        if current is None:
                            continue
                        vdf_path = current.vdf_path
                        meta = inspect_controller_vdf(vdf_path)

                        is_shortcut = not app_id.isdigit() or app_id in self._shortcuts_by_u32
                        force_id = self.resolve_force_id(app_id)
                        game_name = self.resolve_game_name(app_id)

                        vdf_title = meta.title
                        if os.path.basename(vdf_path) == "controller_triton.vdf" and "[Triton]" not in vdf_title:
                            vdf_title = f"{vdf_title} [Triton]"

                        profiles.append(
                            ControllerProfile(
                                app_id=app_id,
                                game_name=game_name,
                                vdf_title=vdf_title,
                                vdf_description=meta.description,
                                vdf_path=vdf_path,
                                controller_type=meta.controller_type or "controller_triton",
                                is_siapi=meta.is_siapi,
                                is_desktop=(app_id == "413080"),
                                is_protected=(app_id in PROTECTED_APP_IDS),
                                is_shortcut=is_shortcut,
                                force_id=force_id,
                                last_modified=current.last_modified,
                                scheme_count=len(schemes),
                                selected_scheme_id=current.scheme_id,
                                selected_scheme_title=current.title,
                            )
                        )

                def _profile_sort_key(p: ControllerProfile) -> tuple[int, int, float, str]:
                    if p.app_id == "2622380":
                        tier = 0
                    elif p.app_id == "413080":
                        tier = 1
                    elif p.app_id in SYSTEM_VIRTUAL_APP_IDS:
                        tier = 3
                    else:
                        tier = 2
                    return (
                        tier,
                        0 if not p.is_siapi else 1,
                        -p.last_modified,
                        p.game_name.casefold(),
                    )

                profiles.sort(key=_profile_sort_key)
                self._profiles_cache = profiles
                gc.collect()

            if not selected_schemes:
                return [replace(p) for p in self._profiles_cache]

            enriched: list[ControllerProfile] = []
            for p in self._profiles_cache:
                pref_sid = selected_schemes.get(p.app_id, "")
                if pref_sid and pref_sid != p.selected_scheme_id:
                    schemes = self.get_game_schemes(
                        p.app_id, selected_scheme_id=pref_sid, force_refresh=False
                    )
                    sel_s = next((s for s in schemes if s.is_selected), None)
                    if sel_s is not None:
                        enriched.append(
                            replace(
                                p,
                                scheme_count=max(1, len(schemes)),
                                selected_scheme_id=sel_s.scheme_id,
                                selected_scheme_title=sel_s.title,
                            )
                        )
                        continue
                enriched.append(replace(p))
            return enriched

    def get_library_games(self, force_refresh: bool = False) -> list[SteamGameItem]:
        """离线聚合游戏库并关联 Steam 当前布局，自动忽略内部代理目录。"""
        if not self._config_root:
            return []
        with self._lock:
            if self._library_cache is not None and not force_refresh:
                return list(self._library_cache)
            if force_refresh:
                self.invalidate_caches()
            self._ensure_external_schemes_indexed_locked()

            self._scan_installed_manifests()
            self._ensure_catalog_loaded()

            lc_path = os.path.join(
                self.steam_root, "userdata", self.account_id, "config", "localconfig.vdf"
            )
            owned_ids = _extract_localconfig_app_ids(lc_path)
            owned_ids.update(self._installed_apps.keys())
            owned_ids.update(self._active_paths)

            cfg_root = self.config_root_dir
            if os.path.isdir(cfg_root):
                try:
                    for entry in os.scandir(cfg_root):
                        if (
                            entry.is_dir()
                            and entry.name.isdigit()
                            and not self.is_proxy_slot_dir(entry.name, entry.path)
                        ):
                            owned_ids.add(entry.name)
                except OSError:
                    pass

            games: list[SteamGameItem] = []
            for aid in owned_ids:
                if not aid.isdigit():
                    continue
                cfg_dir = os.path.join(cfg_root, aid)
                is_proxy = self.is_proxy_slot_dir(aid, cfg_dir)
                active = None if is_proxy else self._active_path(aid)
                active_vdf_path = str(active) if active else os.path.join(cfg_dir, "controller_neptune.vdf")
                has_neptune = active is not None
                is_installed = aid in self._installed_apps

                cat = self._catalog_cache.get(aid)
                app_type = cat.app_type if cat else ""
                name_en = cat.name_en if cat else ""
                name_cn = cat.name_cn if cat else ""

                if not name_en and is_installed:
                    name_en = self._installed_apps.get(aid, "")

                if _is_runtime_or_non_game(
                    aid, app_type, name_en, name_cn, has_neptune
                ):
                    continue

                display_name = name_cn or name_en or f"AppID {aid}"

                cur_title = ""
                cur_siapi = False
                if has_neptune:
                    vdf_meta = inspect_controller_vdf(active_vdf_path)
                    cur_title = vdf_meta.title
                    cur_siapi = vdf_meta.is_siapi

                games.append(
                    SteamGameItem(
                        app_id=aid,
                        name=display_name,
                        name_en=name_en or display_name,
                        name_cn=name_cn,
                        is_installed=is_installed,
                        has_neptune_config=has_neptune,
                        active_vdf_path=active_vdf_path,
                        current_vdf_title=cur_title,
                        current_is_siapi=cur_siapi,
                        is_protected=(aid in PROTECTED_APP_IDS),
                    )
                )

            games.sort(
                key=lambda g: (
                    0 if g.has_neptune_config else 1,
                    0 if g.is_installed else 1,
                    g.name.casefold(),
                    int(g.app_id),
                )
            )
            self._library_cache = games
            gc.collect()
            return list(games)

    def search_library_games(self, query: str) -> list[SteamGameItem]:
        """按简体中文名、英文名、AppID 子串忽略大小写毫秒级检索游戏库。"""
        games = self.get_library_games(force_refresh=False)
        q_raw = (query or "").strip()
        if not q_raw:
            return games

        q = q_raw.casefold()
        q_clean = _NORMALIZE_SEARCH_RE.sub("", q)

        scored: list[tuple[tuple[int, int, int, int, str], SteamGameItem]] = []
        for g in games:
            cn_low = g.name_cn.casefold()
            en_low = g.name_en.casefold()
            disp_low = g.name.casefold()
            aid = g.app_id

            exact_aid = q == aid
            sub_aid = q in aid
            sub_name = (q in cn_low) or (q in en_low) or (q in disp_low)
            sub_clean = False
            if not sub_name and q_clean:
                cn_clean = _NORMALIZE_SEARCH_RE.sub("", cn_low)
                en_clean = _NORMALIZE_SEARCH_RE.sub("", en_low)
                sub_clean = (q_clean in cn_clean) or (q_clean in en_clean)

            if not (exact_aid or sub_aid or sub_name or sub_clean):
                continue

            if exact_aid or disp_low == q or cn_low == q or en_low == q:
                match_rank = 0
            elif (
                disp_low.startswith(q)
                or cn_low.startswith(q)
                or en_low.startswith(q)
                or aid.startswith(q)
            ):
                match_rank = 1
            elif sub_name or sub_aid:
                match_rank = 2
            else:
                match_rank = 3

            sort_key = (
                match_rank,
                0 if g.has_neptune_config else 1,
                0 if g.is_installed else 1,
                int(aid) if exact_aid else 0,
                disp_low,
            )
            scored.append((sort_key, g))

        scored.sort(key=lambda pair: pair[0])
        return [pair[1] for pair in scored]

    def invalidate_caches(self) -> None:
        with self._lock:
            self._profiles_cache = None
            self._library_cache = None
            self._external_schemes_index = None
            self._active_paths.clear()
            self._merged_schemes_cache.clear()
