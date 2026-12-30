import json
import queue
import tempfile
import tkinter as tk
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch
from main import example
from assistant.gui import App, Worker, compute_worker_wait
from assistant.core import Queue, RemoteOrder, at, expand, fmt
from assistant.session import NeedsLogin, Session, HOME, MOBILE_LOGIN
from assistant.tray import TrayIcon, build_ico_bytes, ensure_icon_file


class BookingTemplate(unittest.TestCase):
    def setUp(self):
        storage=tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.path=Path(storage.name)
        directory=patch("assistant.gui.PRIVATE",self.path)
        directory.start()
        self.addCleanup(directory.stop)
        self.spec=dict(example(),weekdays=[4,5,6])
        for old_key in ("first","last","max_fee","ahead","open"):
            self.spec.pop(old_key,None)
        root=tk.Tcl()
        self.app=App.__new__(App)
        self.app.fields={k:tk.StringVar(root,value=v) for k,v in self.spec.items() if k!="weekdays"}
        self.app.days=[tk.BooleanVar(root,value=i in self.spec["weekdays"]) for i in range(7)]
        self.app.addbutton=Mock()
        self.app.edit=0
        self.app.calendar_day=None
        self.app.period=tk.StringVar(root)
        self.app.day_buttons=[Mock() for _ in range(7)]
        self.app.worker=Mock()
        self.app.worker.clock.return_value=at(date(2026,12,28),"08:00")
        self.app.send=Mock()

    def added_spec(self):
        self.app.add()
        op,(spec,edit)=self.app.send.call_args.args
        self.assertEqual((op,edit),("add",self.app.edit))
        return spec

    def test_week_across_year_and_old_template(self):
        legacy=dict(self.spec,first="2020-01-01",last="2020-01-03",times="09:30-21:30")
        (self.path/"booking_template.json").write_text(json.dumps(legacy),encoding="utf-8")
        self.app.load_form(startup=True)
        spec=self.added_spec()
        self.assertEqual((spec["first"],spec["last"]),("2026-12-28","2027-01-03"))
        self.assertEqual([fmt(t.begin,"%Y-%m-%d") for t in expand(spec)],
                         ["2027-01-01","2027-01-02","2027-01-03"])
        self.assertNotIn("first",self.app.form_values())
        self.assertNotIn("last",self.app.form_values())

    def test_sunday_then_monday(self):
        self.app.worker.clock.return_value=at(date(2027,1,3),"08:00")
        self.assertEqual(self.added_spec()["weekdays"],[6])
        self.assertEqual(self.app.day_buttons[5].configure.call_args.kwargs["state"],"disabled")
        # Past dates (Fri/Sat) must be automatically unchecked
        self.assertFalse(self.app.days[4].get())
        self.assertFalse(self.app.days[5].get())
        self.assertTrue(self.app.days[6].get())
        self.app.worker.clock.return_value=at(date(2027,1,4),"00:00")
        spec=self.added_spec()
        self.assertEqual((spec["first"],spec["last"]),("2027-01-04","2027-01-10"))
        self.assertEqual(spec["weekdays"],[6])

    def test_load_template_clears_past_weekdays(self):
        # Saved on Tuesday (weekday=1), loaded on Wednesday (2026-12-30, weekday=2)
        self.app.worker.clock.return_value=at(date(2026,12,30),"09:25")
        saved=dict(self.spec,weekdays=[1,3])
        (self.path/"booking_template.json").write_text(json.dumps(saved),encoding="utf-8")
        self.app.load_form(startup=True)
        self.assertFalse(self.app.days[1].get())
        self.assertTrue(self.app.days[3].get())
        self.assertEqual(self.app.form_values()["weekdays"],[3])

    def test_single_edit_keeps_date(self):
        task=expand(dict(self.spec,first="2027-01-10",last="2027-01-10"))[0]
        task.id=3
        self.app.tasks={3:task}
        self.app.table=Mock()
        self.app.table.selection.return_value=("3",)
        self.app.control("edit")
        spec=self.added_spec()
        self.assertEqual((spec["first"],spec["last"],spec["weekdays"]),("2027-01-10","2027-01-10",[6]))
        self.assertEqual([t.begin for t in expand(spec)],[task.begin])
        self.app.reset()
        self.assertEqual(self.added_spec()["weekdays"],[4,5,6])
        self.assertIn("2026-12-28",self.app.period.get())

    @patch("assistant.gui.messagebox")
    def test_save_and_reload(self,dialogs):
        self.app.save_form()
        self.app.fields["fund"].set("临时经费")
        self.app.days[0].set(True)
        self.app.load_form(startup=True)
        self.assertEqual(self.app.form_values(),self.spec)
        self.assertEqual(self.app.edit,0)
        self.app.fields["instrument"].set("新仪器")
        self.app.save_form()
        self.app.fields["instrument"].set("")
        self.app.load_form()
        self.assertEqual(self.app.form_values(),dict(self.spec,instrument="新仪器"))
        self.assertEqual([p.name for p in self.path.iterdir()],["booking_template.json"])
        dialogs.showwarning.assert_not_called()

    @patch("assistant.gui.messagebox")
    def test_missing_or_incomplete_template(self,dialogs):
        self.app.edit=3
        self.app.load_form(startup=True)
        self.assertFalse(dialogs.mock_calls)
        (self.path/"booking_template.json").write_text('{"weekdays":[1]}',encoding="utf-8")
        self.app.load_form()
        dialogs.showwarning.assert_called_once()
        self.assertEqual(self.app.form_values(),self.spec)
        self.assertEqual(self.app.edit,3)

    @patch("assistant.gui.messagebox")
    def test_save_template_blocked_while_editing(self, dialogs):
        self.app.edit = 3
        self.app.save_form()
        dialogs.showinfo.assert_called_once()
        self.assertFalse((self.path / "booking_template.json").exists())


class DesktopWorker(unittest.TestCase):
    def test_demo_queue_recovery(self):
        with tempfile.TemporaryDirectory() as storage, patch("assistant.gui.PRIVATE",Path(storage)):
            worker=Worker(False)
            worker.start()
            worker.jobs.put(("add",(example(),0)))
            worker.jobs.put(("run",None))
            for _ in range(65):
                worker.jobs.put(("advance",None))
            worker.jobs.put(("quit",None))
            worker.join(8)
            self.assertFalse(worker.is_alive())
            while not worker.ui.empty():
                kind,payload=worker.ui.get()
                self.assertNotEqual(kind,"warn",str(payload))
            q=Queue(Path(storage)/"demo.db")
            try:
                self.assertEqual([t.state for t in q.all()],["done"]*6)
                self.assertEqual(len({t.oid for t in q.all()}),6)
            finally:
                q.close()
            self.assertFalse((Path(storage)/"school.db").exists())

    def test_school_sync_progress_and_browser_auto_close(self):
        with tempfile.TemporaryDirectory() as storage, patch("assistant.gui.PRIVATE", Path(storage)):
            fake_session = Mock()
            fake_session.is_open = True
            def do_close():
                fake_session.is_open = False
            fake_session.close.side_effect = do_close
            def do_login():
                fake_session.is_open = True
            fake_session.login.side_effect = do_login

            future_begin = at(date(2030, 1, 2), "09:00")
            future_finish = at(date(2030, 1, 2), "12:00")
            fake_platform = Mock()
            def fake_fetch(targets):
                fake_session.is_open = True
                return [RemoteOrder("S001", "逻辑分析仪", future_begin, future_finish, "ready")]
            fake_platform.fetch_records.side_effect = fake_fetch

            with patch("assistant.gui.Session", return_value=fake_session), \
                 patch("assistant.gui.Platform", return_value=fake_platform):
                worker = Worker(True)
                worker.start()
                worker.jobs.put(("sync", ("逻辑分析仪", {"location": "A524"})))
                worker.jobs.put(("login", None))
                worker.jobs.put(("quit", None))
                worker.join(8)
                self.assertFalse(worker.is_alive())

            events = []
            while not worker.ui.empty():
                events.append(worker.ui.get())
            self.assertFalse(any(k == "warn" for k, _ in events), str(events))
            self.assertTrue(any(k == "progress" for k, _ in events))
            sync_views = [v for k, v in events if k == "view" and "已同步" in v[2]]
            self.assertTrue(sync_views, str(events))
            self.assertNotIn("正在关闭浏览器", sync_views[-1][2])
            # Browser closed after sync (and again on worker shutdown after login)
            self.assertGreaterEqual(fake_session.close.call_count, 2)
            q = Queue(Path(storage) / "school.db")
            try:
                tasks = q.all()
                self.assertEqual(len(tasks), 1)
                self.assertEqual((tasks[0].oid, tasks[0].state), ("S001", "ready"))
            finally:
                q.close()

    def test_tray_icon_and_gui_minimize_restore(self):
        with tempfile.TemporaryDirectory() as storage:
            ico = build_ico_bytes()
            self.assertEqual(ico[:4], b"\x00\x00\x01\x00")
            ico_path = ensure_icon_file(storage)
            self.assertTrue(Path(ico_path).exists())
            tray = TrayIcon(lambda: None, lambda: None, storage, title="测试托盘")
            if tray.supported:
                try:
                    self.assertTrue(tray.show(tip="测试提示"))
                    self.assertTrue(tray.visible)
                    tray.update_tip("更新后的提示")
                finally:
                    tray.hide()
                self.assertFalse(tray.visible)

        app = App.__new__(App)
        app.tasks = {}
        app.is_running = True
        app.in_tray = False
        app.root = Mock()
        app.tray = Mock(supported=True)
        app.tray.show.return_value = True
        app.minimize_to_tray(silent=True)
        self.assertTrue(app.in_tray)
        app.root.withdraw.assert_called_once()
        app.restore_from_tray()
        self.assertFalse(app.in_tray)
        app.tray.hide.assert_called_once()
        app.root.deiconify.assert_called_once()
        app.root.lift.assert_called_once()
        app.ask_close_action = Mock(return_value="tray")
        app.close()
        self.assertTrue(app.in_tray)
        app.in_tray = False
        app.ask_close_action = Mock(return_value="cancel")
        app.quit_app = Mock()
        app.close()
        self.assertFalse(app.in_tray)
        app.quit_app.assert_not_called()
        app.ask_close_action = Mock(return_value="exit")
        app.close()
        app.quit_app.assert_called_once_with(confirm=False)

    def test_tray_exit_cancel_keeps_tick_alive(self):
        app = App.__new__(App)
        app.clock = Mock()
        app.worker = Mock()
        app.worker.clock.return_value = at(date(2026, 12, 28), "09:00")
        app.worker.ui = queue.Queue()
        app.update_calendar = Mock()
        app.restore_from_tray = Mock()
        app.root = Mock()
        app.tray_events = queue.Queue()
        app.tray_events.put("exit")
        app.quit_app = Mock(return_value=False)
        app.tick()
        app.restore_from_tray.assert_called_once()
        app.root.after.assert_called_once_with(150, app.tick)

        app.root.after.reset_mock()
        app.tray_events.put("exit")
        app.quit_app = Mock(return_value=True)
        app.tick()
        app.root.after.assert_not_called()

        # When minimized to tray, tick throttles to 500ms and skips invisible clock/calendar updates
        app.in_tray = True
        app.clock.reset_mock()
        app.update_calendar.reset_mock()
        app.root.after.reset_mock()
        app.tick()
        app.clock.set.assert_not_called()
        app.update_calendar.assert_not_called()
        app.root.after.assert_called_once_with(500, app.tick)

    def test_worker_error_refreshes_view_and_closes_browser(self):
        with tempfile.TemporaryDirectory() as storage, patch("assistant.gui.PRIVATE", Path(storage)):
            fake_session = Mock()
            fake_session.is_open = True
            fake_session.close.side_effect = lambda: setattr(fake_session, "is_open", False)
            fake_platform = Mock()
            fake_platform.fetch_records.side_effect = NeedsLogin("会话已过期，请重新扫码")
            with patch("assistant.gui.Session", return_value=fake_session), \
                 patch("assistant.gui.Platform", return_value=fake_platform):
                worker = Worker(True)
                worker.start()
                worker.jobs.put(("sync", ("逻辑分析仪", {})))
                worker.jobs.put(("quit", None))
                worker.join(8)
                self.assertFalse(worker.is_alive())
            events = []
            while not worker.ui.empty():
                events.append(worker.ui.get())
            views = [v for k, v in events if k == "view"]
            warns = [v for k, v in events if k == "warn"]
            self.assertTrue(any("会话已过期" in v[2] for v in views), str(events))
            self.assertTrue(any("会话已过期" in w for w in warns), str(events))
            self.assertGreaterEqual(fake_session.close.call_count, 1)

    def test_session_headless_vs_visible_login(self):
        calls = []
        fake_page = Mock()
        fake_page.url = HOME
        fake_page.is_closed.return_value = False
        fake_page.locator.return_value.count.return_value = 0
        fake_page.get_by_text.return_value.filter.return_value.count.return_value = 0
        fake_ctx = Mock()
        fake_ctx.pages = [fake_page]
        fake_ctx.new_page.return_value = fake_page
        fake_pw = Mock()

        def fake_launch(user_dir, **kwargs):
            calls.append(kwargs)
            return fake_ctx

        fake_pw.chromium.launch_persistent_context.side_effect = fake_launch
        with tempfile.TemporaryDirectory() as storage, \
             patch("playwright.sync_api.sync_playwright") as mock_sync:
            mock_sync.return_value.start.return_value = fake_pw
            s = Session(storage)
            # Automated goto defaults to headless=True with explicit desktop viewport and low-memory flags
            s.goto(HOME)
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0]["headless"])
            self.assertEqual(calls[0]["viewport"], {"width": 1280, "height": 900})
            self.assertNotIn("no_viewport", calls[0])
            self.assertIn("--disable-gpu", calls[0]["args"])
            self.assertIn("--renderer-process-limit=2", calls[0]["args"])
            # Login switches to visible headless=False with no_viewport=True
            s.login()
            self.assertEqual(len(calls), 2)
            self.assertFalse(calls[1]["headless"])
            self.assertTrue(calls[1]["no_viewport"])
            self.assertNotIn("--disable-gpu", calls[1]["args"])
            # Mobile login reuses visible headless=False context
            s.mobile_login()
            self.assertEqual(len(calls), 2)
            # Re-opening headless closes visible context and relaunches headless=True
            s.open(headless=True)
            self.assertEqual(len(calls), 3)
            self.assertTrue(calls[2]["headless"])
            s.close()

    def test_compute_worker_wait_adaptive_schedule(self):
        t = expand(example())[0]
        t.state = "ready"
        t.paused = False
        now = 1_700_000_000
        # Before first snapshot -> immediate wake
        self.assertEqual(compute_worker_wait(False, (), now, initialized=False), 0.05)
        # Stopped or no active pending tasks -> block indefinitely (0 wakeups)
        self.assertIsNone(compute_worker_wait(False, [t], now, initialized=True))
        t_done = expand(example())[0]
        t_done.state = "done"
        self.assertIsNone(compute_worker_wait(True, [t_done], now, initialized=True))
        # Far from due (> 6 min) -> 5-minute (300s) sleep
        t.due = now + 3600
        self.assertEqual(compute_worker_wait(True, [t], now), 300.0)
        # Approaching (1..6 min) -> <= 30s sleep without overshooting 60s window
        t.due = now + 180
        self.assertEqual(compute_worker_wait(True, [t], now), 30.0)
        t.due = now + 70
        self.assertEqual(compute_worker_wait(True, [t], now), 10.0)
        # Near due (5..60s) -> <= 5s sleep
        t.due = now + 30
        self.assertEqual(compute_worker_wait(True, [t], now), 5.0)
        # Imminent (<= 5s) -> exact delta
        t.due = now + 3
        self.assertEqual(compute_worker_wait(True, [t], now), 3)
        # Already due -> immediate
        t.due = now - 1
        self.assertEqual(compute_worker_wait(True, [t], now), 0.05)
