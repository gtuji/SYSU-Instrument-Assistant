"""Local task queue. Time is expressed in Unix seconds, converted to Beijing time for display."""
import json
import re
import sqlite3
import time
from dataclasses import dataclass, asdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from .session import NeedsLogin, Review

CN = timezone(timedelta(hours=8), "Asia/Shanghai")
LABELS = dict(wait="待预约", book="提交待核对", pending="待审核", ready="已预约",
              start="开始待核对", active="实验中", end="结束待核对",
              confirm_fee="已完成，费用确认", fee_submit="费用确认待核对",
              done="已完成", fee="待人工结算", failed="未执行", checked="预演完成")
FINAL = {"done", "failed", "fee", "checked"}
BOOKING_INFO = ("location",)
MUTATIONS = {"book", "start", "end", "confirm_fee"}


def fmt(ts, pattern="%Y-%m-%d %H:%M:%S"):
    return datetime.fromtimestamp(ts, CN).strftime(pattern)


def at(d, hhmm):
    text = hhmm.strip().replace("：", ":")
    return int(datetime.strptime(f"{d} {text}", "%Y-%m-%d %H:%M").replace(tzinfo=CN).timestamp())


def parse_slots(raw):
    parts = [v.strip() for v in raw.replace("，", ",").split(",") if v.strip()]
    if not parts:
        raise ValueError("请填写至少一个实验时段，例如 09:00-12:00。")
    result = []
    for item in parts:
        pair = [p.strip() for p in re.split(r"\s*[-–—~～至]+\s*", item)]
        if len(pair) != 2 or not all(pair):
            raise ValueError("时段格式有误，请使用如 09:00-12:00,14:00-16:00 的格式。")
        result.append((pair[0], pair[1]))
    return result


@dataclass
class RemoteOrder:
    oid: str
    instrument: str
    begin: int
    finish: int
    status: str


@dataclass
class Task:
    instrument: str
    begin: int
    finish: int
    release: int
    fields: dict
    oid: str = ""
    state: str = "wait"
    paused: bool = False
    due: int = 0
    note: str = ""
    errors: int = 0
    id: int = 0

    def values(self):
        return dict(self.fields, instrument=self.instrument, date=fmt(self.begin, "%Y-%m-%d"),
                    start=fmt(self.begin, "%H:%M"), end=fmt(self.finish, "%H:%M"), order=self.oid)


def expand(spec):
    try:
        first, last = date.fromisoformat(spec["first"]), date.fromisoformat(spec["last"])
    except (ValueError, TypeError):
        raise ValueError("请检查预约日期格式。")
    if last < first:
        raise ValueError("截止日期不能早于起始日期。")
    days = set(spec["weekdays"])
    open_time = str(spec.get("open", "")).strip()
    ahead = 0
    if open_time or str(spec.get("ahead", "")).strip():
        try:
            ahead = int(str(spec.get("ahead", 0)).strip() or "0")
        except ValueError:
            raise ValueError("提前天数必须为非负整数。")
        if ahead < 0:
            raise ValueError("提前天数不能为负。")
    slots = parse_slots(spec["times"])
    fields = {k:spec[k].strip() for k in ("purpose","quantity")}
    if not spec["instrument"].strip() or not all(fields.values()):
        raise ValueError("请填写仪器及实验信息。")
    for opt_key in ("group", "fund", "project", "sample"):
        fields[opt_key] = spec.get(opt_key, "").strip()
    fields.update({k:spec[k].strip() for k in BOOKING_INFO if spec.get(k)})
    try:
        if int(fields["quantity"]) <= 0:
            raise ValueError
    except ValueError:
        raise ValueError("样品数量必须为正整数。")
    tasks = []
    for n in range((last-first).days+1):
        d = first + timedelta(days=n)
        if d.weekday() not in days:
            continue
        for a,b in slots:
            try:
                begin, finish = at(d,a), at(d,b)
            except ValueError:
                raise ValueError("时段格式有误，请使用 24 小时制（如 09:00-12:00）。")
            if open_time:
                try:
                    release = at(d-timedelta(days=ahead),open_time)
                except ValueError:
                    raise ValueError("开放时刻格式有误，请使用 24 小时制（如 08:00）。")
            else:
                release = 0
            if finish <= begin or release >= begin:
                raise ValueError("应当先开放预约，再开始实验，最后在当天结束。")
            tasks.append(Task(spec["instrument"].strip(),begin,finish,release,fields.copy(),due=release))
    if not tasks:
        raise ValueError("所选日期中没有符合条件的星期。")
    return tasks


class Queue:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=5)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT);
        CREATE TABLE IF NOT EXISTS history(id INTEGER, ts INTEGER, msg TEXT);
        CREATE TABLE IF NOT EXISTS demo(oid TEXT PRIMARY KEY, status TEXT);
        """)

    def close(self):
        self.db.close()

    def all(self):
        return sorted((Task(**json.loads(r[0])) for r in self.db.execute("SELECT data FROM tasks")),
                      key=lambda x:(x.begin,x.id))

    def get(self, num):
        r = self.db.execute("SELECT data FROM tasks WHERE id=?", (num,)).fetchone()
        if not r:
            raise ValueError("任务不存在。")
        return Task(**json.loads(r[0]))

    def add(self, tasks, replace=0):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if replace:
                if len(tasks)!=1 or self.get(replace).state!="wait":
                    raise ValueError("只可单独编辑尚未提交的任务。")
            old = [t for t in self.all() if t.id!=replace and t.state!="failed"]
            for t in tasks:
                if any(t.instrument==u.instrument and t.begin<u.finish and u.begin<t.finish for u in old):
                    raise ValueError("时段重复或重叠，整批未保存。")
                old.append(t)
                t.id = replace or self.db.execute("INSERT INTO tasks(data) VALUES ('{}')").lastrowid
                self._write(t,"修改计划" if replace else "创建计划",time.time())

    def _write(self,t,msg,now):
        self.db.execute("UPDATE tasks SET data=? WHERE id=?", (json.dumps(asdict(t),ensure_ascii=False),t.id))
        if msg:
            self.db.execute("INSERT INTO history VALUES (?,?,?)",(t.id,int(now),msg))

    def save(self,t,msg="",now=None):
        with self.db:
            self._write(t,msg,time.time() if now is None else now)

    def log(self,n=60):
        return [f"{fmt(ts)}  #{i}  {msg}" for i,ts,msg in self.db.execute(
            "SELECT id,ts,msg FROM history ORDER BY rowid DESC LIMIT ?",(n,))]

    def control(self, num, action):
        t = self.get(num)
        if action=="delete":
            with self.db:
                self.db.execute("INSERT INTO history VALUES (?,?,?)",(num,int(time.time()),"删除本地计划"))
                self.db.execute("DELETE FROM tasks WHERE id=?", (num,))
            return
        if t.state in FINAL:
            raise ValueError("该任务已停止调度。")
        t.paused = action=="pause"
        t.errors = t.due = 0
        t.note = "手动暂停" if t.paused else ""
        self.save(t,t.note or "恢复并核对")

    def sync_remote(self, records, now, poll=300, default_fields=None):
        now = int(now)
        by_oid = {r.oid: r for r in records if r.oid}
        active_by_slot = {}
        for r in records:
            if r.begin > 0 and r.finish > r.begin and r.status != "failed":
                active_by_slot.setdefault((r.instrument, r.begin, r.finish), []).append(r)

        def target_state(status, begin, finish, note):
            if status in ("done", "fee", "failed"):
                return status, 0, note
            if status == "confirm_fee":
                return "confirm_fee", now, "已完成待费用确认，待自动执行费用确认"
            if status == "pending":
                if now >= begin:
                    return "failed", 0, "开始时仍未审核通过"
                return "pending", min(now + poll, begin), note
            if status == "ready":
                if now >= finish:
                    return "failed", 0, "已过实验结束时间"
                return "ready", begin, note
            if status == "active":
                return "active", finish, "实验已开始，待结束时间自动关机"
            return None

        base_fields = {}
        if default_fields:
            for k in ("group", "fund", "purpose", "project", "sample", "quantity", *BOOKING_INFO):
                v = default_fields.get(k)
                if isinstance(v, str) and v.strip():
                    base_fields[k] = v.strip()
        base_fields.setdefault("group", "")
        base_fields.setdefault("fund", "")
        base_fields.setdefault("project", "")
        base_fields.setdefault("sample", "")
        base_fields.setdefault("quantity", "1")

        updated = imported = 0
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            tasks = self.all()
            known_oids = {t.oid for t in tasks if t.oid}
            for t in tasks:
                if t.state == "checked":
                    continue
                if t.oid:
                    r = by_oid.get(t.oid)
                else:
                    cands = active_by_slot.get((t.instrument, t.begin, t.finish), [])
                    r = cands[0] if len(cands) == 1 else None
                if not r:
                    continue
                if t.state == "done" and r.status != "confirm_fee":
                    continue
                if t.state == "failed" and r.status == "failed":
                    continue
                if t.state == "failed" and r.status in ("pending", "ready") and t.finish <= now:
                    continue
                new_begin = r.begin if (r.begin > 0 and r.finish > r.begin) else t.begin
                new_finish = r.finish if (r.begin > 0 and r.finish > r.begin) else t.finish
                mapped = target_state(r.status, new_begin, new_finish, "已同步平台状态")
                if not mapped:
                    continue
                new_state, new_due, new_note = mapped
                if (t.oid != r.oid or t.state != new_state or t.paused or t.due != new_due
                        or t.begin != new_begin or t.finish != new_finish):
                    t.oid = r.oid
                    t.begin, t.finish = new_begin, new_finish
                    t.state, t.due, t.paused, t.errors, t.note = new_state, new_due, False, 0, new_note
                    self._write(t, f"同步状态：{LABELS[t.state]}", now)
                    updated += 1
                known_oids.add(r.oid)

            non_failed = [t for t in tasks if t.state != "failed"]
            for r in records:
                if r.oid in known_oids or r.status not in ("pending", "ready", "active", "confirm_fee"):
                    continue
                if r.begin <= 0 or r.finish <= r.begin:
                    continue
                if r.status not in ("active", "confirm_fee") and r.finish <= now:
                    continue
                if any(r.instrument == u.instrument and r.begin < u.finish and u.begin < r.finish for u in non_failed):
                    continue
                mapped = target_state(r.status, r.begin, r.finish, "同步自学校平台")
                if not mapped or mapped[0] in FINAL:
                    continue
                new_state, new_due, new_note = mapped
                task = Task(r.instrument, r.begin, r.finish, 0, base_fields.copy(),
                            oid=r.oid, state=new_state, paused=False, due=new_due, note=new_note)
                task.id = self.db.execute("INSERT INTO tasks(data) VALUES ('{}')").lastrowid
                self._write(task, f"同步导入：{LABELS[new_state]}", now)
                non_failed.append(task)
                known_oids.add(r.oid)
                imported += 1
        return updated, imported


class Engine:
    """Single writer. Persist a write intent before each click. Never replay an uncertain click."""
    def __init__(self,q,site,clock=time.time,grace=90,poll=300,progress=None):
        self.q, self.site, self.clock = q,site,clock
        self.grace, self.poll = grace,poll
        self.progress = progress or (lambda msg, tid=0: None)
        self.login = False

    def has_due(self, within=0):
        if self.login:
            return False
        limit = self.clock() + within
        return any(not t.paused and t.state not in FINAL and t.due <= limit for t in self.q.all())

    def next(self):
        now = self.clock()
        due = [t for t in self.q.all() if not t.paused and t.state not in FINAL and t.due<=now]
        if not due or self.login:
            return False
        t = min(due,key=lambda t:(0 if now>=t.finish else 1 if now>=t.begin else 2,t.due,t.id))
        if hasattr(self.site, "current_task_id"):
            self.site.current_task_id = t.id
        try:
            self.step(t)
        except NeedsLogin as e:
            self.login = True
            self.hold(t,str(e),False)
        except Review as e:
            self.hold(t,str(e))
        except Exception as e:
            t.errors += 1
            t.due = int(self.clock()) + min(30, 3*t.errors)
            self.hold(t,f"访问异常 {type(e).__name__}，请检查网络及页面配置",t.errors>=3)
        finally:
            if hasattr(self.site, "current_task_id"):
                self.site.current_task_id = 0
        return True

    def hold(self,t,msg,pause=True):
        t.note, t.paused = msg, pause
        self.q.save(t,msg,self.clock())

    def change(self,t,state,due=0,msg=""):
        old = t.state
        t.state,t.due,t.note,t.errors = state,due,msg,0
        self.q.save(t,(LABELS[state]+" "+msg).strip() if old!=state or msg else "", self.clock())

    def step(self,t):
        now = int(self.clock())
        if t.state=="wait":
            if now<t.release:
                return self.change(t,"wait",t.release)
            if now>=t.begin:
                return self.change(t,"failed",msg="已到开始时间，不补预约")
        # Even recovery from a crash first reads the platform, never just replays a command.
        if t.state != "wait" or t.oid:
            self.progress(f"正在核对订单状态（{LABELS.get(t.state, t.state)}）…", t.id)
        result = self.site.lookup(t)
        now = int(self.clock())
        if not result:
            if t.state!="wait" or t.oid:
                raise Review("未找到已操作的订单。请核对，程序不会重复提交。")
            return self.act(t,"book")
        oid,status = result
        if not oid or (t.oid and oid!=t.oid):
            raise Review("预约单号不匹配。")
        if not t.oid and t.state!="book":
            raise Review("已有相同时段订单，未重复预约，也未自动接管。")
        t.oid = oid
        if status in ("done","fee","failed"):
            return self.change(t,status)
        if status=="confirm_fee":
            if t.state=="fee_submit":
                raise Review("费用确认已提交但尚未得到明确回执，请查看订单后恢复核对。")
            return self.act(t,"confirm_fee")
        if t.state=="fee_submit":
            raise Review("费用确认回执状态异常，请查看订单后核对。")
        if t.state=="end" or (t.state=="start" and status!="active"):
            raise Review("上次点击尚未得到明确回执，请查看订单后恢复核对。")
        if status=="active":
            if now>=t.finish:
                return self.act(t,"end")
            return self.change(t,"active",t.finish,"实验已开始，待结束时间自动关机")
        if t.state=="active":
            raise Review("进行中的订单状态异常，请人工核对。")
        if status=="pending":
            if now>=t.begin:
                return self.change(t,"failed",msg="开始时仍未审核通过")
            return self.change(t,"pending",min(now+self.poll,t.begin))
        if status!="ready":
            raise Review("未识别的订单状态。")
        if now<t.begin:
            return self.change(t,"ready",t.begin)
        if now>=t.finish:
            return self.change(t,"failed",msg="已过实验结束时间，无法开始")
        return self.act(t,"start")

    def act(self,t,action):
        now = int(self.clock())
        if action=="end" and now>t.finish+self.grace:
            raise Review("已超过结束操作时间范围，请立即检查实际运行状态。")
        action_name = {"book": "预约", "start": "开始实验", "end": "结束实验", "confirm_fee": "费用确认"}.get(action, action)
        self.progress(f"正在准备{action_name}…", t.id)
        click = self.site.prepare(t,action)
        if click is None:
            raise Review("未能生成可执行的操作。")
        now = int(self.clock())
        if action=="book" and not t.release<=now<t.begin:
            raise Review("已不在预约时间范围内。")
        if action=="start" and not (t.begin<=now<t.finish):
            raise Review("已过实验结束时间，无法开始。")
        if action=="end" and not t.finish<=now<=t.finish+self.grace:
            raise Review("请立即核对实验结束状态。")
        state_name = "fee_submit" if action == "confirm_fee" else action
        delay = 15 if action in ("start", "end") else (5 if action == "confirm_fee" else 3)
        self.change(t,state_name,now+delay,"操作前已保存，下一步核对回执")
        self.progress(f"正在执行{action_name}提交…", t.id)
        click()

    def start_now(self, tid):
        t = self.q.get(tid)
        if not t.oid:
            raise ValueError("该计划尚未生成订单号，无法开始实验。")
        if t.state in FINAL:
            raise ValueError("该任务已停止调度。")
        if t.state == "active":
            raise ValueError("该订单已在实验中，无需重复开始。")
        if t.state not in ("ready", "pending"):
            raise ValueError("仅可对「已预约」或「待审核」的订单执行立即开始实验。")
        if int(self.clock()) >= t.finish:
            raise ValueError("该订单已过实验结束时间，无法开始实验。")
        if hasattr(self.site, "current_task_id"):
            self.site.current_task_id = t.id
        try:
            self.progress("正在核对订单是否处于「待进行」…", t.id)
            result = self.site.lookup(t)
            if not result:
                raise Review("未在平台找到该订单，请人工核对。")
            oid, status = result
            if oid != t.oid:
                raise Review("预约单号不匹配。")
            if status in ("done", "fee", "failed"):
                self.change(t, status, msg="平台已结束")
                return status
            if status == "active":
                self.change(t, "active", t.finish, "实验已开始，待结束时间自动关机")
                return "active"
            if status == "pending":
                raise Review("平台显示该订单仍在「待审核」，尚不可开机。")
            if status != "ready":
                raise Review("平台显示该订单当前未处于「待进行」，未执行开机。")
            self.progress("正在准备立即开始实验…", t.id)
            click = self.site.prepare(t, "start")
            if click is None:
                raise Review("未能生成开机操作。")
            now = int(self.clock())
            self.change(t, "start", now + 15, "主动开始前已保存，下一步核对回执")
            self.progress("正在执行开机…", t.id)
            click()
            self.progress("正在核对开机回执…", t.id)
            receipt = self.site.lookup(t)
            if not receipt:
                raise Review("未找到已操作的订单。请核对，程序不会重复提交。")
            _, start_status = receipt
            if start_status == "active":
                self.change(t, "active", t.finish, "实验已开始，待结束时间自动关机")
                return "active"
            if start_status in ("done", "fee", "failed"):
                self.change(t, start_status, msg="平台已结束")
                return start_status
            raise Review("开机已点击但尚未得到明确回执，请查看订单后核对。")
        except NeedsLogin as e:
            self.login = True
            self.hold(t, str(e), False)
            raise
        except Review as e:
            self.hold(t, str(e))
            raise
        finally:
            if hasattr(self.site, "current_task_id"):
                self.site.current_task_id = 0

    def end_now(self, tid):
        t = self.q.get(tid)
        if not t.oid:
            raise ValueError("该计划尚未生成订单号，无法结束实验。")
        if t.state in FINAL:
            raise ValueError("该任务已停止调度。")
        if t.state != "active":
            raise ValueError("仅可对「实验中」的订单执行主动结束实验（请先同步状态确认已开机）。")
        if hasattr(self.site, "current_task_id"):
            self.site.current_task_id = t.id
        try:
            self.progress("正在核对订单是否处于「进行中」…", t.id)
            result = self.site.lookup(t)
            if not result:
                raise Review("未在平台找到该订单，请人工核对。")
            oid, status = result
            if oid != t.oid:
                raise Review("预约单号不匹配。")
            if status in ("done", "fee", "failed"):
                self.change(t, status, msg="平台已结束")
                return status
            if status != "active":
                raise Review("平台显示该订单当前未处于「进行中」，未执行关机。")
            self.progress("正在准备主动结束实验…", t.id)
            click = self.site.prepare(t, "end")
            if click is None:
                raise Review("未能生成关机操作。")
            now = int(self.clock())
            self.change(t, "end", now + 15, "主动结束前已保存，下一步核对回执")
            self.progress("正在执行关机…", t.id)
            click()
            self.progress("正在核对关机回执…", t.id)
            receipt = self.site.lookup(t)
            if not receipt:
                raise Review("未找到已操作的订单。请核对，程序不会重复提交。")
            _, end_status = receipt
            if end_status in ("done", "fee", "failed"):
                self.change(t, end_status, msg="主动结束完成")
                return end_status
            if end_status == "confirm_fee":
                self.change(t, "confirm_fee", int(self.clock()), "已完成待费用确认，继续执行费用确认")
                self.act(t, "confirm_fee")
                self.progress("正在核对费用确认回执…", t.id)
                fee_receipt = self.site.lookup(t)
                if fee_receipt and fee_receipt[1] in ("done", "fee", "failed"):
                    self.change(t, fee_receipt[1], msg="主动结束并完成费用确认")
                    return fee_receipt[1]
                raise Review("费用确认已提交但尚未得到明确回执，请查看订单后核对。")
            raise Review("关机已点击但尚未得到明确回执，请查看订单后核对。")
        except NeedsLogin as e:
            self.login = True
            self.hold(t, str(e), False)
            raise
        except Review as e:
            self.hold(t, str(e))
            raise
        finally:
            if hasattr(self.site, "current_task_id"):
                self.site.current_task_id = 0


class Simulated:
    def __init__(self,q):
        self.db = q.db

    def lookup(self,t):
        oid = "DEMO-%05d"%t.id
        row = self.db.execute("SELECT status FROM demo WHERE oid=?",(oid,)).fetchone()
        if row and row[0]=="pending":
            with self.db:
                self.db.execute("UPDATE demo SET status='ready' WHERE oid=?",(oid,))
        return (oid,row[0]) if row else None

    def prepare(self,t,action):
        def click():
            with self.db:
                if action=="book":
                    self.db.execute("INSERT INTO demo VALUES (?,?)", ("DEMO-%05d"%t.id,"pending"))
                else:
                    target,source = {"start":("active","ready"),"end":("done","active"),
                                     "confirm_fee":("done","confirm_fee")}[action]
                    if self.db.execute("UPDATE demo SET status=? WHERE oid=? AND status=?",
                                       (target,t.oid,source)).rowcount!=1:
                        raise Review("模拟订单状态错误。")
        return click
