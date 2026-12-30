import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock
from main import example
from assistant.core import Queue, Engine, Simulated, RemoteOrder, expand, fmt, LABELS
from assistant.platform import (load_config, parse_number, status_of, matches, verify_summary,
                                slots, Platform, button, parse_quote_total, parse_intervals,
                                parse_any_interval, check_same_day_conflict)
from assistant.session import campus_url, NeedsLogin, Review, check_page, HOME


class Plans(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"temp.db"
        self.q=Queue(self.path)
        self.addCleanup(lambda:self.q.close())
        self.jobs=expand(example())
        self.t=self.jobs[0]
        self.q.add([self.t])
        self.now=self.t.release
        self.site=Simulated(self.q)
        self.e=Engine(self.q,self.site,lambda:self.now)
        self.tid=self.t.id

    def task(self):
        return self.q.get(self.tid)

    def advance(self):
        self.now=max(self.now,self.task().due)
        self.assertTrue(self.e.next())

    def ready(self):
        for _ in range(3):
            self.advance()
        self.assertEqual(self.task().state,"ready")

    def test_dates_slots(self):
        self.assertEqual(len(self.jobs),6)
        self.assertEqual([fmt(t.begin,"%H:%M") for t in self.jobs],["09:00","14:00"]*3)
        self.assertEqual(fmt(self.t.release,"%H:%M"),"08:00")
        self.assertEqual(self.t.begin-self.t.release,25*3600)

    def test_weekday_filter(self):
        self.assertEqual(len(expand(dict(example(),weekdays=[__import__("datetime").date.fromisoformat(example()["first"]).weekday()]))),2)

    def test_overlap_atomic(self):
        with self.assertRaises(ValueError):
            self.q.add([self.jobs[1],self.jobs[0]])
        self.assertEqual(len(self.q.all()),1)

    def test_adjacent_allowed(self):
        t=self.jobs[1]
        t.begin=self.t.finish
        self.q.add([t])
        self.assertEqual(len(self.q.all()),2)

    def test_bad_inputs(self):
        for spec in ({"times":"12:00-08:00"},{"times":"09:00"},{"times":","},{"ahead":"-1"},
                     {"ahead":"abc"},{"quantity":"0"},{"open":"25:00"}):
            with self.assertRaises(ValueError):
                expand(dict(example(),**spec))

    def test_flexible_time_formats(self):
        tasks = expand(dict(example(), first="2027-01-01", last="2027-01-01",
                            times="09:00~12:00， 14：00–16：00,", open="08：00",
                            group="", fund="", project=""))
        self.assertEqual([(fmt(t.begin, "%H:%M"), fmt(t.finish, "%H:%M")) for t in tasks],
                         [("09:00", "12:00"), ("14:00", "16:00")])
        self.assertEqual(fmt(tasks[0].release, "%H:%M"), "08:00")
        self.assertEqual((tasks[0].fields["group"], tasks[0].fields["fund"], tasks[0].fields["project"]), ("", "", ""))

    def test_no_early(self):
        self.now-=1
        self.assertFalse(self.e.next())
        self.now+=1
        self.ready()
        self.now=self.t.begin-1
        self.assertFalse(self.e.next())

    def test_two_clicks(self):
        self.ready()
        self.advance()
        self.assertEqual(self.now,self.t.begin)
        self.assertEqual(self.task().state,"start")
        self.advance()
        self.assertEqual(self.task().state,"active")
        self.advance()
        self.assertEqual(self.now,self.t.finish)
        self.advance()
        self.assertEqual(self.task().state,"done")
        self.assertFalse(self.e.next())

    def test_expired_before_booking(self):
        self.site.lookup=Mock(side_effect=NeedsLogin("登录过期"))
        self.advance()
        self.assertTrue(self.e.login)
        self.assertFalse(self.e.next())
        self.assertEqual(self.task().state,"wait")

    def test_crash_after_submit(self):
        self.advance()
        self.q.close()
        self.q=Queue(self.path)
        self.site=Simulated(self.q)
        self.site.prepare=Mock(side_effect=AssertionError("no duplicate"))
        self.e=Engine(self.q,self.site,lambda:self.now)
        self.advance()
        self.assertEqual(self.task().state,"pending")
        self.site.prepare.assert_not_called()

    def test_expired_after_click(self):
        orig=self.site.prepare
        def prepare(t,a):
            def submit():
                orig(t,a)()
                raise NeedsLogin("登录失效")
            return submit
        self.site.prepare=Mock(side_effect=prepare)
        self.advance()
        self.assertTrue(self.e.login)
        self.assertEqual(self.task().state,"book")
        self.e.login=False
        self.advance()
        self.assertEqual(self.task().state,"pending")
        self.assertEqual(self.site.prepare.call_count,1)

    def test_unknown_result_never_resubmit(self):
        self.site.prepare=Mock(return_value=Mock(side_effect=TimeoutError))
        self.advance()
        self.advance()
        self.assertTrue(self.task().paused)
        self.q.control(self.tid,"resume")
        self.advance()
        self.assertEqual(self.site.prepare.call_count,1)

    def test_no_duplicate_start(self):
        self.ready()
        self.site.prepare=Mock(return_value=Mock())
        self.advance()
        self.advance()
        self.assertTrue(self.task().paused)
        self.assertEqual(self.site.prepare.call_count,1)

    def test_missing_approval(self):
        self.advance()
        self.now=self.t.begin
        self.e.next()
        self.assertEqual(self.task().state,"failed")

    def test_expired_window(self):
        self.ready()
        # 3 minutes after begin is still within [begin, finish) -> start is allowed
        self.now=self.t.begin+180
        self.advance()
        self.assertEqual(self.task().state,"start")

    def test_start_after_finish_fails(self):
        self.ready()
        self.now=self.t.finish
        self.advance()
        self.assertEqual(self.task().state,"failed")

    def test_fee_manual(self):
        self.ready()
        for _ in range(3):
            self.advance()
        self.q.db.execute("UPDATE demo SET status='fee'")
        self.advance()
        self.assertEqual(self.task().state,"fee")
        self.assertFalse(self.e.next())

    def test_existing_unlinked(self):
        self.site.lookup=lambda t:("external","ready")
        self.advance()
        self.assertTrue(self.task().paused)
        self.assertFalse(self.task().oid)

    def test_failure_isolation(self):
        self.q.add(self.jobs[1:2])
        self.q.control(self.tid,"pause")
        self.e.next()
        self.assertEqual(self.q.get(self.jobs[1].id).state,"book")

    def test_edit_delete(self):
        self.q.add(self.jobs[1:2],self.tid)
        self.assertEqual(self.task().begin,self.jobs[1].begin)
        self.q.control(self.tid,"delete")
        self.assertEqual(self.q.all(),[])

    def test_delete_in_progress_or_cancelled_remote_plan(self):
        self.ready()
        self.assertEqual(self.task().state,"ready")
        self.q.control(self.tid,"delete")
        self.assertEqual(self.q.all(),[])
        # After deleting local plan for a remotely cancelled order, the same slot can be re-added
        self.q.add([self.jobs[0]])
        self.assertEqual(len(self.q.all()),1)

    def test_sync_remote_updates_and_imports(self):
        # Task 1 (wait) matches a remote ready order -> binds oid and becomes ready
        # Task 2 (ready, oid=R2) was cancelled remotely -> becomes failed
        # Remote order R3 (upcoming ready) is not in local queue -> imported
        # Remote order R4 (done) is historical -> not imported
        t2 = self.jobs[1]
        t2.oid = "R2"
        t2.state = "ready"
        t2.due = t2.begin
        self.q.add([t2])
        t3 = self.jobs[2]
        records = [
            RemoteOrder("R1", self.t.instrument, self.t.begin, self.t.finish, "ready"),
            RemoteOrder("R2", t2.instrument, t2.begin, t2.finish, "failed"),
            RemoteOrder("R3", t3.instrument, t3.begin, t3.finish, "ready"),
            RemoteOrder("R4", t3.instrument, self.t.begin - 86400, self.t.finish - 86400, "done"),
        ]
        updated, imported = self.q.sync_remote(records, self.now, poll=300, default_fields={"location": "A524"})
        self.assertEqual((updated, imported), (2, 1))
        self.assertEqual((self.task().oid, self.task().state, self.task().due), ("R1", "ready", self.t.begin))
        self.assertEqual(self.q.get(t2.id).state, "failed")
        imported_tasks = [t for t in self.q.all() if t.oid == "R3"]
        self.assertEqual(len(imported_tasks), 1)
        self.assertEqual((imported_tasks[0].state, imported_tasks[0].due), ("ready", t3.begin))
        self.assertEqual(imported_tasks[0].fields["location"], "A524")
        # Idempotent on repeat sync
        self.assertEqual(self.q.sync_remote(records, self.now, poll=300), (0, 0))

    def test_sync_active_order_waits_for_finish_then_triggers_end(self):
        # 1) Unseen remote active order (even started 15 min before begin) is imported as active with due=finish
        slot = self.jobs[1]
        early_now = slot.begin - 900
        updated, imported = self.q.sync_remote(
            [RemoteOrder("ACT1", slot.instrument, slot.begin, slot.finish, "active")],
            early_now, poll=300,
        )
        self.assertEqual((updated, imported), (0, 1))
        active_task = [t for t in self.q.all() if t.oid == "ACT1"][0]
        self.assertEqual((active_task.state, active_task.due), ("active", slot.finish))
        self.assertIn("自动关机", active_task.note)

        # 2) Engine waits until finish, then calls prepare(t, "end")
        end_mock = Mock(return_value=Mock())
        site = Mock()
        site.lookup.return_value = ("ACT1", "active")
        site.prepare.side_effect = end_mock
        clock = [slot.finish - 60]
        eng = Engine(self.q, site, lambda: clock[0])
        self.q.control(self.tid, "pause")
        self.assertFalse(eng.next())
        site.prepare.assert_not_called()

        clock[0] = slot.finish
        self.assertTrue(eng.next())
        site.prepare.assert_called_once()
        self.assertEqual(site.prepare.call_args.args[1], "end")
        self.assertEqual(self.q.get(active_task.id).state, "end")

        # 3) Local task marked failed (e.g. missed start earlier) syncs to done if remote order is 已完成
        t_failed = self.q.get(self.tid)
        t_failed.oid = "DONE1"
        t_failed.state = "failed"
        t_failed.note = "错过开始时间，不补打卡"
        self.q.save(t_failed)
        updated, imported = self.q.sync_remote(
            [RemoteOrder("DONE1", t_failed.instrument, t_failed.begin, t_failed.finish, "done")],
            t_failed.finish + 3600, poll=300,
        )
        self.assertEqual((updated, imported), (1, 0))
        self.assertEqual(self.q.get(self.tid).state, "done")

    def test_late_end_held(self):
        self.ready()
        self.advance()
        self.advance()
        self.now=self.t.finish+120
        self.advance()
        self.assertTrue(self.task().paused)
        self.assertEqual(self.task().state,"active")

    def test_limited_retry(self):
        self.site.lookup=Mock(side_effect=TimeoutError())
        for _ in range(3):
            self.advance()
        self.assertTrue(self.task().paused)

    def test_sync_confirm_fee_and_auto_execute(self):
        # 1) Local task in 'end' syncs to confirm_fee ("已完成，费用确认") when remote has 已完成+费用确认
        self.ready()
        t = self.task()
        t.state = "end"
        self.q.save(t)
        now = t.finish + 120
        updated, imported = self.q.sync_remote(
            [RemoteOrder(t.oid, t.instrument, t.begin, t.finish, "confirm_fee")],
            now, poll=300,
        )
        self.assertEqual((updated, imported), (1, 0))
        synced = self.task()
        self.assertEqual(synced.state, "confirm_fee")
        self.assertEqual(LABELS[synced.state], "已完成，费用确认")
        self.assertEqual(synced.due, now)
        # Engine immediately executes confirm_fee -> fee_submit -> done
        self.q.db.execute("UPDATE demo SET status='confirm_fee' WHERE oid=?", (t.oid,))
        self.now = now
        self.assertTrue(self.e.next())
        self.assertEqual(self.task().state, "fee_submit")
        self.now = self.task().due
        self.assertTrue(self.e.next())
        self.assertEqual(self.task().state, "done")

        # 2) Unknown remote order with confirm_fee is imported even after finish
        slot2 = self.jobs[1]
        updated2, imported2 = self.q.sync_remote(
            [RemoteOrder("FEE-NEW-1", slot2.instrument, slot2.begin, slot2.finish, "confirm_fee")],
            slot2.finish + 600, poll=300,
        )
        self.assertEqual((updated2, imported2), (0, 1))
        imp = [x for x in self.q.all() if x.oid == "FEE-NEW-1"][0]
        self.assertEqual(imp.state, "confirm_fee")

    def test_manual_start_now_and_full_flow(self):
        # Cannot start_now before booking creates an oid
        with self.assertRaises(ValueError):
            self.e.start_now(self.tid)
        self.ready()
        # Allow early manual start (e.g. 5 min before begin) and chain straight into end_now
        self.now = self.t.begin - 300
        self.assertEqual(self.e.start_now(self.tid), "active")
        self.assertEqual(self.task().state, "active")
        self.assertEqual(self.task().due, self.t.finish)
        # Already active -> rejects duplicate start_now
        with self.assertRaises(ValueError):
            self.e.start_now(self.tid)
        # End immediately -> done
        self.assertEqual(self.e.end_now(self.tid), "done")
        self.assertEqual(self.task().state, "done")

    def test_manual_start_now_stale_receipt_pauses_without_retry(self):
        self.ready()
        self.now = self.t.begin
        self.site.prepare = Mock(return_value=Mock())
        with self.assertRaises(Review):
            self.e.start_now(self.tid)
        self.assertEqual(self.task().state, "start")
        self.assertTrue(self.task().paused)
        self.assertEqual(self.site.prepare.call_count, 1)

    def test_manual_end_now_before_finish(self):
        # Cannot end_now before task is active
        self.ready()
        with self.assertRaises(ValueError):
            self.e.end_now(self.tid)
        # Transition to active (10 minutes into experiment, well before finish)
        self.advance()
        self.advance()
        self.assertEqual(self.task().state, "active")
        self.now = self.t.begin + 600
        self.assertLess(self.now, self.t.finish)
        # Manually end early -> succeeds and transitions to done
        self.assertEqual(self.e.end_now(self.tid), "done")
        self.assertEqual(self.task().state, "done")

    def test_manual_end_now_stale_receipt_pauses_without_retry(self):
        self.ready()
        self.advance()
        self.advance()
        self.assertEqual(self.task().state, "active")
        self.site.prepare = Mock(return_value=Mock())
        with self.assertRaises(Review):
            self.e.end_now(self.tid)
        self.assertEqual(self.task().state, "end")
        self.assertTrue(self.task().paused)
        self.assertEqual(self.site.prepare.call_count, 1)


class Adapter(unittest.TestCase):
    def setUp(self):
        self.c=load_config()
        self.t=expand(example())[0]
        d=self.t.values()["date"]
        self.text=f"预约单号：20261234567\n演示仪器\n{d} 09:00:00 - {d} 12:00:00\n预约成功"
        self.summary=self.text+"\n模拟组 模拟经费 科研 测量 样品名称：样品 样品数量：1"
    def test_url(self):
        self.assertEqual(campus_url(HOME),HOME)
        for u in ["http://sharing.sysu.edu.cn/","https://sharing.sysu.edu.cn.foo/","https://sharing.sysu.edu.cn/#/?ticket=XX","https://user@sharing.sysu.edu.cn/"]:
            with self.assertRaises(Review):
                campus_url(u)
    def test_cas_redirect(self):
        with self.assertRaises(NeedsLogin):
            check_page(Mock(url="https://example.org/cas"))
    def test_login_screen(self):
        p=Mock(url=HOME)
        p.locator.return_value.count.return_value=1
        with self.assertRaises(NeedsLogin):
            check_page(p)
    def test_unbound(self):
        with self.assertRaises(NeedsLogin):
            Platform(None,dict(self.c,records_url="")).verify()
    def test_order(self):
        self.assertEqual(parse_number(self.text,self.c),"20261234567")
        self.assertTrue(matches(self.text,self.t))
        self.assertFalse(matches(self.text.replace("12:00","12:30"),self.t))
        self.assertEqual(status_of(self.text,self.c),"ready")
    def test_ambiguous(self):
        with self.assertRaises(Review):
            parse_number(self.text+"\n预约单号：123",self.c)
        with self.assertRaises(Review):
            status_of(self.text+"\n进行中",self.c)
    def test_amount(self):
        self.t.fields["max_fee"] = "0"
        verify_summary(self.summary,"合计：￥0.00元",self.t)
        for cost in ("未知","1元","0.001","-2元"):
            with self.assertRaises(Review):
                verify_summary(self.summary,cost,self.t)
        with self.assertRaises(Review):
            verify_summary(self.summary.replace("数量：1","数量：10"),"0",self.t)
    def test_slots(self):
        self.assertEqual(len(list(slots(self.t,15))),12)
        with self.assertRaises(Review):
            list(slots(self.t,17))
    def test_disabled(self):
        scope=Mock()
        found=scope.locator.return_value.filter.return_value.filter.return_value
        found.count.return_value=1
        found.first.is_enabled.return_value=False
        with self.assertRaises(Review):
            button(scope,["开机"])
        found.first.click.assert_not_called()

    def test_quote_total_parser(self):
        self.assertEqual(parse_quote_total("总价 10元"), Decimal("10"))
        self.assertEqual(parse_quote_total("总价：￥1,200.50元"), Decimal("1200.50"))
        self.assertEqual(parse_quote_total("总价\t1.5小时\t12.50元"), Decimal("12.50"))
        self.assertEqual(parse_quote_total("总价 0.00"), Decimal("0.00"))
        self.assertIsNone(parse_quote_total("总价 10元 20元"))
        self.assertIsNone(parse_quote_total("未知"))

    def test_same_day_conflict_and_cancelled(self):
        d = self.t.values()["date"]
        self.assertEqual(len(parse_intervals(self.text, d)), 1)
        # Non-overlapping same-day slot and adjacent slot are allowed
        check_same_day_conflict(f"预约单号：1\n演示仪器\n{d} 14:00:00 ~ {d} 16:00:00\n预约成功", self.t, self.c)
        check_same_day_conflict(f"预约单号：2\n演示仪器\n{d} 12:00:00 ~ {d} 14:00:00\n预约成功", self.t, self.c)
        # Cancelled overlapping slot is ignored
        check_same_day_conflict(f"预约单号：3\n演示仪器\n{d} 10:00:00 ~ {d} 11:00:00\n已取消", self.t, self.c)
        # Active overlapping slot is rejected
        with self.assertRaisesRegex(Review, "重叠"):
            check_same_day_conflict(f"预约单号：4\n演示仪器\n{d} 10:00:00 ~ {d} 11:00:00\n预约成功", self.t, self.c)
        # Unparseable time on same day is rejected
        with self.assertRaisesRegex(Review, "格式不明"):
            check_same_day_conflict(f"预约单号：5\n演示仪器\n{d} 上午场\n预约成功", self.t, self.c)

    def test_parse_any_interval(self):
        d = self.t.values()["date"]
        card = f"预约单号：99\n下单时间：2026-12-27 10:00:00\n演示仪器\n预约时间：{d} 09:00:00 ~ {d} 12:00:00\n预约成功"
        self.assertEqual(parse_any_interval(card), (self.t.begin, self.t.finish))
        self.assertEqual(parse_any_interval("无时间信息"), (0, 0))

    def test_status_of_confirm_fee_vs_done(self):
        card_need_fee = "预约单号：1\n支付状态：预约费用冻结成功 费用审核状态：待申请人确认\n已完成\n订单详情\n费用确认"
        card_done = "预约单号：2\n支付状态：实际费用冻结成功 费用审核状态：费用已审核完成\n已完成\n订单详情"
        card_manual = "预约单号：3\n待确认费用\n订单详情"
        self.assertEqual(status_of(card_need_fee, self.c), "confirm_fee")
        self.assertEqual(status_of(card_done, self.c), "done")
        self.assertEqual(status_of(card_manual, self.c), "fee")
