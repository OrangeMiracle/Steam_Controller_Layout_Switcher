"""Rebuild the x64 SwitcherSDL3 library from a pinned upstream source archive."""

from hashlib import file_digest
import os
from pathlib import Path
import shutil
import subprocess
import urllib.request
import zipfile

from apply_patch import patch


NATIVE = Path(__file__).resolve().parent
WORK = NATIVE.parent / "build" / "sdl-pulse"
VERSION = "3.4.18"
ARCHIVE = f"SDL3-{VERSION}.zip"
URL = f"https://github.com/libsdl-org/SDL/releases/download/release-{VERSION}/{ARCHIVE}"
SHA256 = "9cd42377704398796071b8597cd7e21da254a43bad98c4199739647adc13fa6f"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def build() -> None:
    cmake = shutil.which("cmake") or Path(os.environ["ProgramFiles"]) / "CMake/bin/cmake.exe"
    source = WORK / f"SDL3-{VERSION}"
    build_dir = WORK / "cmake"
    archive = WORK / ARCHIVE
    WORK.mkdir(parents=True, exist_ok=True)
    if not archive.is_file() or digest(archive) != SHA256:
        temporary = archive.with_suffix(".zip.part")
        with urllib.request.urlopen(URL, timeout=90) as response, temporary.open("wb") as output:
            shutil.copyfileobj(response, output)
        if digest(temporary) != SHA256:
            raise ValueError(f"Upstream SDL archive failed SHA-256 verification: {temporary}")
        temporary.replace(archive)
    with zipfile.ZipFile(archive) as package:
        package.extractall(WORK)
    if (source / "LICENSE.txt").read_text() != (NATIVE / "SDL3-LICENSE.txt").read_text():
        raise ValueError("The included SDL license differs from the upstream license")
    patch(source)
    configure = [
        cmake, "-S", source, "-B", build_dir, "-G", "Visual Studio 17 2022", "-A", "x64",
        "-DSDL_STATIC=OFF", "-DSDL_SHARED=ON", "-DSDL_TESTS=OFF", "-DSDL_TEST_LIBRARY=OFF",
        "-DSDL_EXAMPLES=OFF", "-DSDL_INSTALL=OFF", "-DSDL_LIBC=OFF",
        "-DCMAKE_SHARED_LINKER_FLAGS_RELEASE=/INCREMENTAL:NO /OPT:REF /OPT:ICF /Brepro",
        "-DCMAKE_C_FLAGS_RELEASE=/O2 /Ob2 /DNDEBUG /MP8 /Brepro",
        # VS uses the C++ flags for this mixed-language target, including its C files.
        # Map __FILE__ in SDL assertion messages to a stable relative path.
        "-DCMAKE_CXX_FLAGS_RELEASE=/O2 /Ob2 /DNDEBUG /MP8 /Brepro "
        f'/experimental:deterministic "/pathmap:{source}=SDL3"',
    ]
    # SDL enables C++ partway through configuration on Windows. Regenerate with
    # both language caches populated so a fresh VS build gets the Release flags.
    subprocess.run(configure, check=True)
    subprocess.run(configure, check=True)
    subprocess.run([
        cmake, "--build", build_dir, "--config", "Release", "--target", "SDL3-shared",
        "--parallel", "8",
    ], check=True)
    dll = NATIVE / "out" / "SwitcherSDL3.dll"
    dll.parent.mkdir(exist_ok=True)
    built = build_dir / "Release" / "SDL3.dll"
    if not dll.exists() or digest(built) != digest(dll):
        temp_dll = dll.with_suffix(".dll.part")
        shutil.copyfile(built, temp_dll)
        temp_dll.replace(dll)
    print(f"{dll}\nSHA-256 {digest(dll)}")
    print("If this hash changed, verify the build before updating the expected hashes in src/hajimi.rs and packaging/windows.ps1.")


if __name__ == "__main__":
    build()
