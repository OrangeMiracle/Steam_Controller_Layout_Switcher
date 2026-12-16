"""每游戏 Steam Input 开关仅从临时账号配置读取。"""

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from core.controller_routing import _hid_family, detect_controller_families, should_use_steam_input
from core.steam_input_policy import SteamInputMode, read_steam_input_policy


class SteamInputPolicyTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "userdata" / "1" / "config" / "localconfig.vdf"
        self.path.parent.mkdir(parents=True)

    def policy(self, value=None, extra=""):
        if value is not None:
            text = (
                '"UserLocalConfigStore" { "apps" { '
                '"2622380" { "UseSteamControllerConfig" "' + value + '" } '
                '"123" { "UseSteamControllerConfig" "2" } } ' + extra + " }"
            )
            self.path.write_text(text, encoding="utf-8")
        return read_steam_input_policy(str(self.root), "1", "2622380")

    def test_override_reloaded_per_game_without_changing_file(self):
        for value, mode in (("0", SteamInputMode.DISABLED), ("1", SteamInputMode.DEFAULT),
                            ("2", SteamInputMode.ENABLED)):
            with self.subTest(value=value):
                policy = self.policy(value)
                self.assertEqual(policy.mode, mode)
                for family in ("steam", "remote"):
                    self.assertIs(policy.enabled_for(family), True)
                if value != "1":
                    for family in ("ps", "xbox", "switch", "generic"):
                        self.assertIs(policy.enabled_for(family), value == "2")
                before = self.path.read_bytes()
                self.assertEqual(read_steam_input_policy(str(self.root), "1", "123").mode,
                                 SteamInputMode.ENABLED)
                self.assertEqual(self.path.read_bytes(), before)

    def test_missing_or_bad_file_is_not_disabled(self):
        for data in (None, "bad VDF"):
            if data:
                self.path.write_text(data, encoding="utf-8")
            policy = self.policy()
            self.assertEqual(policy.mode, SteamInputMode.UNKNOWN)
            self.assertIsNone(policy.enabled_for("xbox"))
            self.assertIsNot(policy.enabled_for("unknown"), False)

    def test_absent_game_uses_default(self):
        self.path.write_text('"UserLocalConfigStore" { "apps" {} }', encoding="utf-8")
        self.assertEqual(self.policy().mode, SteamInputMode.DEFAULT)

    @patch("core.steam_scanner.read_steam_input_mask")
    def test_default_uses_global_and_game_support_without_guessing(self, developer):
        extra = ('"SteamController_XBoxSupport" "0" "SteamController_PSSupport" "1" '
                 '"SteamController_GenericGamepadSupport" "1" "SteamController_SwitchSupport" "0"')
        developer.return_value = None
        policy = self.policy("1", extra)
        self.assertIsNone(policy.enabled_for("xbox"))
        self.assertIs(policy.enabled_for("generic"), True)
        developer.return_value = 2
        policy = self.policy()
        self.assertIs(policy.enabled_for("xbox"), True)
        self.assertIs(policy.enabled_for("switch"), False)
        self.assertIsNone(policy.enabled_for("ps"))
        developer.assert_called_with(str(self.root), "2622380")


class FamilyTests(TestCase):
    def test_physical_controllers_and_virtual_outputs(self):
        for vendor, product, family in (
            (0x28DE, 0x11FF, None), (0x28DE, 0x1302, "steam"),
            (0x045E, 0x028E, "xbox"), (0x054C, 0x0CE6, "ps"),
            (0x057E, 0x2009, "switch"), (0x045E, 0xFFFF, "unknown"),
        ):
            with self.subTest(vendor=vendor, product=product):
                self.assertEqual(_hid_family(vendor, product, "HID"), family)

    @patch("core.controller_routing._raw_controller_families", side_effect=lambda: {"xbox"})
    def test_streaming_session_and_steam_telemetry_override_disabled_xbox(self, raw):
        with TemporaryDirectory() as tmp:
            log = Path(tmp) / "logs" / "console_log.txt"
            log.parent.mkdir()
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            log.write_text(f"[{now}] Session state Idle -> Streaming\n", encoding="utf-8")
            self.assertEqual(detect_controller_families(tmp, False), {"xbox", "remote"})
            with log.open("a", encoding="utf-8") as out:
                out.write(f"[{now}] Session state Streaming -> Idle\n")
            self.assertEqual(detect_controller_families(tmp, True), {"xbox", "steam"})
            self.assertEqual(detect_controller_families(tmp, False), {"xbox"})
            raw.side_effect = OSError("missing")
            self.assertEqual(detect_controller_families(tmp, False), {"unknown"})

    def test_release_only_if_every_device_explicitly_disabled(self):
        policy = Mock()
        policy.enabled_for.return_value = False
        for families, expected in (
            (set(), None), ({"xbox", "unknown"}, None), ({"xbox", "ps"}, False),
            ({"xbox", "steam"}, True), ({"remote"}, True),
        ):
            self.assertIs(should_use_steam_input(policy, families), expected)
