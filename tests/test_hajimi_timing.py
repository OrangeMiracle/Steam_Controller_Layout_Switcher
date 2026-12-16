"""只解析 VDF 与检查入口，不导入旧手柄运行时。"""

import ast
import io
import sys
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import main
from core.hajimi_activators import parse_activators
from core.vdf_converter import parse_vdf_ordered_tree


class ActivatorTests(TestCase):
    def parse(self, activator, settings, bindings=("xinput_button X",)):
        actions = " ".join(f'"binding" "{key}, , "' for key in bindings)
        body = parse_vdf_ordered_tree(
            f'"activators" {{ "{activator}" {{ "bindings" {{ {actions} }} '
            f'"settings" {{ {settings} }} }} }}'
        )
        return parse_activators(body, str.lower, {"button_b": "b"}.get)

    def test_chord_mask_and_delayed_edges(self):
        for value in ("button_b", "32"):
            actions, warnings = self.parse("Chord_Press", f'"chord_button" "{value}"')
            self.assertFalse(warnings)
            self.assertEqual(actions[0]["chord"], "b")
        for name, key, effect in (("Long_Press", "long_press_time", "long_ms"),
                                  ("Double_Press", "double_tap_time", "double_ms"),
                                  ("Release", "delay_start", "delay_start")):
            actions, warnings = self.parse(name, f'"{key}" "175"')
            self.assertFalse(warnings)
            self.assertEqual(actions[0][effect], 175)

    def test_repeat_interval_without_hold_repeat_does_not_enable_turbo(self):
        actions, _ = self.parse("Full_Press", '"repeat_rate" "76"')
        self.assertFalse(actions[0].get("repeat_ms"))
        actions, _ = self.parse("Full_Press", '"repeat_rate" "76" "hold_repeats" "1"')
        self.assertEqual(actions[0]["repeat_ms"], 76)

    def test_keyboard_slot_is_retained_but_not_emitted_by_cycle(self):
        actions, warnings = self.parse("Full_Press", '"cycle" "1"',
                                      ("xinput_button Y", "key_press ESCAPE", "xinput_button X"))
        self.assertTrue(warnings)
        self.assertEqual(actions[0]["targets"], ("y", "", "x"))

    def test_unknown_effect_is_reported_without_inventing_press(self):
        for name, settings in (("Unrecognized", ""), ("Full_Press", '"delay_start" "-50"'),
                               ("Long_Press", '"unsupported_flag" "1"')):
            actions, warnings = self.parse(name, settings)
            self.assertFalse(actions)
            self.assertTrue(warnings)


class StaticOnlyTests(TestCase):
    def test_retired_entry_points_only_reject_calls(self):
        # 直接检查语法树，避免将来误恢复旧模块时在测试机上运行它。
        core = Path(__file__).resolve().parents[1] / "core"
        for filename, method in (("hajimi_session.py", "start"),
                                 ("hajimi_pad_io.py", "run_bridge"),
                                 ("hajimi_worker.py", "main")):
            with self.subTest(filename=filename):
                tree = ast.parse((core / filename).read_text(encoding="utf-8-sig"))
                nodes = list(ast.walk(tree))
                self.assertFalse(any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in nodes))
                functions = [n for n in nodes if isinstance(n, ast.FunctionDef)]
                self.assertEqual([f.name for f in functions], [method])
                body = functions[0].body
                self.assertEqual(len(body), 1)
                if method == "main":
                    self.assertIsInstance(body[0], ast.Return)
                    self.assertEqual(ast.literal_eval(body[0].value), 2)
                else:
                    self.assertIsInstance(body[0], ast.Raise)
                    self.assertEqual(body[0].exc.func.id, "RuntimeError")
                self.assertEqual(ast.unparse(tree.body[-1]), "if __name__ == '__main__':\n    raise SystemExit(2)")

    def test_legacy_command_rejected_before_startup(self):
        blocked = {name: None for name in (
            "ui", "core.backend_service", "core.hajimi_worker", "core.ingame_worker",
        )}
        with (
            patch.dict(sys.modules, blocked),
            patch("sys.stderr", new_callable=io.StringIO),
            patch("subprocess.Popen") as spawn,
            patch.object(main, "SingleInstanceGuard") as guard,
        ):
            for argv in (["--hajimi-worker"], ["--tray", "--hajimi-worker"],
                         ["--hajimi-worker", "--ingame-worker"]):
                with self.subTest(argv=argv), self.assertRaises(SystemExit) as exc:
                    main.main(argv)
                self.assertEqual(exc.exception.code, 2)
            spawn.assert_not_called()
            guard.assert_not_called()

    def test_ordinary_startup_does_not_import_legacy_modules(self):
        root = Path(__file__).resolve().parents[1]
        removed = {"hajimi_pad_io", "hajimi_worker", "hajimi_session", "hajimi_timing"}
        forbidden = removed | {"vgamepad", "vigem", "sdl3"}
        for path in (root / "main.py", *root.glob("core/*.py"), *root.glob("ui/*.py")):
            if path.stem in removed:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or "", *(a.name for a in node.names)]
                elif isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    names = [node.value]
                else:
                    continue
                for name in names:
                    self.assertFalse(forbidden.intersection(name.lower().split(".")),
                                     f"{path.name}:{node.lineno} {name}")

class OfflineTimingTests(TestCase):
    """仅验证独立计算，全部输入均为常量，输出永不投递给设备。"""

    def setUp(self):
        from core.hajimi_timing import PulseMapper
        self.mapper = PulseMapper

    def sample(self, ms, *buttons):
        return self.state.update(frozenset(buttons), (0,) * 6, ms / 1000)[0]

    def test_press_edges_and_held_physical_source(self):
        for ms in (20, 50, 135):
            with self.subTest(ms=ms):
                self.state = self.mapper([("b", "x", True), ("paddle1", "rightstick", True)],
                                         pulse_ms=ms)
                self.assertEqual(self.sample(0, "b", "paddle1"), {"paddle1", "rightstick", "x"})
                self.assertIn("x", self.sample(ms - 1, "b"))
                self.assertEqual(self.sample(ms, "b", "rightstick"), {"rightstick"})
                self.assertFalse(self.sample(1000, "b"))
                self.assertFalse(self.sample(1001))
                self.assertEqual(self.sample(1002, "b"), {"x"})

    def test_fast_repress_and_reset(self):
        self.state = self.mapper([("b", "x", True)])
        self.assertEqual(self.sample(0, "b"), {"x"})
        self.assertEqual(self.sample(1), {"x"})
        self.assertEqual(self.sample(2, "b"), {"x"})
        self.assertFalse(self.sample(20))
        self.assertFalse(self.sample(52))
        self.assertEqual(self.sample(53), {"x"})
        self.assertEqual(self.state.reset(wait_release=True), (frozenset(), (0,) * 6))
        self.assertFalse(self.sample(54, "b"))
        self.assertFalse(self.sample(55))
        self.assertEqual(self.sample(56, "b"), {"x"})

    def test_explicit_delay_and_duration(self):
        self.state = self.mapper([], effects=[dict(source="b", kind="start", targets=("x",),
                                                   delay_start=75, delay_end=30)])
        self.assertFalse(self.sample(0, "b"))
        self.assertFalse(self.sample(74))
        self.assertEqual(self.sample(75), {"x"})
        self.assertEqual(self.sample(104), {"x"})
        self.assertFalse(self.sample(105))

    def test_long_press_interrupts_regular_tap(self):
        self.state = self.mapper([], effects=[
            dict(source="b", kind="full", targets=("x",)),
            dict(source="b", kind="long", targets=("y",), long_ms=200),
        ])
        self.assertFalse(self.sample(0, "b"))
        self.assertEqual(self.sample(150), {"x"})
        self.assertFalse(self.sample(300, "b"))
        self.assertFalse(self.sample(499, "b"))
        self.assertEqual(self.sample(500, "b"), {"y"})
        self.assertFalse(self.sample(501))

    def test_release_double_and_chord(self):
        self.state = self.mapper([], effects=[
            dict(source="b", kind="release", targets=("x",)),
            dict(source="a", kind="double", targets=("y",), double_ms=200),
            dict(source="x", kind="chord", targets=("start",), chord="b"),
        ])
        self.assertEqual(self.sample(0, "a", "x", "b"), {"start"})
        self.assertEqual(self.sample(5), {"x"})
        self.assertEqual(self.sample(100, "a"), {"y"})
        self.assertFalse(self.sample(101))

    def test_repeat_cycle_and_toggle_reset(self):
        self.state = self.mapper([], effects=[
            dict(source="b", kind="full", targets=("x", "y"), repeat_ms=100, cycle=True),
            dict(source="a", kind="full", targets=("start",), toggle=True),
        ])
        self.assertEqual(self.sample(0, "a", "b"), {"x", "start"})
        self.assertEqual(self.sample(50, "b"), {"start"})
        self.assertEqual(self.sample(100, "b"), {"y", "start"})
        self.state.reset()
        self.assertFalse(self.sample(101))
