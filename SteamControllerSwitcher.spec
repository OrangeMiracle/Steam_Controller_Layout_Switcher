# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir --noconsole build specification for Steam 手柄方案切换器."""

import os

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
        part.startswith(("vigem", "vgamepad", "sdl3", "libsdl3"))
        or "core." + part.split(".")[0] in _BLOCKED_MODULES
        or part in _BLOCKED_MODULES
        for part in normalized.split("/")
    )


for table in (a.pure, a.scripts, a.binaries, a.datas, a.zipped_data):
    for target, source, _ in table:
        if _blocked(target) or (source and _blocked(source)):
            raise SystemExit(f"Forbidden controller dependency: {target} ({source})")

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Steam手柄方案切换器",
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

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Steam手柄方案切换器",
)
