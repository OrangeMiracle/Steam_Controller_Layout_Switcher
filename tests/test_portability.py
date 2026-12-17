"""只使用临时安装目录、模拟注册表和设置文件，不启动服务或 Steam。"""

from contextlib import chdir, nullcontext
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import winreg

from core.backend_service import BackendService
from core.models import AppSettings
from core.steam_ipc import resolve_steam_exe
from core.steam_scanner import (
    STEAMID64_BASE, SteamScanner, detect_active_account_id, detect_steam_root, steam_library_folders,
)
from core.vdf_converter import convert_and_deploy_sc_xinput, deploy_vdf_to_proxy_slot


class PortableSteamTests(TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.base / "程序 文件" / "客户端"
        self.root.mkdir(parents=True)
        (self.root / "steam.exe").touch()
        self.reg = {"SteamPath": str(self.root)}
        self.enterContext(patch("winreg.OpenKey", side_effect=lambda hive, key: nullcontext(hive)))
        self.enterContext(patch("winreg.QueryValueEx", side_effect=self.query))
        self.drives = [str(self.base / name) for name in ("系统盘", "游戏盘")]
        self.enterContext(patch("core.steam_scanner._fixed_drive_roots", return_value=self.drives))
        self.enterContext(patch.dict(os.environ, {
            k: str(self.base / k) for k in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")
        }))

    def query(self, hive, name):
        expected = winreg.HKEY_LOCAL_MACHINE if name == "InstallPath" else winreg.HKEY_CURRENT_USER
        if hive != expected or name not in self.reg:
            raise FileNotFoundError(name)
        return self.reg[name], winreg.REG_DWORD if name == "ActiveUser" else winreg.REG_SZ

    def test_registry_skips_stale_path_and_accepts_quoted_exe(self):
        old = self.base / "旧版"
        (old / "steamapps").mkdir(parents=True)
        self.reg.update(SteamPath=str(old), SteamExe=f'"{self.root.as_posix()}/steam.exe"')
        self.assertEqual(Path(detect_steam_root()), self.root)
        self.reg = {"InstallPath": str(self.root)}
        self.assertEqual(Path(detect_steam_root()), self.root)

    def test_no_registry_searches_program_files_and_other_fixed_drives(self):
        self.reg.clear()
        for folder in (Path(os.environ["ProgramFiles(x86)"]), Path(self.drives[1])):
            with self.subTest(folder=folder):
                client = folder / "Steam"
                client.mkdir(parents=True)
                exe = client / "steam.exe"
                exe.touch()
                self.assertEqual(Path(detect_steam_root()), client)
                exe.unlink()

    def test_missing_install_never_uses_current_directory(self):
        self.reg.clear()
        with chdir(self.root):
            self.assertFalse(AppSettings().steam_root)
            self.assertFalse(detect_steam_root())
            self.assertFalse(resolve_steam_exe(""))
            self.assertEqual(detect_active_account_id(""), "0")
            scanner = SteamScanner()
            self.assertFalse(scanner.config_root_dir)
            self.assertFalse(scanner.account_is_current())
            self.assertEqual(scanner.get_game_schemes("123"), [])
            self.assertEqual(scanner.get_profiles(), [])
            self.assertEqual(scanner.get_library_games(), [])

    def test_saved_client_is_only_a_fallback(self):
        old = self.base / "旧版"
        old.mkdir()
        (old / "steam.exe").touch()
        self.assertEqual(Path(detect_steam_root(str(old))), self.root)
        self.reg.clear()
        self.assertEqual(Path(detect_steam_root(str(old))), old)
        (old / "steam.exe").unlink()
        (old / "steamapps").mkdir()
        self.assertFalse(detect_steam_root(str(old)))

    def test_first_run_and_recovery_from_truncated_settings_probe_local_client(self):
        (self.root / "userdata" / "11").mkdir(parents=True)
        backend = BackendService.__new__(BackendService)
        path = self.base / "settings.json"
        backend._settings_path = str(path)
        for content in (None, '{"steam_root":'):
            with self.subTest(content=content):
                if content is not None:
                    path.write_text(content, encoding="utf-8")
                settings = backend._load_settings_from_disk()
                self.assertEqual(Path(settings.steam_root), self.root)
                self.assertEqual(settings.account_id, "11")
                self.assertEqual(settings.control_mode, "steam")
                self.assertFalse(settings.hajimi_exe_path)

    def test_legacy_libraries_ignore_duplicates_relative_and_offline_paths(self):
        second = self.base / "其他库"
        second.mkdir()
        manifest = self.root / "config" / "libraryfolders.vdf"
        manifest.parent.mkdir()
        manifest.write_text(
            f'"LibraryFolders" {{ "1" "{second.as_posix()}" "2" "{second.as_posix()}" '
            f'"3" "." "4" "{self.base.as_posix()}/missing" }}', encoding="utf-8",
        )
        self.assertEqual(list(map(Path, steam_library_folders(str(self.root)))), [self.root, second])

    def test_multiple_accounts_use_active_user_then_login_record(self):
        for account in ("11", "22"):
            (self.root / "userdata" / account).mkdir(parents=True)
        self.assertEqual(detect_active_account_id(str(self.root)), "0")
        login = self.root / "config" / "loginusers.vdf"
        login.parent.mkdir()
        login.write_text(
            f'"users" {{ "{STEAMID64_BASE + 11}" {{ "MostRecent" "0" "Timestamp" "99" }} '
            f'"{STEAMID64_BASE + 22}" {{ "MostRecent" "1" "Timestamp" "10" }} }}',
            encoding="utf-8-sig",
        )
        self.assertEqual(detect_active_account_id(str(self.root)), "22")
        self.reg["ActiveUser"] = 11
        self.assertEqual(detect_active_account_id(str(self.root)), "11")
        self.reg["ActiveUser"] = 33
        self.assertEqual(detect_active_account_id(str(self.root)), "0")

    @patch("core.backend_service.convert_and_deploy_sc_xinput")
    def test_live_account_switch_blocks_deployment_and_proxy_registration(self, deploy):
        for account in ("11", "22"):
            (self.root / "userdata" / account).mkdir(parents=True)
        self.reg["ActiveUser"] = 11
        backend = BackendService.__new__(BackendService)
        backend._scanner = SteamScanner(str(self.root))
        self.assertTrue(backend._scanner.account_is_current())
        self.reg["ActiveUser"] = 22
        self.assertFalse(backend._scanner.account_is_current())
        ok, reason = backend.apply_sc_xinput_to_game("123", auto_activate=False)
        self.assertFalse(ok)
        self.assertIn("账号", reason)
        self.assertEqual(backend._ensure_proxy_pool_initialized(), [])
        deploy.assert_not_called()

    def load(self, **changes):
        backend = BackendService.__new__(BackendService)
        backend._settings_path = str(self.base / "settings.json")
        backend._settings_dirty = False
        raw = dict(steam_root=str(self.root), account_id="11", control_mode="software",
                   selected_app_id="123", selected_schemes={"123": "workshop:456"},
                   proxy_pool_app_ids=["789"], release_on_exit=False)
        raw.update(changes)
        Path(backend._settings_path).write_text(json.dumps(raw), encoding="utf-8")
        return backend._load_settings_from_disk()

    def test_changed_install_or_account_resets_only_account_state(self):
        for account in ("11", "22"):
            (self.root / "userdata" / account).mkdir(parents=True)
        self.reg["ActiveUser"] = 11
        self.assertEqual(self.load().selected_schemes, {"123": "workshop:456"})
        for active, saved_root in ((11, self.base / "旧安装"), (22, self.root), (33, self.root)):
            with self.subTest(active=active):
                self.reg["ActiveUser"] = active
                settings = self.load(steam_root=str(saved_root))
                self.assertEqual(Path(settings.steam_root), self.root)
                self.assertEqual(settings.account_id, str(active) if active != 33 else "0")
                self.assertEqual(settings.control_mode, "steam")
                self.assertFalse(settings.selected_app_id)
                self.assertFalse(settings.selected_schemes)
                self.assertFalse(settings.proxy_pool_app_ids)
                self.assertFalse(settings.release_on_exit)

    def test_invalid_accounts_cannot_write(self):
        source = self.base / "source.vdf"
        source.write_text('"controller_mappings" { "title" "测试" }', encoding="utf-8")
        for account in ("", "0", "..", "999"):
            with self.subTest(account=account):
                with self.assertRaises(PermissionError):
                    deploy_vdf_to_proxy_slot(str(self.root), account, "123", str(source))
                with self.assertRaises(PermissionError):
                    convert_and_deploy_sc_xinput(str(self.root), account, "123")
        self.assertFalse((self.root / "steamapps").exists())

    def test_missing_source_does_not_use_other_account(self):
        (self.root / "userdata" / "11").mkdir(parents=True)
        configs = self.root / "steamapps" / "common" / "Steam Controller Configs"
        other = configs / "22" / "config" / "2622380" / "controller_neptune.vdf"
        other.parent.mkdir(parents=True)
        other.write_text('"controller_mappings" { "title" "他人配置" }', encoding="utf-8")
        self.reg["ActiveUser"] = 11
        with self.assertRaises(FileNotFoundError):
            convert_and_deploy_sc_xinput(str(self.root), "11", "123")
        self.assertFalse((configs / "11").exists())
