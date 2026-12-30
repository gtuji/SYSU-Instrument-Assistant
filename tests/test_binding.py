"""Use temporary browser pages with all requests intercepted locally."""
import unittest
from importlib.util import find_spec
from unittest.mock import Mock

from assistant.platform import Platform, load_config, check_booking_info, check_booking_form
from assistant.session import Session, NeedsLogin, Review
from assistant.core import expand
from main import example


@unittest.skipUnless(find_spec("playwright"), "需要校内模式的 Playwright 环境")
class Binding(unittest.TestCase):
    url = "https://sharing.sysu.edu.cn/home/#/user"
    records = "<aside>预约记录</aside><table><tr><th>预约时间</th></tr></table>"
    profile = "<div>测试甲，欢迎您！</div><div>登录名：U.123</div>"

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright, Error
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        for channel in ("msedge", "chrome", None):
            try:
                cls.browser = pw.chromium.launch(channel=channel)
                cls.addClassCleanup(cls.browser.close)
                return
            except Error:
                continue
        raise unittest.SkipTest("没有可启动的测试浏览器")

    def setUp(self):
        self.html = self.profile + self.records
        session = Session()
        session.ctx = self.browser.new_context()
        self.addCleanup(session.ctx.close)
        session.ctx.route("**/*", lambda route: route.fulfill(
            content_type="text/html; charset=utf-8", body=self.html))
        self.page = session.login_tab = session.ctx.new_page()
        self.page.goto(self.url)
        self.site = Platform(session, load_config())

    def test_delayed_table_and_recheck(self):
        self.page.set_content(self.profile + """<aside>预约记录</aside>
            <script>setTimeout(() => document.body.insertAdjacentHTML('beforeend',
            '<table><tr><th>预约时间</th></tr></table>'), 500)</script>""")
        self.site.bind(" 测试甲 ")
        self.assertIsNot(self.site.page, self.page)
        self.assertEqual(self.site.c["account_marker"], "测试甲")
        self.assertEqual(self.site.c["records_url"], self.url)
        self.site.verify()

    def test_login_name(self):
        self.site.bind("U.123")
        self.assertEqual(self.site.c["account_marker"], "U.123")

    def test_other_account_in_new_tab(self):
        self.html = self.records + "<div>测试甲乙，欢迎您！</div><div>申请人：<span>测试甲</span></div>"
        self.site.c.update(account_marker="原账号", records_url="https://sharing.sysu.edu.cn/old")
        with self.assertRaisesRegex(NeedsLogin, "账号未匹配"):
            self.site.bind("测试甲")
        self.assertEqual(self.site.c["account_marker"], "原账号")
        self.assertEqual(self.site.c["records_url"], "https://sharing.sysu.edu.cn/old")

    def test_empty_marker(self):
        with self.assertRaisesRegex(NeedsLogin, "请先填写"):
            self.site.bind("  ")

    def test_room_disambiguation(self):
        self.html = """<div class="search-bar"><input placeholder="支持仪器名称">
            <div class="el-input-group__append"><button>查找</button></div></div>"""
        for room in ("A211","A524-A525"):
            self.html+=f"""<div class="item-details"><p class="item-title"><a>逻辑分析仪</a></p>
                <p><span>放置地点：</span><span>{room}</span></p></div>"""
        search=self.site.session.search
        self.assertIn("A524-A525",search("逻辑分析仪","A524-A525").inner_text())
        for room in ("","A524"):
            with self.assertRaisesRegex(Review,"A211"):
                search("逻辑分析仪",room)

    def test_booking_form(self):
        spec=dict(example(),location="A524",
                  first="2027-01-01",last="2027-01-01",times="09:30-11:00",sample="")
        t=expand(spec)[0]
        html="""<div class="row"><span>示例仪器</span><span>A524</span></div>
            <div class="swiperContainer"><div class="item" onclick="this.classList.add('active')">
            <span>2027-01-01</span></div></div>
            <div class="pageContainer">
            <div class="selectedTimeContainer">选中时间段：</div>
            <ul>
            <li class="item" onclick="this.classList.add('active')"><span>09:30 ~ 10:00</span></li>
            <li class="item" onclick="this.dataset.clicked='yes'"><span>10:00 ~ 10:30</span></li>
            <li class="item" onclick="document.querySelectorAll('.pageContainer li')
                .forEach(el => el.classList.add('active'));
                document.querySelector('.selectedTimeContainer').textContent=
                '选中时间段：2027-01-01 09:30 ~ 2027-01-01 11:00'"><span>10:30 ~ 11:00</span></li>
            </ul></div>
            <div class="el-form-item"><label>预 约 人：</label><input readonly value="测试甲"></div>
            <div class="el-form-item"><label>联系方式：</label><input value="12345"></div>
            <div class="el-form-item"><label>实验项目：</label><div class="el-checkbox-group">
            <label class="el-checkbox"><input type="checkbox" checked><span>测量</span></label></div></div>
            <input placeholder="样品名称"><input type="number" placeholder="样品数量">
            <button onclick="document.querySelector('.el-dialog').hidden=false">提交预约</button>
            <div class="el-dialog" hidden>预冻结费用详情
            <p>2027-01-01 09:30 ~ 2027-01-01 11:00</p>
            <div class="el-table__footer-wrapper"><span>总价</span><span id="amount">10元</span></div>
            <button onclick="this.dataset.clicked='yes'">确定预约</button></div>"""
        for label,key in (("所属研究课题","group"),("使用用途","purpose"),("选择经费项目","fund")):
            html+=f"""<div class="el-form-item"><label>{label}：</label>
                <div class="el-select"><input readonly value="{spec[key]}"></div></div>"""
        self.page.set_content(html.replace("示例仪器",t.instrument))
        self.site.c["booking_url"]=self.url
        self.site.session=Mock()
        self.site.session.goto.return_value=self.page
        final=self.page.get_by_role("button",name="确定预约",exact=True)
        click=self.site.prepare(t,"book")
        self.assertEqual(self.page.locator(".pageContainer li.item.active").count(),3)
        self.assertEqual(self.page.locator(".pageContainer li[data-clicked]").count(),0)
        self.assertTrue(self.page.locator("input[type=checkbox]").is_checked())
        self.assertEqual(self.page.locator("input[placeholder='样品名称']").input_value(),"")
        self.assertEqual(self.page.locator("input[type=number]").input_value(),t.fields["quantity"])
        self.assertIsNone(final.get_attribute("data-clicked"))
        click()
        self.assertEqual(final.get_attribute("data-clicked"),"yes")
        quantity=self.page.locator("input[type=number]")
        quantity.fill("2")
        with self.assertRaisesRegex(Review,"样品数量"):
            check_booking_form(self.page,t)
        quantity.fill("1")
        self.page.locator(".selectedTimeContainer").evaluate(
            "element => element.textContent='选中时间段：2027-01-02 09:30 ~ 2027-01-02 10:00'")
        with self.assertRaisesRegex(Review,"完整时段"):
            check_booking_form(self.page,t)
        self.page.locator(".pageContainer li").nth(1).evaluate("element => element.className='item disable'")
        with self.assertRaisesRegex(Review,"不可约"):
            self.site.form_step(self.page,t,self.site.c["steps"][4])
        check_booking_info(self.page,t)

    def test_paginated_order_lookup(self):
        t=expand(dict(example(),instrument="示例仪器",first="2027-01-01",last="2027-01-01",
                      times="09:30-10:00"))[0]
        self.site.c["records_url"]=self.url
        self.site.c["account_marker"]="测试甲"
        self.site.verify=Mock(return_value=self.page)
        # Before booking (wait), skip scanning historical records completely
        self.assertIsNone(self.site.lookup(t))
        self.site.verify.assert_not_called()
        # After booking (book), if receipt is on page 1, stop immediately without clicking next
        t.state="book"
        self.page.set_content("""<div class="list"><div class="el-card">
            预约单号：12345\n示例仪器\n2027-01-01 09:30:00 ~ 2027-01-01 10:00:00\n待进行</div></div>
            <button class="btn-next" onclick="this.dataset.clicked='yes'">下一页</button>""")
        self.assertEqual(self.site.lookup(t),("12345","ready"))
        self.assertIsNotNone(self.site.row)
        self.assertIsNone(self.page.locator("button.btn-next").get_attribute("data-clicked"))
        # If receipt is on page 2, paginate and find it
        self.page.set_content("""<div class="list"><div class="el-card">上一笔其他订单</div></div>
            <button class="btn-next" onclick="document.querySelector('.el-card').innerText =
            '预约单号：12345\\n示例仪器\\n2027-01-01 09:30:00 ~ 2027-01-01 10:00:00\\n待进行';
            this.disabled=true">下一页</button>""")
        self.assertEqual(self.site.lookup(t),("12345","ready"))
        self.assertIsNotNone(self.site.row)

    def test_same_day_multi_slot_and_cancelled_lookup(self):
        t = expand(dict(example(), instrument="示例仪器", first="2027-01-01", last="2027-01-01",
                        times="14:00-16:00"))[0]
        self.site.c["check_before_book"] = True
        self.site.verify = Mock(return_value=self.page)
        # Same-day earlier slot (09:00-12:00) + cancelled same slot (14:00-16:00) must not block booking
        self.page.set_content("""<div class="list">
            <div class="el-card">预约单号：10001\n示例仪器\n2027-01-01 09:00:00 ~ 2027-01-01 12:00:00\n预约成功</div>
            <div class="el-card">预约单号：10002\n示例仪器\n2027-01-01 14:00:00 ~ 2027-01-01 16:00:00\n已取消</div>
        </div>""")
        self.assertIsNone(self.site.lookup(t))
        # Overlapping active slot (15:00-17:00) must be blocked
        self.page.set_content("""<div class="list">
            <div class="el-card">预约单号：10003\n示例仪器\n2027-01-01 15:00:00 ~ 2027-01-01 17:00:00\n预约成功</div>
        </div>""")
        with self.assertRaisesRegex(Review, "重叠"):
            self.site.lookup(t)

    def test_booking_success_message_box_not_treated_as_error(self):
        spec = dict(example(), location="A524",
                    first="2027-01-01", last="2027-01-01", times="09:30-10:00", sample="")
        t = expand(spec)[0]
        html = """<div class="row"><span>示例仪器</span><span>A524</span></div>
            <div class="swiperContainer"><div class="item" onclick="this.classList.add('active')">
              <span>2027-01-01</span></div></div>
            <div class="pageContainer">
            <div class="selectedTimeContainer">选中时间段：</div>
            <ul><li class="item" onclick="this.classList.add('active');
              document.querySelector('.selectedTimeContainer').textContent='选中时间段：2027-01-01 09:30 ~ 2027-01-01 10:00'">
              <span>09:30 ~ 10:00</span></li></ul></div>
            <div class="el-form-item"><label>预 约 人：</label><input readonly value="测试甲"></div>
            <div class="el-form-item"><label>联系方式：</label><input value="12345"></div>
            <div class="el-form-item"><label>实验项目：</label><div class="el-checkbox-group">
              <label class="el-checkbox"><input type="checkbox" checked><span>测量</span></label></div></div>
            <input placeholder="样品名称" value="通用样品"><input type="number" placeholder="样品数量">
            <button onclick="document.querySelector('.el-dialog').hidden=false">提交预约</button>
            <div class="el-dialog" hidden>预冻结费用详情
              <p>2027-01-01 09:30 ~ 2027-01-01 10:00</p>
              <div class="el-table__footer-wrapper"><span>总价</span><span>0元</span></div>
              <button onclick="document.querySelector('.el-dialog').hidden=true;
                document.querySelector('.el-message-box').hidden=false">确定预约</button>
            </div>
            <div class="el-message-box" hidden><div class="el-message-box__title">提示</div>
              <div class="el-message-box__message">预约成功</div><button>确定</button></div>"""
        for label, key in (("所属研究课题", "group"), ("使用用途", "purpose"), ("选择经费项目", "fund")):
            html += f"""<div class="el-form-item"><label>{label}：</label>
                <div class="el-select"><input readonly value="{spec[key]}"></div></div>"""
        self.page.set_content(html.replace("示例仪器", t.instrument))
        self.site.c["booking_url"] = self.url
        self.site.session = Mock()
        self.site.session.goto.return_value = self.page
        click = self.site.prepare(t, "book")
        # Must succeed cleanly without misidentifying the success .el-message-box as an error
        click()

    def test_booking_form_enhancements(self):
        spec = dict(example(), location="A524",
                    first="2027-01-05", last="2027-01-05", times="09:30-10:30",
                    project="项目A,项目B", sample="")
        t = expand(spec)[0]
        html = """<div class="row"><span>示例仪器</span><span>A524</span></div>
            <div class="swiperContainer">
              <div class="item"><span>2027-01-01</span></div>
              <div class="item" id="target-day" style="display:none" onclick="this.classList.add('active')">
                <span>2027-01-05</span></div>
              <button class="swiper-button-next" onclick="document.querySelector('#target-day').style.display='block'">&gt;</button>
            </div>
            <div class="pageContainer">
            <div class="selectedTimeContainer">选中时间段：</div>
            <ul>
            <li class="item" onclick="this.classList.add('active')"><span>09:30 ~ 10:00</span></li>
            <li class="item" onclick="document.querySelectorAll('.pageContainer li').forEach(el => el.classList.add('active'));
                document.querySelector('.selectedTimeContainer').textContent='选中时间段：2027-01-05 09:30 ~ 2027-01-05 10:30'">
                <span>10:00 ~ 10:30</span></li>
            </ul></div>
            <div class="el-form-item"><label>预 约 人：</label><input id="app" readonly value=""></div>
            <div class="el-form-item"><label>联系方式：</label><input id="tel" value=""></div>
            <div class="el-form-item"><label>实验项目：</label><div class="el-checkbox-group">
              <label class="el-checkbox"><input type="checkbox" checked><span>默认杂项</span></label>
              <label class="el-checkbox"><input type="checkbox"><span>项目A</span></label>
              <label class="el-checkbox"><input type="checkbox"><span>项目B</span></label>
            </div></div>
            <input placeholder="样品名称" value="通用样品"><input type="number" placeholder="样品数量">
            <button onclick="document.querySelector('.el-dialog').hidden=false">提交预约</button>
            <div class="el-dialog" hidden>预冻结费用详情
              <p>2027-01-05 09:30 ~ 2027-01-05 10:30</p>
              <div class="el-table__footer-wrapper"><span>总价</span><span>1.0小时</span><span>0.00元</span></div>
              <button onclick="document.querySelector('.el-message--error').hidden=false">确定预约</button>
            </div>
            <div class="el-message--error" hidden>该时段已被他人预约</div>
            <script>setTimeout(() => {
              document.querySelector('#app').value='测试甲';
              document.querySelector('#tel').value='12345';
            }, 250);</script>"""
        for label, key in (("所属研究课题", "group"), ("使用用途", "purpose"), ("选择经费项目", "fund")):
            html += f"""<div class="el-form-item"><label>{label}：</label>
                <div class="el-select"><input readonly value="{spec[key]}"></div></div>"""
        self.page.set_content(html.replace("示例仪器", t.instrument))
        self.site.c["booking_url"] = self.url
        self.site.session = Mock()
        self.site.session.goto.return_value = self.page
        click = self.site.prepare(t, "book")
        # Default pre-checked box should be unchecked, both 项目A and 项目B checked, 通用样品 preserved
        boxes = self.page.locator("label.el-checkbox input[type=checkbox]")
        self.assertFalse(boxes.nth(0).is_checked())
        self.assertTrue(boxes.nth(1).is_checked())
        self.assertTrue(boxes.nth(2).is_checked())
        self.assertEqual(self.page.locator("input[placeholder='样品名称']").input_value(), "通用样品")
        # Server rejection toast after clicking 确定预约 must surface cleanly
        with self.assertRaisesRegex(Review, "该时段已被他人预约"):
            click()

    def test_fetch_records_for_sync(self):
        events = []
        self.site._progress = lambda msg, tid=0: events.append((tid, msg))
        self.site.verify = Mock(return_value=self.page)
        # Page 1 last card is 待进行 -> must flip to Page 2
        # Page 2 last card is 已取消 -> must stop even though btn-next stays enabled (Page 3 exists)
        self.page.set_content("""<div class="list">
            <div class="el-card">预约单号：2027001\n下单时间：2026-12-28 08:00:00\n逻辑分析仪\n2027-01-02 09:00:00 ~ 2027-01-02 12:00:00\n待进行</div>
            <div class="el-card">预约单号：2027002\n示波器\n2027-01-02 09:00:00 ~ 2027-01-02 12:00:00\n待进行</div>
        </div>
        <button class="btn-next" data-page="1" onclick="
            if (this.dataset.page === '1') {
                this.dataset.page = '2';
                document.querySelector('.list').innerHTML =
                    '<div class=&quot;el-card&quot;>预约单号：2027003\\n逻辑分析仪\\n2027-01-02 14:00:00 ~ 2027-01-02 16:00:00\\n待进行</div>' +
                    '<div class=&quot;el-card&quot;>预约单号：2027004\\n逻辑分析仪\\n2027-01-01 10:00:00 ~ 2027-01-01 11:00:00\\n已取消</div>';
            } else {
                this.dataset.page = '3';
                document.querySelector('.list').innerHTML =
                    '<div class=&quot;el-card&quot;>预约单号：2027005\\n逻辑分析仪\\n2026-12-20 10:00:00 ~ 2026-12-20 11:00:00\\n已完成</div>';
            }">下一页</button>""")
        records = self.site.fetch_records(["逻辑分析仪"])
        self.assertEqual([(r.oid, r.instrument, r.status) for r in records],
                         [("2027001", "逻辑分析仪", "ready"),
                          ("2027003", "逻辑分析仪", "ready"),
                          ("2027004", "逻辑分析仪", "failed")])
        # Must NOT have flipped to page 3 because page 2 ended with 已取消 (not 待进行)
        self.assertEqual(self.page.locator("button.btn-next").get_attribute("data-page"), "2")
        self.assertGreater(records[0].finish, records[0].begin)
        self.assertTrue(any("第 2 页" in msg for _, msg in events))

    def test_receipt_lookup_follows_pending_start_and_stops_on_done(self):
        t = expand(dict(example(), instrument="示例仪器", first="2027-01-05", last="2027-01-05",
                        times="09:30-10:00"))[0]
        t.state = "book"
        self.site.verify = Mock(return_value=self.page)
        # 4 pages where pages 1..3 end with 待进行 and receipt is on page 4 -> must find it
        self.page.set_content("""<div class="list">
            <div class="el-card">预约单号：1\n其他仪器\n2027-01-01 09:00:00 ~ 2027-01-01 10:00:00\n待进行</div>
        </div>
        <button class="btn-next" data-page="1" onclick="
            const p = Number(this.dataset.page) + 1;
            this.dataset.page = String(p);
            if (p < 4) {
                document.querySelector('.list').innerHTML =
                    '<div class=&quot;el-card&quot;>预约单号：' + p + '\\n其他仪器\\n2027-01-0' + p + ' 09:00:00 ~ 2027-01-0' + p + ' 10:00:00\\n待进行</div>';
            } else {
                document.querySelector('.list').innerHTML =
                    '<div class=&quot;el-card&quot;>预约单号：44444\\n示例仪器\\n2027-01-05 09:30:00 ~ 2027-01-05 10:00:00\\n待进行</div>';
                this.disabled = true;
            }">下一页</button>""")
        self.assertEqual(self.site.lookup(t), ("44444", "ready"))
        self.assertEqual(self.page.locator("button.btn-next").get_attribute("data-page"), "4")

        # If page 1 already ends with 已完成 and receipt isn't there, stop immediately on page 1
        self.page.set_content("""<div class="list">
            <div class="el-card">预约单号：9\n其他仪器\n2026-12-01 09:00:00 ~ 2026-12-01 10:00:00\n已完成</div>
        </div>
        <button class="btn-next" onclick="this.dataset.clicked='yes'">下一页</button>""")
        self.assertIsNone(self.site.lookup(t))
        self.assertIsNone(self.page.locator("button.btn-next").get_attribute("data-clicked"))

    def test_blank_project_auto_match_and_mismatch_hint(self):
        spec = dict(example(), instrument="毫米波模拟信号发生器", location="A524",
                    first="2027-01-01", last="2027-01-01", times="09:30-10:00",
                    project="", sample="")
        t = expand(spec)[0]

        def make_html(checkboxes):
            html = f"""<div class="row"><span>{t.instrument}</span><span>A524</span></div>
                <div class="swiperContainer"><div class="item" onclick="this.classList.add('active')">
                  <span>2027-01-01</span></div></div>
                <div class="pageContainer"><div class="selectedTimeContainer">选中时间段：</div>
                <ul><li class="item" onclick="this.classList.add('active');
                  document.querySelector('.selectedTimeContainer').textContent='选中时间段：2027-01-01 09:30 ~ 2027-01-01 10:00'">
                  <span>09:30 ~ 10:00</span></li></ul></div>
                <div class="el-form-item"><label>实验项目：</label><div class="el-checkbox-group">
                  {checkboxes}
                </div></div>
                <input placeholder="样品名称" value="通用样品"><input type="number" placeholder="样品数量">
                <button onclick="document.querySelector('.el-dialog').hidden=false">提交预约</button>
                <div class="el-dialog" hidden>预冻结费用详情
                  <p>2027-01-01 09:30 ~ 2027-01-01 10:00</p>
                  <div class="el-table__footer-wrapper"><span>总价</span><span>0元</span></div>
                  <button onclick="this.dataset.clicked='yes'">确定预约</button>
                </div>"""
            for label, key in (("所属研究课题", "group"), ("使用用途", "purpose"), ("选择经费项目", "fund")):
                html += f"""<div class="el-form-item"><label>{label}：</label>
                    <div class="el-select"><input readonly value="{spec[key]}"></div></div>"""
            return html

        self.site.c["booking_url"] = self.url
        self.site.session = Mock()
        self.site.session.goto.return_value = self.page

        # 1) Single unchecked project -> auto-checked when project is blank
        self.page.set_content(make_html(
            '<label class="el-checkbox"><input type="checkbox"><span>毫米波信号源测试</span></label>'))
        click = self.site.prepare(t, "book")
        self.assertTrue(self.page.locator("input[type=checkbox]").is_checked())
        click()

        # 2) Multiple unchecked projects when blank -> lists available options
        self.page.set_content(make_html(
            '<label class="el-checkbox"><input type="checkbox"><span>信号源项目A</span></label>'
            '<label class="el-checkbox"><input type="checkbox"><span>信号源项目B</span></label>'))
        with self.assertRaisesRegex(Review, "信号源项目A[\\s\\S]*信号源项目B"):
            self.site.prepare(t, "book")

        # 3) Wrong leftover project name -> lists actual available options
        t_wrong = expand(dict(spec, project="逻辑分析仪测试项目"))[0]
        with self.assertRaisesRegex(Review, "未找到「逻辑分析仪测试项目」[\\s\\S]*信号源项目A"):
            self.site.prepare(t_wrong, "book")

    def test_blank_group_and_fund_auto_match(self):
        spec = dict(example(), instrument="毫米波模拟信号发生器", location="A524",
                    first="2027-01-01", last="2027-01-01", times="09:30-10:00",
                    group="", fund="", project="", sample="")
        t = expand(spec)[0]

        def make_html(fund_options, group_val="默认课题组"):
            opts_html = "".join(
                f'<li class="el-select-dropdown__item" onclick="document.querySelector(\'#fund-input\').value=this.textContent;'
                f'document.querySelector(\'#fund-dd\').hidden=true"><span>{o}</span></li>'
                for o in fund_options
            )
            return f"""<div class="row"><span>{t.instrument}</span><span>A524</span></div>
                <div class="el-form-item"><label>所属研究课题：</label>
                  <div class="el-select"><input readonly value="{group_val}"></div></div>
                <div class="el-form-item"><label>使用用途：</label>
                  <div class="el-select"><input readonly value="{spec['purpose']}"></div></div>
                <div class="el-form-item"><label>选择经费项目：</label>
                  <div class="el-select"><input id="fund-input" readonly value=""
                    onclick="document.querySelector('#fund-dd').hidden=false"></div></div>
                <div id="fund-dd" class="el-select-dropdown" hidden><ul>{opts_html}</ul></div>
                <div class="swiperContainer"><div class="item" onclick="this.classList.add('active')">
                  <span>2027-01-01</span></div></div>
                <div class="pageContainer"><div class="selectedTimeContainer">选中时间段：</div>
                <ul><li class="item" onclick="this.classList.add('active');
                  document.querySelector('.selectedTimeContainer').textContent='选中时间段：2027-01-01 09:30 ~ 2027-01-01 10:00'">
                  <span>09:30 ~ 10:00</span></li></ul></div>
                <div class="el-form-item"><label>实验项目：</label><div class="el-checkbox-group">
                  <label class="el-checkbox"><input type="checkbox"><span>毫米波信号源测试</span></label>
                </div></div>
                <input placeholder="样品名称" value="通用样品"><input type="number" placeholder="样品数量">
                <button onclick="document.querySelector('.el-dialog').hidden=false">提交预约</button>
                <div class="el-dialog" hidden>预冻结费用详情
                  <p>2027-01-01 09:30 ~ 2027-01-01 10:00</p>
                  <div class="el-table__footer-wrapper"><span>总价</span><span>0元</span></div>
                  <button onclick="this.dataset.clicked='yes'">确定预约</button>
                </div>"""

        self.site.c["booking_url"] = self.url
        self.site.session = Mock()
        self.site.session.goto.return_value = self.page

        # 1) Pre-filled group kept + single fund option auto-selected from dropdown
        self.page.set_content(make_html(["国家自然科学基金A"]))
        click = self.site.prepare(t, "book")
        self.assertEqual(self.page.locator("#fund-input").input_value(), "国家自然科学基金A")
        click()

        # 2) Multiple fund options when blank -> raises Review listing options
        self.page.set_content(make_html(["经费A", "经费B"]))
        with self.assertRaisesRegex(Review, "经费A[\\s\\S]*经费B"):
            self.site.prepare(t, "book")

        # 3) Mismatched fund name -> raises Review listing actual options
        t_wrong = expand(dict(spec, fund="旧经费"))[0]
        self.page.set_content(make_html(["经费A", "经费B"]))
        with self.assertRaisesRegex(Review, "未找到「旧经费」[\\s\\S]*经费A"):
            self.site.prepare(t_wrong, "book")

    def test_mobile_power_on_and_off(self):
        t = expand(dict(example(), instrument="毫米波模拟信号发生器",
                        first="2026-12-29", last="2026-12-29", times="10:30-21:30"))[0]
        t.oid = "202612290936595219"
        t.state = "ready"
        style = "<style>uni-page-body,uni-view,uni-button{display:block}</style>"
        self.page.set_content(style + """<uni-page-body id="list-view">
            <uni-view class="list" id="card14">
              <uni-view class="top">预约单号:202612290936595219\n待进行</uni-view>
              <uni-view class="content">预约时间：\n2026-12-29 10:30:00~2026-12-29 21:30:00\n预约仪器：\n毫米波模拟信号发生器</uni-view>
            </uni-view>
        </uni-page-body>
        <uni-page-body id="detail-view" style="display:none">
            <uni-view class="contents">预约单号： 202612290936595219</uni-view>
            <uni-view class="contents">仪器名称： 毫米波模拟信号发生器</uni-view>
            <uni-view class="contents">预约时间： 2026-12-29 10:30:00~2026-12-29 21:30:00</uni-view>
            <uni-button class="u-btn foot_btn" onclick="document.querySelector('.uni-modal').hidden=false">开机</uni-button>
            <div class="uni-modal" hidden>
              <div>确定要开机吗？</div>
              <div class="uni-modal__btn uni-modal__btn_primary"
                   onclick="this.dataset.confirmed='yes'; document.querySelector('.uni-modal').hidden=true;
                            document.querySelector('#detail-view uni-button').textContent='关机'">确定</div>
            </div>
        </uni-page-body>
        <script>
          document.querySelector('#card14').onclick = () => {
            history.replaceState(null,'','https://sharing.sysu.edu.cn/mobile/#/pages/me/components/commonDetail?id=921536');
            document.querySelector('#list-view').style.display='none';
            document.querySelector('#detail-view').style.display='block';
          };
        </script>""")
        self.site.session = Mock()
        self.site.session.goto.return_value = self.page
        click = self.site.prepare(t, "start")
        click()
        self.assertEqual(self.page.locator(".uni-modal__btn_primary").get_attribute("data-confirmed"), "yes")

        # End action: 关机 -> closeOrder 确定关机 -> 弹窗确认 -> commonDetail 确认费用 -> 确认无误 -> 弹窗确认
        self.html = style + """<uni-page-body id="detail-fee-view">
            <uni-view class="contents">预约单号： 202612290936595219</uni-view>
            <uni-view class="contents">仪器名称： 毫米波模拟信号发生器</uni-view>
            <uni-view class="contents">预约时间： 2026-12-29 10:30:00~2026-12-29 21:30:00</uni-view>
            <uni-button id="fee-btn" class="u-btn u-btn--primary"
              onclick="document.querySelector('#fee-sheet').hidden=false">确认费用</uni-button>
            <div id="fee-sheet" hidden>
              <span id="fee-ok" onclick="document.querySelector('#fee-sheet').hidden=true;
                document.querySelector('#fee-modal').hidden=false">确认无误</span>
              <span>有误,我要提交问题</span>
            </div>
            <uni-view id="fee-modal" class="u-model" hidden>
              <div>提示\n确定通过审核吗?</div>
              <div class="u-model__footer__button">取消</div>
              <div id="fee-confirm" class="u-model__footer__button"
                onclick="this.dataset.confirmed='yes'; document.querySelector('#fee-modal').hidden=true;
                         document.querySelector('#fee-btn').style.display='none'">确认</div>
            </uni-view>
        </uni-page-body>"""
        self.page.set_content(style + """<uni-page-body id="list-view">
            <uni-view class="list" id="card14">
              <uni-view class="top">预约单号:202612290936595219\n进行中</uni-view>
              <uni-view class="content">预约时间：\n2026-12-29 10:30:00~2026-12-29 21:30:00\n预约仪器：\n毫米波模拟信号发生器</uni-view>
            </uni-view>
        </uni-page-body>
        <uni-page-body id="detail-view" style="display:none">
            <uni-view class="contents">预约单号： 202612290936595219</uni-view>
            <uni-view class="contents">仪器名称： 毫米波模拟信号发生器</uni-view>
            <uni-view class="contents">预约时间： 2026-12-29 10:30:00~2026-12-29 21:30:00</uni-view>
            <uni-button id="off-btn" class="u-btn foot_btn">关机</uni-button>
        </uni-page-body>
        <uni-page-body id="close-view" style="display:none">
            <uni-view>实验项目消耗品确认</uni-view>
            <div id="async-row"></div>
            <uni-button id="confirm-off-btn" class="u-btn u-btn--primary"
              onclick="if(window.__closeReady) document.querySelector('#off-modal').hidden=false">确定关机</uni-button>
            <uni-view id="off-modal" class="u-model" hidden>
              <div>提示\n确定关机吗？</div>
              <div class="u-model__footer__button">取消</div>
              <div id="off-confirm" class="u-model__footer__button">确认</div>
            </uni-view>
            <uni-view id="off-success-modal" class="u-model" hidden>
              <div>提示\n关机成功</div>
              <div id="off-success-ok" class="u-model__footer__button">确认</div>
            </uni-view>
            <div id="loading-toast" hidden>请求中...</div>
        </uni-page-body>
        <script>
          window.__closeReady = false;
          document.querySelector('#card14').onclick = () => {
            history.replaceState(null,'','https://sharing.sysu.edu.cn/mobile/#/pages/me/components/commonDetail?id=921536');
            document.querySelector('#list-view').style.display='none';
            document.querySelector('#detail-view').style.display='block';
          };
          document.querySelector('#off-btn').onclick = () => {
            history.replaceState(null,'','https://sharing.sysu.edu.cn/mobile/#/pages/me/pages/orderRecord/pages/closeOrder/index?id=921536&is_off=off');
            document.querySelector('#detail-view').style.display='none';
            document.querySelector('#close-view').style.display='block';
            setTimeout(() => {
              document.querySelector('#async-row').innerHTML = '<div style="height:32px">异步加载消耗品项目</div>';
              window.__closeReady = true;
            }, 250);
          };
          document.querySelector('#off-confirm').onclick = () => {
            document.querySelector('#off-modal').hidden=true;
            document.querySelector('#loading-toast').hidden=false;
            setTimeout(() => {
              document.querySelector('#loading-toast').hidden=true;
              document.querySelector('#off-success-modal').hidden=false;
            }, 600);
          };
          document.querySelector('#off-success-ok').onclick = () => {
            document.querySelector('#off-success-modal').hidden=true;
            document.querySelector('#close-view').style.display='none';
            history.replaceState(null,'','https://sharing.sysu.edu.cn/mobile/#/pages/me/components/commonDetail?id=921536');
          };
        </script>""")
        click_end = self.site.prepare(t, "end")
        click_end()
        self.assertEqual(self.page.locator("#fee-confirm").get_attribute("data-confirmed"), "yes")
        self.assertEqual(self.page.locator("#fee-btn").filter(visible=True).count(), 0)

    def test_power_receipt_retries_until_status_switches(self):
        t = expand(dict(example(), instrument="毫米波模拟信号发生器",
                        first="2026-12-29", last="2026-12-29", times="10:30-21:30"))[0]
        t.oid = "202612290936595219"
        t.state = "start"
        self.site.c["power_receipt_retries"] = 3
        self.site.c["power_receipt_interval_ms"] = 100
        calls = {"n": 0}
        def fake_verify():
            calls["n"] += 1
            st = "待进行" if calls["n"] < 3 else "进行中"
            self.page.set_content(f"""<div class="list"><div class="el-card">
                预约单号：202612290936595219\n毫米波模拟信号发生器\n2026-12-29 10:30:00 ~ 2026-12-29 21:30:00\n{st}
            </div></div>""")
            return self.page
        self.site.verify = fake_verify
        self.assertEqual(self.site.lookup(t), ("202612290936595219", "active"))
        self.assertEqual(calls["n"], 3)

    def test_pc_fee_confirm_flow(self):
        t = expand(dict(example(), instrument="毫米波模拟信号发生器",
                        first="2026-12-30", last="2026-12-30", times="10:00-10:30"))[0]
        t.oid = "202612300944573197"
        t.state = "confirm_fee"
        self.page.set_content("""<div id="list-box" class="list">
            <div class="el-card">
              预约单号：202612300944573197 费用审核状态：待申请人确认
              毫米波模拟信号发生器 2026-12-30 10:00:00~2026-12-30 10:30:00
              已完成
              <button class="el-button">订单详情</button>
              <button class="el-button" id="card-fee-btn"
                onclick="document.querySelector('#list-box').hidden=true;
                         document.querySelector('#detail-box').hidden=false">费用确认</button>
            </div>
        </div>
        <div id="detail-box" hidden>
            <div>预约单号：202612300944573197</div>
            <div>毫米波模拟信号发生器</div>
            <div>预约时间：2026-12-30 10:00:00~2026-12-30 10:30:00</div>
            <button class="el-button">返回</button>
            <button class="el-button" id="detail-fee-btn"
              onclick="document.querySelector('#fee-dlg').hidden=false">费用确认</button>
        </div>
        <div id="fee-dlg" class="el-dialog" hidden>
            <div>扣费确认</div>
            <div>费用明细确认：</div>
            <label class="el-radio" id="radio-ok" onclick="this.dataset.checked='yes'">正确</label>
            <label class="el-radio" id="radio-no">不正确</label>
            <button class="el-button">取 消</button>
            <button class="el-button" id="fee-submit"
              onclick="this.dataset.submitted='yes'; document.querySelector('#fee-dlg').hidden=true;
                       document.querySelector('#ok-toast').hidden=false">提 交</button>
        </div>
        <div id="ok-toast" class="el-message--success" hidden>操作成功</div>""")
        self.site.verify = lambda: self.page
        self.assertEqual(self.site.lookup(t), ("202612300944573197", "confirm_fee"))
        click = self.site.prepare(t, "confirm_fee")
        self.assertEqual(self.page.locator("#radio-ok").get_attribute("data-checked"), "yes")
        click()
        self.assertEqual(self.page.locator("#fee-submit").get_attribute("data-submitted"), "yes")
