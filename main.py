"""Entry point. Demo, validation and real browser profiles use separate storage."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from assistant.core import CN, Queue, Engine, Simulated, expand, FINAL
from assistant.session import PRIVATE


def example():
    first = datetime.now(CN).date()+timedelta(days=1)
    return dict(instrument="演示仪器", group="模拟组", fund="模拟经费", purpose="科研",
                project="测量", sample="样品", quantity="1", max_fee="0", first=str(first),
                last=str(first+timedelta(days=2)),weekdays=list(range(7)),times="09:00-12:00,14:00-16:00",
                ahead="1",open="08:00")


def demo():
    with TemporaryDirectory() as directory:
        q=Queue(Path(directory)/"test.db")
        try:
            tasks=expand(example())
            q.add(tasks)
            clock=min(t.release for t in tasks)
            e=Engine(q,Simulated(q),lambda:clock)
            for _ in range(250):
                due=[t.due for t in q.all() if not t.paused and t.state not in FINAL]
                if not due:
                    break
                clock=max(clock,min(due))
                e.next()
            for line in reversed(q.log(150)):
                print(line)
            n=sum(t.state=="done" for t in q.all())
            if n!=6:
                raise RuntimeError("offline demo failed")
            print("PASS | 3 dates, 6 reservations, 6 starts, 6 ends | simulated | no external requests")
        finally:
            q.close()


@contextmanager
def lock(mode):
    PRIVATE.mkdir(parents=True,exist_ok=True)
    with (PRIVATE/(mode+".lock")).open("a+b") as f:
        f.seek(0)
        try:
            import os
            if os.name=="nt":
                import msvcrt
                msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("请先关闭已在运行的同模式助手。")
        yield


def alert(message, title="仪器预约助手"):
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showwarning(title, message)
        root.destroy()
    except Exception:
        pass


if __name__=="__main__":
    p=argparse.ArgumentParser()
    m=p.add_mutually_exclusive_group()
    m.add_argument("--demo",action="store_true",help="offline accelerated self-test")
    m.add_argument("--school",action="store_true",help="school browser")
    args=p.parse_args()
    if args.demo:
        demo()
    else:
        from assistant.gui import App
        try:
            with lock("school" if args.school else "demo"):
                App(args.school)
        except SystemExit as exc:
            if exc.code and isinstance(exc.code, str):
                alert(exc.code)
            raise
