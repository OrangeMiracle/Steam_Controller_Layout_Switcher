"""不创建窗口、不操作系统托盘，只验证布局入口和显示数据。"""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from ui.main_window import MainWindow
from ui.tray_icon import CMD_HAND_BACK, TrayIcon


GAME = "2622380"


def profile(title="自用SC"):
    return SimpleNamespace(
        app_id=GAME, game_name="黑夜君临", vdf_title="自用SC",
        is_siapi=True, scheme_count=2, selected_scheme_title=title,
    )


class HajimiLauncherUiTests(TestCase):
    def setUp(self):
        w = self.window = MainWindow.__new__(MainWindow)
        w.root = Mock()
        w.backend = Mock()
        w.dispatch_to_ui = lambda callback: callback()
        thread = patch("ui.main_window.threading.Thread")
        self.thread = thread.start()
        self.addCleanup(thread.stop)
        self.thread.side_effect = lambda **kw: SimpleNamespace(start=kw["target"])
        w.snackbar = Mock()
        w._closed = False
        w._settings = SimpleNamespace(launcher_compat_mode=True)
        w.sw_launcher_compat = Mock()
        w.sw_launcher_compat.get.return_value = True
        w.hajimi_experiment_row = Mock()
        w.hajimi_launch_btn = Mock()
        w.hajimi_press_btn = Mock()
        w.backend.preview_hajimi_layout.return_value = (True, "「蓝牙新方案」L4→Y R4→A")
        w.backend.update_settings.side_effect = lambda **kw: SimpleNamespace(**kw)
        dialog = patch("ui.main_window.messagebox.askokcancel", return_value=False)
        self.confirm = dialog.start()
        self.addCleanup(dialog.stop)
        error = patch("ui.main_window.messagebox.showerror")
        self.error = error.start()
        self.addCleanup(error.stop)

    def test_only_confirmed_click_launches(self):
        w = self.window
        w.sw_launcher_compat.get.return_value = False
        w._on_toggle_launcher_compat(False)
        w.hajimi_experiment_row.grid_remove.assert_called_once()
        w._on_launch_hajimi_experiment()
        w.sw_launcher_compat.get.return_value = True
        w._on_toggle_launcher_compat(True)
        w.hajimi_experiment_row.grid.assert_called_once()
        self.confirm.assert_not_called()
        w.backend.preview_hajimi_layout.assert_not_called()
        w._on_launch_hajimi_experiment()
        self.assertEqual(self.confirm.call_args.kwargs["default"], "cancel")
        warning = self.confirm.call_args.args[1]
        self.assertIn("「蓝牙新方案」L4→Y R4→A", warning)
        self.assertNotIn("自用SC", warning)
        w.backend.launch_hajimi_lan_experiment.assert_not_called()
        self.confirm.return_value = True
        w.backend.preview_hajimi_layout.return_value = (True, "有线新方案")
        w.backend.launch_hajimi_lan_experiment.return_value = (True, "ok")
        w._on_launch_hajimi_experiment()
        self.assertIn("有线新方案", self.confirm.call_args.args[1])
        w.backend.launch_hajimi_lan_experiment.assert_called_once_with()

    def test_pulse_requires_confirmation_and_locks_both_buttons(self):
        w = self.window
        w._on_launch_hajimi_experiment(start_press=True)
        w.backend.preview_hajimi_layout.assert_called_once_with(start_press=True)
        self.assertEqual(self.confirm.call_args.kwargs["default"], "cancel")
        title, warning = self.confirm.call_args.args
        self.assertEqual(title, "启动基米包")
        self.assertIn("LAN", warning)
        self.assertIn("「蓝牙新方案」L4→Y R4→A", warning)
        self.assertNotIn("实验", warning)
        w.backend.launch_hajimi_lan_experiment.assert_not_called()
        pending = []
        self.thread.side_effect = lambda **kw: SimpleNamespace(start=lambda: pending.append(kw["target"]))
        self.confirm.return_value = True
        w.backend.launch_hajimi_lan_experiment.return_value = True, "ok"
        w._on_launch_hajimi_experiment(start_press=True)
        w._on_launch_hajimi_experiment()
        self.assertEqual(len(pending), 1)
        for button in (w.hajimi_launch_btn, w.hajimi_press_btn):
            button.configure_button.assert_any_call(disabled=True)
        pending.pop()()
        w.backend.launch_hajimi_lan_experiment.assert_called_once_with(start_press=True)
        w.backend.update_settings.assert_not_called()
        for button in (w.hajimi_launch_btn, w.hajimi_press_btn):
            button.configure_button.assert_called_with(disabled=False)

    def test_preview_failure_or_reentry_never_double_launches(self):
        w = self.window
        w.backend.preview_hajimi_layout.return_value = (False, "布局不可用")
        w._on_launch_hajimi_experiment()
        self.confirm.assert_not_called()
        self.assertIn("布局不可用", self.error.call_args.args)
        w.backend.launch_hajimi_lan_experiment.assert_not_called()
        w.hajimi_launch_btn.configure_button.assert_called_with(disabled=False)
        w.backend.preview_hajimi_layout.return_value = (True, "可以启动")
        self.confirm.side_effect = lambda *a, **kw: w._on_launch_hajimi_experiment() or True
        w.backend.launch_hajimi_lan_experiment.return_value = (False, "进程已存在")
        w._on_launch_hajimi_experiment()
        self.confirm.assert_called_once()
        w.backend.launch_hajimi_lan_experiment.assert_called_once_with()
        self.assertIn("进程已存在", self.error.call_args.args)
        self.assertFalse(w._hajimi_launch_busy)

    def test_dialog_failure_or_state_change_cancels_launch(self):
        w = self.window
        self.confirm.side_effect = RuntimeError("dialog unavailable")
        w._on_launch_hajimi_experiment()
        for obj, field, value in ((w._settings, "launcher_compat_mode", False),
                                  (w, "_closed", True)):
            with self.subTest(field=field):
                w._settings.launcher_compat_mode = True
                self.confirm.side_effect = lambda *a, **kw: setattr(obj, field, value) or True
                w._on_launch_hajimi_experiment()
        self.assertEqual(self.confirm.call_count, 3)
        w.backend.launch_hajimi_lan_experiment.assert_not_called()

    def test_pending_worker_prevents_second_launch_until_status_updated(self):
        w = self.window
        pending = []
        self.thread.side_effect = lambda **kw: SimpleNamespace(start=lambda: pending.append(kw["target"]))
        w.hajimi_status_label = Mock()
        self.confirm.return_value = True
        w.backend.launch_hajimi_lan_experiment.return_value = True, "已请求启动"
        w.backend.get_status.return_value = SimpleNamespace(hajimi_status="本次使用静态 SDL")
        w._on_launch_hajimi_experiment()
        self.assertTrue(w._hajimi_launch_busy)
        w._on_launch_hajimi_experiment()
        self.assertEqual(len(pending), 1)
        self.confirm.assert_called_once()
        pending.pop()()
        self.assertFalse(w._hajimi_launch_busy)
        w.hajimi_status_label.configure.assert_called_with(text="本次使用静态 SDL")
        w.backend.launch_hajimi_lan_experiment.assert_called_once_with()

    def test_worker_completion_after_window_close_does_not_touch_tk(self):
        w = self.window
        results = []
        w.dispatch_to_ui = results.append
        w.backend.launch_hajimi_lan_experiment.return_value = False, "应用已退出"
        self.confirm.return_value = True
        w._on_launch_hajimi_experiment()
        self.assertEqual(len(results), 1)
        w._closed = True
        w.hajimi_launch_btn.reset_mock()
        results.pop()()
        w.hajimi_launch_btn.configure_button.assert_not_called()
        w.snackbar.show.assert_not_called()
        self.error.assert_not_called()


class ResumeUiTests(TestCase):
    def setUp(self):
        w = self.window = Mock()
        w._status = SimpleNamespace(control_mode="steam", target_app_id="", input_resume_pending=True)
        w._resolve_resume_app_id.return_value = GAME
        w.backend.hand_back_to_steam.return_value = True, "取消自动恢复"
        w.dispatch_to_ui.side_effect = lambda callback: callback()
        w._do_hand_back = MainWindow._do_hand_back.__get__(w)

    def test_primary_action_changes_only_while_paused(self):
        w = self.window
        MainWindow._on_hero_primary_action(w)
        w.backend.hand_back_to_steam.assert_called_once_with()
        w._do_activate_profile.assert_not_called()
        w._status.input_resume_pending = False
        MainWindow._on_hero_primary_action(w)
        w._do_activate_profile.assert_called_once_with(GAME)
        w.backend.hand_back_to_steam.assert_called_once_with()

    @patch("ui.tray_icon.win32gui")
    def test_checked_tray_handback_still_cancels(self, gui):
        w = self.window
        gui.GetCursorPos.return_value = (0, 0)
        gui.TrackPopupMenu.return_value = CMD_HAND_BACK
        tray = TrayIcon(Mock(), MainWindow.hand_back_from_tray.__get__(w), Mock(), Mock())
        tray._hwnd = 1
        tray.update_status(w._status, [])
        tray._show_context_menu()
        self.assertTrue(any(c.args[2] == CMD_HAND_BACK for c in gui.AppendMenu.call_args_list))
        w.backend.hand_back_to_steam.assert_called_once_with()


class CurrentLayoutUiTests(TestCase):
    @patch("ui.tray_icon.win32gui")
    def test_siapi_profile_callable_from_live_and_cached_menu(self, gui):
        gui.GetCursorPos.return_value = (0, 0)
        for live in (True, False):
            with self.subTest(live=live):
                gui.reset_mock()
                activate = Mock()
                profiles = [profile(), SimpleNamespace(app_id="12345", is_siapi=False)]
                tray = TrayIcon(Mock(), Mock(), activate, Mock(), (lambda: profiles) if live else None)
                tray.update_status(None, [] if live else profiles)
                tray._hwnd = 1

                def select_current(*args):
                    return next(
                        (item.args[2] for item in gui.AppendMenu.call_args_list
                         if GAME in item.args[3] and "自用SC" in item.args[3]), 0
                    )

                gui.TrackPopupMenu.side_effect = select_current
                tray._show_context_menu()
                activate.assert_called_once_with(GAME)

    def test_game_click_refreshes_previous_saved_title(self):
        window = Mock()
        window._closed = False
        window._tray = None
        window._profiles = [profile("旧副本")]
        window.scheme_drawer.is_open = True
        window.scheme_drawer.current_app_id = GAME
        window._game_card_map = {}
        window._resolve_context_scheme_info.return_value = (GAME, "黑夜君临", 2)
        window.backend.get_status.return_value = SimpleNamespace(
            control_mode="software", target_app_id=GAME, active_scheme_title="自用SC",
            active_scheme_id="local:2622380:controller_neptune.vdf",
        )
        window.backend.get_profiles.return_value = [profile()]
        window.backend.activate_profile.return_value = (True, "")
        for method in (MainWindow.refresh_profiles, MainWindow._refresh_after_activation,
                       MainWindow._pull_and_refresh_status,
                       MainWindow._apply_status_update):
            setattr(window, method.__name__, method.__get__(window))
        rendered = []
        window._render_profile_cards.side_effect = lambda **kw: rendered.append(
            window._profiles[0].selected_scheme_title
        )
        MainWindow._do_activate_profile(window, GAME)
        window.backend.activate_profile.assert_called_once_with(GAME)
        self.assertTrue(rendered)
        self.assertEqual(rendered[-1], "自用SC")
        window.scheme_drawer._handle_manual_refresh.assert_called_once_with()
