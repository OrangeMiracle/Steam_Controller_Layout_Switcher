"""只读核验随切换器分发的 SDL3 库，不在当前进程中加载它。"""

from __future__ import annotations

from hashlib import file_digest
from pathlib import Path
import sys

from core.hajimi_devices import SDL_GUIDS


PULSE_DLL_SHA256 = "2586748029f52eb103311f79fa1b7563ca670abe804f3a65504a89dd0e219dcc"


def verified_pulse_library() -> str:
    if getattr(sys, "frozen", False):
        base = Path(sys._MEIPASS)
        folder = base / "pulse"
    else:
        base = Path(__file__).resolve().parents[1]
        folder = base / "native" / "out"
    library = folder / "SwitcherSDL3.dll"
    if not library.is_absolute() or not library.is_file():
        raise ValueError("缺少随附的 SwitcherSDL3.dll，请使用完整安装包。")
    if library.resolve(strict=True) != library:
        raise ValueError("SwitcherSDL3.dll 路径被重定向，请使用原始安装目录。")
    # 上游 SDL 3.4.18 在 Windows 用 GetEnvironmentVariableA / LoadLibraryA，
    # 且把逗号视为其他候选库的分隔符，不能让路径截断或被替换。
    path = str(library)
    encoded = path.encode("mbcs", errors="replace")
    if "," in path or len(encoded) >= 260 or encoded.decode("mbcs", errors="replace") != path:
        raise ValueError("无法可靠读取 SwitcherSDL3.dll 路径，请将切换器移至较短且不含逗号的英文目录。")
    with library.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    if digest != PULSE_DLL_SHA256:
        raise ValueError("SwitcherSDL3.dll 的 SHA-256 校验失败，请使用完整安装包。")
    return path


def render_start_press(sources: tuple[str, ...]) -> str:
    buttons = ",".join(sources)
    return ";".join(f"{guid}:{buttons}" for guid in SDL_GUIDS)
