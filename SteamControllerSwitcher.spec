# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir --noconsole build specification for Steam 手柄方案切换器."""

import ast
import hashlib
import os
import shutil
import stat
import uuid
import zipfile
from pathlib import Path

block_cipher = None

_BLOCKED_MODULES = (
    "core.hajimi_pad_io",
    "core.hajimi_session",
    "core.hajimi_timing",
    "core.hajimi_worker",
    "vgamepad",
    "vigem",
    "sdl3",
)

# 仅保留 main.py / core/* / ui/* 实际 AST 依赖，严格剔除全局环境重型第三方库与冗余标准库
EXCLUDES = [
    # 全局环境无关重型第三方库
    "torch",
    "torchvision",
    "torchaudio",
    "cv2",
    "numpy",
    "scipy",
    "matplotlib",
    "polars",
    "pandas",
    "onnx",
    "onnxruntime",
    "onnxslim",
    "frida",
    "ultralytics",
    "pydantic",
    "pydantic_core",
    "Flask",
    "flask",
    "uvicorn",
    "starlette",
    "werkzeug",
    "jinja2",
    "click",
    "typer",
    "psutil",
    "keyboard",
    *_BLOCKED_MODULES,
    "dxcam",
    "comtypes",
    "cryptography",
    "cffi",
    "pycparser",
    "capstone",
    "httpx",
    "httpcore",
    "anyio",
    "requests",
    "urllib3",
    "certifi",
    "charset_normalizer",
    "idna",
    "openai",
    "mcp",
    "fastmcp",
    "rich",
    "pygments",
    "openpyxl",
    "psd_tools",
    "aggdraw",
    "fonttools",
    "contourpy",
    "cycler",
    "kiwisolver",
    "pyparsing",
    "sympy",
    "mpmath",
    "networkx",
    "huggingface_hub",
    "yaml",
    "PyYAML",
    "keyring",
    "setuptools",
    "pkg_resources",
    "pip",
    "wheel",
    "packaging",
    # 无关 pywin32 / COM 组件
    "win32com",
    "pythoncom",
    "pythonwin",
    "adodbapi",
    "isapi",
    "win32ui",
    # 冗余标准库及 Tcl/Tk 演示/测试模块
    "unittest",
    "pydoc",
    "doctest",
    "pdb",
    "sqlite3",
    "asyncio",
    "multiprocessing",
    "concurrent",
    "xml",
    "xmlrpc",
    "http",
    "email",
    "urllib",
    "ftplib",
    "poplib",
    "imaplib",
    "smtplib",
    "ssl",
    "venv",
    "ensurepip",
    "idlelib",
    "turtle",
    "turtledemo",
    "tkinter.tix",
    "tkinter.test",
    "tkinter.ttk",
    "test",
    "distutils",
]

APP = "Steam手柄方案切换器"
root = Path(SPECPATH)
pulse_dll = root / "native/out/SwitcherSDL3.dll"
if not pulse_dll.is_file():
    raise SystemExit("Missing SwitcherSDL3.dll. Run: python -B native/build_sdl.py")
license_file = root / "native/SDL3-LICENSE.txt"
if not license_file.is_file() or not license_file.read_bytes().strip():
    raise SystemExit("Missing native/SDL3-LICENSE.txt")
module = ast.parse((root / "core/hajimi_pulse.py").read_text(encoding="utf-8-sig"))
pins = [
    ast.literal_eval(node.value)
    for node in module.body
    if isinstance(node, ast.Assign)
    and any(isinstance(t, ast.Name) and t.id == "PULSE_DLL_SHA256" for t in node.targets)
]
if pins != [hashlib.sha256(pulse_dll.read_bytes()).hexdigest()]:
    raise SystemExit("SwitcherSDL3.dll SHA-256 mismatch or missing pin")

a = Analysis(
    ["main.py"],
    pathex=[SPECPATH],
    binaries=[],
    datas=[],
    hiddenimports=[
        "PIL.Image",
        "PIL.ImageDraw",
        "PIL.ImageTk",
        "PIL._imagingtk",
        "core.ingame_worker",
        "core.backend_service",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)

# 剔除 Tcl/Tk 中本程序完全不使用的庞大时区与多国语言演示数据（保留 _tcl_data/encoding 以兼容中文系统 cp936）
_SKIP_DATA_PREFIXES = (
    "_tcl_data/tzdata",
    "_tcl_data/msgs",
    "_tk_data/msgs",
    "_tk_data/demos",
    "_tk_data/images",
    "tcl8/8.5/tcltest",
    "tcl8/8.6/http",
)
a.datas = [
    entry
    for entry in a.datas
    if not entry[0].replace("\\", "/").startswith(_SKIP_DATA_PREFIXES)
]

# Fail closed if a hook or a transitive dependency reintroduces the bridge.
# Check both names so renaming a collected file cannot hide its origin.
def _blocked(path):
    normalized = "/" + path.replace("\\", "/").casefold() + "/"
    return "/assets/pad/" in normalized or any(
        part.startswith(("vigem", "vgamepad", "sdl3", "libsdl3", "switchersdl3"))
        or "core." + part.split(".")[0] in _BLOCKED_MODULES
        or part in _BLOCKED_MODULES
        for part in normalized.split("/")
    )


for table in (a.pure, a.scripts, a.binaries, a.datas, a.zipped_data):
    for target, source, _ in table:
        if _blocked(target) or (source and _blocked(source)):
            raise SystemExit(f"Forbidden controller dependency: {target} ({source})")

# Only admit the explicitly pinned build after checking implicit dependencies.
# Keep the DLL as DATA to preserve its exact bytes and avoid dependency scanning.
for asset in (pulse_dll, license_file):
    a.datas.append((os.path.join("pulse", asset.name), str(asset), "DATA"))

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(SPECPATH, "assets", "app_icon.ico"),
)

def reject_link(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (path.is_symlink()
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or stat.S_ISREG(info.st_mode) and info.st_nlink > 1):
        raise SystemExit(f"Refusing to publish through a link: {path}")


# Collect into a fresh sibling so PyInstaller never deletes a user's settings.
output = Path(DISTPATH)
reject_link(output)
target = output / APP
reject_link(target)
token = uuid.uuid4().hex
stage = output / (".stage-" + token)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=stage.name,
)

# Archive only the freshly collected files, before carrying local settings forward.
pulse = stage / "_internal" / "pulse"
if hashlib.sha256((pulse / pulse_dll.name).read_bytes()).hexdigest() != pins[0]:
    raise SystemExit("Packaged SwitcherSDL3.dll SHA-256 mismatch")
if (pulse / license_file.name).read_bytes() != license_file.read_bytes():
    raise SystemExit("Packaged SDL license mismatch")
archive = stage.with_suffix(".zip")
with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED) as package:
    for item in sorted(stage.rglob("*")):
        if item.is_file():
            if item.name.casefold() == "settings.json":
                raise SystemExit("Unexpected settings.json in distribution")
            package.write(item, Path(APP) / item.relative_to(stage))

if target.exists():
    for item in stage.rglob("*"):
        destination = target / item.relative_to(stage)
        reject_link(destination)
        if destination.exists() and destination.is_dir() != item.is_dir():
            raise SystemExit(f"File/directory conflict: {destination}")
    # Preserve settings and other user-created files. No stale files enter the ZIP.
    shutil.copytree(stage, target, dirs_exist_ok=True)
    shutil.rmtree(stage)
else:
    stage.rename(target)
archive.replace(output / (APP + ".zip"))
