"""Computer-side login. All browser operations stay on the worker thread."""
from pathlib import Path
from urllib.parse import urlsplit, unquote
import os
import re

HOME = 'https://sharing.sysu.edu.cn/home/#/home'
SERVICE = 'https://sharing.sysu.edu.cn/home/#/orderService'
MOBILE_HOME = 'https://sharing.sysu.edu.cn/mobile/#/'
MOBILE_LOGIN = 'https://sharing.sysu.edu.cn/mobile/#/pages/login/index'
MOBILE_RECORDS = 'https://sharing.sysu.edu.cn/mobile/#/pages/me/pages/orderRecord/index?type=1'
ROOT = Path(__file__).resolve().parents[1]
PRIVATE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "SYSU_Instrument_Assistant"


class NeedsLogin(Exception):
    pass


class Review(Exception):
    pass


def campus_url(url):
    try:
        u = urlsplit(url.strip())
        if (u.scheme == "https" and u.netloc.lower() == "sharing.sysu.edu.cn"
                and not re.search(r"(?i)(ticket|access_token|token|code|password|session|auth|key|sign)=", unquote(url))
                and not any(c in url for c in "\r\n\t\\")):
            return url.strip()
    except ValueError:
        pass
    raise Review("请使用学校共享平台的固定 https 地址，不要填写认证跳转链接。")


def check_page(page):
    if urlsplit(page.url).netloc.lower() != "sharing.sysu.edu.cn" or not page.url.startswith("https://"):
        raise NeedsLogin("请在独立窗口完成学校认证。")
    if page.locator("input[type=password]:visible").count() or page.get_by_text(
            re.compile(r"^(校内师生统一身份认证登录|请先登录|请登录后操作|登录已过期|重新登录)$")).filter(visible=True).count():
        raise NeedsLogin("学校会话未登录或已失效。请扫码或完成统一认证。")


def check_mobile_page(page):
    if urlsplit(page.url).netloc.lower() != "sharing.sysu.edu.cn" or not page.url.startswith("https://"):
        raise NeedsLogin("移动端会话未登录或已失效，请点击顶部「移动端登录」重新登录。")
    if "/pages/login" in page.url or page.locator("input[type=password]:visible").count() or page.get_by_text(
            re.compile(r"^(使用统一身份认证|请先登录|请登录后操作|登录已过期|重新登录)$")).filter(visible=True).count():
        raise NeedsLogin("移动端会话未登录或已失效，请点击顶部「移动端登录」重新登录。")


def wait_records(page, ready):
    from playwright.sync_api import TimeoutError as BrowserTimeout
    try:
        page.get_by_text("预约记录",exact=True).filter(visible=True).first.wait_for(timeout=8000)
        page.locator(ready).filter(visible=True).first.wait_for(timeout=15000)
    except BrowserTimeout:
        check_page(page)
        raise NeedsLogin("未找到预约记录列表。请进入「预约管理 → 预约记录」，或检查页面配置 records_ready。")
    check_page(page)


class Session:
    def __init__(self, directory=PRIVATE):
        self.directory = Path(directory)
        self.pw = self.ctx = self.login_tab = self.work = None
        self._headless = None

    def open(self, headless=True):
        if self.ctx and (self._headless is None or self._headless == headless):
            try:
                if self.ctx.pages:
                    return
            except Exception:
                pass
        self.close()
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise Review("请先运行 setup_browser.cmd 安装 Playwright。")
        self.pw = sync_playwright().start()
        for channel in ("msedge", "chrome", None):
            try:
                args = [
                    "--disable-save-password-bubble",
                    "--disable-extensions",
                    "--disable-background-networking",
                    "--disable-component-update",
                    "--disable-sync",
                    "--no-first-run",
                    "--mute-audio",
                ]
                if headless:
                    args.extend([
                        "--disable-gpu",
                        "--disable-software-rasterizer",
                        "--disable-features=Translate,BackForwardCache,MediaRouter,OptimizationHints",
                        "--renderer-process-limit=2",
                    ])
                opts = dict(
                    channel=channel,
                    headless=headless,
                    locale="zh-CN",
                    timezone_id="Asia/Shanghai",
                    accept_downloads=False,
                    args=args,
                )
                if headless:
                    opts["viewport"] = {"width": 1280, "height": 900}
                else:
                    opts["no_viewport"] = True
                self.ctx = self.pw.chromium.launch_persistent_context(
                    str(self.directory / 'browser'), **opts)
                self._headless = headless
                if headless:
                    self.ctx.route(
                        "**/*",
                        lambda route: route.abort() if route.request.resource_type in ("image", "media") else route.continue_(),
                    )
                self.ctx.set_default_timeout(5500)
                self.ctx.set_default_navigation_timeout(25000)
                self.login_tab = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
                return
            except Exception:
                continue
        self.close()
        raise Review("无法打开独立浏览器。请关闭重复运行的助手，或运行 setup_browser.cmd。")

    def login(self):
        self.open(headless=False)
        if self.login_tab.is_closed():
            self.login_tab = self.ctx.new_page()
        self.login_tab.goto(HOME, wait_until="domcontentloaded")
        self.login_tab.bring_to_front()

    def mobile_login(self):
        self.open(headless=False)
        if self.login_tab.is_closed():
            self.login_tab = self.ctx.new_page()
        self.login_tab.goto(MOBILE_LOGIN, wait_until="domcontentloaded")
        self.login_tab.bring_to_front()

    def records_tab(self, ready):
        if not self.ctx:
            raise NeedsLogin("请先点击微信扫码登录。")
        pending = None
        for page in [self.login_tab]+[p for p in reversed(self.ctx.pages) if p is not self.login_tab]:
            if page.is_closed() or not page.url.startswith("https://sharing.sysu.edu.cn/"):
                continue
            menu = page.get_by_text("预约记录", exact=True).filter(visible=True).count()
            if menu and page.locator(ready).filter(visible=True).count():
                check_page(page)
                return page
            if pending is None and (menu or "#/user" in page.url):
                pending = page
        if pending is not None:
            wait_records(pending, ready)
            return pending
        raise NeedsLogin("请在助手打开的浏览器中进入「用户中心 → 预约管理 → 预约记录」，等列表加载后再验证。")

    def goto(self, url, headless=None):
        if headless is None:
            headless = self._headless if (self.ctx and self._headless is not None) else True
        self.open(headless=headless)
        if self.work is None or self.work.is_closed():
            self.work = self.ctx.new_page()
        p = self.work
        target=campus_url(url)
        if p.url==target:
            p.reload(wait_until="domcontentloaded")
        else:
            p.goto(target, wait_until="domcontentloaded")
        check_page(p)
        return p

    def search(self, name, location=""):
        from playwright.sync_api import TimeoutError as BrowserTimeout
        p = self.goto(SERVICE)
        box = p.locator('.search-bar input[placeholder^="支持仪器名称"]').filter(visible=True).first
        box.wait_for(timeout=20000)
        # The initial unfiltered list can arrive after a fast keyword search.
        p.locator(".item-details:visible").first.wait_for(timeout=20000)
        p.locator(".el-loading-mask:visible").first.wait_for(state="hidden",timeout=15000)
        box.fill(name)
        p.locator(".search-bar .el-input-group__append button").filter(visible=True).first.click()
        p.wait_for_timeout(200)
        p.locator(".el-loading-mask:visible").first.wait_for(state="hidden",timeout=15000)
        # Match the anchor itself rather than accepting part of an instrument name.
        cards = p.locator(".item-details").filter(visible=True).filter(
            has=p.locator(".item-title a").filter(has_text=re.compile(r"^\s*"+re.escape(name)+r"\s*$")))
        try:
            cards.first.wait_for(timeout=16000)
        except BrowserTimeout:
            check_page(p)
            raise Review(f"未找到名称为「{name}」的仪器，请核对仪器全名。")
        p.wait_for_timeout(500)
        p.locator(".el-loading-mask:visible").first.wait_for(state="hidden",timeout=15000)
        check_page(p)
        p.bring_to_front()
        card = cards
        if location:
            room = re.compile(r"^\s*放置地点\s*[:：]\s*"+re.escape(location.strip())+r"\s*$")
            card = cards.filter(has=p.locator("p").filter(has_text=room))
        if card.count()!=1:
            choices = [re.sub(r"^\s*放置地点\s*[:：]\s*","",s).strip()
                       for s in cards.locator("p").filter(has_text=re.compile(r"^\s*放置地点\s*[:：]")).all_inner_texts()]
            raise Review("无法唯一确定仪器。请核对「放置地点」和仪器全名。\n"+"\n".join(choices))
        card.scroll_into_view_if_needed()
        return card

    @property
    def is_open(self):
        return bool(self.ctx or self.pw)

    def close(self):
        for obj, action in [(self.ctx, "close"), (self.pw, "stop")]:
            if obj:
                try:
                    getattr(obj, action)()
                except Exception:
                    pass
        self.ctx = self.pw = self.login_tab = self.work = None
        self._headless = None

