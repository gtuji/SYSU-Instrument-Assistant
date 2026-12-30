"""Visible-page adapter. Post-login selectors are configurable and must be checked locally."""
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from .core import RemoteOrder, at, fmt
from .session import ROOT, MOBILE_RECORDS, check_page, check_mobile_page, campus_url, wait_records, Review, NeedsLogin

CONFIG = ROOT/"config"/"site.json"
ACTIONS = {"start":("开始实验","开始试验","开机"),"end":("结束实验","结束试验","关机")}
SAMPLE_NAME = "input[placeholder^='样品名称'], textarea[placeholder^='样品名称']"
SAMPLE_QUANTITY = "input[placeholder='样品数量']"
BOOKING_CHOICES = (("所属研究课题","group"),("使用用途","purpose"),("选择经费项目","fund"))
SWIPER_NEXT = ".swiperContainer .swiper-button-next, .swiperContainer .el-icon-arrow-right, .swiper-button-next"


def load_config(path=CONFIG):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def wait_loading(scope, c, timeout=15000):
    sel = c.get("loading")
    if sel:
        scope.locator(sel).first.wait_for(state="hidden", timeout=timeout)


def parse_projects(raw):
    items = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
    return list(dict.fromkeys(items))


def parse_quote_total(text):
    cleaned = compact(text)
    if not any(k in cleaned for k in ("总价", "合计", "总计", "总费用", "总金额")):
        return None
    direct = re.fullmatch(r"(?:总价|合计|总计|总费用|总金额)[：:]?[￥¥]?(\d+(?:,\d{3})*(?:\.\d{1,2})?)元?", cleaned)
    if direct:
        return Decimal(direct[1].replace(",", ""))
    amounts = re.findall(r"[￥¥]?(\d+(?:,\d{3})*(?:\.\d{1,2})?)元", cleaned)
    if len(amounts) == 1:
        return Decimal(amounts[0].replace(",", ""))
    return None


SUCCESS_TEXT = re.compile(r"预约成功|提交成功|申请成功|操作成功")
ERROR_TEXT = re.compile(r"失败|错误|不足|不可|冲突|已被|超出|上限|无法|不能|禁止|无权限|过期|失效|已约|异常")


def page_success_text(page):
    for sel in (".el-message--success:visible", ".el-message-box:visible"):
        loc = page.locator(sel)
        if not loc.count():
            continue
        for item in loc.all():
            msg = item.inner_text().strip()
            if sel.startswith(".el-message--success") or item.locator(".el-icon-success").count() or SUCCESS_TEXT.search(msg):
                return msg or "预约成功"
    return ""


def page_error_text(page):
    err_toast = page.locator(".el-message--error:visible")
    if err_toast.count():
        msg = " ".join(x.strip() for x in err_toast.all_inner_texts() if x.strip())
        if msg:
            return msg
    boxes = page.locator(".el-message-box:visible")
    if boxes.count():
        for box in boxes.all():
            msg = box.inner_text().strip()
            if not msg or box.locator(".el-icon-success").count() or SUCCESS_TEXT.search(msg):
                continue
            if box.locator(".el-icon-error, .el-icon-warning").count() or ERROR_TEXT.search(msg):
                return msg
    return ""


def wait_booking_submit(page, quote, c):
    start_url = page.url
    wait_loading(page, c, timeout=12000)
    for _ in range(20):
        err = page_error_text(page)
        if err:
            raise Review(f"平台提示预约失败：{err}")
        if page_success_text(page):
            check_page(page)
            return
        if page.url != start_url or not quote.filter(visible=True).count():
            page.wait_for_timeout(350)
            wait_loading(page, c, timeout=12000)
            err = page_error_text(page)
            if err:
                raise Review(f"平台提示预约失败：{err}")
            check_page(page)
            return
        page.wait_for_timeout(120)
    wait_loading(page, c, timeout=12000)
    err = page_error_text(page)
    if err:
        raise Review(f"平台提示预约失败：{err}")
    check_page(page)


def unique(loc, label):
    shown = loc.filter(visible=True)
    if shown.count()!=1:
        raise Review(f"无法唯一定位「{label}」，请检查页面和配置。")
    return shown.first


def button(scope, names):
    rx = re.compile(r"^\s*(?:"+"|".join(map(re.escape,names))+r")\s*$")
    c = scope.locator('button,uni-button,[role=button],a,.el-button,.u-btn').filter(has_text=rx)
    if not c.filter(visible=True).count():
        c = scope.get_by_text(rx)
    b = unique(c," / ".join(names))
    if not b.is_enabled() or b.get_attribute("aria-disabled")=="true" or "disabled" in (b.get_attribute("class") or ""):
        raise Review("按钮不可用，未点击。")
    return b


def check_mobile_error_toast(page):
    for sel in (".uni-toast:visible", ".u-toast:visible"):
        toast = page.locator(sel)
        if toast.count():
            msg = " ".join(x.strip() for x in toast.all_inner_texts() if x.strip())
            if msg and "请求中" not in msg and not SUCCESS_TEXT.search(msg) and ERROR_TEXT.search(msg):
                raise Review(f"移动端提示操作失败：{msg}")


def wait_stable(loc, page, settle_ms=350, tries=12):
    prev = None
    for _ in range(tries):
        try:
            box = loc.bounding_box()
        except Exception:
            box = None
        if box and prev and all(abs(box[k] - prev[k]) < 1.0 for k in ("x", "y", "width", "height")):
            return
        prev = box
        page.wait_for_timeout(settle_ms)


def click_mobile_modal_confirm(page, timeout=8000):
    modal_sel = ".u-model:visible, .u-modal:visible, .uni-modal:visible"
    modals = page.locator(modal_sel)
    try:
        modals.first.wait_for(timeout=timeout)
    except Exception:
        return False
    for attempt in range(2):
        if not modals.count():
            return True
        modal = modals.first
        u_ok = modal.locator(".u-model__footer__button:visible").filter(
            has_text=re.compile(r"^\s*(?:确认|确定|OK)\s*$"))
        uni_ok = modal.locator(".uni-modal__btn_primary:visible")
        if u_ok.count() == 1:
            target = u_ok.first
        elif uni_ok.count() == 1:
            target = uni_ok.first
        else:
            target = button(modal, ("确认", "确定", "OK"))
        wait_stable(target, page, settle_ms=250, tries=6)
        target.scroll_into_view_if_needed()
        target.click(timeout=2500)
        page.wait_for_timeout(400)
        body_txt = page.inner_text("body") if page.locator("body").count() else ""
        if not modals.count() or "请求中" in body_txt:
            return True
        if attempt == 0:
            page.wait_for_timeout(300)
    return True


def handle_mobile_start_feedback(page):
    page.wait_for_timeout(600)
    modal_sel = ".uni-modal:visible, .u-model:visible, .u-modal:visible"
    modals = page.locator(modal_sel)
    if modals.count():
        modal = modals.first
        msg = modal.inner_text().strip()
        if re.search(r"失败|错误|故障|异常|不能|无法|未到|超时", msg):
            raise Review(f"移动端弹窗提示异常：{msg}")
        if re.search(r"开机|开始|确定|确认|是否", msg):
            click_mobile_modal_confirm(page, timeout=2500)
            page.wait_for_timeout(700)
    rx = re.compile(r"^\s*(?:" + "|".join(map(re.escape, ACTIONS["start"])) + r")\s*$")
    old_btn = page.locator("uni-page-body").locator("button,uni-button,[role=button],a,.el-button,.u-btn").filter(has_text=rx)
    for _ in range(30):
        check_mobile_error_toast(page)
        if not old_btn.filter(visible=True).count():
            break
        page.wait_for_timeout(500)
    check_mobile_page(page)


MOBILE_MODAL_ERR = re.compile(r"失败|错误|故障|异常|不能|无法|未到|超时|离线|无响应|蓝牙|小程序")


def handle_mobile_end_flow(page, detail_url, report):
    # Step 1 -> Step 2: wait for closeOrder page ("确定关机") or a direct confirm modal
    confirm_off = page.locator("uni-page-body").locator("button,uni-button,.u-btn").filter(
        has_text=re.compile(r"^\s*(?:确定关机|确认关机|确定锁屏下机|确认锁屏下机)\s*$"))
    modal_sel = ".u-model:visible, .u-modal:visible, .uni-modal:visible"
    for _ in range(24):
        check_mobile_error_toast(page)
        if confirm_off.filter(visible=True).count() or page.locator(modal_sel).count():
            break
        page.wait_for_timeout(300)

    if confirm_off.filter(visible=True).count():
        # closeOrder fetches consumables/detail asynchronously and shifts the button down ~30px;
        # wait for layout stability and retry clicking if the confirm modal does not open yet.
        page.wait_for_timeout(450)
        confirmed = False
        for attempt in range(3):
            if not confirm_off.filter(visible=True).count():
                confirmed = True
                break
            report("正在关机确认页点击「确定关机」…" if attempt == 0 else f"正在重试点击「确定关机」（第 {attempt + 1} 次）…")
            btn = unique(confirm_off, "确定关机")
            wait_stable(btn, page, settle_ms=350, tries=10)
            btn.scroll_into_view_if_needed()
            btn.click(timeout=2500)
            modal_shown = False
            for _ in range(10):
                check_mobile_error_toast(page)
                if page.locator(modal_sel).count():
                    modal_shown = True
                    break
                if "closeOrder" not in page.url or not confirm_off.filter(visible=True).count():
                    confirmed = True
                    break
                page.wait_for_timeout(250)
            if confirmed:
                break
            if modal_shown:
                m_txt = page.locator(modal_sel).first.inner_text().strip()
                if MOBILE_MODAL_ERR.search(m_txt):
                    raise Review(f"移动端无法完成关机：{m_txt}")
                if click_mobile_modal_confirm(page, timeout=3000):
                    report("已点击「确认」，正在等待关机成功提示…")
                    confirmed = True
                    break
            page.wait_for_timeout(400)
        if not confirmed:
            raise Review("点击「确定关机」后未弹出确认弹窗，请核对移动端页面。")
        page.wait_for_timeout(600)
        # Wait for "请求中..." to finish and handle the result modal ("关机成功" -> click "确认" -> history.back())
        left_close = False
        for _ in range(60):
            check_mobile_error_toast(page)
            modals = page.locator(modal_sel)
            for modal in modals.all():
                m_txt = modal.inner_text().strip()
                if not m_txt or re.search(r"确定关机吗|锁定电脑桌面", m_txt):
                    continue
                if MOBILE_MODAL_ERR.search(m_txt):
                    raise Review(f"移动端关机失败：{m_txt}")
                has_cancel = modal.locator(".u-model__footer__button:visible").filter(
                    has_text=re.compile(r"^\s*取消\s*$")).count() > 0
                if re.search(r"关机成功|关闭成功|下机成功|操作成功|成功|已完成", m_txt) or not has_cancel:
                    report("关机成功，正在点击结果弹窗「确认」…")
                    ok_btn = modal.locator(".u-model__footer__button:visible").filter(
                        has_text=re.compile(r"^\s*(?:确认|确定|OK)\s*$"))
                    target = ok_btn.first if ok_btn.count() == 1 else button(modal, ("确认", "确定", "OK"))
                    wait_stable(target, page, settle_ms=250, tries=6)
                    target.scroll_into_view_if_needed()
                    target.click(timeout=2500)
                    page.wait_for_timeout(800)
                    left_close = True
                    break
            if left_close:
                break
            body_txt = page.inner_text("body") if page.locator("body").count() else ""
            if "closeOrder" not in page.url and "请求中" not in body_txt:
                left_close = True
                break
            if "请求中" not in body_txt and not confirm_off.filter(visible=True).count():
                left_close = True
                break
            page.wait_for_timeout(500)
        if not left_close and confirm_off.filter(visible=True).count():
            raise Review("关机请求超时未完成，请核对移动端订单状态。")
    elif page.locator(modal_sel).count():
        report("正在弹窗点击「确认」执行关机…")
        click_mobile_modal_confirm(page, timeout=4000)
        rx = re.compile(r"^\s*(?:" + "|".join(map(re.escape, ACTIONS["end"])) + r")\s*$")
        old_btn = page.locator("uni-page-body").locator("button,uni-button,.u-btn").filter(has_text=rx)
        for _ in range(30):
            check_mobile_error_toast(page)
            if not old_btn.filter(visible=True).count():
                break
            page.wait_for_timeout(500)

    # Step 3: Fee confirmation on commonDetail ("确认费用" -> "确认无误" -> "确认")
    if detail_url:
        report("正在返回订单详情页检查「确认费用」…")
        if "commonDetail" not in page.url:
            page.goto(detail_url, wait_until="domcontentloaded")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(1200)
        check_mobile_page(page)
        fee_btn = page.locator("uni-page-body").locator("button,uni-button,.u-btn").filter(
            has_text=re.compile(r"^\s*(?:确认费用|费用确认)\s*$"))
        for _ in range(12):
            if fee_btn.filter(visible=True).count():
                break
            page.wait_for_timeout(400)
        if fee_btn.filter(visible=True).count():
            ok_opt = page.get_by_text("确认无误", exact=True).filter(visible=True)
            for attempt in range(2):
                report("正在点击「确认费用」…" if attempt == 0 else "正在重试点击「确认费用」…")
                fb = unique(fee_btn, "确认费用")
                wait_stable(fb, page, settle_ms=300, tries=8)
                fb.scroll_into_view_if_needed()
                fb.click(timeout=2500)
                try:
                    ok_opt.first.wait_for(timeout=3500)
                    break
                except Exception:
                    if attempt == 1:
                        raise Review("点击「确认费用」后未弹出「确认无误」选项，请人工核对费用。")
            report("正在选择「确认无误」…")
            wait_stable(ok_opt.first, page, settle_ms=250, tries=6)
            ok_opt.first.click(timeout=2500)
            page.wait_for_timeout(400)
            if not click_mobile_modal_confirm(page, timeout=8000):
                raise Review("点击「确认无误」后未弹出最终审核确认弹窗，请人工核对费用。")
            report("正在弹窗点击「确认」通过费用审核…")
            for _ in range(24):
                check_mobile_error_toast(page)
                if not fee_btn.filter(visible=True).count():
                    break
                page.wait_for_timeout(500)
    check_mobile_page(page)


def compact(s):
    return re.sub(r"\s+", "",s)


def form_box(page, key):
    label = re.compile(r"^\s*"+r"\s*".join(map(re.escape,key))+r"\s*[:：]?\s*$")
    boxes = page.locator(".el-form-item").filter(has=page.locator("label").filter(has_text=label))
    boxes.filter(visible=True).first.wait_for()
    return unique(boxes,key)


def check_booking_info(page, t):
    location = t.fields.get("location")
    if location:
        for value in (t.instrument,location):
            row = page.locator(".row").filter(has=page.get_by_text(value,exact=True))
            row.filter(visible=True).first.wait_for(timeout=8000)


def check_booking_date(page,t):
    day=unique(page.locator(".swiperContainer .item.active"),"当前选中日期")
    if day.get_by_text(t.values()["date"],exact=True).filter(visible=True).count()!=1:
        raise Review("网页选中的日期与计划不一致。")


def check_booking_form(page,t):
    check_booking_info(page,t)
    check_booking_date(page,t)
    values=t.values()
    time_range=unique(page.locator(".selectedTimeContainer"),"选中时间段").inner_text()
    expected="{date} {start} ~ {date} {end}".format_map(values)
    actual=re.sub(r"^选中时间段[:：]", "", compact(time_range))
    if actual!=compact(expected):
        raise Review("网页选中的完整时段与计划不一致。")
    for label,key in BOOKING_CHOICES:
        selected=unique(form_box(page,label).locator(".el-select input"),label)
        actual=selected.input_value().strip()
        if values[key]:
            if actual!=values[key]:
                raise Review(f"网页上的「{label}」与计划不一致。")
        elif not actual:
            raise Review(f"网页上的「{label}」未选中任何值，请手动填写。")
    project=form_box(page,"实验项目")
    options=project.locator("label.el-checkbox:visible")
    checked=[option for option in options.all() if option.locator("input[type=checkbox]").is_checked()]
    wanted=parse_projects(values["project"])
    if wanted:
        if len(checked)!=len(wanted) or any(
                sum(option.get_by_text(name,exact=True).count()==1 for option in checked)!=1 for name in wanted):
            raise Review("网页勾选的实验项目与计划不一致。")
    elif len(checked)!=1:
        raise Review("网页未选中唯一实验项目，请手动填写「实验项目」。")
    name=unique(page.locator(SAMPLE_NAME),"样品名称").input_value().strip() or "通用样品"
    if name!=(values["sample"] or "通用样品"):
        raise Review("网页上的样品名称与计划不一致。")
    quantity=unique(page.locator(SAMPLE_QUANTITY),"样品数量").input_value().strip()
    if not quantity.isdecimal() or int(quantity)!=int(values["quantity"]):
        raise Review("网页上的样品数量与计划不一致。")


def check_account(page, marker):
    from playwright.sync_api import TimeoutError as BrowserTimeout
    # On the SYSU profile, an applicant in the order list need not be the signed-in user.
    name = re.escape(marker)
    profile = re.compile(rf"^\s*(?:{name}\s*[,，]\s*欢迎您\s*[!！]?|登录名\s*[:：]\s*{name})\s*$")
    account = page.get_by_text(profile)
    if "#/user" not in page.url:
        # Older records pages display the full name as a separate element.
        account = account.or_(page.get_by_text(marker, exact=True))
    try:
        account.filter(visible=True).first.wait_for(timeout=8000)
    except BrowserTimeout:
        check_page(page)
        raise NeedsLogin("账号未匹配。请填写头像下方“，欢迎您！”前的完整姓名，或“登录名：”后的完整内容。")


def normalize_date_text(text):
    return compact(text).replace("年","-").replace("月","-").replace("日","").replace("/","-")


def matches(text,t):
    day=fmt(t.begin,"%Y-%m-%d")
    a,b=fmt(t.begin,"%H:%M"),fmt(t.finish,"%H:%M")
    s=normalize_date_text(text)
    return (compact(t.instrument) in s and
            bool(re.search(r"(?<!\d)"+day+r"(?:至|时间[：:]?)?"+a+r"(?::00)?[-—~～至]+(?:"+day+r")?"+b+r"(?::00)?(?![:\d])",s)))


def parse_intervals(text, day):
    s = normalize_date_text(text)
    pattern = r"(?<!\d)" + re.escape(day) + r"(?:至|时间[：:]?)?(\d{2}:\d{2})(?::\d{2})?[-—~～至]+(?:" + re.escape(day) + r")?(\d{2}:\d{2})(?::\d{2})?(?![:\d])"
    intervals = []
    for a, b in re.findall(pattern, s):
        try:
            start, end = at(day, a), at(day, b)
        except ValueError:
            continue
        if end > start:
            intervals.append((start, end))
    return intervals


def parse_any_interval(text):
    s = normalize_date_text(text)
    m = re.search(
        r"(?<!\d)(\d{4}-\d{1,2}-\d{1,2})(?:至|时间[：:]?)?(\d{2}:\d{2})(?::\d{2})?"
        r"[-—~～至]+(?:\1)?(\d{2}:\d{2})(?::\d{2})?(?![:\d])",
        s,
    )
    if not m:
        return 0, 0
    try:
        day = date(*map(int, m.group(1).split("-"))).isoformat()
        start, end = at(day, m.group(2)), at(day, m.group(3))
    except ValueError:
        return 0, 0
    return (start, end) if end > start else (0, 0)


def parse_number(text,c):
    ids=set(re.findall(c["number_pattern"], text))
    if len(ids)!=1 or not isinstance(next(iter(ids)),str):
        raise Review("无法唯一识别预约单号。")
    return ids.pop()


def status_of(text,c):
    words={w.strip() for w in re.split(r"[\s：:]+",text)}
    found=[k for k,vs in c["status"].items() if words.intersection(vs)]
    if "done" in found and words.intersection({"费用确认", "确认费用"}):
        other = [k for k in found if k not in ("done", "fee")]
        if not other:
            return "confirm_fee"
    if len(found)!=1:
        raise Review("预约状态不明确，请在学校页面核实。")
    return found[0]


def optional_status(text, c):
    try:
        return status_of(text, c)
    except Review:
        return ""


def check_same_day_conflict(text, t, c):
    day = t.values()["date"]
    s = normalize_date_text(text)
    if compact(t.instrument) not in s or day not in s:
        return
    if optional_status(text, c) == "failed":
        return
    intervals = parse_intervals(text, day)
    if not intervals:
        raise Review("同日已有记录，时段格式不明，请核对订单。")
    if any(b < t.finish and t.begin < e for b, e in intervals):
        raise Review("同名仪器当天已有重叠时段记录，请核对后再操作。")


def verify_summary(text,cost,t,asset=""):
    f=t.fields
    if not matches(text,t) or any(compact(x) not in compact(text) for x in
                                  (asset,f["group"],f["fund"],f["project"],f["purpose"],f["sample"] or "通用样品")):
        raise Review("确认页上的仪器、预约时段或实验信息不完整。未提交。")
    if not re.search(r"(?:样品数量|数量)[:：]?"+re.escape(f["quantity"])+r"(?![\d.])",compact(text)):
        raise Review("无法核对样品数量。")
    if f.get("max_fee"):
        amount = re.fullmatch(r"(?:合计|总计|总费用|总金额)?[：:]?[￥¥]?(\d+(?:\.\d{1,2})?)元?",compact(cost))
        if not amount or Decimal(amount[1])>Decimal(f["max_fee"]):
            raise Review("无法核实费用，或超过该笔预约的费用上限。")


def slots(t,minutes):
    if minutes<=0 or (t.finish-t.begin)%(60*minutes):
        raise Review("时段与预约最小时间单位不符。")
    for x in range(t.begin,t.finish,60*minutes):
        yield fmt(x,"%H:%M"),fmt(x+60*minutes,"%H:%M")


def is_pending_start_card(text):
    return bool(re.search(r"(?:^|[\s：:])(?:待进行|进行中|实验中|使用中|待申请人确认|费用确认|确认费用)(?:$|[\s：:])", text))


def step_label(step, t):
    op, *args = step
    vals = t.values()
    if op == "slots":
        return f"选择时段 {vals['start']}-{vals['end']}"
    if op == "pick":
        return f"选择日期 {vals['date']}"
    if op == "fill":
        if "样品名称" in args[0]:
            return "填写样品名称"
        if "样品数量" in args[0]:
            return "填写样品数量"
        return "填写表单项"
    if op in ("choose", "field", "select"):
        return f"设置「{args[0]}」"
    if op == "next":
        return f"点击「{args[0]}」"
    return op


class Platform:
    def __init__(self,session,config,progress=None):
        self.session,self.c = session,config
        self._progress = progress or (lambda msg, tid=0: None)
        self.current_task_id = 0
        self.row = self.page = None

    def report(self, msg, tid=None):
        self._progress(msg, self.current_task_id if tid is None else tid)

    def bind(self, marker):
        marker = marker.strip()
        if not marker:
            raise NeedsLogin("请先填写预约记录页上的本人姓名或登录名。")
        p = self.session.records_tab(self.c["records_ready"])
        link=campus_url(p.url)
        check_account(p, marker)
        old = self.c["records_url"],self.c["account_marker"]
        self.c["records_url"],self.c["account_marker"] = link, marker
        try:
            self.verify()
        except Exception:
            self.c["records_url"],self.c["account_marker"] = old
            raise

    def verify(self):
        c = self.c
        if not c["records_url"] or not c["account_marker"]:
            raise NeedsLogin("请先登录，在预约记录页绑定本人账号。")
        self.page=None
        p=self.session.goto(c["records_url"])
        self.page=p
        wait_records(p, c["records_ready"])
        check_account(p, c["account_marker"])
        check_page(p)
        return p

    def fetch_records(self, instruments, max_pages=50):
        from playwright.sync_api import expect
        names = sorted({x.strip() for x in instruments if x and x.strip()}, key=len, reverse=True)
        if not names:
            return []
        try:
            self.report("正在进入预约记录页并核验登录…", 0)
            p = self.verify()
            c = self.c
            records = []
            seen = set()

            def collect(texts):
                for text in texts:
                    s = normalize_date_text(text)
                    matched = next((name for name in names if compact(name) in s), "")
                    if not matched:
                        continue
                    try:
                        oid = parse_number(text, c)
                        st = status_of(text, c)
                    except Review:
                        continue
                    if oid in seen:
                        continue
                    seen.add(oid)
                    begin, finish = parse_any_interval(text)
                    records.append(RemoteOrder(oid=oid, instrument=matched, begin=begin, finish=finish, status=st))

            if c.get("verify_booking_form"):
                cards = p.locator(".list .el-card:visible")
                empty = p.get_by_text(re.compile(r"^(暂无数据|暂无记录|没有数据)$")).filter(visible=True)
                if c.get("empty"):
                    empty = empty.or_(p.locator(c["empty"]).filter(visible=True))
                for page_idx in range(max_pages):
                    self.report(f"正在扫描预约记录第 {page_idx + 1} 页…", 0)
                    cards.or_(empty).first.wait_for(timeout=12000)
                    wait_loading(p, c)
                    check_page(p)
                    texts = cards.all_inner_texts()
                    collect(texts)
                    self.report(f"已扫描第 {page_idx + 1} 页（累计匹配 {len(records)} 条）", 0)
                    if not texts or not is_pending_start_card(texts[-1]):
                        break
                    nxt = p.locator("button.btn-next:visible:enabled:not(.is-disabled)")
                    if not nxt.count() or page_idx + 1 >= max_pages:
                        break
                    self.report(f"第 {page_idx + 1} 页末项为待进行/进行中，正在翻至第 {page_idx + 2} 页…", 0)
                    unique(nxt, "预约记录下一页").click()
                    expect(cards.first).not_to_have_text(texts[0], use_inner_text=True, timeout=12000)
            else:
                rows = p.locator(c["row"]).filter(visible=True)
                empty = p.locator(c["empty"]).filter(visible=True)
                rows.or_(empty).first.wait_for(timeout=12000)
                wait_loading(p, c)
                check_page(p)
                collect(rows.all_inner_texts())
            return records
        except Exception:
            if self.page and not self.page.is_closed():
                check_page(self.page)
            raise

    def lookup(self,t):
        try:
            return self._lookup(t)
        except Exception:
            if self.page and not self.page.is_closed():
                check_page(self.page)
            raise

    def _lookup(self,t):
        self.row = None
        c=self.c
        if c.get("verify_booking_form") and t.state=="wait" and not t.oid and not c.get("check_before_book"):
            # Skip scanning historical records before booking; the booking page checks login, info and slot availability.
            if not c["records_url"] or not c["account_marker"]:
                raise NeedsLogin("请先登录，在预约记录页绑定本人账号。")
            return None
        p=self.verify()
        self.page = p
        if c.get("verify_booking_form"):
            result = self.lookup_cards(p, t)
            if t.state in ("start", "end", "fee_submit") and result:
                retries = int(c.get("power_receipt_retries", 3))
                wait_ms = int(c.get("power_receipt_interval_ms", 5000))
                for attempt in range(1, retries + 1):
                    _, st = result
                    if t.state == "start":
                        settled = (st == "active")
                    elif t.state == "end":
                        settled = (st in ("done", "fee", "failed", "confirm_fee"))
                    else:
                        settled = (st in ("done", "fee", "failed"))
                    if settled:
                        break
                    self.report(f"状态尚未切换，等待后第 {attempt}/{retries} 次复核回执…")
                    p.wait_for_timeout(wait_ms)
                    p = self.verify()
                    result = self.lookup_cards(p, t)
                    if not result:
                        break
            return result
        rows=p.locator(c["row"]).filter(visible=True)
        empty=p.locator(c["empty"]).filter(visible=True)
        rows.or_(empty).first.wait_for(timeout=12000)
        wait_loading(p, c)
        check_page(p)
        if not rows.count() and (not empty.count() or not re.search("暂无|无记录|没有",empty.first.inner_text())):
            raise Review("未确认订单列表已加载。")
        hits=[]
        for row in rows.all():
            text=row.inner_text()
            if t.oid and not re.search(r"(?<![\w-])"+re.escape(t.oid)+r"(?![\w-])",text,re.ASCII):
                continue
            if matches(text,t):
                st = status_of(text, c)
                if not t.oid and st == "failed":
                    continue
                hits.append((row,text,st))
            elif not t.oid:
                check_same_day_conflict(text, t, c)
        if not hits:
            if p.locator("button.btn-next:visible:enabled:not(.is-disabled)").count():
                raise Review("订单存在下一页，请将预约记录筛选到单页后再核对。")
            return None
        if len(hits)!=1:
            raise Review("发现多条匹配订单，请人工核对。")
        self.row,text,st=hits[0]
        return parse_number(text,c),st

    def lookup_cards(self,p,t):
        from playwright.sync_api import expect
        self.row = None
        cards=p.locator(".list .el-card:visible")
        empty=p.get_by_text(re.compile(r"^(暂无数据|暂无记录|没有数据)$")).filter(visible=True)
        if self.c.get("empty"):
            empty = empty.or_(p.locator(self.c["empty"]).filter(visible=True))
        max_pages = 1 if (t.state=="wait" and not t.oid) else 50
        for page_idx in range(max_pages):
            self.report(f"正在核对预约记录第 {page_idx + 1} 页…")
            cards.or_(empty).first.wait_for(timeout=12000)
            wait_loading(p, self.c)
            check_page(p)
            texts=cards.all_inner_texts()
            page_hits=[]
            for i,text in enumerate(texts):
                if t.oid and not re.search(r"(?<![\w-])"+re.escape(t.oid)+r"(?![\w-])",text,re.ASCII):
                    continue
                if matches(text,t):
                    st = status_of(text,self.c)
                    if not t.oid and st == "failed":
                        continue
                    result=parse_number(text,self.c),st
                    if t.oid or t.state=="wait":
                        self.row=cards.nth(i)
                        return result
                    page_hits.append((result, i))
                elif not t.oid:
                    check_same_day_conflict(text, t, self.c)
            if page_hits:
                if len(page_hits)>1:
                    raise Review("找到多笔可能的预约回执，请人工核对。")
                result, hit_idx = page_hits[0]
                self.row = cards.nth(hit_idx)
                return result
            nxt=p.locator("button.btn-next:visible:enabled:not(.is-disabled)")
            if not nxt.count() or page_idx + 1 >= max_pages:
                return None
            if not texts:
                raise Review("预约记录未加载完成。")
            if t.state=="book" and not t.oid:
                last_text = texts[-1]
                if not is_pending_start_card(last_text):
                    if optional_status(last_text, self.c) in ("done", "failed") or page_idx + 1 >= 3:
                        return None
            elif t.oid and page_idx + 1 >= 10 and not is_pending_start_card(texts[-1]):
                return None
            unique(nxt,"预约记录下一页").click()
            expect(cards.first).not_to_have_text(texts[0],use_inner_text=True,timeout=12000)
        return None

    def prepare(self,t,action):
        try:
            return self._prepare(t,action)
        except Exception:
            if self.page and not self.page.is_closed():
                check_page(self.page)
            raise

    def _prepare_mobile_power(self, t, action):
        from playwright.sync_api import TimeoutError as BrowserTimeout
        c = self.c
        self.page = None
        url = c.get("mobile_records_url") or MOBILE_RECORDS
        action_label = "开机" if action == "start" else "关机"
        self.report(f"正在打开移动端预约记录查找单号 {t.oid}…")
        p = self.session.goto(url)
        self.page = p
        p.wait_for_timeout(1200)
        check_mobile_page(p)
        cards = p.locator("uni-view.list:visible").filter(has=p.locator(".top"))
        empty = p.get_by_text(re.compile(r"^(暂无数据|暂无记录|没有数据|暂无预约记录)$")).filter(visible=True)
        try:
            cards.or_(empty).first.wait_for(timeout=12000)
        except BrowserTimeout:
            check_mobile_page(p)
            has_life = False
            try:
                has_life = bool(p.evaluate("() => localStorage.getItem('lifeData')"))
            except Exception:
                pass
            if not has_life:
                raise NeedsLogin("移动端会话未登录或已失效，请点击顶部「移动端登录」重新登录。")
            raise Review("未加载出移动端预约记录，请核对移动端登录状态。")
        check_mobile_page(p)

        oid_rx = re.compile(r"(?<![\w-])" + re.escape(t.oid) + r"(?![\w-])", re.ASCII)
        target_card = None
        prev_count = -1
        for _ in range(8):
            texts = cards.all_inner_texts()
            for i, text in enumerate(texts):
                if oid_rx.search(text) and matches(text, t):
                    target_card = cards.nth(i)
                    break
            if target_card is not None or len(texts) == prev_count:
                break
            prev_count = len(texts)
            p.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            p.wait_for_timeout(900)
        if target_card is None:
            raise Review(f"在移动端预约记录中未找到单号 {t.oid}。")

        self.report(f"正在进入移动端订单详情准备{action_label}…")
        target_card.scroll_into_view_if_needed()
        target_card.click()
        scope = p.locator("uni-page-body").filter(visible=True).first
        for _ in range(25):
            if "commonDetail" in p.url and scope.count() and oid_rx.search(scope.inner_text()):
                break
            p.wait_for_timeout(300)
        p.wait_for_timeout(500)
        check_mobile_page(p)

        def guard():
            check_mobile_page(p)
            if not scope.count():
                raise Review("未加载出移动端订单详情页。")
            txt = scope.inner_text()
            if parse_number(txt, c) != t.oid or not matches(txt, t) or compact(c.get("asset", "")) not in compact(txt):
                raise Review("移动端订单详情与计划不符。")
            return button(scope, ACTIONS[action])

        detail_url = p.url
        guard()

        def click():
            self.report(f"正在移动端点击「{action_label}」…")
            guard().click(timeout=2500)
            if action == "end":
                handle_mobile_end_flow(p, detail_url, self.report)
            else:
                handle_mobile_start_feedback(p)

        return click

    def _prepare_pc_fee_confirm(self, t):
        c = self.c
        self.report(f"正在预约记录页定位订单 {t.oid} 准备费用确认…")
        if self.row is None or self.page is None or self.page.is_closed():
            found = self.lookup(t)
            if not found or self.row is None:
                raise Review("未在预约记录中定位到对应订单，无法执行费用确认。")
        p = self.page
        check_page(p)
        card_txt = self.row.inner_text()
        if parse_number(card_txt, c) != t.oid or not matches(card_txt, t):
            raise Review("订单卡片信息与计划不符，未执行费用确认。")
        card_fee_btn = button(self.row, ("费用确认", "确认费用"))
        self.report("正在进入订单费用确认详情页…")
        card_fee_btn.scroll_into_view_if_needed()
        card_fee_btn.click(timeout=2500)
        wait_loading(p, c, timeout=12000)
        p.wait_for_timeout(600)
        check_page(p)

        detail_fee_rx = re.compile(r"^\s*(?:费用确认|确认费用)\s*$")
        detail_fee_btns = p.locator("button, a, .el-button").filter(has_text=detail_fee_rx)
        dlg_sel = p.locator(".el-dialog:visible").filter(has_text=re.compile(r"扣费确认|费用明细确认|费用确认"))
        if not dlg_sel.count():
            detail_fee_btns.filter(visible=True).first.wait_for(timeout=12000)
            wait_loading(p, c, timeout=12000)
            body_txt = p.inner_text("body")
            if t.oid not in body_txt and not matches(body_txt, t):
                raise Review("费用确认详情页与计划订单不符。")
            detail_btn = unique(detail_fee_btns, "详情页费用确认")
            detail_btn.scroll_into_view_if_needed()
            detail_btn.click(timeout=2500)
            dlg_sel.first.wait_for(timeout=12000)

        def submit_button():
            check_page(p)
            dlg = unique(dlg_sel, "扣费确认弹窗")
            ok_radio = dlg.locator(".el-radio:visible").filter(has_text=re.compile(r"^\s*正确\s*$"))
            if ok_radio.count() == 1:
                ok_radio.first.click(timeout=2500)
            sub = dlg.locator("button, .el-button").filter(
                has_text=re.compile(r"^\s*(?:提\s*交|确\s*定|确\s*认)\s*$"))
            return unique(sub, "提交费用确认")

        submit_button()

        def click():
            self.report("正在「扣费确认」弹窗选择「正确」并提交…")
            submit_button().click(timeout=2500)
            wait_booking_submit(p, dlg_sel, c)

        return click

    def _prepare(self,t,action):
        c=self.c
        if action=="confirm_fee":
            return self._prepare_pc_fee_confirm(t)
        if action=="book":
            self.page = None
            if c["booking_url"]:
                self.report("正在打开预约页面…")
                p=self.session.goto(c["booking_url"])
            else:
                self.report(f"正在搜索仪器「{t.instrument}」…")
                card=self.session.search(t.instrument,t.fields.get("location",""))
                p=self.session.work
                self.report("正在进入仪器预约表单…")
                unique(card.locator("button.yqyy-btn"),"仪器预约").click()
            self.page=p
            p.wait_for_timeout(650)
            wait_loading(p, c)
            check_page(p)
            self.report("正在核对设备信息…")
            check_booking_info(p,t)
            total_steps = len(c["steps"])
            for idx, step in enumerate(c["steps"], 1):
                self.report(f"正在{step_label(step, t)}（{idx}/{total_steps}）…")
                self.form_step(p,t,step)
            if c.get("verify_booking_form"):
                self.report("正在核对整张表单并点击「提交预约」…")
                check_booking_form(p,t)
                submit=unique(p.get_by_role("button",name="提交预约",exact=True),"提交预约")
                if not submit.is_enabled():
                    raise Review("「提交预约」按钮不可用，请核对表单。")
                submit.click()
                self.report("正在核对预冻结费用详情与预约时段…")
                quote=p.locator(".el-dialog:visible").filter(has_text="预冻结费用详情")
                quote.first.wait_for(timeout=12000)

                def quote_button():
                    check_page(p)
                    dialog=unique(quote,"预冻结费用详情")
                    dialog.get_by_text("总价",exact=True).first.wait_for(timeout=12000)
                    wait_loading(dialog, c, timeout=12000)
                    expected="{date} {start} ~ {date} {end}".format_map(t.values())
                    unique(dialog.get_by_text(expected,exact=True),"预冻结费用时段")
                    return button(dialog,["确定预约"])

                quote_button()
                def confirm_quote():
                    self.report("正在点击「确定预约」并等待平台响应…")
                    quote_button().click(timeout=2500)
                    wait_booking_submit(p, quote, c)
                return confirm_quote
            def guard():
                check_page(p)
                check_booking_info(p,t)
                summary=p.locator(c["summary"])
                summary.first.wait_for()
                s=unique(summary,"预约摘要")
                verify_summary(s.inner_text(),unique(p.locator(c["fee"]),"总费用").inner_text(),t,c["asset"])
                if c["confirm"] not in ("确定预约","确认预约","提交预约"):
                    raise Review("不支持该提交按钮。")
                return button(p,[c["confirm"]])
        else:
            if c.get("mobile_power_control", True):
                return self._prepare_mobile_power(t, action)
            self.report(f"正在打开订单详情准备{'开始实验' if action=='start' else '结束实验'}…")
            if self.row is None or self.page is None or self.page.is_closed():
                found = self.lookup(t)
                if not found or self.row is None:
                    raise Review("未定位到对应订单记录，请人工核对。")
            p=self.page
            check_page(p)
            unique(self.row.locator(c["detail_button"]),"订单详情").click()
            scope=p.locator(c["detail"])
            scope.first.wait_for()
            def guard():
                check_page(p)
                s=unique(scope,"订单详情")
                txt=s.inner_text()
                if parse_number(txt,c)!=t.oid or not matches(txt,t) or compact(c["asset"]) not in compact(txt):
                    raise Review("订单详情与计划不符。")
                return button(s,ACTIONS[action])
        guard()

        def click():
            guard().click(timeout=2500)
            p.wait_for_timeout(700)
            wait_loading(p, c)
            check_page(p)
        return click

    def form_step(self,p,t,step):
        check_page(p)
        op,*args=step
        args=[value.format_map({**t.values(),"a":"{a}","b":"{b}"}) for value in args]
        key=args[0]
        if op=="next":
            if key not in ("下一步","费用预览","预览"):
                raise Review("不支持的步骤按钮。")
            button(p,[key]).click()
        elif op=="slots":
            verify_form=self.c.get("verify_booking_form")
            if verify_form:
                check_booking_date(p,t)
            items=[]
            for a,b in slots(t,int(key)):
                text=args[1].format(a=a,b=b)
                cell=p.locator(".pageContainer li").filter(has=p.get_by_text(text,exact=True))
                cell.first.wait_for()
                item=unique(cell,text)
                item.scroll_into_view_if_needed()
                classes=set((item.get_attribute("class") or "").split())
                if (not item.is_enabled() or
                        (verify_form and ("item" not in classes or classes-{"item","active"})) or
                        re.search("disable|unavailable|occupied|is-busy"," ".join(classes))):
                    raise Review(f"目标时段 {text} 不可约，请核对网页。")
                items.append((item,text))
            if verify_form:
                selected=p.locator(".pageContainer li.item.active:visible")
                already_selected=selected.count()
                if already_selected==0:
                    items[0][0].click()
                    if len(items)>1:
                        items[-1][0].click()
                    for _ in range(10):
                        if selected.count()==len(items):
                            break
                        p.wait_for_timeout(100)
                if selected.count()!=len(items) or any(
                        "active" not in (item.get_attribute("class") or "").split()
                        for item,_ in items):
                    if already_selected:
                        raise Review("网页已存在其他选中时段，请核对后再操作。")
                    raise Review("网页选中的半小时时段与计划不一致。")
            else:
                for item,_ in items:
                    item.click()
        elif op in ("fill","select","pick"):
            loc=p.locator(key)
            if op=="pick" and ".swiperContainer" in key and not loc.filter(visible=True).count():
                arrows = p.locator(SWIPER_NEXT).filter(visible=True)
                for _ in range(6):
                    if loc.filter(visible=True).count() or not arrows.count():
                        break
                    arrows.first.click()
                    p.wait_for_timeout(200)
            loc.first.wait_for()
            el=unique(loc,key)
            if op=="pick":
                if compact(el.inner_text())!=compact(args[1]):
                    raise Review("选项名称不符。")
                el.click()
                wait_loading(p, self.c)
            elif op=="select":
                el.select_option(label=args[1])
            else:
                if args[1]=="" and key==SAMPLE_NAME and el.input_value().strip() in ("","通用样品"):
                    pass
                else:
                    el.fill(args[1])
                    el.press("Tab")
        elif op in ("field","choose"):
            box=form_box(p,key)
            if op=="field":
                unique(box.locator("input,textarea"),key).fill(args[1])
            elif box.locator(".el-checkbox-group").count():
                options=box.locator("label.el-checkbox:visible").all()
                if not options:
                    raise Review("未在网页上找到可选的实验项目。")
                names=[opt.inner_text().strip() for opt in options]
                wanted=parse_projects(args[1])
                if not wanted:
                    checked_now=[opt for opt in options if opt.locator("input[type=checkbox]").is_checked()]
                    if len(options)==1:
                        if not checked_now:
                            options[0].click()
                    elif len(checked_now)==1:
                        pass
                    else:
                        raise Review("该仪器有多个实验项目，请填写「实验项目」：\n"+"\n".join(names))
                    checked=[opt for opt in options if opt.locator("input[type=checkbox]").is_checked()]
                    if len(checked)!=1:
                        raise Review("未能自动选中唯一实验项目，请填写「实验项目」：\n"+"\n".join(names))
                else:
                    missing=[name for name in wanted if box.locator("label.el-checkbox:visible").filter(
                        has=p.get_by_text(name,exact=True)).count()!=1]
                    if missing:
                        raise Review(f"网页的「实验项目」中未找到「{'、'.join(missing)}」。可选项目：\n"+"\n".join(names))
                    for option in options:
                        should_check=any(option.get_by_text(name,exact=True).count()==1 for name in wanted)
                        is_checked=option.locator("input[type=checkbox]").is_checked()
                        if should_check != is_checked:
                            option.click()
                    checked=[option for option in options if option.locator("input[type=checkbox]").is_checked()]
                    if len(checked)!=len(wanted) or any(
                            sum(option.get_by_text(name,exact=True).count()==1 for option in checked)!=1 for name in wanted):
                        raise Review("实验项目没有选中，请核对网页。")
            elif box.locator(".el-select input:visible").count():
                selected=unique(box.locator(".el-select input"),key)
                current=selected.input_value().strip()
                if not args[1]:
                    if current:
                        pass
                    else:
                        selected.click()
                        dropdown=p.locator(".el-select-dropdown:visible")
                        dropdown.first.wait_for()
                        p.wait_for_timeout(150)
                        wait_loading(p, self.c)
                        items=dropdown.locator(".el-select-dropdown__item:visible:not(.is-disabled)")
                        opts=items.all()
                        names=[o.inner_text().strip() for o in opts if o.inner_text().strip()]
                        if len(opts)==1:
                            opts[0].click()
                            p.wait_for_timeout(180)
                            wait_loading(p, self.c)
                            if not selected.input_value().strip():
                                raise Review(f"未能自动选中「{key}」，请手动填写。")
                        elif len(opts)>1:
                            p.keyboard.press("Escape")
                            raise Review(f"「{key}」有多个可选项，请手动填写：\n"+"\n".join(names))
                        else:
                            p.keyboard.press("Escape")
                            raise Review(f"网页的「{key}」中没有可选项，请核对页面。")
                elif current!=args[1]:
                    selected.click()
                    dropdown=p.locator(".el-select-dropdown:visible")
                    dropdown.first.wait_for()
                    p.wait_for_timeout(150)
                    wait_loading(p, self.c)
                    items=dropdown.locator(".el-select-dropdown__item:visible:not(.is-disabled)")
                    if items.count():
                        opt=items.filter(has=p.get_by_text(args[1],exact=True))
                        if opt.filter(visible=True).count()!=1:
                            names=[o.inner_text().strip() for o in items.all() if o.inner_text().strip()]
                            p.keyboard.press("Escape")
                            raise Review(f"网页的「{key}」中未找到「{args[1]}」。可选项：\n"+"\n".join(names))
                    else:
                        opt=dropdown.get_by_text(args[1],exact=True)
                        opt.first.wait_for()
                    unique(opt,key).click()
                    p.wait_for_timeout(180)
                    wait_loading(p, self.c)
                    if selected.input_value().strip()!=args[1]:
                        raise Review(f"未能核对「{key}」的选中值。")
            elif box.locator("select:visible").count():
                unique(box.locator("select"),key).select_option(label=args[1])
            elif box.get_by_text(args[1],exact=True).filter(visible=True).count():
                unique(box.get_by_text(args[1],exact=True),key).click()
            else:
                unique(box.locator(".el-select"),key).click()
                opt=p.locator(".el-select-dropdown:visible").get_by_text(args[1],exact=True)
                opt.first.wait_for()
                unique(opt,key).click()
                wait_loading(p, self.c)
        else:
            raise Review("不支持的表单操作。")
        p.wait_for_timeout(180)
