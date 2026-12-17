"""蓝牙局域网启动与控制权。所有进程、设备、Steam 指令均为模拟。"""

import json
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

if __package__:
    from .test_nightreign import GAME, OfflineBackendCase, triton_vdf
else:
    from test_nightreign import GAME, OfflineBackendCase, triton_vdf

from core import controller_telemetry as telemetry


class BluetoothTelemetryTests(TestCase):
    @patch.object(telemetry, "_enumerate_valve_hid_endpoints")
    def test_only_online_second_generation_ble_sets_flag(self, enumerate_devices):
        monitor = telemetry.ControllerTelemetryMonitor()
        for pid, expected in ((0x1303, True), (0x1106, False), (0x1303, True), (None, False)):
            with self.subTest(pid=pid):
                direct = [] if pid is None else [
                    telemetry._ValveHidEndpoint("fixture", pid, 1, 5, 64, "bluetooth", 1, 74)
                ]
                enumerate_devices.return_value = [], False, direct
                monitor._probe_cycle(is_first_run=True)
                snapshot = monitor.get_snapshot()
                self.assertIs(snapshot.triton_ble_connected, expected)
                self.assertIs(snapshot.controller_is_connected, pid is not None)


class BluetoothLanTests(OfflineBackendCase):
    def setUp(self):
        super().setUp()
        self.families.return_value = frozenset({"steam"})
        self.telemetry = self.service._telemetry_monitor.get_snapshot.return_value
        self.telemetry.controller_is_connected = True
        self.telemetry.controller_conn_state = "bluetooth"
        self.telemetry.triton_ble_connected = True
        self.vdf(GAME).write_text(triton_vdf(), encoding="utf-8")
        exe = self.log.parent / "HajimiMod.exe"
        exe.touch()
        self.service._settings.hajimi_exe_path = str(exe)
        self.service._settings.auto_set_ingame_status = True
        self.spawn = self.enterContext(patch("subprocess.Popen"))
        self.spawn.return_value.poll.return_value = None
        self.running = self.enterContext(patch("core.hajimi_launcher._running_target", return_value=""))
        self.enterContext(patch("os.environ", {}))
        self.launch = self.service.launch_hajimi_lan_experiment
        self.run_dir = exe.parent / "Launcher/App/Data/Runs" / ("a" * 32)

    def record_lan(self, *, age=0):
        self.run_dir.mkdir(parents=True, exist_ok=True)
        created = (time.time_ns() - age * 10**9) // 100 + 116444736000000000
        metadata = {"pid": 29732, "creation": str(created), "runId": self.run_dir.name}
        (self.run_dir / "lan-native.json").write_text(json.dumps(metadata), encoding="utf-8")
        (self.run_dir / "lan-steam.log").write_text(
            "09:35:19.330 LANSTEAM|PAD_SDL init=1 version=3004018\n", encoding="utf-8"
        )
        self.running.return_value = "nightreign.exe"

    def lock_game(self):
        ok, message = self.service.activate_profile(GAME)
        self.assertTrue(ok, message)
        self.assertEqual(self.sent_ids()[-1], GAME)

    @patch("core.launcher_compat_guard.threading.Timer")
    def test_release_after_confirmed_lan_without_guard_reassertion(self, timer):
        self.lock_game()
        manager = self.service._ingame_mgr
        manager.get_active_info.return_value = (GAME, "游戏")
        self.assertTrue(self.service.preview_hajimi_layout()[0])
        self.spawn.assert_not_called()
        ok, message = self.launch()
        self.assertTrue(ok, message)
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), [GAME])
        manager.stop.assert_not_called()
        self.record_lan()
        self.service.refresh_input_routing()
        manager.stop.assert_called_once()
        self.assertEqual(self.sent_ids(), [GAME, "0"])
        mapping = self.spawn.call_args.kwargs["env"]["SDL_GAMECONTROLLERCONFIG"]
        self.assertIn("05000000de2800000313000000006800,", mapping)
        self.assertEqual(self.service.get_settings().control_mode, "steam")
        self.external("0")
        self.service.refresh_input_routing()
        timer.assert_not_called()
        self.assertEqual(self.sent_ids(), [GAME, "0"])

    def test_release_failure_keeps_lock_without_repeated_release(self):
        self.lock_game()
        self.assertTrue(self.launch()[0])
        self.record_lan()
        self.send.return_value = False, "模拟交还失败"
        self.service.refresh_input_routing()
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), [GAME, "0"])
        self.assertEqual(self.service.get_settings().control_mode, "software")

    def test_no_release_when_launcher_validation_fails(self):
        self.lock_game()
        Path(self.service._settings.hajimi_exe_path).unlink()
        self.assertFalse(self.launch()[0])
        self.assertEqual(self.sent_ids(), [GAME])
        self.spawn.assert_not_called()

    def test_spawn_failure_does_not_block_next_lock(self):
        self.spawn.side_effect = PermissionError("模拟创建进程失败")
        self.assertFalse(self.launch()[0])
        self.spawn.assert_called_once()
        self.send.assert_not_called()
        self.record_lan()
        self.lock_game()

    @patch("core.hajimi_launcher.verified_pulse_library", return_value="fixture.dll")
    def test_start_press_steam_mode_blocks_lock_only_during_session(self, library):
        ok, message = self.launch(start_press=True)
        self.assertTrue(ok, message)
        self.assertIn("SCS_START_PRESS", self.spawn.call_args.kwargs["env"])
        self.spawn.return_value.poll.return_value = 0
        self.record_lan()
        ok, reason = self.service.activate_profile(GAME)
        self.assertFalse(ok)
        self.assertIn("蓝牙", reason)
        self.send.assert_not_called()
        self.running.return_value = ""
        self.service.refresh_input_routing()
        self.lock_game()

    def test_wired_to_bluetooth_handover_only_once(self):
        self.telemetry.controller_conn_state = "wired"
        self.telemetry.triton_ble_connected = False
        self.lock_game()
        self.assertTrue(self.launch()[0])
        self.record_lan()
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), [GAME])
        self.telemetry.controller_conn_state = "bluetooth"
        self.telemetry.triton_ble_connected = True
        self.service.refresh_input_routing()
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), [GAME, "0"])
        self.assertEqual(self.service.get_settings().control_mode, "steam")

    def test_legacy_bluetooth_keeps_lock(self):
        self.telemetry.triton_ble_connected = False
        self.lock_game()
        self.assertTrue(self.launch()[0])
        self.record_lan()
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), [GAME])

    @patch("core.launcher_compat_guard.threading.Timer")
    def test_external_lock_is_not_released(self, timer):
        self.lock_game()
        self.assertTrue(self.launch()[0])
        self.external("123")
        timer.assert_called_once()
        self.record_lan()
        timer.call_args.args[1]()
        self.assertEqual(self.sent_ids(), [GAME])
        self.assertEqual(self.service.get_settings().control_mode, "steam")

    def test_other_game_unaffected_by_bluetooth_session(self):
        self.assertTrue(self.launch()[0])
        self.record_lan()
        self.service._scanner.get_game_schemes.return_value = []
        self.assertTrue(self.service.activate_profile("123")[0])
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), ["123"])

    def test_same_game_shell_command_belongs_to_launcher(self):
        self.lock_game()
        self.assertTrue(self.launch()[0])
        self.external(GAME)
        self.record_lan()
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), [GAME])
        self.service._ingame_mgr.stop.assert_called_once()
        self.assertEqual(self.service.get_settings().control_mode, "steam")

    def test_closed_launcher_session_does_not_claim_next_manual_run(self):
        self.assertTrue(self.launch()[0])
        self.spawn.return_value.poll.return_value = 0
        self.running.return_value = ""
        self.service.refresh_input_routing()
        self.record_lan()
        self.lock_game()

    def test_previous_session_evidence_ignored(self):
        self.record_lan(age=3600)
        self.running.return_value = ""
        self.lock_game()
        self.assertTrue(self.launch()[0])
        self.running.return_value = "nightreign.exe"
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), [GAME])

    def test_subsequent_non_lan_process_does_not_inherit_exemption(self):
        self.assertTrue(self.launch()[0])
        self.record_lan()
        self.assertFalse(self.service.activate_profile(GAME)[0])
        self.running.side_effect = lambda name, *, pid=None: "" if pid else "nightreign.exe"
        self.lock_game()

    def test_missing_sdl_init_is_not_lan_confirmation(self):
        self.lock_game()
        self.assertTrue(self.launch()[0])
        self.record_lan()
        (self.run_dir / "lan-steam.log").write_text("LANSTEAM|PAD_SDL init=0\n", encoding="utf-8")
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), [GAME])

    def test_incomplete_metadata_waits_for_valid_record(self):
        self.lock_game()
        self.assertTrue(self.launch()[0])
        self.record_lan()
        (self.run_dir / "lan-native.json").write_text('{"pid":', encoding="utf-8")
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), [GAME])
        self.record_lan()
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), [GAME, "0"])

    def test_unrelated_launcher_session_does_not_affect_lock(self):
        self.record_lan()
        self.lock_game()
        self.service.refresh_input_routing()
        self.assertEqual(self.sent_ids(), [GAME])
