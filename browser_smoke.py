"""Optional Windows browser test on an isolated in-memory page. Does not visit SYSU."""
from playwright.sync_api import sync_playwright
from assistant.platform import button,ACTIONS,status_of,load_config,unique
from assistant.session import Review


def smoke():
    with sync_playwright() as pw:
        for channel in ["msedge","chrome",None]:
            try:
                browser=pw.chromium.launch(channel=channel)
                break
            except Exception:
                continue
        else:
            raise SystemExit("Chrome / Edge unavailable. Run .venv\\Scripts\\python -m playwright install chromium")
        page=browser.new_page()
        page.route("**/*",lambda route:route.abort())
        page.set_content("""<!DOCTYPE html><meta charset="utf-8">
        <div class="order"><span id="state">待提交</span>
        <input id="sample" type="text"><button type="button">确定预约</button>
        <button type="button" disabled>开门</button></div>
        <script>
        const s=document.querySelector('#state'),b=document.querySelector('button');
        b.onclick=()=>{
          if (s.textContent==='待提交' && document.querySelector('#sample').value==='样品'){
            s.textContent='预约成功'; b.textContent='开机';
          } else if (s.textContent==='预约成功'){
            s.textContent='进行中'; b.textContent='结束实验';
          } else if(s.textContent==='进行中'){
            s.textContent='待确认费用'; b.textContent='确认费用';
          } else {s.textContent='误操作'}
        }
        </script>""")
        scope=page.locator('.order')
        unique(scope.locator('#sample'),'样品').fill("样品")
        for names,status in [(["确定预约"],"ready"),(ACTIONS["start"],"active"),(ACTIONS["end"],"fee")]:
            button(scope,names).click()
            assert status_of(page.locator("#state").inner_text(),load_config())==status
        assert page.get_by_text("确认费用",exact=True).is_visible()
        try:
            button(scope,ACTIONS["end"])
        except Review:
            pass
        else:
            raise AssertionError("ending twice")
        print("PASS: browser mock only. No school login or real equipment.",browser.version)
        browser.close()


if __name__=="__main__":
    smoke()
