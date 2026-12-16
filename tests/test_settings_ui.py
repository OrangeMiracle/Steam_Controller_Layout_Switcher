"""在透明、无任务栏入口的 Tk 容器中验证真实分段控件，所有后端调用均为模拟。"""

import tkinter as tk
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from core.models import AppSettings
from ui.main_window import MainWindow
from ui.m3_theme import M3Theme


class SettingsControlTests(TestCase):
    def setUp(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk 不可用: {exc}")
        root.withdraw()
        self.addCleanup(root.destroy)
        root.overrideredirect(True)
        root.attributes("-alpha", 0.0)
        root.geometry("512x349+0+0")
        self.errors = []
        root.report_callback_exception = lambda *args: self.errors.append(args)
        w = self.window = MainWindow.__new__(MainWindow)
        w.root = root
        w.theme = M3Theme(root)
        w.page_host = tk.Frame(root)
        w.page_host.pack(fill="both", expand=True)
        w.pages = {}
        w._closed = False
        w._settings = AppSettings()
        w._status = SimpleNamespace(input_resume_pending=True, control_mode="steam")
        w.backend = Mock()
        w.backend.update_settings.side_effect = lambda **kw: replace(w._settings, **kw)
        w.snackbar = Mock()
        w._do_hand_back = Mock()
        w._build_settings_page()
        w.pages["settings"].pack(fill="both", expand=True)
        root.deiconify()
        root.update()

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_both_launchers_fit_and_follow_compat_switch(self):
        w = self.window
        row = w.hajimi_experiment_row
        buttons = (w.hajimi_launch_btn, w.hajimi_press_btn)
        self.assertEqual([btn._text for btn in buttons], ["启动基米包", "开始按压实验启动"])
        for width in (512, 580):
            w.root.geometry(f"{w.theme.dp(width)}x{w.theme.dp(349)}+0+0")
            w.root.update()
            for btn in buttons:
                self.assertLessEqual(btn.winfo_x() + btn.winfo_width(), btn.master.winfo_width())
                self.assertLessEqual(btn.winfo_y() + btn.winfo_height(), btn.master.winfo_height())
            for label in (c for c in row.body.winfo_children()
                          if isinstance(c, tk.Label) and c.winfo_ismapped()):
                self.assertLessEqual(label.winfo_reqwidth(), label.winfo_width())
                self.assertLessEqual(label.winfo_reqheight(), label.winfo_height())
        for enabled in (False, True):
            w.sw_launcher_compat.set(enabled)
            w._settings.launcher_compat_mode = enabled
            w._sync_hajimi_experiment_visibility()
            w.root.update()
            for btn in buttons:
                self.assertEqual(bool(btn.winfo_ismapped()), enabled)
        w.backend.preview_hajimi_layout.assert_not_called()
        w.backend.launch_hajimi_lan_experiment.assert_not_called()

    def test_cancel_requires_valid_click_on_already_selected_steam_segment(self):
        w = self.window
        seg = w.settings_mode_seg
        self.assertEqual(seg.get_selected(), "steam")
        left, right = seg.winfo_width() // 4, seg.winfo_width() * 3 // 4
        mid = seg.winfo_height() // 2

        def gesture(start, end):
            w._do_hand_back.reset_mock()
            for name, (x, y) in (("<ButtonPress-1>", start), ("<ButtonRelease-1>", end)):
                seg.event_generate(name, x=x, y=y)
            w.root.update()

        for start, end in (
            ((right, mid), (left, mid)),
            ((left, mid), (right, mid)),
            ((left, mid), (-1, mid)),
            ((left, mid), (left, seg.winfo_height() + 3)),
        ):
            with self.subTest(start=start, end=end):
                gesture(start, end)
                w._do_hand_back.assert_not_called()
        w._status.input_resume_pending = False
        gesture((left, mid), (left, mid))
        w._do_hand_back.assert_not_called()
        w._status.input_resume_pending = True
        gesture((left, mid), (left, mid))
        w._do_hand_back.assert_called_once_with()

    def test_runtime_controls_removed(self):
        notice = "".join(c.cget("text") for c in self.window.hajimi_experiment_row.body.winfo_children()
                         if isinstance(c, tk.Label) and c.winfo_ismapped())
        for term in ("有线", "接收器", "蓝牙", "静态", "自动弹起", "宏"):
            self.assertIn(term, notice)
        for control in ("sw_hajimi_runtime", "hajimi_pulse_row", "hajimi_pulse_label",
                        "hajimi_pulse_plus", "hajimi_pulse_minus"):
            self.assertFalse(hasattr(self.window, control), control)
        self.window.backend.update_settings.assert_not_called()

    def test_static_notice_fits_at_minimum_width(self):
        w = self.window
        w._sync_hajimi_status(SimpleNamespace(hajimi_status="使用静态 SDL，不模拟自动弹起或宏。"))
        w.root.update()
        self.assertTrue(w.hajimi_status_label.winfo_ismapped())

        def check_children(parent):
            for child in parent.winfo_children():
                if child.winfo_ismapped():
                    self.assertLessEqual(child.winfo_x() + child.winfo_width(), parent.winfo_width())
                    self.assertLessEqual(child.winfo_y() + child.winfo_height(), parent.winfo_height())
                    if isinstance(child, tk.Label):
                        self.assertLessEqual(child.winfo_reqheight(), child.winfo_height())
                    check_children(child)
        check_children(w.hajimi_experiment_row.body)
