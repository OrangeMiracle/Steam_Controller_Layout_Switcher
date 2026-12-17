"""离线回归。仅使用临时配置、模拟日志和模拟 Steam 指令。"""

import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

# 设备遥测模块在导入时绑定 Windows API，必须先隔离再加载后端。
with patch("ctypes.WinDLL"):
    from core.backend_service import BackendService

from core.hajimi_layout import convert_layout
from core.hajimi_pulse import verified_pulse_library
from core.models import AppSettings, GameSavedScheme
from core.steam_scanner import parse_text_vdf_dict
from core.vdf_converter import (
    PROXY_MARKER_FILENAME, convert_vdf_to_pure_xinput_text,
)


GAME = "2622380"
SLOT = "400"
SCHEME = "local:2622380:controller_neptune.vdf"


def triton_vdf():
    inputs = {
        "button_back_left_upper": ("Full_Press", "game_action fnr_controls pad_l_thumb, 点击左摇杆, , "),
        "button_back_right_upper": ("Start_Press", "game_action fnr_controls pad_r_thumb, 点击右摇杆, , "),
        "button_back_left": ("Full_Press", "key_press LEFT_SHIFT, , "),
        "button_back_right": ("Full_Press", "key_press E, , "),
    }
    buttons = "\n".join(
        f'"{key}" {{ "activators" {{ "{press}" {{ "bindings" {{ "binding" "{binding}" }} }} }} }}'
        for key, (press, binding) in inputs.items()
    )
    return (
        '"controller_mappings" { "title" "自用SC" "controller_type" "controller_triton" '
        '"group" { "id" "41" "mode" "switches" "inputs" { ' + buttons + ' } } '
        '"preset" { "name" "fnr_controls" "group_source_bindings" { "41" "switch active" } } }'
    )


def start_layout():
    face = (
        '"group" { "id" "42" "mode" "four_buttons" "inputs" { '
        '"button_b" { "activators" { "Start_Press" { "bindings" { '
        '"binding" "game_action fnr_controls pad_r_right, , " } } } } } } '
    )
    return triton_vdf().replace('"preset"', face + '"preset"').replace(
        '"41" "switch active"', '"41" "switch active" "42" "button_diamond active"')


class StartPressTests(TestCase):
    def test_only_single_active_digital_start_presses_are_pulsed(self):
        self.assertEqual(convert_layout(start_layout()).start_press_sources, ("b1", "b12"))
        for old, new in (
            ("Start_Press", "Full_Press"),
            ('"Start_Press" {', '"Start_Press" { "settings" { "delay_end" "35" }'),
            ('"Start_Press" {', '"Start_Press" { "settings" { "toggle" "1" }'),
            ('"Start_Press" {', '"Full_Press" {} "Start_Press" {'),
            ('"Start_Press" { "bindings" {', '"Start_Press" { "bindings" { "binding" "key_press Q, , "'),
            ("pad_r_thumb", "pad_l_trigger"),
            ("game_action fnr_controls pad_r_thumb", "xinput_button GUIDE"),
            ("game_action fnr_controls pad_r_thumb", "xinput_button DPAD_UP"),
            ("game_action fnr_controls pad_r_thumb", "game_action other pad_r_thumb"),
        ):
            with self.subTest(replacement=new):
                self.assertEqual(convert_layout(triton_vdf().replace(old, new)).start_press_sources, ())
        inactive = start_layout().replace("button_diamond active", "button_diamond inactive")
        self.assertEqual(convert_layout(inactive).start_press_sources, ("b12",))

    def test_shared_hat_source_excluded_and_pulsed_paddle_has_one_output(self):
        dpad = (
            '"group" { "id" "45" "mode" "dpad" "inputs" { '
            '"dpad_north" { "activators" { "Full_Press" { "bindings" { '
            '"binding" "xinput_button B, , " } } } } } } '
        )
        text = start_layout().replace('"preset"', dpad + '"preset"').replace(
            '"41" "switch active"', '"41" "switch active" "45" "dpad active"')
        layout = convert_layout(text)
        self.assertEqual(layout.start_press_sources, ("b12",))
        self.assertIn("paddle1:b12", layout.mapping)
        for line in layout.start_press_mapping.splitlines():
            self.assertIn("b:h0.1", line)
            self.assertIn("paddle2:b13", line)
            self.assertEqual([b for b in line.split(",") if b.endswith(":b12")], ["rightstick:b12"])

    def test_frozen_library_is_checked_without_loading_binary(self):
        data = b"fixture, not a library"
        with (
            TemporaryDirectory() as root,
            patch("sys.frozen", True, create=True),
            patch("sys._MEIPASS", root, create=True),
            patch("core.hajimi_pulse.PULSE_DLL_SHA256", hashlib.sha256(data).hexdigest()),
            patch("ctypes.CDLL", side_effect=AssertionError),
            patch("ctypes.WinDLL", side_effect=AssertionError),
        ):
            library = Path(root) / "pulse" / "SwitcherSDL3.dll"
            library.parent.mkdir()
            with self.assertRaises(ValueError):
                verified_pulse_library()
            library.write_bytes(data)
            self.assertEqual(verified_pulse_library(), str(library))
            library.write_bytes(data + b"modified")
            with self.assertRaises(ValueError):
                verified_pulse_library()
            unsafe = Path(root) / "comma,folder"
            other = unsafe / "pulse" / library.name
            other.parent.mkdir(parents=True)
            other.write_bytes(data)
            with patch("sys._MEIPASS", str(unsafe)):
                with self.assertRaises(ValueError):
                    verified_pulse_library()


class BackButtonTests(TestCase):
    def test_triton_bindings_and_press_types(self):
        with TemporaryDirectory() as tmp:
            src = Path(tmp) / "source.vdf"
            src.write_text(triton_vdf(), encoding="utf-8")
            text = convert_vdf_to_pure_xinput_text(str(src), str(Path(tmp) / "proxy.vdf"))
        self.assertNotIn("game_action", text)
        mapping = parse_text_vdf_dict(text)["controller_mappings"]
        self.assertEqual(mapping["preset"]["group_source_bindings"][mapping["group"]["id"]], "switch active")
        out = mapping["group"]["inputs"]
        for key, expected in {
            "button_back_left_upper": "xinput_button JOYSTICK_LEFT, , ",
            "button_back_right_upper": "xinput_button JOYSTICK_RIGHT, , ",
            "button_back_left": "key_press LEFT_SHIFT, , ",
            "button_back_right": "key_press E, , ",
        }.items():
            with self.subTest(button=key):
                press = "Start_Press" if key == "button_back_right_upper" else "Full_Press"
                self.assertEqual(out[key]["activators"][press]["bindings"]["binding"], expected)


class DynamicLayoutTests(TestCase):
    def test_feedback_and_multiple_sources_for_same_button(self):
        text = triton_vdf().replace("pad_r_thumb", "pad_l_thumb")
        layout = convert_layout(text)
        self.assertEqual(layout.converted, 2)
        self.assertIn("键鼠", layout.summary())
        self.assertIn("瞬发", layout.summary())
        for line in layout.mapping.splitlines():
            self.assertCountEqual([key for key in line.split(",") if key.startswith("leftstick:")],
                                  ["leftstick:b7", "leftstick:b12", "leftstick:b13"])
            self.assertNotIn("key_press", line)

    def test_repeated_physical_button_or_ambiguous_active_group_rejected(self):
        text = triton_vdf()
        for ambiguous in (
            text.replace("button_back_left_upper", "button_back_right_upper"),
            text.replace('"41" "switch active"', '"41" "switch active" "41" "switch active"'),
        ):
            with self.assertRaises(ValueError):
                convert_layout(ambiguous)

    def test_keep_only_base_preset_and_skip_timed_macro(self):
        text = triton_vdf().replace(
            '"preset"', '"preset" { "name" "menu" "group_source_bindings" '
            '{ "999" "switch active" } } "preset"'
        ).replace('"Full_Press" {', '"Full_Press" { "settings" { "fire_delay" "120" }', 1)
        result = convert_layout(text)
        self.assertTrue(result.warnings)
        for line in result.mapping.splitlines():
            self.assertNotIn("leftstick:b13", line)
            self.assertIn("paddle2:b13", line)
            self.assertIn("rightstick:b12", line)


class OfflineBackendCase(TestCase):
    def setUp(self):
        for target in ("ctypes.WinDLL", "ctypes.CDLL", "subprocess.Popen"):
            blocked = patch(target, side_effect=AssertionError(target))
            blocked.start()
            self.addCleanup(blocked.stop)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.log = root / "logs" / "console_log.txt"
        self.log.parent.mkdir()
        self.log.touch()
        self.config = root / "steamapps" / "common" / "Steam Controller Configs" / "1" / "config"
        settings = AppSettings(steam_root=str(root), account_id="1", launcher_compat_mode=True)

        def mock_backend(name, **kwargs):
            p = patch("core.backend_service." + name, **kwargs)
            self.addCleanup(p.stop)
            return p.start()

        self.send = mock_backend("dispatch_force_input_appid")
        self.families = mock_backend("detect_controller_families", return_value=frozenset())
        self.input_policy = mock_backend("read_steam_input_policy")
        self.send.return_value = True, ""
        mock_backend("SteamInGameManager").return_value.get_active_info.return_value = ("", "")
        mock_backend("ControllerTelemetryMonitor")
        scanner = mock_backend("SteamScanner").return_value
        scanner.steam_root, scanner.account_id = str(root), "1"
        scanner.config_root_dir = str(self.config)
        scanner.is_proxy_slot_dir.side_effect = lambda aid, *args: (
            self.config / aid / PROXY_MARKER_FILENAME
        ).is_file()
        scanner.resolve_force_id.side_effect = str
        scanner.resolve_game_name.return_value = "游戏"
        scanner.matches_app_or_force_id.side_effect = lambda target, loaded, path: target == loaded
        with patch.object(BackendService, "_load_settings_from_disk", return_value=settings), \
                patch("core.backend_service.atexit.register"):
            self.service = BackendService(str(root / "settings.json"))
        self.addCleanup(self.service._compat_guard.stop)
        self.scheme = GameSavedScheme(
            SCHEME, GAME, "自用SC", "", "active", "", str(self.vdf(GAME)), True, True, True
        )
        self.vdf(GAME).parent.mkdir(parents=True)
        self.source = (
            '"controller_mappings" { "title" "自用SC" "controller_type" "controller_triton" '
            '"group" { "id" "41" "mode" "switches" "inputs" { "button_back_right_upper" { '
            '"activators" { "Start_Press" { "bindings" { '
            '"binding" "game_action fnr_controls pad_r_thumb, 点击右摇杆, , " } } } } } } '
            '"preset" { "group_source_bindings" { "41" "switch active" } } }'
        )
        self.vdf(GAME).write_text(self.source, encoding="utf-8")
        scanner.get_game_schemes.return_value = [self.scheme]
        self.service._ensure_proxy_pool_initialized = Mock(return_value=[SLOT])
        self.service._log_watcher.poll_once()

    def vdf(self, app_id):
        return self.config / app_id / "controller_neptune.vdf"

    def append_log(self, line):
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
        self.service._log_watcher.poll_once()

    def external(self, app_id):
        self.append_log(
            f'ExecCommandLine: "steam.exe -- steam://forceinputappid/{app_id}"\n'
            f'ExecuteSteamURL: "steam://forceinputappid/{app_id}"'
        )

    def sent_ids(self):
        return [call.args[1] for call in self.send.call_args_list]


class HajimiLauncherTests(OfflineBackendCase):
    IGNORE = "SDL_GAMECONTROLLER_IGNORE_DEVICES"
    CONFIG = "SDL_GAMECONTROLLERCONFIG"

    def setUp(self):
        def start(mock_patch):
            result = mock_patch.start()
            self.addCleanup(mock_patch.stop)
            return result

        super().setUp()
        self.settings_path = Path(self.service._settings_path)
        exe = self.settings_path.parent / "模拟 启动器" / "HajimiMod.exe"
        exe.parent.mkdir()
        exe.touch()
        self.EXE = str(exe)
        self.service._settings.hajimi_exe_path = self.EXE
        self.spawn = start(patch("subprocess.Popen"))
        self.spawn.return_value.poll.return_value = None
        self.spawn.return_value.pid = 12345
        start(patch("os.environ", {"TEST_INHERITED": "保留"}))
        self.vdf(GAME).write_text(triton_vdf(), encoding="utf-8")
        self.service._settings.selected_schemes = {GAME: SCHEME, "123": "workshop:456"}
        self.service._settings.proxy_pool_app_ids = [SLOT, "550"]
        self.running = start(patch("core.hajimi_launcher._running_target", return_value=""))

    def reload_settings(self):
        with (
            patch("core.backend_service.detect_steam_root", return_value=str(self.settings_path.parent)),
            patch("core.backend_service.detect_active_account_id", return_value="1"),
        ):
            self.service._settings = self.service._load_settings_from_disk()
        return self.service.get_settings()

    def launch(self, expected, *, start_press=False):
        result = self.service.launch_hajimi_lan_experiment(start_press=start_press)
        self.assertIsInstance(result, tuple)
        ok, message = result
        self.assertIs(ok, expected, message)
        self.assertIsInstance(message, str)
        self.assertTrue(message.strip())
        return message

    def test_legacy_settings_require_explicit_launcher_selection(self):
        self.assertEqual(AppSettings().hajimi_exe_path, "")
        self.settings_path.write_text('{"launcher_compat_mode":true}', encoding="utf-8")
        self.assertEqual(self.reload_settings().hajimi_exe_path, "")
        self.assertFalse(self.service.preview_hajimi_layout()[0])
        self.launch(False)
        self.running.assert_not_called()
        self.spawn.assert_not_called()

    @patch("core.hajimi_launcher.verified_pulse_library", return_value="fixture.dll")
    def test_custom_path_persists_and_launches_both_modes(self, library):
        exe = self.settings_path.parent / "基米 包" / "新 启动器.EXE"
        exe.parent.mkdir()
        exe.touch()
        updated = self.service.update_settings(hajimi_exe_path=exe.as_posix())
        self.assertEqual(updated.hajimi_exe_path, str(exe))
        self.assertEqual(self.reload_settings().hajimi_exe_path, str(exe))
        self.vdf(GAME).write_text(start_layout(), encoding="utf-8")
        self.spawn.return_value.poll.return_value = 0
        for press in (False, True):
            with self.subTest(start_press=press):
                ok, detail = self.service.preview_hajimi_layout(start_press=press)
                self.assertTrue(ok, detail)
                self.assertIn(str(exe), detail)
                self.spawn.assert_not_called()
                self.launch(True, start_press=press)
                self.spawn.assert_called_once()
                args, kwargs = self.spawn.call_args
                self.assertEqual(args, ([str(exe)],))
                self.assertEqual(kwargs["cwd"], str(exe.parent))
                self.assertIs(kwargs["shell"], False)
                self.assertEqual("SCS_START_PRESS" in kwargs["env"], press)
                self.running.assert_called_with(exe.name)
                self.spawn.reset_mock()

    def test_invalid_selection_and_save_failure_keep_previous_path(self):
        self.service.update_settings(hajimi_exe_path=self.EXE)
        before = self.settings_path.read_bytes()
        folder = self.settings_path.parent / "目录.exe"
        folder.mkdir()
        wrong = folder / "启动器.exe.bat"
        wrong.touch()
        for path in ("", "relative.exe", str(folder), str(wrong), str(folder / "missing.exe")):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.service.update_settings(hajimi_exe_path=path)
        self.assertEqual(self.service.get_settings().hajimi_exe_path, self.EXE)
        other = folder / "other.exe"
        other.touch()
        with patch("core.backend_service.os.replace", side_effect=PermissionError), self.assertRaises(OSError):
            self.service.update_settings(hajimi_exe_path=str(other))
        self.assertEqual(self.service.get_settings().hajimi_exe_path, self.EXE)
        self.assertEqual(self.settings_path.read_bytes(), before)
        self.spawn.assert_not_called()

    def test_path_change_during_layout_read_cancels_launch(self):
        other = self.settings_path.parent / "other.exe"
        other.touch()

        def read_layout(*args):
            self.service.update_settings(hajimi_exe_path=str(other))
            return convert_layout(triton_vdf())

        with patch("core.hajimi_launcher.read_current_layout", side_effect=read_layout) as read:
            self.launch(False)
            read.assert_called_once()
        self.spawn.assert_not_called()

    def test_only_explicit_launch_with_compat_enabled(self):
        before = os.environ.copy()
        self.service.update_settings(launcher_compat_mode=False)
        self.launch(False)
        self.service.update_settings(launcher_compat_mode=True)
        self.external(GAME)
        self.spawn.assert_not_called()
        self.running.assert_not_called()
        self.assertEqual(os.environ.copy(), before)
        settings = self.service.get_settings()
        source = self.vdf(GAME).read_bytes()
        self.launch(True)
        child = self.spawn.call_args.kwargs["env"]
        self.assertIsNot(child, os.environ)
        self.assertNotIn(self.IGNORE, child)
        self.spawn.assert_called_once_with(
            [self.EXE], cwd=os.path.dirname(self.EXE),
            env={**before, self.CONFIG: child[self.CONFIG]}, shell=False,
        )
        self.assertEqual(os.environ.copy(), before)
        self.assertEqual(self.service.get_settings(), settings)
        self.assertEqual(self.vdf(GAME).read_bytes(), source)
        self.send.assert_not_called()

    def mapped_buttons(self):
        value = self.spawn.call_args.kwargs["env"][self.CONFIG]
        records = [line.rstrip(",").split(",") for line in value.splitlines()]
        self.assertCountEqual([row[0] for row in records], [
            "03000000de2800000413000000006800",  # 接收器
            "05000000de2800000313000000006800",  # 蓝牙
            "03000000de2800000213000000006800",  # 有线
            "03000000de2800000513000000006800",
            "03000000de2800000313000000006800",
        ])
        for _, name, *bindings in records:
            self.assertTrue(name)
            self.assertCountEqual(bindings, records[0][2:])
        return records[0][2:]

    def test_physical_mapping_preserves_buttons_axes_and_both_stick_sources(self):
        self.launch(True)
        buttons = self.mapped_buttons()
        # 重复的逻辑键是刻意保留的，转成 dict 会丢失原来的摇杆按键。
        self.assertCountEqual(buttons, (
            "a:b0 b:b1 x:b2 y:b3 back:b4 guide:b5 start:b6 "
            "dpup:h0.1 dpright:h0.2 dpdown:h0.4 dpleft:h0.8 "
            "leftx:a0 lefty:a1 rightx:a2 righty:a3 lefttrigger:a4 righttrigger:a5 "
            "leftshoulder:b9 rightshoulder:b10 leftstick:b7 rightstick:b8 "
            "paddle1:b12 paddle2:b13 paddle3:b14 paddle4:b15 touchpad:b17 "
            "misc1:b11 misc2:b16 misc3:b19 misc4:b18 misc5:b21 misc6:b20 "
            "leftstick:b13 rightstick:b12"
        ).split())

    def test_recheck_live_vdf_before_every_launch(self):
        self.spawn.return_value.poll.return_value = 0
        self.launch(True)
        self.assertIn("leftstick:b13", self.mapped_buttons())
        changed = (triton_vdf().replace("自用SC", "背键方案乙").replace('"41"', '"87"')
                   .replace("pad_l_thumb", "pad_r_down")
                   .replace("game_action fnr_controls pad_r_thumb", "xinput_button Y")
                   .replace("key_press E", "xinput_button X")
                   .replace("key_press LEFT_SHIFT", "xinput_button B"))
        self.vdf(GAME).write_text(changed, encoding="utf-8")
        self.assertIn("背键方案乙", self.service.preview_hajimi_layout()[1])
        self.launch(True)
        buttons = self.mapped_buttons()
        for binding in ("a:b13", "y:b12", "b:b15", "x:b14", "paddle1:b12", "paddle2:b13"):
            self.assertIn(binding, buttons)
        self.assertNotIn("leftstick:b13", buttons)
        self.assertNotIn("rightstick:b12", buttons)
        self.vdf(GAME).write_text(changed.replace("pad_r_down", "pad_l_up"), encoding="utf-8")
        self.launch(True)
        self.assertIn("dpup:b13", self.mapped_buttons())
        self.assertNotIn("a:b13", self.mapped_buttons())

    @patch("core.hajimi_launcher.verified_pulse_library")
    def test_explicit_start_press_reloads_sources_and_is_child_only(self, library):
        before = os.environ.copy()
        library.return_value = str(Path(self.EXE).with_name("SwitcherSDL3.dll"))
        self.spawn.return_value.poll.return_value = 0
        self.vdf(GAME).write_text(start_layout(), encoding="utf-8")
        ok, preview = self.service.preview_hajimi_layout(start_press=True)
        self.assertTrue(ok, preview)
        self.assertNotIn("实验", preview)
        for term in ("LAN", "20 ms", "B→B", "R4→R3", "宏"):
            self.assertIn(term, preview)
        self.spawn.assert_not_called()
        changed = (start_layout().replace('"button_b"', '"button_x"').replace("pad_r_right", "pad_r_up")
                   .replace("button_back_left_upper", "temporary")
                   .replace("button_back_right_upper", "button_back_left_upper")
                   .replace("temporary", "button_back_right_upper"))
        for layout, buttons in ((changed, "b2,b13"), (start_layout(), "b1,b12")):
            self.vdf(GAME).write_text(layout, encoding="utf-8")
            self.spawn.reset_mock()
            ok, message = self.service.launch_hajimi_lan_experiment(start_press=True)
            self.assertTrue(ok, message)
            self.assertNotIn("实验", message)
            self.mapped_buttons()
            mapping = convert_layout(layout).start_press_mapping
            rules = ";".join(f"{line[:32]}:{buttons}" for line in mapping.splitlines())
            self.spawn.assert_called_once_with(
                [self.EXE], cwd=os.path.dirname(self.EXE), shell=False,
                env={**before, self.CONFIG: mapping, "SCS_START_PRESS": rules,
                     "SDL3_DYNAMIC_API": library.return_value},
            )
            self.assertEqual(before, os.environ.copy())
        library.reset_mock()
        self.launch(True)
        library.assert_not_called()
        self.assertEqual(self.spawn.call_args.kwargs["env"],
                         {**before, self.CONFIG: convert_layout(start_layout()).mapping})

    @patch("core.hajimi_launcher.verified_pulse_library", return_value="fixture.dll")
    def test_start_press_rejects_environment_conflicts_and_disabled_hidapi(self, library):
        for env in ({"SDL3_DYNAMIC_API": "other.dll"}, {"SCS_START_PRESS": "existing"},
                    {"SDL_JOYSTICK_HIDAPI": "0"}, {"SDL_JOYSTICK_HIDAPI_STEAM": "FaLsE"},
                    {"SDL_JOYSTICK_HIDAPI": "1", "SDL_JOYSTICK_HIDAPI_STEAM": "0"}):
            with self.subTest(env=env), patch.dict(os.environ, env):
                before = os.environ.copy()
                self.assertFalse(self.service.preview_hajimi_layout(start_press=True)[0])
                self.assertFalse(self.service.launch_hajimi_lan_experiment(start_press=True)[0])
                self.assertEqual(os.environ.copy(), before)
        library.assert_not_called()
        self.spawn.assert_not_called()
        with patch.dict(os.environ, {"SDL_JOYSTICK_HIDAPI": "0", "SDL_JOYSTICK_HIDAPI_STEAM": "1"}):
            self.assertTrue(self.service.preview_hajimi_layout(start_press=True)[0])

    @patch("core.hajimi_launcher.verified_pulse_library", side_effect=ValueError("校验失败"))
    def test_pulse_fails_closed_and_static_remains_independent(self, library):
        for request in (self.service.preview_hajimi_layout, self.service.launch_hajimi_lan_experiment):
            ok, message = request(start_press=True)
            self.assertFalse(ok)
            self.assertIn("校验失败", message)
            self.assertIn("静态映射", message)
        self.spawn.assert_not_called()
        library.reset_mock()
        self.launch(True)
        library.assert_not_called()
        self.assertEqual(self.spawn.call_args.kwargs["env"],
                         {**os.environ, self.CONFIG: convert_layout(triton_vdf()).mapping})

    @patch("core.hajimi_launcher.verified_pulse_library")
    def test_no_eligible_start_press_uses_static_without_pulse_dependencies(self, library):
        self.spawn.return_value.poll.return_value = 0
        for press in ("Full_Press", "Long_Press"):
            with self.subTest(press=press), patch.dict(os.environ, {"SDL_JOYSTICK_HIDAPI": "0"}):
                ordinary = triton_vdf().replace("Start_Press", press)
                self.vdf(GAME).write_text(ordinary, encoding="utf-8")
                self.spawn.reset_mock()
                ok, preview = self.service.preview_hajimi_layout(start_press=True)
                self.assertTrue(ok, preview)
                self.assertIn("静态", preview)
                self.spawn.assert_not_called()
                message = self.launch(True, start_press=True)
                self.assertIn("静态", message)
                self.spawn.assert_called_once_with(
                    [self.EXE], cwd=os.path.dirname(self.EXE), shell=False,
                    env={**os.environ, self.CONFIG: convert_layout(ordinary).mapping},
                )
        library.assert_not_called()

    @patch("core.hajimi_launcher.verified_pulse_library", return_value="fixture.dll")
    def test_start_press_preview_does_not_pin_mode_after_layout_changes(self, library):
        ok, preview = self.service.preview_hajimi_layout(start_press=True)
        self.assertTrue(ok, preview)
        self.assertIn("R4→R3", preview)
        library.assert_called_once()
        library.reset_mock()
        ordinary = triton_vdf().replace("Start_Press", "Full_Press")
        self.vdf(GAME).write_text(ordinary, encoding="utf-8")
        self.assertIn("静态", self.launch(True, start_press=True))
        library.assert_not_called()
        self.assertEqual(self.spawn.call_args.kwargs["env"],
                         {**os.environ, self.CONFIG: convert_layout(ordinary).mapping})

    def test_face_buttons_replace_default_and_ignore_inactive_group(self):
        face = (
            '"group" { "id" "42" "mode" "four_buttons" "inputs" { '
            '"button_a" { "activators" { "Full_Press" { "bindings" { '
            '"binding" "xinput_button B, , " } } } } } } '
        )
        inactive = face.replace('"42"', '"43"').replace("xinput_button B", "xinput_button Y")
        text = triton_vdf().replace('"preset"', face + inactive + '"preset"').replace(
            '"41" "switch active"', '"41" "switch active" "42" "button_diamond active" '
            '"43" "button_diamond inactive"')
        self.vdf(GAME).write_text(text, encoding="utf-8")
        self.launch(True)
        self.assertEqual([b for b in self.mapped_buttons() if b.endswith(":b0")], ["b:b0"])

    def test_complex_bindings_do_not_override_physical_defaults(self):
        for old, new in (
            ("Start_Press", "Long_Press"),
            ('"binding" "game_action fnr_controls pad_r_thumb',
             '"binding" "key_press E, , " "binding" "game_action fnr_controls pad_r_thumb'),
        ):
            with self.subTest(change=new):
                self.spawn.return_value.poll.return_value = 0
                self.vdf(GAME).write_text(triton_vdf().replace(old, new), encoding="utf-8")
                self.launch(True)
                buttons = self.mapped_buttons()
                self.assertIn("leftstick:b13", buttons)
                self.assertEqual([b for b in buttons if b.endswith(":b12")], ["paddle1:b12"])

    def test_invalid_layout_never_reuses_last_mapping(self):
        self.spawn.return_value.poll.return_value = 0
        self.launch(True)
        for value in ("", triton_vdf().replace("switch active", "switch inactive"),
                      triton_vdf().replace("controller_triton", "controller_xboxone")):
            self.vdf(GAME).write_text(value, encoding="utf-8")
            ok, message = self.service.preview_hajimi_layout()
            self.assertFalse(ok, message)
            self.launch(False)
        self.spawn.assert_called_once()

    def test_missing_layout_and_triton_fallback_under_active_lock(self):
        self.service._settings.control_mode = "software"
        self.service._settings.selected_app_id = GAME
        self.service._active_dispatch_id = GAME
        current = self.vdf(GAME)
        current.unlink()
        self.launch(False)
        self.spawn.assert_not_called()
        current.with_name("controller_triton.vdf").write_text(triton_vdf(), encoding="utf-8-sig")
        self.launch(True)
        self.send.assert_not_called()

    def test_preview_and_launch_follow_configset_and_reread_after_confirmation(self):
        triton = self.vdf(GAME).with_name("controller_triton.vdf")
        value = triton_vdf().replace("自用SC", "蓝牙方案").replace("pad_l_thumb", "pad_r_left")
        triton.write_text(value, encoding="utf-8")
        self.append_log(f"Loaded Config for Local Selection Path for App ID {GAME}, "
                        f"Controller 1: {self.vdf(GAME)}")
        configset = self.config / "configset_controller_triton.vdf"
        configset.write_text('"controller_config" { "2622380" { "autosave" "1" } }', encoding="utf-8")
        ok, message = self.service.preview_hajimi_layout()
        self.assertTrue(ok, message)
        self.assertIn("蓝牙方案", message)
        self.spawn.assert_not_called()
        triton.write_text(value.replace("pad_r_left", "pad_r_up"), encoding="utf-8")
        self.launch(True)
        self.assertIn("y:b13", self.mapped_buttons())
        self.assertNotIn("x:b13", self.mapped_buttons())

    def test_current_log_tiebreaker_rejects_another_account(self):
        triton = self.vdf(GAME).with_name("controller_triton.vdf")
        triton.write_text(triton_vdf().replace("自用SC", "在用槽位"), encoding="utf-8")
        foreign = self.config.parent.parent / "2" / "config" / GAME / triton.name
        foreign.parent.mkdir(parents=True)
        foreign.write_text(triton_vdf().replace("自用SC", "其他账号"), encoding="utf-8")
        for path in (triton, foreign):
            self.append_log(f"Loaded Config for Local Selection Path for App ID {GAME}, Controller 1: {path}")
            ok, message = self.service.preview_hajimi_layout()
            self.assertTrue(ok, message)
            self.assertNotIn("其他账号", message)
            if path == triton:
                self.assertIn("在用槽位", message)
        self.spawn.assert_not_called()

    def test_device_template_and_workshop_are_reloaded_without_overwriting_active_file(self):
        index = self.config / "configset_FX123.vdf"
        current = self.vdf(GAME).read_bytes()
        self.append_log(f"Loaded Config for Local Selection Path for App ID {GAME}, "
                        f"Controller 1: {self.vdf(GAME)}")
        template = self.vdf(GAME).with_name("改键.vdf")
        template.write_text(triton_vdf().replace("自用SC", "另存布局"), encoding="utf-8")
        workshop = self.config.parents[3] / "workshop" / "content" / "241100" / "456"
        workshop.mkdir(parents=True)
        (workshop / "mapping.bin").write_text(triton_vdf().replace("自用SC", "工坊布局"), encoding="utf-8")
        for selection, title in (('"template" "CLOUD_2622380/改键"', "另存布局"),
                                 ('"workshop" "456"', "工坊布局")):
            index.write_text('"controller_config" { "2622380" { ' + selection + ' } }', encoding="utf-8")
            ok, message = self.service.preview_hajimi_layout()
            self.assertTrue(ok, message)
            self.assertIn(title, message)
        self.assertEqual(self.vdf(GAME).read_bytes(), current)
        self.spawn.assert_not_called()

    def test_wrong_game_or_proxy_rejects_launch(self):
        self.service._settings.control_mode = "software"
        self.service._settings.selected_app_id = "123"
        self.launch(False)
        self.service._settings.selected_app_id = GAME
        self.service._using_xinput_proxy = True
        self.launch(False)
        self.spawn.assert_not_called()

    def test_conflicts_never_spawn_or_modify_parent(self):
        for key, value in (
            (self.CONFIG, "custom mapping"),
            (self.CONFIG + "_FILE", "gamecontrollerdb.txt"),
            ("SDL_JOYSTICK_BLACKLIST_DEVICES", "0x28de/0x1304"),
            ("SDL_HIDAPI_IGNORE_DEVICES", "0x28de/0x1304"),
            ("SDL3_DYNAMIC_API", "custom.dll"),
            ("SCS_START_PRESS", "unexpected"),
            (self.IGNORE, "0x28de/0x1304"),
            (self.IGNORE, "0x1234/0x5678,0x28DE/0x1304"),
            (self.IGNORE, "@filters.txt"),
            (self.IGNORE, "0x1234/0x5678,0x28DE/0x11FF"),
            (self.IGNORE, "broken"),
            (self.IGNORE + "_EXCEPT", "0x1234/0x5678"),
        ):
            with self.subTest(value=value), patch.dict(os.environ, {key: value}):
                before = os.environ.copy()
                self.launch(False)
                self.assertEqual(os.environ.copy(), before)
        self.spawn.assert_not_called()

    def test_shutdown_blocks_launch(self):
        self.service._is_shutdown = True
        self.launch(False)
        self.running.assert_not_called()
        self.spawn.assert_not_called()

    @patch("core.hajimi_launcher.verified_pulse_library")
    @patch("core.hajimi_launcher.read_current_layout")
    def test_third_party_only_launch_does_not_need_steam_controller_layout(self, read, library):
        self.vdf(GAME).unlink()
        self.families.return_value = frozenset({"ps"})
        self.input_policy.return_value.enabled_for.return_value = False
        self.spawn.return_value.poll.return_value = 0
        for start_press in (True, False):
            with self.subTest(start_press=start_press):
                self.spawn.reset_mock()
                ok, message = self.service.preview_hajimi_layout(start_press=start_press)
                self.assertTrue(ok, message)
                self.assertIn("普通启动", message)
                self.assertIn(self.EXE, message)
                self.spawn.assert_not_called()
                self.assertIn("普通启动", self.launch(True, start_press=start_press))
                self.spawn.assert_called_once_with(
                    [self.EXE], cwd=os.path.dirname(self.EXE), shell=False, env=os.environ,
                )
        read.assert_not_called()
        library.assert_not_called()
        self.send.assert_not_called()

    def test_mixed_devices_keep_steam_controller_layout(self):
        self.families.return_value = frozenset({"xbox", "steam"})
        self.input_policy.return_value.enabled_for.side_effect = {"steam": True, "xbox": False}.get
        self.launch(True)
        self.assertIn("leftstick:b13", self.mapped_buttons())

    def test_legacy_runtime_settings_cannot_change_static_launch(self):
        path = Path(self.service._settings_path)
        root = str(path.parent)
        self.spawn.return_value.poll.return_value = 0
        parent = os.environ.copy()
        for duration in (20, 50, 133, 500, -1, None, "50"):
            with (
                self.subTest(duration=duration),
                patch("core.backend_service.detect_steam_root", return_value=root),
                patch("core.backend_service.detect_active_account_id", return_value="1"),
            ):
                path.write_text(json.dumps({
                    "steam_root": root, "account_id": "1", "launcher_compat_mode": True,
                    "hajimi_exe_path": self.EXE,
                    "hajimi_runtime_enabled": True, "hajimi_pulse_ms": duration,
                    "selected_schemes": {"123": "workshop:456"},
                }), encoding="utf-8")
                self.service._settings = self.service._load_settings_from_disk()
                settings = self.service.get_settings()
                self.assertTrue(settings.launcher_compat_mode)
                self.assertFalse(hasattr(settings, "hajimi_runtime_enabled"))
                self.assertFalse(hasattr(settings, "hajimi_pulse_ms"))
                self.spawn.reset_mock()
                ok, preview = self.service.preview_hajimi_layout()
                self.assertTrue(ok, preview)
                for term in ("静态 SDL", "自动弹起", "宏"):
                    self.assertIn(term, preview)
                self.spawn.assert_not_called()
                self.launch(True)
                self.assertIn("rightstick:b12", self.mapped_buttons())
                self.spawn.assert_called_once_with(
                    [self.EXE], cwd=os.path.dirname(self.EXE), shell=False,
                    env={**parent, self.CONFIG: convert_layout(triton_vdf()).mapping},
                )
                self.assertEqual(os.environ.copy(), parent)
                self.service._save_settings_locked()
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertNotIn("hajimi_runtime_enabled", saved)
                self.assertNotIn("hajimi_pulse_ms", saved)
                self.assertEqual(saved["selected_schemes"], {"123": "workshop:456"})

    def test_removed_runtime_arguments_are_rejected_before_launch(self):
        for func, args in (
            (self.service.preview_hajimi_layout, {"use_pulses": True}),
            (self.service.launch_hajimi_lan_experiment, {"use_pulses": True}),
            (self.service.update_settings, {"hajimi_runtime_enabled": True}),
            (self.service.update_settings, {"hajimi_pulse_ms": 50}),
        ):
            with self.subTest(func=func, args=args), self.assertRaises(TypeError):
                func(**args)
        self.spawn.assert_not_called()

    def test_disabling_compat_while_reading_layout_cancels_launch(self):
        def read_layout(*args):
            self.service.update_settings(launcher_compat_mode=False)
            return convert_layout(triton_vdf())

        with patch("core.hajimi_launcher.read_current_layout", side_effect=read_layout) as read:
            self.launch(False)
            read.assert_called_once()
        self.spawn.assert_not_called()

    @patch("sys.frozen", True, create=True)
    @patch("core.hajimi_launcher._get_dll_directory", return_value="bundle")
    @patch("core.hajimi_launcher._set_dll_directory")
    def test_frozen_restores_dll_directory_after_spawn_failure(self, set_dir, get_dir):
        self.spawn.side_effect = PermissionError("access denied")
        self.launch(False)
        get_dir.assert_called_once_with()
        self.assertEqual(set_dir.call_args_list, [call(None), call("bundle")])

    def test_running_process_missing_file_and_errors(self):
        self.service.update_settings(hajimi_exe_path=self.EXE)
        Path(self.EXE).unlink()
        self.assertEqual(self.reload_settings().hajimi_exe_path, self.EXE)
        self.assertFalse(self.service.preview_hajimi_layout()[0])
        self.launch(False)
        self.spawn.assert_not_called()
        Path(self.EXE).touch()
        for name in ("HajimiMod.exe", "NightreignModLauncher.exe", "nightreign.exe"):
            with self.subTest(name=name):
                self.running.return_value = name
                self.launch(False)
        self.running.side_effect = OSError("process snapshot failed")
        self.launch(False)
        self.spawn.assert_not_called()
        self.running.side_effect = None
        self.running.return_value = ""
        self.spawn.side_effect = PermissionError("access denied")
        self.launch(False)
        self.spawn.side_effect = None
        self.launch(True)
        self.launch(False)
        self.assertEqual(self.spawn.call_count, 2)


class RoutingTests(OfflineBackendCase):
    def setUp(self):
        super().setUp()
        self.input_policy.return_value.enabled_for.side_effect = {
            "steam": True, "remote": True, "xbox": False, "ps": False,
        }.get

    def test_disabled_third_party_never_forces_or_deploys(self):
        self.families.return_value = frozenset({"xbox", "ps"})
        self.scheme.source_type = "workshop"
        self.scheme.scheme_id = "workshop:123"
        for activate in (lambda: self.service.activate_profile(GAME),
                         lambda: self.service.activate_game_scheme(GAME, self.scheme.scheme_id),
                         lambda: self.service.set_control_mode("software", GAME)):
            ok, reason = activate()
            self.assertFalse(ok, reason)
            self.assertTrue(reason)
            self.assertEqual(self.service.get_status().control_mode, "steam")
        self.send.assert_not_called()
        self.service._ensure_proxy_pool_initialized.assert_not_called()
        self.assertFalse(self.service.get_status().input_resume_pending)
        self.refresh_with("steam")
        self.send.assert_not_called()

    def refresh_with(self, *devices):
        self.families.return_value = frozenset(devices)
        self.service.refresh_input_routing()

    def pause_owned_lock(self):
        self.families.return_value = frozenset({"steam"})
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.refresh_with("xbox")
        self.assertEqual(self.sent_ids(), [GAME, "0"])
        self.assertTrue(self.service.get_status().input_resume_pending)
        self.assertEqual(self.service.get_settings().control_mode, "steam")

    def test_resume_only_once_when_support_returns(self):
        self.pause_owned_lock()
        for devices in ((), ("unknown",), ("xbox", "unknown"), ("xbox",)):
            self.refresh_with(*devices)
            self.assertEqual(self.sent_ids(), [GAME, "0"])
        self.refresh_with("remote")
        self.refresh_with("steam")
        self.assertEqual(self.sent_ids(), [GAME, "0", GAME])
        self.assertFalse(self.service.get_status().input_resume_pending)

    def test_resume_explicit_workshop_selection(self):
        self.families.return_value = frozenset({"steam"})
        self.scheme.source_type = "workshop"
        self.scheme.scheme_id = "workshop:123"
        self.assertTrue(self.service.activate_game_scheme(GAME, self.scheme.scheme_id)[0])
        self.refresh_with("ps")
        self.refresh_with("steam")
        self.assertEqual(self.sent_ids(), [SLOT, "0", SLOT])
        self.assertEqual(self.service.get_settings().selected_schemes[GAME], self.scheme.scheme_id)

    def test_removed_scheme_is_not_replaced_during_resume(self):
        self.families.return_value = frozenset({"steam"})
        self.scheme.source_type = "workshop"
        self.scheme.scheme_id = "workshop:123"
        self.assertTrue(self.service.activate_game_scheme(GAME, self.scheme.scheme_id)[0])
        self.refresh_with("ps")
        self.service._scanner.get_game_schemes.return_value = []
        self.refresh_with("steam")
        self.refresh_with("steam")
        self.assertEqual(self.sent_ids(), [SLOT, "0"])
        self.assertFalse(self.service.get_status().input_resume_pending)
        self.assertIn("失败", self.service.get_status().input_route_notice)

    def test_same_third_party_device_follows_changed_game_preference(self):
        self.families.return_value = frozenset({"xbox"})
        self.input_policy.return_value.enabled_for.side_effect = None
        self.input_policy.return_value.enabled_for.return_value = True
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.input_policy.return_value.enabled_for.return_value = False
        self.refresh_with("xbox")
        self.input_policy.return_value.enabled_for.return_value = None
        self.refresh_with("xbox")
        self.assertEqual(self.sent_ids(), [GAME, "0"])
        self.input_policy.return_value.enabled_for.return_value = True
        self.refresh_with("xbox")
        self.assertEqual(self.sent_ids(), [GAME, "0", GAME])

    def test_manual_handback_cancels_without_double_release(self):
        self.pause_owned_lock()
        self.assertTrue(self.service.set_control_mode("steam")[0])
        self.assertFalse(self.service.get_status().input_resume_pending)
        self.refresh_with("steam")
        self.assertEqual(self.sent_ids(), [GAME, "0"])

    def test_external_command_cancels_pending_resume(self):
        self.pause_owned_lock()
        self.external("123")
        self.refresh_with("steam")
        self.assertEqual(self.sent_ids(), [GAME, "0"])
        self.assertFalse(self.service.get_status().input_resume_pending)

    def test_even_same_external_game_cancels_pending_resume(self):
        self.pause_owned_lock()
        self.external(GAME)
        self.refresh_with("steam")
        self.assertEqual(self.sent_ids(), [GAME, "0"])
        self.assertFalse(self.service.get_status().input_resume_pending)

    @patch("time.monotonic", return_value=100.0)
    def test_only_own_zero_echo_may_keep_pending_resume(self, clock):
        self.pause_owned_lock()
        clock.return_value = 100.1
        self.external("0")
        self.assertTrue(self.service.get_status().input_resume_pending)
        clock.return_value = 104.0
        self.external("0")
        self.refresh_with("steam")
        self.assertEqual(self.sent_ids(), [GAME, "0"])
        self.assertFalse(self.service.get_status().input_resume_pending)

    def test_explicit_switch_supersedes_pending_game(self):
        self.pause_owned_lock()
        self.families.return_value = frozenset({"steam"})
        self.assertTrue(self.service.activate_profile("123")[0])
        self.refresh_with("steam")
        self.assertFalse(self.service.get_status().input_resume_pending)
        self.assertEqual(self.sent_ids(), [GAME, "0", "123"])

    def test_shutdown_never_resumes_and_does_not_release_twice(self):
        self.pause_owned_lock()
        self.service.shutdown()
        self.refresh_with("steam")
        self.assertEqual(self.sent_ids(), [GAME, "0"])
        self.assertFalse(self.service.get_status().input_resume_pending)

    def test_initial_disabled_restore_is_not_a_session_lock(self):
        self.families.return_value = frozenset({"xbox"})
        self.service._settings.control_mode = "software"
        self.service._settings.selected_app_id = GAME
        with patch("core.backend_service.threading.Thread"):
            self.service.start()
        self.refresh_with("steam")
        self.assertFalse(self.service.get_status().input_resume_pending)
        self.send.assert_not_called()

    def test_failure_to_release_does_not_repeat_on_every_poll(self):
        self.families.return_value = frozenset({"steam"})
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.send.return_value = False, "无法发送"
        self.refresh_with("ps")
        self.refresh_with("ps")
        self.assertEqual(self.sent_ids(), [GAME, "0"])
        self.assertFalse(self.service.get_status().input_resume_pending)

    def test_no_device_unknown_or_mixed_does_not_infer_opt_out(self):
        for devices in ((), ("unknown",), ("xbox", "unknown"), ("steam",), ("remote",),
                        ("steam", "xbox"), ("remote", "ps")):
            with self.subTest(devices=devices):
                self.families.return_value = frozenset(devices)
                ok, message = self.service.activate_profile(GAME)
                self.assertTrue(ok, message)
                self.assertEqual(self.sent_ids()[-1], GAME)

    def test_mixed_does_not_force_proxy_over_disabled_controller(self):
        self.families.return_value = frozenset({"steam", "xbox"})
        self.scheme.source_type = "workshop"
        self.scheme.scheme_id = "workshop:123"
        self.service.activate_game_scheme(GAME, self.scheme.scheme_id)
        self.assertEqual(self.sent_ids(), [GAME])
        self.service._ensure_proxy_pool_initialized.assert_not_called()

    @patch("core.launcher_compat_guard.threading.Timer")
    def test_hot_unplug_releases_owned_lock_once_and_stops_guard(self, timer):
        self.families.return_value = frozenset({"steam", "xbox"})
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.families.return_value = frozenset({"xbox"})
        self.service.refresh_input_routing()
        self.service.refresh_input_routing()
        self.external(GAME)
        self.assertEqual(self.sent_ids(), [GAME, "0"])
        self.assertEqual(self.service.get_status().control_mode, "steam")
        self.assertTrue(self.service.get_status().input_route_notice)
        timer.assert_not_called()

    def test_external_handover_is_not_released_or_falsely_reported(self):
        self.families.return_value = frozenset({"steam"})
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.external("123")
        self.families.return_value = frozenset({"xbox"})
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), [GAME])
        self.assertEqual(self.service._log_watcher.get_snapshot().last_forced_id, "123")

    def test_other_controller_hotplug_exits_proxy_via_game_policy(self):
        self.families.return_value = frozenset({"steam"})
        self.scheme.source_type = "workshop"
        self.scheme.scheme_id = "workshop:123"
        self.assertTrue(self.service.activate_game_scheme(GAME, self.scheme.scheme_id)[0])
        self.families.return_value = frozenset({"steam", "xbox"})
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), [SLOT, GAME])
        self.assertTrue(all(c.args[2] == GAME for c in self.input_policy.call_args_list))


class ActivationTests(OfflineBackendCase):
    def select_saved(self):
        self.scheme.source_type = "workshop"
        self.scheme.scheme_id = "workshop:123"
        return self.service.activate_game_scheme(GAME, self.scheme.scheme_id)

    def test_explicit_saved_scheme_uses_proxy_and_requires_load_confirmation(self):
        self.assertTrue(self.select_saved()[0])
        self.assertEqual(self.sent_ids(), [SLOT])
        self.assertEqual(self.vdf(GAME).read_text(encoding="utf-8"), self.source)
        self.assertIn("xinput_button JOYSTICK_RIGHT", self.vdf(SLOT).read_text(encoding="utf-8"))
        self.assertEqual(self.service.get_status().proxy_app_id, SLOT)
        self.assertFalse(self.service.get_status().using_xinput_proxy)
        for app_id, path_id, confirmed in (
            (GAME, GAME, False), (SLOT, SLOT, True), (SLOT, GAME, False)
        ):
            self.append_log(
                f"Loaded Config for Local Selection Path for App ID {app_id}, "
                f"Controller 1: {self.vdf(path_id)}"
            )
            self.assertEqual(self.service.get_status().using_xinput_proxy, confirmed)

    def test_failed_deployment_does_not_dispatch_native(self):
        self.service._ensure_proxy_pool_initialized.return_value = []
        self.assertFalse(self.select_saved()[0])
        self.send.assert_not_called()
        self.assertEqual(self.service.get_settings().control_mode, "steam")

    def test_unconvertible_scheme_does_not_dispatch_native(self):
        self.scheme.can_auto_xinput = False
        self.assertFalse(self.select_saved()[0])
        self.send.assert_not_called()

    def test_compat_off_keeps_native_game(self):
        self.service.update_settings(launcher_compat_mode=False)
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.assertEqual(self.sent_ids(), [GAME])
        self.assertFalse(self.vdf(SLOT).exists())

    def test_other_game_keeps_native_input(self):
        self.scheme.app_id = "12345"
        self.assertTrue(self.service.activate_profile(self.scheme.app_id)[0])
        self.assertEqual(self.sent_ids(), [self.scheme.app_id])
        self.assertFalse(self.vdf(SLOT).exists())

    def test_current_steam_scheme_never_deploys_or_modifies_files(self):
        self.service._settings.selected_schemes[GAME] = SCHEME
        self.scheme.can_auto_xinput = False
        before = self.vdf(GAME).stat().st_mtime_ns
        self.assertTrue(self.service.set_control_mode("software", GAME)[0])
        self.assertTrue(self.service.activate_game_scheme(GAME, SCHEME)[0])
        self.assertTrue(self.service.activate_game_scheme(GAME, "")[0])
        self.assertEqual(self.sent_ids(), [GAME] * 3)
        self.service._ensure_proxy_pool_initialized.assert_not_called()
        self.assertEqual(list(self.config.rglob("*")), [self.vdf(GAME).parent, self.vdf(GAME)])
        self.assertEqual(self.vdf(GAME).read_text(encoding="utf-8"), self.source)
        self.assertEqual(self.vdf(GAME).stat().st_mtime_ns, before)
        self.assertEqual(self.service.get_status().proxy_app_id, "")

    def test_game_click_after_explicit_proxy_targets_steam_current(self):
        self.assertTrue(self.select_saved()[0])
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.assertEqual(self.sent_ids(), [SLOT, GAME])
        self.assertEqual(self.service.get_status().proxy_app_id, "")
        self.assertFalse(self.service.get_status().using_xinput_proxy)
        self.service._ensure_proxy_pool_initialized.assert_called_once()

    def test_active_title_after_switch_even_if_old_copy_is_listed_first(self):
        saved = GameSavedScheme(
            "workshop:123", GAME, "旧副本", "", "workshop", "", str(self.vdf(GAME)),
            True, True, True,
        )
        self.scheme.is_selected = False
        self.service._scanner.get_game_schemes.return_value = [saved, self.scheme]
        self.assertTrue(self.service.activate_game_scheme(GAME, saved.scheme_id)[0])
        self.assertEqual(self.service.get_status().active_scheme_title, "旧副本")
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.assertEqual(self.service.get_status().active_scheme_title, "自用SC")
        self.assertEqual(self.service.get_status().active_scheme_id, SCHEME)
        self.assertEqual(self.sent_ids(), [SLOT, GAME])

    @patch("core.launcher_compat_guard.threading.Timer")
    def test_switching_back_to_current_cancels_pending_proxy_reassertion(self, timer):
        self.assertTrue(self.select_saved()[0])
        self.external(GAME)
        old_timer = timer.call_args.args[1]
        self.scheme.source_type = "active"
        self.scheme.scheme_id = SCHEME
        self.assertTrue(self.service.activate_game_scheme(GAME, SCHEME)[0])
        old_timer()
        self.append_log(
            f"Loaded Config for Local Selection Path for App ID {GAME}, "
            f"Controller 1: {self.vdf(GAME)}"
        )
        status = self.service.get_status()
        self.assertFalse(status.pending_wake)
        self.assertFalse(status.using_xinput_proxy)
        self.assertEqual(status.effective_app_id, GAME)
        self.assertEqual(self.sent_ids(), [SLOT, GAME])
        self.external("0")
        timer.call_args.args[1]()
        self.assertEqual(self.sent_ids(), [SLOT, GAME, GAME])

    def test_startup_restores_original_id_without_registering_pool(self):
        settings = self.service._settings
        settings.control_mode = "software"
        settings.selected_app_id = GAME
        settings.selected_schemes[GAME] = SCHEME
        with patch("core.backend_service.threading.Thread"):
            self.service.start()
        self.service._ensure_proxy_pool_initialized.assert_not_called()
        self.assertEqual(self.sent_ids(), [GAME])

    def test_old_template_setting_restores_steam_current_only(self):
        settings = self.service._settings
        settings.control_mode = "software"
        settings.selected_app_id = GAME
        settings.selected_schemes[GAME] = "template:old.vdf"
        with patch("core.backend_service.threading.Thread"):
            self.service.start()
        self.assertEqual(self.sent_ids(), [GAME])
        self.service._ensure_proxy_pool_initialized.assert_not_called()
        self.assertNotEqual(self.service.get_settings().selected_schemes.get(GAME), "template:old.vdf")

    def test_unknown_explicit_scheme_does_not_activate_another_one(self):
        self.assertFalse(self.service.activate_game_scheme(GAME, "workshop:deleted")[0])
        self.send.assert_not_called()

    def test_marked_slot_cannot_be_selected_as_a_game(self):
        self.assertTrue(self.select_saved()[0])
        self.assertFalse(self.service.activate_profile(SLOT)[0])
        self.assertEqual(self.sent_ids(), [SLOT])

    def test_missing_slot_file_cannot_confirm_proxy(self):
        self.assertTrue(self.select_saved()[0])
        self.vdf(SLOT).unlink()
        self.append_log(
            f"Loaded Config for Local Selection Path for App ID {SLOT}, "
            f"Controller 1: {self.vdf(SLOT)}"
        )
        self.assertFalse(self.service.get_status().using_xinput_proxy)
        self.assertTrue(self.select_saved()[0])
        self.assertTrue(self.vdf(SLOT).exists())

    def test_relock_rebuilds_modified_slot(self):
        self.assertTrue(self.select_saved()[0])
        self.vdf(SLOT).write_text(self.source, encoding="utf-8")
        self.assertTrue(self.select_saved()[0])
        self.assertIn("xinput_button JOYSTICK_RIGHT", self.vdf(SLOT).read_text(encoding="utf-8"))

    def test_relock_does_not_overwrite_slot_without_marker(self):
        self.assertTrue(self.select_saved()[0])
        (self.vdf(SLOT).parent / PROXY_MARKER_FILENAME).unlink()
        self.vdf(SLOT).write_text(self.source, encoding="utf-8")
        self.assertFalse(self.select_saved()[0])
        self.assertEqual(self.vdf(SLOT).read_text(encoding="utf-8"), self.source)
        self.assertEqual(self.sent_ids(), [SLOT])

    def test_no_local_scheme_still_uses_steam(self):
        self.service._scanner.get_game_schemes.return_value = []
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.assertEqual(self.sent_ids(), [GAME])
        self.service._ensure_proxy_pool_initialized.assert_not_called()

    @patch("core.launcher_compat_guard.threading.Timer")
    def test_native_load_after_proxy_confirmation_without_url(self, timer):
        self.assertTrue(self.select_saved()[0])
        for app_id in (SLOT, GAME):
            self.append_log(
                f"Loaded Config for Local Selection Path for App ID {app_id}, "
                f"Controller 1: {self.vdf(app_id)}"
            )
            self.assertEqual(self.service.get_status().using_xinput_proxy, app_id == SLOT)
        timer.assert_called_once()
        timer.call_args.args[1]()
        self.assertEqual(self.sent_ids(), [SLOT, SLOT])

    @patch("core.launcher_compat_guard.threading.Timer")
    def test_reenable_compat_after_external_release(self, timer):
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.service.update_settings(launcher_compat_mode=False)
        self.external("0")
        timer.assert_not_called()
        self.service.update_settings(launcher_compat_mode=True)
        timer.assert_called_once()
        timer.call_args.args[1]()
        self.assertEqual(self.sent_ids(), [GAME, GAME])

    def test_write_error_stops_activation(self):
        with patch("core.vdf_converter._atomic_write_text", side_effect=PermissionError):
            self.assertFalse(self.select_saved()[0])
        self.send.assert_not_called()
        self.assertFalse(self.vdf(SLOT).exists())
        self.assertEqual(self.vdf(GAME).read_text(encoding="utf-8"), self.source)
        self.assertEqual(self.service.get_settings().control_mode, "steam")

    @patch("core.launcher_compat_guard.threading.Timer")
    @patch("core.log_watcher.time.monotonic", return_value=100.0)
    def test_external_zero_after_handback_echo_and_relock(self, _clock, timer):
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.assertTrue(self.service.hand_back_to_steam()[0])
        self.external("0")  # 本软件释放指令的回显
        timer.assert_not_called()
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.external("0")  # 旧去重窗口内启动器再次释放
        timer.assert_called_once()
        timer.call_args.args[1]()
        self.assertEqual(self.sent_ids(), [GAME, "0", GAME, GAME])

    @patch("core.launcher_compat_guard.threading.Timer")
    def test_quick_relock_rejects_old_timer_but_accepts_external_zero(self, timer):
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.external(SLOT)
        stale = timer.call_args.args[1]
        self.assertTrue(self.service.hand_back_to_steam()[0])
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.external("0")
        self.assertEqual(timer.call_count, 2)
        current = timer.call_args.args[1]
        stale()
        self.assertEqual(self.sent_ids(), [GAME, "0", GAME])
        current()
        self.assertEqual(self.sent_ids(), [GAME, "0", GAME, GAME])

    @patch("core.launcher_compat_guard.threading.Timer")
    def test_launcher_force_and_release_then_manual_handback(self, timer):
        self.assertTrue(self.service.activate_profile(GAME)[0])
        self.external(GAME)
        timer.assert_not_called()
        for index, app_id in enumerate((SLOT, "0"), 1):
            self.external(app_id)
            self.assertEqual(timer.call_count, index)
            timer.call_args.args[1]()
        self.assertEqual(self.sent_ids(), [GAME, GAME, GAME])
        self.external(SLOT)
        self.assertEqual(timer.call_count, 3)
        pending = timer.call_args.args[1]
        self.assertTrue(self.service.set_control_mode("steam")[0])
        timer.return_value.cancel.assert_called()
        pending()
        self.external("0")
        self.external(SLOT)
        self.assertEqual(timer.call_count, 3)
        self.assertEqual(self.sent_ids(), [GAME, GAME, GAME, "0"])
        self.assertEqual(self.service.get_status().control_mode, "steam")
        self.assertEqual(self.service.get_status().proxy_app_id, "")
