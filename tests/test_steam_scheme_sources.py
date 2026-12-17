"""使用独立的 Steam 目录树验证当前方案与工坊列表。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from core.models import AppSettings
from core.steam_scanner import SteamScanner, detect_active_account_id
from core.vdf_converter import deploy_vdf_to_proxy_slot


GAME = "2622380"


class AccountDetectionTests(TestCase):
    @patch("core.steam_scanner.winreg.OpenKey", side_effect=FileNotFoundError)
    def test_neutral_fallback_yields_to_local_account(self, open_key):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "steam.exe").touch()
            self.assertEqual(AppSettings().account_id, "0")
            self.assertEqual(detect_active_account_id(folder), "0")
            self.assertEqual(SteamScanner(folder).account_id, "0")
            (root / "userdata" / "123").mkdir(parents=True)
            self.assertEqual(detect_active_account_id(folder), "123")
            self.assertEqual(SteamScanner(folder, "0").account_id, "123")


class SchemeSourceTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / "steamapps" / "common" / "Steam Controller Configs" / "1" / "config"
        self.game = self.config / GAME
        self.game.mkdir(parents=True)
        self.workshop = self.root / "steamapps" / "workshop"
        self.items = self.workshop / "content" / "241100"
        self.current = self.game / "controller_neptune.vdf"
        self.local = self.game / "另存.vdf"
        self.template = self.root / "controller_base" / "templates" / "global.vdf"
        self.layout(self.current, "当前")
        self.layout(self.local, "本地另存")
        self.layout(self.template, "模板")
        self.layout(self.items / "111" / "layout.bin", "此游戏工坊")
        self.layout(self.items / "222" / "layout.bin", "另一游戏", "123")
        self.layout(self.items / "333" / "layout.bin", "同名动作集", "")
        self.layout(self.items / "444" / "layout.bin", "未订阅缓存")
        subscriptions = self.root / "userdata" / "1" / "ugc" / "241100_subscriptions.vdf"
        subscriptions.parent.mkdir(parents=True)
        subscriptions.write_text(
            '"subscribedfiles" { "appid" "241100" '
            '"0" { "publishedfileid" "111" "disabled_locally" "0" } '
            '"1" { "publishedfileid" "222" "disabled_locally" "0" } '
            '"2" { "publishedfileid" "333" "disabled_locally" "0" } }',
            encoding="utf-8",
        )
        self.scanner = SteamScanner(str(self.root), "1")
        self.assertEqual(Path(self.scanner.config_root_dir), self.config)

    def layout(self, path, title, game=GAME):
        path.parent.mkdir(parents=True, exist_ok=True)
        url = f'"url" "usercloud://{game}/layout"' if game else ""
        path.write_text(
            f'"controller_mappings"\n{{\n"title" "{title}"\n"controller_type" "controller_triton"\n'
            f'{url}\n"actions" {{ "fnr_controls" {{ }} }}\n'
            '"group" { "id" "42" "mode" "four_buttons" "inputs" { "button_a" { '
            '"activators" { "Full_Press" { "bindings" { "binding" "xinput_button A, , " } } } } } } '
            '"preset" { "group_source_bindings" { "42" "button_diamond active" } } }',
            encoding="utf-8",
        )

    def select(self, selection):
        (self.config / "configset_controller_neptune.vdf").write_text(
            '"controller_config" { "2622380" { ' + selection + ' } }', encoding="utf-8"
        )

    def test_only_current_and_this_games_workshop_survive_stale_selection(self):
        for old in ("template:global.vdf", "local:2622380:另存.vdf"):
            schemes = self.scanner.get_game_schemes(GAME, selected_scheme_id=old)
            self.assertEqual([(s.source_type, s.title) for s in schemes],
                             [("active", "当前"), ("workshop", "此游戏工坊")])
            self.assertEqual([s.title for s in schemes if s.is_selected], ["当前"])
        self.assertTrue(self.local.is_file())
        self.assertTrue(self.template.is_file())

    def test_explicit_steam_selection_is_current_across_menu_and_game_library(self):
        self.select('"template" "CLOUD_2622380/另存"')
        schemes = self.scanner.get_game_schemes(GAME, force_refresh=True)
        self.assertEqual(schemes[0].source_type, "active")
        self.assertEqual(Path(schemes[0].vdf_path), self.local)
        self.assertEqual([s.title for s in schemes], ["本地另存", "此游戏工坊"])
        profile = next(p for p in self.scanner.get_profiles(force_refresh=True) if p.app_id == GAME)
        self.assertEqual(profile.scheme_count, len(schemes))
        self.assertEqual(profile.selected_scheme_title, "本地另存")
        game = next(g for g in self.scanner.get_library_games(force_refresh=True) if g.app_id == GAME)
        self.assertEqual(Path(game.active_vdf_path), self.local)
        self.select('"autosave" "1"')
        self.assertEqual(self.scanner.get_game_schemes(GAME, force_refresh=True)[0].title, "当前")

    def test_workshop_active_appears_once(self):
        self.select('"workshop" "111"')
        schemes = self.scanner.get_game_schemes(GAME, force_refresh=True)
        self.assertEqual([(s.source_type, s.title) for s in schemes], [("active", "此游戏工坊")])

    @patch("core.steam_scanner.winreg.OpenKey")
    @patch("core.steam_scanner.winreg.QueryValueEx", return_value=(1, 4))
    def test_secondary_library_scans_and_writes_only_current_account(self, query, open_key):
        library = self.root / "另一个 游戏库"
        apps = library / "steamapps"
        apps.mkdir(parents=True)
        (apps / "appmanifest_241100.acf").write_text('"AppState" { "appid" "241100" }', encoding="utf-8")
        (self.root / "steamapps" / "libraryfolders.vdf").write_text(
            f'"libraryfolders" {{ "1" {{ "path" "{library.as_posix()}" }} }}',
            encoding="utf-8",
        )
        configs = apps / "common" / "Steam Controller Configs"
        config = configs / "1" / "config"
        config.parent.mkdir(parents=True)
        self.config.rename(config)
        self.workshop.rename(apps / "workshop")
        self.layout(self.current, "移库前残留")
        other = self.config.parents[1] / "2" / "config"
        self.layout(other / GAME / self.current.name, "其他账号")
        scanner = SteamScanner(str(self.root))
        self.assertEqual(Path(scanner.config_root_dir), config)
        schemes = scanner.get_game_schemes(GAME, force_refresh=True)
        self.assertEqual([s.title for s in schemes], ["当前", "此游戏工坊"])
        target = deploy_vdf_to_proxy_slot(str(self.root), "1", "789", schemes[0].vdf_path)
        self.assertEqual(Path(target), config / "789" / self.current.name)
        self.assertTrue(Path(target).is_file())
        self.assertFalse((self.config / "789").exists())
        self.assertFalse((other / "789").exists())

    def test_uninstalled_workshop_cache_is_not_offered(self):
        (self.workshop / "appworkshop_241100.acf").write_text(
            '"AppWorkshop" { "WorkshopItemsInstalled" { "222" { "size" "12" } } }',
            encoding="utf-8",
        )
        schemes = self.scanner.get_game_schemes(GAME, force_refresh=True)
        self.assertEqual([s.title for s in schemes], ["当前"])

    def test_cloud_scheme_belongs_to_logged_in_account_and_selected_game(self):
        for account, game, title in (("1", GAME, "云端布局"), ("1", "456", "其他游戏"),
                                     ("2", GAME, "其他账号")):
            remote = self.root / "userdata" / account / "241100" / "remote"
            self.layout(remote / f"{game}_controller_config.vdf", title, game)
        schemes = self.scanner.get_game_schemes(GAME, force_refresh=True)
        self.assertCountEqual([s.title for s in schemes], ["当前", "此游戏工坊", "云端布局"])

    def test_missing_current_does_not_promote_stale_local_file(self):
        self.current.unlink()
        schemes = self.scanner.get_game_schemes(GAME, force_refresh=True)
        self.assertEqual([s.title for s in schemes], ["此游戏工坊"])
        self.assertFalse(any(s.is_selected for s in schemes))
