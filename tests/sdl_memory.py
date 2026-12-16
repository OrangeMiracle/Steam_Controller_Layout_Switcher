"""Run with an official SDL3.dll and *only* the isolated DLL from build_memory_sdl.py.

python tests/sdl_memory.py path/to/SDL3.dll scratch/build/Release/SDL3.dll
Each scenario uses a fresh process, with a revision check before SDL_Init.
"""
from contextlib import contextmanager
import ctypes as c
from hashlib import sha256
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time

from build_memory_sdl import REVISION

OFFICIAL_SHA = "2b4b128d8d510cc2d442693cf848c050d700d43dc667afe9e5fd82b0570d667e"
B, R3, R4 = 1, 8, 12
DOWN, UP = 0x651, 0x652
GUID = "ff000000341200007856000000007601"
OTHER = "ff000000341200007956000000007601"
MAPPING = "a:b0,b:b1,x:b3,y:b2,rightstick:b8,rightstick:b12,leftstick:b13,"


class Descriptor(c.Structure):
    # SDL_VirtualJoystickDesc, SDL 3.4.18 x64. No callbacks, effects or sensors.
    _fields_ = [
        ("version", c.c_uint32),
        *((name, c.c_uint16) for name in
          "type pad vendor product axes buttons balls hats touchpads sensors pad1 pad2".split()),
        ("button_mask", c.c_uint32), ("axis_mask", c.c_uint32),
        ("name", c.c_char_p), ("unused", c.c_void_p * 11),
    ]


def load(path):
    if sha256(path.read_bytes()).hexdigest() != OFFICIAL_SHA:
        raise RuntimeError("Unexpected upstream SDL3.dll")
    api = c.CDLL(str(path))

    def bind(name, result, *args):
        fn = getattr(api, "SDL_" + name)
        fn.restype, fn.argtypes = result, list(args)
        setattr(api, name, fn)

    ptr, uint, integer, flag = c.c_void_p, c.c_uint32, c.c_int, c.c_bool
    bind("GetRevision", c.c_char_p)
    # DYNAPI falls back silently on load failure. Never initialize the stock
    # driver table, even if the test path or environment was misconfigured.
    if api.GetRevision() != REVISION.encode():
        raise RuntimeError("DYNAPI did not route to the memory-only test build")
    bind("GetVersion", integer)
    if api.GetVersion() != 3004018:
        raise RuntimeError("Unexpected SDL version")
    bind("Init", flag, uint)
    bind("Quit", None)
    bind("GetError", c.c_char_p)
    bind("AttachVirtualJoystick", uint, c.POINTER(Descriptor))
    bind("IsJoystickVirtual", flag, uint)
    bind("DetachVirtualJoystick", flag, uint)
    bind("OpenGamepad", ptr, uint)
    bind("CloseGamepad", None, ptr)
    bind("GetGamepadJoystick", ptr, ptr)
    bind("SetJoystickVirtualButton", flag, ptr, integer, flag)
    bind("GetJoystickButton", flag, ptr, integer)
    bind("GetGamepadButton", flag, ptr, integer)
    bind("UpdateGamepads", None)
    bind("UpdateJoysticks", None)
    bind("PollEvent", flag, ptr)
    return api


class Pad:
    def __init__(self, api, gamepad):
        self.api, self.gamepad = api, gamepad
        self.joy = api.GetGamepadJoystick(gamepad)
        assert self.joy, api.GetError()

    def set(self, button, down):
        assert self.api.SetJoystickVirtualButton(self.joy, button, down), self.api.GetError()
        self.api.UpdateGamepads()

    def raw(self, button):
        return self.api.GetJoystickButton(self.joy, button)

    def get(self, button):
        return self.api.GetGamepadButton(self.gamepad, button)

    def events(self, button):
        event = c.create_string_buffer(128)
        result = []
        while self.api.PollEvent(event):
            kind, key = struct.unpack_from("<I16xB", event)
            if kind in (DOWN, UP) and key == button:
                result.append(kind)
        return result


@contextmanager
def connected(api, product=0x5678):
    desc = Descriptor(version=c.sizeof(Descriptor), type=1, vendor=0x1234, product=product,
                      buttons=22, axes=6, hats=1, name=b"In-memory test")
    assert desc.version == 136
    device = api.AttachVirtualJoystick(c.byref(desc))
    assert device and api.IsJoystickVirtual(device), api.GetError()
    pad = api.OpenGamepad(device)
    assert pad, api.GetError()
    try:
        yield Pad(api, pad)
    finally:
        api.CloseGamepad(pad)
        assert api.DetachVirtualJoystick(device), api.GetError()


def check(api, scenario):
    with connected(api) as pad:
        pad.set(B, True)
        assert pad.raw(B) and pad.get(B)
        if scenario != "pulse":
            time.sleep(.035)
            assert pad.get(B) and pad.raw(B)
            pad.set(B, False)
            assert not pad.get(B)
            pad.set(2, True)
            time.sleep(.035)
            assert pad.get(3) == (scenario != "remap")
            return
        started = time.perf_counter()
        while pad.get(B) and time.perf_counter() - started < .2:
            time.sleep(.0005)
        elapsed = (time.perf_counter() - started) * 1000
        print(f"B expired at {elapsed:.2f} ms (polling)", flush=True)
        assert 18 <= elapsed < 80 and not pad.raw(B)
        for _ in range(6):
            time.sleep(.01)
            api.UpdateJoysticks()
            assert not pad.get(B)
        assert pad.events(B) == [DOWN, UP]
        pad.set(B, False)
        pad.set(B, True)
        assert pad.get(B)
        pad.set(B, False)
        assert pad.get(B)  # a short tap lasts the complete pulse
        time.sleep(.035)
        api.UpdateGamepads()
        assert pad.events(B) == [DOWN, UP]
        assert not pad.get(B)
        pad.set(R4, True)
        assert pad.get(R3) and not pad.raw(R3) and pad.raw(R4)
        time.sleep(.035)
        api.UpdateGamepads()
        assert not pad.get(R3)
        assert pad.events(R3) == [DOWN, UP]
        pad.set(R4, False)
        for first, second in ((R3, R4), (R4, R3)):
            pad.set(first, True)
            pad.set(second, True)
            time.sleep(.035)
            api.UpdateGamepads()
            assert pad.get(R3) and pad.raw(R3) and not pad.raw(R4)
            assert pad.events(R3) == [DOWN]
            pad.set(R3, False)
            assert not pad.get(R3)
            assert pad.events(R3) == [UP]
            pad.set(R4, False)
        for first, second in ((R3, R4), (R4, R3)):
            pad.set(first, True)
            pad.set(second, True)
            pad.set(first, False)
            assert pad.get(R3)
            pad.set(second, False)
            assert pad.get(R3)  # R4's deadline still pending
            time.sleep(.035)
            api.UpdateJoysticks()
            assert not pad.get(R3) and pad.events(R3) == [DOWN, UP]
        pad.set(B, True)
        pad.set(B, False)
        pad.set(B, True)
        time.sleep(.035)
        api.UpdateJoysticks()
        assert pad.events(B) == [DOWN, UP, DOWN, UP]
        pad.set(B, False)
        with connected(api) as twin:
            pad.set(B, True)
            assert pad.get(B) and not twin.get(B)
            time.sleep(.035)
            api.UpdateJoysticks()
            twin.set(B, True)
            assert twin.get(B) and not pad.get(B)
            twin.set(R3, True)
            pad.set(R4, True)
            time.sleep(.035)
            api.UpdateJoysticks()
            assert twin.get(R3) and not pad.get(R3)
            assert not twin.get(B) and not pad.get(B)
        pad.set(B, False)
        pad.set(B, True)  # detach during a pulse
    with connected(api, 0x5679) as other:
        other.set(B, True)
        time.sleep(.035)
        assert other.get(B)  # no matched GUID
    with connected(api) as again:
        assert not again.get(B)
        again.set(B, True)
        assert again.get(B)
        time.sleep(.035)
        assert not again.get(B)


def run(original, test_dll):
    with tempfile.TemporaryDirectory() as tmp:
        dll = Path(tmp) / "开始按压 实验" / "SwitcherSDL3.dll"
        dll.parent.mkdir()
        shutil.copyfile(test_dll, dll)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(
            ("SDL_", "SDL3_", "SCS_", "STEAM"))}
        env["SDL3_DYNAMIC_API"] = str(dll)
        env["SDL_GAMECONTROLLERCONFIG"] = "\n".join(
            f"{guid},In-memory test,{MAPPING}" for guid in (GUID, OTHER))
        for scenario, spec in (
            ("static", ""), ("malformed", f"{GUID}:b1,b256"),
            ("remap", f"{GUID}:b2"), ("pulse", f"{'0'*32}:b1;{GUID}:b1,b12"),
        ):
            if spec:
                env["SCS_START_PRESS"] = spec
            subprocess.run([sys.executable, "-B", __file__, "--child", str(original), scenario],
                           check=True, env=env, timeout=15)
            print(scenario, "OK", flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    if sys.argv[1] == "--child":
        api = load(Path(sys.argv[2]))
        assert api.Init(0x2000), api.GetError()
        try:
            check(api, sys.argv[3])
        finally:
            api.Quit()
    else:
        run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
