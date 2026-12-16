"""Build an SDL test library with only the in-memory joystick driver.

Usage: python tests/build_memory_sdl.py <official SDL3-3.4.18.zip> <new scratch directory>
The resulting library is only for tests/sdl_memory.py. Never distribute it.
"""
import hashlib
from pathlib import Path
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
REVISION = "scs-memory-only-3.4.18"


def build(archive, work):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != (
        "9cd42377704398796071b8597cd7e21da254a43bad98c4199739647adc13fa6f"
    ):
        raise ValueError("Expected the SDL3-3.4.18 source zip")
    work.mkdir(parents=True)
    with zipfile.ZipFile(archive) as z:
        z.extractall(work)
    source = work / "SDL3-3.4.18"
    subprocess.run([sys.executable, "-B", ROOT / "native/apply_patch.py", source], check=True)

    # HIDAPI may enumerate even when its hints are disabled. Do not register
    # ANY physical driver, and compile HIDAPI out altogether.
    joystick = source / "src/joystick/SDL_joystick.c"
    text = joystick.read_text(encoding="utf-8")
    start = text.index("static SDL_JoystickDriver *SDL_joystick_drivers[] = {")
    end = text.index("\n};", start)
    text = (text[:start] + "static SDL_JoystickDriver *SDL_joystick_drivers[] = {\n"
            "    &SDL_VIRTUAL_JoystickDriver," + text[end:])
    text = text.replace("SDL_InitSteamVirtualGamepadInfo();", "")
    joystick.write_text(text, encoding="utf-8")
    # The upstream CMake option depends on HIDAPI, although the virtual
    # backend itself does not. Enable this one backend without that dependency.
    cmake = source / "CMakeLists.txt"
    text = cmake.read_text(encoding="utf-8")
    cmake.write_text(text.replace("  if(SDL_VIRTUAL_JOYSTICK)",
                                  "  if(TRUE) # memory-only test"), encoding="utf-8")
    main = source / "src/SDL.c"
    text = main.read_text(encoding="utf-8")
    main.write_text(text.replace("return SDL_REVISION;", f'return "{REVISION}";'), encoding="utf-8")
    out = work / "build"
    subprocess.run([
        "cmake", "-S", source, "-B", out, "-G", "Visual Studio 17 2022", "-A", "x64",
        "-DSDL_STATIC=OFF", "-DSDL_SHARED=ON", "-DSDL_TESTS=OFF", "-DSDL_TEST_LIBRARY=OFF",
        "-DSDL_EXAMPLES=OFF", "-DSDL_INSTALL=OFF", "-DSDL_LIBC=OFF",
        "-DSDL_HIDAPI=OFF", "-DSDL_HIDAPI_JOYSTICK=OFF", "-DSDL_HAPTIC=OFF", "-DSDL_SENSOR=OFF",
    ], check=True)
    subprocess.run(["cmake", "--build", out, "--config", "Release",
                    "--target", "SDL3-shared", "--parallel", "6"], check=True)
    print(out / "Release/SDL3.dll")


if __name__ == "__main__":
    build(*(Path(arg).resolve() for arg in sys.argv[1:]))
