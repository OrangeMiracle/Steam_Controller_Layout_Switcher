"""只读检查本进程可见的 XInput 槽位及 L3、R3、A、B 信号。"""

import argparse
import ctypes
import sys
import time


BUTTONS = {"L3": 0x0040, "R3": 0x0080, "A": 0x1000, "B": 0x2000}
ERROR_DEVICE_NOT_CONNECTED = 1167


class XInputState(ctypes.Structure):
    _fields_ = [
        ("packet", ctypes.c_uint32),
        ("buttons", ctypes.c_uint16),
        ("triggers", ctypes.c_uint8 * 2),
        ("sticks", ctypes.c_int16 * 4),
    ]


def load_xinput():
    for name in ("xinput1_4.dll", "xinput9_1_0.dll"):
        try:
            dll = ctypes.WinDLL(name, winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
        except OSError:
            continue
        get_state = dll.XInputGetState
        get_state.argtypes = (ctypes.c_uint32, ctypes.POINTER(XInputState))
        get_state.restype = ctypes.c_uint32
        return get_state
    raise SystemExit("无法加载 Windows 系统目录中的 XInput。")


def status_text(code):
    if code is None:
        return "未采样"
    if code == 0:
        return "已连接"
    if code == ERROR_DEVICE_NOT_CONNECTED:
        return "未连接"
    return f"读取错误 0x{code:08X}"


class Slot:
    def __init__(self, index):
        self.index = index
        self.status = None
        self.next_poll = 0.0
        self.samples = 0
        self.last_sample = 0.0
        self.max_gap = 0.0
        self.buttons = 0
        self.counts = dict.fromkeys(BUTTONS, 0)
        self.pressed_at = {}

    def observe(self, code, buttons, elapsed):
        def report(message):
            print(f"[{elapsed:7.3f}s] 槽 {self.index}  {message}", flush=True)

        changed = code != self.status
        if changed:
            self.status = code
            self.pressed_at.clear()
            report(status_text(code))
        if code:
            return
        if not changed:
            self.max_gap = max(self.max_gap, elapsed - self.last_sample)
        self.last_sample = elapsed
        self.samples += 1
        previous, self.buttons = self.buttons, buttons
        if changed:
            # 首帧或重连时已按住的键没有可观测的上升沿。
            for name, mask in BUTTONS.items():
                if buttons & mask:
                    report(f"{name} 已按住（不计次）")
            return
        for name, mask in BUTTONS.items():
            if not ((buttons ^ previous) & mask):
                continue
            if buttons & mask:
                self.counts[name] += 1
                self.pressed_at[name] = elapsed
                report(f"{name} 按下")
            else:
                start = self.pressed_at.pop(name, None)
                duration = "" if start is None else f"（约 {(elapsed - start) * 1000:.1f} ms）"
                report(f"{name} 释放{duration}")

    def summary(self):
        prefix = f"槽 {self.index}  结束时{status_text(self.status)}"
        if not self.samples:
            return f"{prefix}  无在线样本"
        counts = "  ".join(f"{k}={v}" for k, v in self.counts.items())
        if not self.max_gap:
            return f"{prefix}  无连续在线样本，无法判断按键变化"
        return (f"{prefix}  在线采样 {self.samples} 次  最大连续间隔 {self.max_gap * 1000:.2f} ms"
                f"  按下次数 {counts}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=15, help="检测时长，默认 15 秒")
    args = parser.parse_args()
    if not 0.1 <= args.seconds <= 120:
        parser.error("--seconds 应在 0.1 至 120 秒之间")
    if sys.platform != "win32":
        parser.error("此工具需要 Windows。")

    # 部分 Windows 环境首次调用 XInput 时需要当前线程先初始化 COM。
    ole32 = ctypes.OleDLL("ole32")
    ole32.CoUninitialize.restype = None
    ole32.CoInitializeEx(None, 0)
    try:
        probe(load_xinput(), args.seconds)
    finally:
        ole32.CoUninitialize()


def probe(get_state, seconds):
    state = XInputState()
    slots = [Slot(i) for i in range(4)]
    print(f"检测 {seconds:g} 秒。看到已连接后，依次按住 A、B 各一秒作对照，再分别按 L4、R4 几次。")
    print("预期依次看到 A、B、L3、R3。仅反映本进程可见的输出，无法识别实体键来源或确认游戏收到输入。")
    print("在线时目标采样间隔 1 ms。Start_Press 短脉冲可能落在采样之间，无法保证最短可检时长。")
    print("Ctrl+C 提前结束。", flush=True)
    start = time.perf_counter()
    end = start + seconds
    try:
        while time.perf_counter() < end:
            for slot in slots:
                if time.perf_counter() < slot.next_poll:
                    continue
                code = get_state(slot.index, ctypes.byref(state))
                now = time.perf_counter()
                # 在线槽约每毫秒读取，空槽降低重试频率。
                slot.next_poll = now + (0.2 if code else 0.001)
                slot.observe(code, state.buttons, now - start)
            delay = min(end, *(s.next_poll for s in slots)) - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
    except KeyboardInterrupt:
        print("\n提前结束。")
    for slot in slots:
        print(slot.summary())


if __name__ == "__main__":
    main()
