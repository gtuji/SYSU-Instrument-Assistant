import ctypes
import gc
import json
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox
from datetime import datetime,timedelta
from .core import Queue, Simulated, Engine, CN, expand, LABELS, fmt, FINAL, BOOKING_INFO
from .session import Session, PRIVATE, NeedsLogin, Review
from .platform import Platform, load_config
from .tray import TrayIcon, ensure_icon_file

APP_NAME = "仪器预约助手"
APP_VERSION = "v1.0.0"
APP_AUTHOR = "一夜默雨"


def _enable_hidpi():
    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def trim_memory():
    gc.collect()
    if os.name == "nt":
        try:
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.SetProcessWorkingSetSize.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
            k32.SetProcessWorkingSetSize.restype = ctypes.c_bool
            k32.SetProcessWorkingSetSize(k32.GetCurrentProcess(), ctypes.c_size_t(-1), ctypes.c_size_t(-1))
        except Exception:
            pass


def compute_worker_wait(running, tasks, now, initialized=True):
    if not initialized:
        return 0.05
    if not running:
        return None
    pending_dues = [t.due for t in tasks if not t.paused and t.state not in FINAL]
    if not pending_dues:
        return None
    delta = min(pending_dues) - now
    if delta <= 0:
        return 0.05
    if delta <= 5:
        return max(0.05, delta)
    if delta <= 60:
        return min(5.0, max(0.5, delta - 1.0))
    if delta <= 360:
        return min(30.0, max(5.0, delta - 60.0))
    return min(300.0, delta - 60.0)


def save_template(spec):
    path = PRIVATE/"booking_template.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(spec,ensure_ascii=False,indent=2),encoding="utf-8")
    tmp.replace(path)


class Worker(threading.Thread):
    """Tk owns the UI. This worker exclusively owns Playwright, task writes and the clock."""
    def __init__(self, school):
        super().__init__(daemon=True)
        self.school = school
        self.jobs, self.ui = queue.Queue(), queue.Queue()
        self.running = False
        self.now = int(time.time())
        self.message = "尚未启动"

    def clock(self):
        return time.time() if self.school else self.now

    def emit_progress(self, msg, tid=0):
        self.ui.put(("progress", (tid, msg, fmt(self.clock(), "%H:%M:%S"))))

    def run(self):
        session=Session()
        PRIVATE.mkdir(parents=True,exist_ok=True)
        self.q=Queue(PRIVATE/("school.db" if self.school else "demo.db"))
        self.bound=PRIVATE/"binding.json"
        login_open=False

        def close_browser(reason=""):
            if session.is_open:
                if reason:
                    self.emit_progress(reason, 0)
                session.close()
                if self.school and hasattr(self.site, "page"):
                    self.site.page = self.site.row = None
                trim_memory()

        try:
            cfg=load_config() if self.school else {}
            if self.school and self.bound.exists():
                binding=json.loads(self.bound.read_text(encoding="utf-8"))
                cfg.update({k:binding[k] for k in ("records_url","account_marker")})
            if self.school:
                self.ui.put(("marker",cfg["account_marker"]))
            self.site=Platform(session,cfg,progress=self.emit_progress) if self.school else Simulated(self.q)
            self.engine=Engine(self.q,self.site,self.clock,int(cfg.get("time_grace_seconds",90)),
                               int(cfg.get("poll_seconds",30)),progress=self.emit_progress)
            last=None
            while True:
                try:
                    wait_s = compute_worker_wait(
                        self.running,
                        last[0] if last is not None else (),
                        self.clock(),
                        initialized=(last is not None),
                    )
                    try:
                        op,arg=self.jobs.get(timeout=wait_s)
                    except queue.Empty:
                        op,arg="",None
                    if op=="quit":
                        return
                    if op=="login":
                        self.running=False
                        self.emit_progress("正在打开登录浏览器…")
                        session.login()
                        login_open=True
                        self.message="请在独立窗口扫码，进入用户中心的预约记录页"
                    if op=="mobile_login":
                        self.running=False
                        self.emit_progress("正在打开移动端登录页…")
                        session.mobile_login()
                        login_open=True
                        self.message="请在独立窗口完成移动端登录（登录成功后关闭该浏览器或点暂停即可）"
                    if op=="bind":
                        self.running=False
                        if cfg["account_marker"] and cfg["account_marker"]!=arg.strip() and any(
                                t.state not in FINAL for t in self.q.all()):
                            raise Review("本机还有其他账号标记的计划。请先核对原账号，避免以其他身份操作。")
                        self.emit_progress("正在验证账号并核对预约记录页…")
                        self.site.bind(arg)
                        data={k:cfg[k] for k in ("account_marker","records_url")}
                        self.bound.write_text(json.dumps(data,ensure_ascii=False),encoding="utf-8")
                        login_open=False
                        close_browser("账号绑定完成，正在关闭浏览器…")
                        self.message="已核对账号和预约记录页，可启动任务"
                    if op=="search":
                        if self.running:
                            raise ValueError("请先暂停调度再试查仪器。")
                        name,location=arg
                        if not name:
                            raise ValueError("请输入仪器全名。")
                        if login_open:
                            close_browser()
                            login_open=False
                        try:
                            self.emit_progress(f"正在后台查找仪器「{name}」…")
                            session.search(name,location)
                            self.message=f"已找到 {name} {location}，未点击预约"
                        finally:
                            close_browser("试查完成，正在关闭后台浏览器…")
                    if op=="add":
                        if self.school and self.running:
                            raise ValueError("请先暂停再修改计划，核对后重新启动。")
                        spec,edit=arg
                        batch=expand(spec)
                        if any(t.begin<=self.clock() for t in batch):
                            raise ValueError("所选时段已开始。请取消勾选今天，或选择尚未开始的时段。")
                        self.q.add(batch,edit)
                        self.message=f"已保存 {len(batch)} 个时段"
                        self.ui.put(("added",None))
                    if op=="run":
                        if login_open:
                            close_browser()
                            login_open=False
                        if self.school:
                            self.emit_progress("正在后台核验账号与登录会话…")
                            self.site.verify()
                        self.engine.login=False
                        self.running=True
                        self.message="调度中"
                        if self.school and not self.engine.has_due(within=5):
                            close_browser("登录核验完成，正在关闭后台浏览器…")
                    if op=="sync" and self.school:
                        self.running=False
                        if login_open:
                            close_browser()
                            login_open=False
                        instrument,form_fields=arg
                        targets=[x for x in dict.fromkeys([instrument]+[t.instrument for t in self.q.all()]) if x]
                        if not targets:
                            raise ValueError("请先填写仪器全名，或先添加预约计划后再同步。")
                        try:
                            records=self.site.fetch_records(targets)
                            self.emit_progress(f"正在将 {len(records)} 条匹配记录同步到本地…")
                            updated,imported=self.q.sync_remote(records,int(self.clock()),self.engine.poll,form_fields)
                            self.engine.login=False
                            self.running=True
                            self.message=f"已同步（更新 {updated} 条，导入 {imported} 条），调度中"
                            snap=(self.q.all(),self.q.log(),self.message,self.running)
                            self.ui.put(("view",snap))
                            last=snap
                        finally:
                            if not (self.running and self.engine.has_due(within=5)):
                                close_browser("同步完成，正在关闭浏览器…")
                    if op=="stop":
                        self.running=False
                        login_open=False
                        close_browser()
                        self.message="已暂停，暂停期间不会自动结束实验"
                    if op=="resume" and self.school and self.running:
                        raise ValueError("请先暂停全部，再恢复该任务并统一启动。")
                    if op in ("pause","resume","delete"):
                        self.q.control(arg,op)
                    if op=="start_now":
                        if login_open:
                            close_browser()
                            login_open=False
                        try:
                            status=self.engine.start_now(arg)
                            self.message=f"任务 #{arg} 已立即开始（{LABELS.get(status, status)}）"
                        finally:
                            if self.school and not (self.running and self.engine.has_due(within=5)):
                                close_browser("开始实验完成，正在关闭后台浏览器…")
                    if op=="end_now":
                        if login_open:
                            close_browser()
                            login_open=False
                        try:
                            status=self.engine.end_now(arg)
                            self.message=f"任务 #{arg} 已主动结束（{LABELS.get(status, status)}）"
                        finally:
                            if self.school and not (self.running and self.engine.has_due(within=5)):
                                close_browser("结束实验完成，正在关闭后台浏览器…")
                    if op=="advance" and not self.school:
                        due=[t.due for t in self.q.all() if not t.paused and t.state not in FINAL]
                        if due:
                            self.now=max(self.now,min(due))
                            self.running=True
                            self.message="演示时钟已前进"
                    did=False
                    if self.running:
                        did=self.engine.next()
                        if self.engine.login:
                            self.running=False
                            close_browser()
                            self.message="会话已失效，请重新登录后点启动"
                            self.ui.put(("warn",self.message+"。进行中的实验请及时核对结束状态。"))
                        elif self.school and did and not self.engine.has_due(within=5):
                            close_browser("页面操作完成，正在关闭浏览器…")
                            self.message="调度中"
                        elif self.school and session.is_open and not login_open and not self.engine.has_due(within=5):
                            close_browser()
                    elif self.school and session.is_open and not login_open:
                        close_browser()
                    if last is None or op or did:
                        tasks=self.q.all()
                        snap=(tasks,self.q.log(),self.message,self.running)
                        if snap!=last or op:
                            if last:
                                old={j.id:j for j in last[0]}
                                for j in tasks:
                                    if j.id in old and (j.paused and not old[j.id].paused and j.note!="手动暂停"
                                            or j.state in ("fee","failed") and old[j.id].state!=j.state):
                                        self.ui.put(("warn",f"任务 #{j.id}  {j.instrument}\n{j.note or LABELS[j.state]}"))
                            self.ui.put(("view",snap))
                            last=snap
                except (Review,NeedsLogin,ValueError) as exc:
                    if not login_open:
                        close_browser()
                    self.message=str(exc).splitlines()[0] or "操作未完成"
                    snap=(self.q.all(),self.q.log(),self.message,self.running)
                    self.ui.put(("view",snap))
                    last=snap
                    self.ui.put(("warn",str(exc)))
                except Exception as exc:
                    self.running=False
                    if not login_open:
                        close_browser()
                    self.message="操作未完成，请核对网页和设置"
                    snap=(self.q.all(),self.q.log(),self.message,self.running)
                    self.ui.put(("view",snap))
                    last=snap
                    self.ui.put(("warn","操作未完成，已暂停。请检查网页和设置。"+type(exc).__name__))
        except Exception as exc:
            self.ui.put(("view", ([], [], "初始化失败，请检查配置后重启", False)))
            self.ui.put(("warn",f"初始化失败。请检查 config/site.json 和本地数据。\n{type(exc).__name__}: {exc}"))
        finally:
            close_browser()
            self.q.close()


class App:
    def __init__(self,school):
        _enable_hidpi()
        self.root=r=tk.Tk()
        r.title(f"{APP_NAME} {APP_VERSION}  ·  中山大学" if school else f"{APP_NAME} {APP_VERSION}  ·  离线演示")
        sw,sh=r.winfo_screenwidth(),r.winfo_screenheight()
        r.geometry(f"{min(1160,max(960,sw-80))}x{min(800,max(660,sh-90))}")
        r.minsize(min(1020,max(880,sw-80)),min(660,max(580,sh-90)))

        BG="#eef3f7"
        CARD="#ffffff"
        BORDER="#d6e2ec"
        BRAND="#00584e"
        BRAND_HOVER="#00443c"
        BRAND_LIGHT="#e6f4f1"
        TEXT="#163245"
        MUTED="#5a7284"

        style=ttk.Style()
        style.theme_use("clam")
        r.option_add("*Font", ("Microsoft YaHei UI",10))
        r.configure(bg=BG)

        style.configure(".",font=("Microsoft YaHei UI",10),background=BG,foreground=TEXT)
        style.configure("TFrame",background=BG)
        style.configure("Card.TFrame",background=CARD)
        style.configure("Card.TLabel",background=CARD,foreground=TEXT)
        style.configure("CardMuted.TLabel",background=CARD,foreground=MUTED,font=("Microsoft YaHei UI",9))
        style.configure("CardTitle.TLabel",background=CARD,foreground=BRAND,font=("Microsoft YaHei UI",10,"bold"))
        style.configure("Card.TCheckbutton",background=CARD,foreground=TEXT,font=("Microsoft YaHei UI",9))
        style.map("Card.TCheckbutton",
                  background=[("active",BRAND_LIGHT),("disabled",CARD)],
                  foreground=[("disabled","#a6b7c4")])
        style.configure("TEntry",fieldbackground="#f7fafc",bordercolor="#c6d6e2",lightcolor="#c6d6e2",
                        darkcolor="#c6d6e2",padding=(6,4))
        style.map("TEntry",bordercolor=[("focus",BRAND)],lightcolor=[("focus",BRAND)],fieldbackground=[("focus","#ffffff")])

        style.configure("TButton",padding=(10,5),background="#e8eff5",foreground=TEXT,
                        bordercolor="#cbd9e4",relief="flat",font=("Microsoft YaHei UI",9))
        style.map("TButton",background=[("active","#d7e4ef"),("pressed","#c9dae8")],
                  bordercolor=[("active","#a9c0d1")])
        style.configure("Go.TButton",padding=(12,5),background=BRAND,foreground="#ffffff",
                        bordercolor=BRAND,relief="flat",font=("Microsoft YaHei UI",9,"bold"))
        style.map("Go.TButton",background=[("active",BRAND_HOVER),("pressed","#003630")])
        style.configure("Soft.TButton",padding=(10,5),background=BRAND_LIGHT,foreground=BRAND,
                        bordercolor="#b4ddd6",relief="flat",font=("Microsoft YaHei UI",9,"bold"))
        style.map("Soft.TButton",background=[("active","#d2ece7"),("pressed","#bfe4dd")])
        style.configure("Warn.TButton",padding=(10,5),background="#fdf1ec",foreground="#a13c16",
                        bordercolor="#efc8b8",relief="flat",font=("Microsoft YaHei UI",9))
        style.map("Warn.TButton",background=[("active","#f9e1d7"),("pressed","#f4d0c1")])

        style.configure("Treeview",background="#ffffff",fieldbackground="#ffffff",foreground=TEXT,
                        rowheight=28,borderwidth=0,font=("Microsoft YaHei UI",9))
        style.configure("Treeview.Heading",background="#e6eff6",foreground="#1a3b50",
                        relief="flat",padding=(8,6),font=("Microsoft YaHei UI",9,"bold"))
        style.map("Treeview.Heading",background=[("active","#d8e7f2")])
        style.map("Treeview",background=[("selected","#d4ede9")],foreground=[("selected","#00423b")])
        style.configure("Vertical.TScrollbar",background="#d6e2ec",troughcolor="#f3f7fa",bordercolor="#f3f7fa",arrowcolor="#5a7284")

        self.school,self.edit=school,0
        self.tasks={}
        self.is_running=False
        self.in_tray=False
        self.history_logs=[]
        self.live_logs=[]
        self.tray_events=queue.Queue()
        self.tray=TrayIcon(lambda:self.tray_events.put("show"),lambda:self.tray_events.put("exit"),
                           PRIVATE,title=f"{APP_NAME} {APP_VERSION}")
        if os.name=="nt":
            ico=ensure_icon_file(PRIVATE)
            if ico:
                try:
                    r.iconbitmap(ico)
                except Exception:
                    pass
        self.worker=Worker(school)
        self.fields={}
        now=datetime.fromtimestamp(self.worker.clock(),CN)
        default_times="09:00-12:00"
        self.days=[tk.BooleanVar(value=i>now.weekday() or (i==now.weekday() and now.strftime("%H:%M")<default_times[:5]))
                   for i in range(7)]
        self.day_buttons=[]
        self.calendar_day=None
        self.period=tk.StringVar()
        self.marker=tk.StringVar()
        self.note=tk.StringVar(value="正在读取任务…")
        self.head=tk.StringVar(value="中山大学共享平台" if school else "离线演示模式 · 不连接学校平台")
        self.clock=tk.StringVar()

        # Top brand header banner
        header=tk.Frame(r,bg=BRAND,padx=18,pady=9)
        header.pack(fill="x")
        title_box=tk.Frame(header,bg=BRAND)
        title_box.pack(side="left")
        tk.Label(title_box,text=APP_NAME,bg=BRAND,fg="#ffffff",
                 font=("Microsoft YaHei UI",14,"bold")).pack(side="left")
        tk.Label(title_box,text=APP_VERSION,bg="#0f766a",fg="#e0f7f4",
                 font=("Microsoft YaHei UI",8,"bold"),padx=7,pady=2).pack(side="left",padx=(10,0),pady=(2,0))
        tk.Label(title_box,textvariable=self.head,bg=BRAND,fg="#bce4de",
                 font=("Microsoft YaHei UI",9)).pack(side="left",padx=(14,0),pady=(2,0))
        clock_box=tk.Frame(header,bg="#00443c",padx=10,pady=3)
        clock_box.pack(side="right")
        tk.Label(clock_box,textvariable=self.clock,bg="#00443c",fg="#e7f7f4",
                 font=("Microsoft YaHei UI",9)).pack()

        # Footer Bar with Author & Version (packed before main area so it stays anchored on resize)
        footer=tk.Frame(r,bg="#e3ecf3",padx=18,pady=6)
        footer.pack(fill="x",side="bottom")
        tk.Label(footer,text="中山大学大型科研仪器开放共享平台桌面助手 · 自动化任务默认后台静默执行",
                 bg="#e3ecf3",fg=MUTED,font=("Microsoft YaHei UI",8)).pack(side="left")
        tk.Label(footer,text=f"作者：{APP_AUTHOR}    |    版本：{APP_VERSION}",
                 bg="#e3ecf3",fg="#29485c",font=("Microsoft YaHei UI",9,"bold")).pack(side="right")

        base=ttk.Frame(r,padding=(14,10,14,6))
        base.pack(fill="both",expand=True)

        def make_card(pad=(14,8),expand=False,pady=(0,8)):
            outer=tk.Frame(base,bg=CARD,highlightthickness=1,highlightbackground=BORDER,bd=0)
            outer.pack(fill="both" if expand else "x",expand=expand,pady=pady)
            inner=ttk.Frame(outer,style="Card.TFrame",padding=pad)
            inner.pack(fill="both",expand=True)
            return inner

        def btn(w,title,call,kind="TButton",side="left",padx=(0,6)):
            b=ttk.Button(w,text=title,command=call,style=kind)
            b.pack(side=side,padx=padx)
            return b

        # Card 1: Account & Auth
        auth_card=make_card(pad=(14,9))
        if school:
            ttk.Label(auth_card,text="账号认证",style="CardTitle.TLabel").pack(side="left",padx=(0,12))
            btn(auth_card,"微信扫码 / 统一认证",lambda:self.send("login"),"Soft.TButton")
            btn(auth_card,"移动端登录",lambda:self.send("mobile_login"),"Soft.TButton")
            tk.Frame(auth_card,bg=BORDER,width=1,height=22).pack(side="left",padx=(4,10))
            ttk.Label(auth_card,text="本人姓名 / 登录名",style="CardMuted.TLabel").pack(side="left")
            ttk.Entry(auth_card,width=15,textvariable=self.marker).pack(side="left",padx=(6,8))
            btn(auth_card,"验证并绑定",lambda:self.send("bind",self.marker.get()),"TButton")
            btn(auth_card,"试查仪器",lambda:self.send("search",(self.fields["instrument"].get().strip(),
                                                     self.fields["location"].get().strip())),"TButton",side="right",padx=(6,0))
        else:
            ttk.Label(auth_card,text="演示说明",style="CardTitle.TLabel").pack(side="left",padx=(0,10))
            ttk.Label(auth_card,text="演示数据独立保存。添加计划后点击「启动 / 续跑」，再按「下一时间点」逐步查看审核、开始和结束。",
                      style="CardMuted.TLabel").pack(side="left")

        # Card 2: Booking Form & Weekly Calendar
        form_card=make_card(pad=(14,10))
        form_head=ttk.Frame(form_card,style="Card.TFrame")
        form_head.pack(fill="x",pady=(0,8))
        ttk.Label(form_head,text="预约计划配置",style="CardTitle.TLabel").pack(side="left")
        tk.Label(form_head,textvariable=self.period,bg=BRAND_LIGHT,fg=BRAND,
                 font=("Microsoft YaHei UI",8,"bold"),padx=8,pady=2).pack(side="left",padx=(10,0))
        ttk.Label(form_head,text="课题、经费、实验项目和样品名称可留空自动匹配；多时段用逗号隔开（如 09:00-12:00,14:00-16:00）",
                  style="CardMuted.TLabel").pack(side="right")

        f=ttk.Frame(form_card,style="Card.TFrame")
        f.pack(fill="x")
        if school:
            rows=[[("instrument","仪器全名",""),("location","放置地点",""),("group","所属研究课题","")],
                  [("fund","选择经费项目",""),("project","实验项目",""),("purpose","使用用途","科研")],
                  [("sample","样品名称",""),("quantity","样品数量","1"),("times","时段",default_times)]]
        else:
            rows=[[("instrument","仪器全名","示例仪器"),("group","所属研究课题","示例课题组"),("fund","选择经费项目","演示经费")],
                  [("project","实验项目","性能测试"),("purpose","使用用途","科研"),("sample","样品名称","示例样品")],
                  [("quantity","样品数量","1"),("times","时段",default_times),None]]
        for i,row in enumerate(rows):
            for j,item in enumerate(row):
                if item is None:
                    continue
                key,label,default=item
                self.fields[key]=tk.StringVar(value=default)
                ttk.Label(f,text=label,style="Card.TLabel").grid(row=i,column=2*j,sticky="w",padx=(0,8),pady=4)
                ttk.Entry(f,textvariable=self.fields[key],width=20).grid(row=i,column=2*j+1,sticky="ew",padx=(0,16),pady=4)
                f.columnconfigure(2*j+1,weight=1)

        tk.Frame(form_card,bg="#eaf0f5",height=1).pack(fill="x",pady=(8,8))

        sched_bar=ttk.Frame(form_card,style="Card.TFrame")
        sched_bar.pack(fill="x")
        for var in self.days:
            day=ttk.Checkbutton(sched_bar,variable=var,style="Card.TCheckbutton")
            day.pack(side="left",padx=(0,5))
            self.day_buttons.append(day)

        act_box=ttk.Frame(sched_bar,style="Card.TFrame")
        act_box.pack(side="right")
        self.addbutton=btn(act_box,"添加计划",self.add,"Go.TButton")
        btn(act_box,"退出编辑",self.reset,"TButton")
        btn(act_box,"启动 / 续跑",self.run,"Go.TButton")
        btn(act_box,"暂停全部",lambda:self.send("stop"),"Warn.TButton")
        if school:
            btn(act_box,"同步预约状态",self.sync_and_run,"Go.TButton",padx=(0,0))
        else:
            btn(act_box,"下一时间点",lambda:self.send("advance"),"Go.TButton",padx=(0,0))

        # Card 3: Task Schedule Table & Controls
        table_card=make_card(pad=(14,10),expand=True)
        status_bar=ttk.Frame(table_card,style="Card.TFrame")
        status_bar.pack(fill="x",pady=(0,8))
        ttk.Label(status_bar,text="任务队列",style="CardTitle.TLabel").pack(side="left",padx=(0,10))
        self.status_dot=tk.Label(status_bar,text="●",bg=CARD,fg="#7b8f9e",font=("Microsoft YaHei UI",10))
        self.status_dot.pack(side="left",padx=(0,5))
        ttk.Label(status_bar,textvariable=self.note,style="Card.TLabel",foreground=BRAND).pack(side="left")

        tree_wrap=tk.Frame(table_card,bg=CARD,highlightthickness=1,highlightbackground="#dde7ef",bd=0)
        tree_wrap.pack(fill="both",expand=True,pady=(0,8))
        cols={"编号":54,"仪器":185,"预约日期":102,"实验时段":112,"订单号":150,"进度":126,"说明":250}
        self.table=ttk.Treeview(tree_wrap,columns=list(cols),show="headings",height=6,selectmode="browse")
        yscroll=ttk.Scrollbar(tree_wrap,orient="vertical",command=self.table.yview)
        self.table.configure(yscrollcommand=yscroll.set)
        for key,width in cols.items():
            self.table.heading(key,text=key)
            self.table.column(key,width=width,anchor="center" if key in ("编号","预约日期","实验时段") else "w",minwidth=44)
        self.table.pack(side="left",fill="both",expand=True)
        yscroll.pack(side="right",fill="y")
        self.table.tag_configure("odd",background="#f7fafc")
        self.table.tag_configure("done",foreground="#166534")
        self.table.tag_configure("confirm",foreground="#92400e",background="#fef7e6")
        self.table.tag_configure("bad",foreground="#b43818",background="#fdf2ef")
        self.table.tag_configure("busy",foreground="#00584e",background="#dff4f0")
        self.table.bind("<Double-1>",lambda e:self.control("edit"))

        ctrl_bar=ttk.Frame(table_card,style="Card.TFrame")
        ctrl_bar.pack(fill="x")
        for label,op in [("编辑","edit"),("暂停所选","pause"),("恢复核对","resume"),("删除本地计划","delete")]:
            btn(ctrl_bar,label,lambda op=op:self.control(op),"TButton")
        tk.Frame(ctrl_bar,bg=BORDER,width=1,height=22).pack(side="left",padx=(4,10))
        btn(ctrl_bar,"立即开始实验",lambda:self.control("start_now"),"Soft.TButton")
        btn(ctrl_bar,"主动结束实验",lambda:self.control("end_now"),"Soft.TButton")
        if school:
            btn(ctrl_bar,"载入模板",self.load_form,"TButton",side="right",padx=(6,0))
            btn(ctrl_bar,"保存模板",self.save_form,"TButton",side="right",padx=(6,0))

        # Card 4: Live & History Console
        log_outer=tk.Frame(base,bg="#0f2433",highlightthickness=1,highlightbackground="#1e3c52",bd=0)
        log_outer.pack(fill="x",pady=(0,6))
        log_head=tk.Frame(log_outer,bg="#153145",padx=12,pady=5)
        log_head.pack(fill="x")
        tk.Label(log_head,text="运行日志",bg="#153145",fg="#cce5f0",
                 font=("Microsoft YaHei UI",9,"bold")).pack(side="left")
        tk.Label(log_head,text="关闭程序或电脑休眠将中断定时操作 · 点击右上角关闭可最小化到托盘",
                 bg="#153145",fg="#7fa6be",font=("Microsoft YaHei UI",8)).pack(side="right")
        log_body=tk.Frame(log_outer,bg="#0f2433")
        log_body.pack(fill="x")
        self.logs=tk.Text(log_body,height=4,relief="flat",background="#0f2433",foreground="#d6e9f2",
                          insertbackground="#d6e9f2",selectbackground="#1f4e69",
                          font=("Consolas",9),padx=12,pady=6,state="disabled",wrap="none")
        log_scroll=ttk.Scrollbar(log_body,orient="vertical",command=self.logs.yview)
        self.logs.configure(yscrollcommand=log_scroll.set)
        self.logs.pack(side="left",fill="x",expand=True)
        log_scroll.pack(side="right",fill="y")

        r.protocol("WM_DELETE_WINDOW",self.close)
        if school:
            self.load_form(startup=True)
        self.worker.start()
        self.tick()
        r.mainloop()

    def send(self,op,arg=None):
        self.worker.jobs.put((op,arg))

    def form_values(self):
        spec={k:v.get().strip() for k,v in self.fields.items()}
        spec["weekdays"]=[i for i,v in enumerate(self.days) if v.get()]
        return spec

    def update_calendar(self,force=False):
        today=datetime.fromtimestamp(self.worker.clock(),CN).date()
        if not force and today==self.calendar_day:
            return
        self.calendar_day=today
        anchor=self.edit_date if self.edit else today
        self.monday=anchor-timedelta(days=anchor.weekday())
        self.sunday=self.monday+timedelta(days=6)
        self.period.set(f"编辑单日   {anchor}" if self.edit else f"本周   {self.monday}（周一）至 {self.sunday}（周日）")
        for i,button in enumerate(self.day_buttons):
            day=self.monday+timedelta(days=i)
            past=day<today
            if not self.edit and past and self.days[i].get():
                self.days[i].set(False)
            button.configure(text=f"周{'一二三四五六日'[i]}\n{day:%m/%d}",
                             state="disabled" if self.edit or past else "normal")

    def add(self):
        self.update_calendar()
        spec=self.form_values()
        if self.edit:
            spec.update(first=str(self.edit_date),last=str(self.edit_date))
        else:
            spec.update(first=str(self.monday),last=str(self.sunday))
            spec["weekdays"]=[i for i in spec["weekdays"] if i>=self.calendar_day.weekday()]
            if not spec["weekdays"]:
                return messagebox.showinfo("预约日期","请勾选本周今天或之后的日期。")
        self.send("add",(spec,self.edit))

    def save_form(self):
        if self.edit:
            return messagebox.showinfo("预约模板","请先点击「退出编辑」，再保存预约模板。")
        try:
            save_template(self.form_values())
        except OSError:
            return messagebox.showwarning("预约模板","无法保存模板，请检查本地数据目录的写入权限。")
        messagebox.showinfo("预约模板","已保存到本机，下次打开校内版会自动载入。未添加预约计划。")

    def load_form(self,startup=False):
        try:
            spec=json.loads((PRIVATE/"booking_template.json").read_text(encoding="utf-8"))
            days=spec["weekdays"]
            for key in BOOKING_INFO:
                spec.setdefault(key,"")
            if (not isinstance(days,list) or any(type(d) is not int or d not in range(7) for d in days)
                    or any(not isinstance(spec[k],str) for k in self.fields)):
                raise ValueError
        except FileNotFoundError:
            if not startup:
                messagebox.showinfo("预约模板","请先填写预约信息并点击「保存模板」。")
            return
        except (OSError,ValueError,KeyError,TypeError):
            return messagebox.showwarning("预约模板","无法读取本地模板，表单未更改。请核对后重新保存。")
        self.reset()
        for k,v in self.fields.items():
            v.set(spec[k])
        for i,v in enumerate(self.days):
            day=self.monday+timedelta(days=i)
            v.set(i in days and day>=self.calendar_day)

    def reset(self):
        if self.edit:
            for day,checked in zip(self.days,self.previous_days):
                day.set(checked)
        self.edit=0
        self.update_calendar(force=True)
        self.addbutton.configure(text="添加计划")

    def run(self):
        if self.school and not messagebox.askokcancel(
                "正式运行","将按列表中的时段依次提交预约，并按时开始、结束实验。请核对计划，确认仪器允许此操作、实验条件满足且费用已获授权。"):
            return
        self.send("run")

    def sync_and_run(self):
        if not messagebox.askokcancel(
                "同步预约状态","将进入学校预约记录同步当前仪器的预约状态到本地，并随后启动计划调度。确认继续吗？"):
            return
        self.send("sync",(self.fields["instrument"].get().strip(),self.form_values()))

    def control(self,op):
        sel=self.table.selection()
        if not sel:
            return
        t=self.tasks[int(sel[0])]
        if op=="edit":
            if t.state!="wait":
                return messagebox.showinfo("编辑","仅可编辑未提交计划。")
            if not self.edit:
                self.previous_days=[day.get() for day in self.days]
            self.edit=t.id
            self.addbutton.configure(text=f"保存 #{t.id}")
            v=t.values()
            a=datetime.fromtimestamp(t.begin,CN).date()
            v.update(times=v["start"]+"-"+v["end"])
            for k,x in self.fields.items():
                x.set(v.get(k,""))
            self.edit_date=a
            for i,d in enumerate(self.days):
                d.set(i==a.weekday())
            self.update_calendar(force=True)
        elif op=="delete":
            if t.state in FINAL | {"wait"}:
                prompt="仅删除本地计划，不会取消学校订单。继续吗？"
            else:
                order=f"（订单号 {t.oid}）" if t.oid else ""
                prompt=(f"任务 #{t.id} 当前状态为「{LABELS.get(t.state,t.state)}」{order}。\n"
                        "仅删除本地计划，不会自动取消学校平台订单。\n"
                        "若该订单已在学校平台取消或改由人工处理，可确认删除。继续吗？")
            if messagebox.askyesno("删除本地计划",prompt):
                if self.edit==t.id:
                    self.reset()
                self.send(op,t.id)
        elif op=="start_now":
            if not t.oid:
                return messagebox.showinfo("立即开始实验","该计划尚未生成订单号，无法开始实验。")
            if t.state in FINAL:
                return messagebox.showinfo("立即开始实验","该任务已结束。")
            if t.state=="active":
                return messagebox.showinfo("立即开始实验","该订单已在实验中，无需重复开始。")
            if t.state not in ("ready","pending"):
                return messagebox.showinfo("立即开始实验","仅可对「已预约」或「待审核」的订单执行立即开始实验。")
            if messagebox.askyesno(
                    "立即开始实验",
                    f"确定立即开始任务 #{t.id}「{t.instrument}」（单号 {t.oid}）吗？\n\n"
                    "将进入移动端订单详情页点击「开机」并核对开始回执。"):
                self.send("start_now",t.id)
        elif op=="end_now":
            if not t.oid:
                return messagebox.showinfo("主动结束实验","该计划尚未生成订单号，无法结束实验。")
            if t.state in FINAL:
                return messagebox.showinfo("主动结束实验","该任务已结束。")
            if t.state!="active":
                return messagebox.showinfo("主动结束实验","仅可对「实验中」的订单执行主动结束实验（请先同步预约状态确认已开机）。")
            if messagebox.askyesno(
                    "主动结束实验",
                    f"确定立即结束任务 #{t.id}「{t.instrument}」（单号 {t.oid}）吗？\n\n"
                    "将进入移动端订单详情页点击「关机」并核对结束回执。"):
                self.send("end_now",t.id)
        else:
            self.send(op,t.id)

    def task_note(self,t):
        if t.note:
            return t.note
        if t.state=="wait":
            return f"待开放 {fmt(t.release,'%m-%d %H:%M')}" if t.release else "启动后立即预约"
        if t.state=="pending":
            return f"待审核（下次核对 {fmt(t.due,'%H:%M')}）" if t.due else "等待审核"
        if t.state=="ready":
            return f"待开始（{fmt(t.begin,'%m-%d %H:%M')}）"
        if t.state=="active":
            return f"进行中（{fmt(t.finish,'%H:%M')} 结束）"
        if t.state=="confirm_fee":
            return "已完成待费用确认，待自动执行费用确认"
        return ""

    def render_logs(self):
        lines=self.live_logs[:15]+self.history_logs
        self.logs.configure(state="normal")
        self.logs.delete("1.0","end")
        self.logs.insert("1.0","\n".join(lines[:80]))
        self.logs.configure(state="disabled")

    def tray_tip(self):
        done_cnt=sum(t.state=="done" for t in self.tasks.values())
        state="运行中" if self.is_running else "已停止"
        return f"{APP_NAME} {APP_VERSION} · {state} · 已完成 {done_cnt}/{len(self.tasks)}"

    def minimize_to_tray(self,silent=False):
        balloon="" if silent else "已最小化到任务栏托盘，后台继续定时调度，点击图标可恢复窗口。"
        if self.tray.show(tip=self.tray_tip(),balloon=balloon):
            self.in_tray=True
            self.root.withdraw()
            trim_memory()
        else:
            self.root.iconify()

    def restore_from_tray(self):
        self.tray.hide()
        self.in_tray=False
        self.root.deiconify()
        try:
            self.root.state("normal")
        except Exception:
            pass
        self.root.lift()
        self.root.focus_force()
        if hasattr(self,"clock") and hasattr(self,"worker"):
            self.clock.set("北京时间   "+fmt(self.worker.clock()))
        if hasattr(self,"update_calendar"):
            try:
                self.update_calendar()
            except Exception:
                pass

    def tick(self):
        in_tray=getattr(self,"in_tray",False)
        if not in_tray:
            self.clock.set("北京时间   "+fmt(self.worker.clock()))
            self.update_calendar()
        while not self.tray_events.empty():
            ev=self.tray_events.get()
            if ev=="show":
                self.restore_from_tray()
            elif ev=="exit":
                self.restore_from_tray()
                if self.quit_app(confirm=True):
                    return
        while not self.worker.ui.empty():
            kind,v=self.worker.ui.get()
            if kind=="warn":
                if self.in_tray:
                    self.restore_from_tray()
                self.root.bell()
                messagebox.showwarning("预约助手",v)
            elif kind=="marker":
                self.marker.set(v)
            elif kind=="added":
                self.reset()
            elif kind=="progress":
                tid,msg,ts=v
                prefix=f"任务 #{tid}：" if tid else ""
                done_cnt=sum(t.state=="done" for t in self.tasks.values())
                self.note.set(f"{'运行中' if self.is_running else '执行中'}    ·    已完成 {done_cnt}/{len(self.tasks)}    ·    {prefix}{msg}")
                if hasattr(self,"status_dot"):
                    self.status_dot.configure(fg="#d97706")
                if tid and self.table.exists(str(tid)) and tid in self.tasks:
                    t=self.tasks[tid]
                    self.table.item(str(tid),values=(t.id,t.instrument,fmt(t.begin,"%Y-%m-%d"),
                        fmt(t.begin,"%H:%M")+"–"+fmt(t.finish,"%H:%M"),
                        t.oid or "—","执行中 · "+LABELS.get(t.state,t.state),msg),tags=("busy",))
                self.live_logs.insert(0,f"{ts}  {'#'+str(tid) if tid else '进度'}  {msg}")
                self.live_logs=self.live_logs[:15]
                self.render_logs()
                if self.in_tray:
                    self.tray.update_tip(self.tray_tip())
            elif kind=="view":
                tasks,logs,message,running=v
                self.is_running=running
                done_cnt=sum(t.state=="done" for t in tasks)
                self.note.set(f"{'运行中' if running else '已停止'}    ·    已完成 {done_cnt}/{len(tasks)}（共 {len(tasks)} 个时段）    ·    {message}")
                if hasattr(self,"status_dot"):
                    self.status_dot.configure(fg="#00897b" if running else "#7b8f9e")
                self.tasks={t.id:t for t in tasks}
                sel=self.table.selection()
                self.table.delete(*self.table.get_children())
                for i,t in enumerate(tasks):
                    row_tags=[]
                    if i%2:
                        row_tags.append("odd")
                    if t.paused or t.state in ("failed","fee"):
                        row_tags.append("bad")
                    elif t.state=="confirm_fee":
                        row_tags.append("confirm")
                    elif t.state=="done":
                        row_tags.append("done")
                    self.table.insert("","end",iid=str(t.id),values=(t.id,t.instrument,fmt(t.begin,"%Y-%m-%d"),
                        fmt(t.begin,"%H:%M")+"–"+fmt(t.finish,"%H:%M"),
                        t.oid or "—",("暂停 · " if t.paused else "")+LABELS.get(t.state,t.state),self.task_note(t)),
                        tags=tuple(row_tags))
                if sel and self.table.exists(sel[0]):
                    self.table.selection_set(sel[0])
                self.history_logs=logs
                self.render_logs()
                if self.in_tray:
                    self.tray.update_tip(self.tray_tip())
        self.root.after(500 if getattr(self,"in_tray",False) else 150,self.tick)

    def quit_app(self,confirm=True):
        if confirm and not messagebox.askokcancel("退出","退出后所有定时操作都会停止。确认退出吗？"):
            return False
        self.tray.hide()
        self.in_tray=False
        self.send("quit")
        self.root.withdraw()
        def wait():
            if self.worker.is_alive():
                self.root.after(200,wait)
            else:
                self.root.destroy()
        wait()
        return True

    def ask_close_action(self):
        choice={"value":"cancel"}
        dlg=tk.Toplevel(self.root)
        dlg.title(f"关闭 {APP_NAME} {APP_VERSION}")
        dlg.configure(bg="#ffffff")
        dlg.resizable(False,False)
        dlg.transient(self.root)

        body=ttk.Frame(dlg,style="Card.TFrame",padding=(22,18))
        body.pack(fill="both",expand=True)
        ttk.Label(body,text="请选择关闭方式",style="CardTitle.TLabel",
                  font=("Microsoft YaHei UI",11,"bold")).pack(anchor="w")
        ttk.Label(body,text="最小化到托盘后定时调度会继续在后台静默运行；\n彻底退出将停止所有定时预约、开始和结束操作。",
                  style="CardMuted.TLabel",justify="left").pack(anchor="w",pady=(8,16))

        def pick(val):
            choice["value"]=val
            dlg.destroy()

        btns=ttk.Frame(body,style="Card.TFrame")
        btns.pack(fill="x")
        tray_btn=ttk.Button(btns,text="最小化到托盘",style="Go.TButton",command=lambda:pick("tray"))
        tray_btn.pack(side="left",padx=(0,8))
        ttk.Button(btns,text="退出程序",style="Warn.TButton",command=lambda:pick("exit")).pack(side="left",padx=(0,8))
        ttk.Button(btns,text="取消",command=lambda:pick("cancel")).pack(side="right")

        dlg.protocol("WM_DELETE_WINDOW",lambda:pick("cancel"))
        dlg.bind("<Escape>",lambda e:pick("cancel"))
        dlg.bind("<Return>",lambda e:pick("tray"))
        dlg.update_idletasks()
        w,h=dlg.winfo_reqwidth(),dlg.winfo_reqheight()
        rx,ry=self.root.winfo_rootx(),self.root.winfo_rooty()
        rw,rh=self.root.winfo_width(),self.root.winfo_height()
        dlg.geometry(f"+{rx+max(0,(rw-w)//2)}+{ry+max(0,(rh-h)//2)}")
        dlg.grab_set()
        tray_btn.focus_set()
        self.root.wait_window(dlg)
        return choice["value"]

    def close(self):
        if self.tray.supported:
            action=self.ask_close_action()
            if action=="tray":
                self.minimize_to_tray()
            elif action=="exit":
                self.quit_app(confirm=False)
            return
        self.quit_app(confirm=True)
