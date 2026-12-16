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


class RetiredRuntimeTests(TestCase):
    REMOVED = {"hajimi_pad_io", "hajimi_worker", "hajimi_session", "hajimi_timing"}

    def test_retired_modules_are_absent(self):
        core = Path(__file__).resolve().parents[1] / "core"
        for name in self.REMOVED:
            self.assertFalse((core / f"{name}.py").exists(), name)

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
        forbidden = self.REMOVED | {"vgamepad", "vigem", "sdl3"}
        for path in (root / "main.py", *root.glob("core/*.py"), *root.glob("ui/*.py")):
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
