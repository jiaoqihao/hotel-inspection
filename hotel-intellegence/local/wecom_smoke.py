"""Browser acceptance at the standard local URL, backed by an isolated synthetic store."""

import argparse
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import wave
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
import uvicorn


def verify(directory, screenshot=False):
    os.environ["HOTEL_VOICE_DATA"] = directory
    from local import server
    from local.test_badge_wecom import TEST_HOOK, sample
    from local.badge_scripts import local_day
    from local.badge_sync import Configuration

    base = "http://127.0.0.1:8765"
    DAY = local_day().isoformat()

    def vendor(path, body, token=None):
        return {
            "/auth/token": {"accessToken": "test"},
            "/Device/Page": {"items": [dict(deviceNo="TEST-WECOM", deviceType="Bg4g", status="Offline")]},
            "/audio/list": [],
        }[path]

    fake_receipt = ("已发送", "", False)
    with (
        socket.socket() as sock,
        patch("local.badge_sync.vendor", vendor),
        patch("local.wecom_api.post_text", return_value=fake_receipt),
        patch("local.wecom_delivery.post_text", return_value=fake_receipt),
        patch("local.badge_daily.checked_text", side_effect=lambda v: v),
        patch.dict(os.environ, {"DEEPSEEK_API_KEY":"synthetic-test-only"}),
        patch("local.wecom_daily.request_json", return_value={
            "findings":["合成测试：发现需复核事项"], "tasks":["合成测试：跟进待办"],
            "notes":["合成测试：仅用于页面验收"]}),
    ):
        sock.bind(("127.0.0.1", 0))
        upstream = f"http://127.0.0.1:{sock.getsockname()[1]}"
        service = uvicorn.Server(uvicorn.Config(server.app, log_level="error"))
        worker = threading.Thread(target=service.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if service.started:
                    break
                time.sleep(0.1)
            server.badge_sync.configure(Configuration(appId="QA", secret="fixture"))
            item = sample(
                filename="合成验收样本",
                recordedAt=DAY + "T08:00:00+08:00",
                createdAt=DAY + "T08:01",
                progress=100,
                size=0,
                sceneHint="餐厅服务",
                reviewed=False,
                duration=5,
                extension=".wav",
                scriptChecks={"1": [dict(segment=3, quote="欢迎光临", result="符合")]},
            )
            item["report"].update(checks=[], insights=[], summary="合成验收场景", scope="合成测试")
            for group in ("risks", "todos"):
                item["report"][group][0]["evidence"] = [dict(segment=3, start=2, quote="欢迎光临")]
            with wave.open(str(server.AUDIO / "synthetic.wav"), "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", ""))
                wav.writeframes(bytes(16000 * 2 * 5))
            server.save(item)
            server.save(dict(item, id="test-excluded", filename="已标记测试录音", test=True))
            from local import vision_api, platform_db
            camera_id = "a" * 32
            folder = vision_api.STORE / camera_id
            folder.mkdir()
            vision_api.save(folder, dict(id=camera_id, filename="合成巡检测试", created=DAY+"T10:00:00+08:00",
                scene="公区卫生", state="已完成", review="待整改", hotel="", test=False,
                groups=[dict(findings=[dict(name=f"合成发现 {i+1}" + ("：较长内容换行后仍应完整显示"*5 if i==1 else ""),
                    status="发现异常") for i in range(7)])]))
            with platform_db.database() as db:
                db.execute("""INSERT INTO calls(id,source,external_id,caller,callee,started,room,direction,
                    filename,stored,duration,test,status,revision,category,summary)
                    VALUES(?,'manual','synthetic-phone','','',?,'','呼入','合成电话测试','',5,0,'已转写',1,'客需','合成送物需求')""",
                    ("b"*32, DAY+"T11:00:00+08:00"))
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="msedge", ignore_default_args=["--hide-scrollbars"])
                page = browser.new_page(viewport={"width": 1440, "height": 980})
                page.route(base + "/**", lambda r: r.continue_(url=r.request.url.replace(base, upstream, 1)))
                page.goto(base)
                assert Path(
                    page.evaluate("async()=> (await (await fetch('/api/status')).json()).storage")
                ) == Path(directory)

                def b(name):
                    return page.get_by_role("button", name=name, exact=True)

                def check_scroll_lists():
                    for label in ("重要发现", "待办事项"):
                        region = page.get_by_role("region", name=label, exact=True)
                        expect(region.locator(':scope > .wc-rule')).to_have_count(7)
                        assert region.evaluate("""el => {
                            const rows = [...el.children];
                            const firstFive = rows.slice(0,5).reduce((sum,row) => sum+row.getBoundingClientRect().height,0);
                            return Math.abs(el.clientHeight-firstFive)<1 && el.scrollHeight>el.clientHeight;
                        }"""), label
                        region.evaluate('el => el.scrollTop = el.scrollHeight')
                        assert region.evaluate("""el => el.lastElementChild.getBoundingClientRect().bottom
                            <= el.getBoundingClientRect().bottom+1"""), label
                        region.evaluate('el => el.scrollTop = 0')

                page.get_by_role("navigation",name="工作台主导航").get_by_role("button",name="挂牌与胸牌语音",exact=True).click()
                b("TEST-WECOM").click()
                page.get_by_label("员工姓名", exact=True).fill("测试员工")
                page.get_by_label("绑定生效日期").fill(DAY)
                b("保存员工绑定").click()
                expect(page.get_by_text("绑定记录已保存")).to_be_visible()
                with server.connection() as db:
                    assert tuple(db.execute("SELECT since,employee FROM badge_wearers").fetchone()) == (
                        DAY,
                        "测试员工",
                    )
                b("关闭窗口").click()
                b("服务标准").click()
                b("新增话术").click()
                page.get_by_label("话术生效日期").fill(DAY)
                page.get_by_label("启用此话术").check()
                b("保存话术版本").click()
                expect(page.get_by_text("话术版本已保存")).to_be_visible()
                b("企微推送").click()
                expect(page.get_by_label("数据日期")).to_have_value(DAY)
                page.get_by_label("群 Webhook").fill(TEST_HOOK)
                b("保存设置").click()
                b("编辑").click()
                b("发送测试消息").click()
                expect(page.get_by_text("企微已接收测试消息，请在目标群确认。")).to_be_visible()
                expect(page.get_by_text("1 段正式录音 · 已分析 1", exact=False)).to_be_visible()
                page.get_by_text("话术依据与人工复核", exact=False).click()
                page.locator(".wc-evidence summary").first.click()
                b("回听发言").click()
                expect(page.get_by_role("dialog", name="录音分析详情")).to_be_visible()
                page.wait_for_function("document.querySelector('audio')?.currentTime >= 2")
                b("关闭详情").click()
                page.get_by_label("复核结论").select_option("已确认偏差")
                b("保存复核").click()
                expect(page.get_by_text("迎宾问候 · 已确认偏差 1")).to_be_visible()
                b("预览群消息").click()
                expect(page.get_by_role("region", name="群消息预览")).to_contain_text("栖鉴 · 语音分析日报")
                b("发送日报").click()
                expect(page.get_by_text("已发送 · 已送达 1/1 条", exact=False)).to_be_visible(timeout=25000)
                page.get_by_label("每日发送昨日报").check()
                b("保存设置").click()
                expect(page.get_by_text("每日 09:00（北京时间）")).to_be_visible()
                types = page.get_by_role("navigation", name="企微日报类型")
                types.get_by_role("button", name="摄像头巡检", exact=False).click()
                expect(page.get_by_label("数据日期")).to_have_value(DAY)
                expect(page.get_by_text("1 条正式记录 · 已分析 1", exact=False)).to_be_visible()
                check_scroll_lists()
                expect(page.get_by_label("每日发送昨日报")).not_to_be_checked()
                page.get_by_label("群 Webhook").fill(TEST_HOOK)
                page.get_by_label("北京时间", exact=False).fill("10:15")
                page.get_by_label("消息编辑要求（选填）").fill("先列整改事项，表达简明")
                b("保存设置").click()
                expect(page.get_by_text("推送设置已保存", exact=True)).to_be_visible()
                b("预览群消息").click()
                expect(page.get_by_role("region", name="群消息预览")).to_contain_text("摄像头巡检日报")
                b("发送日报").click()
                expect(page.get_by_text("已发送 · 已送达 1/1 条", exact=False)).to_be_visible(timeout=25000)
                types.get_by_role("button", name="电话录音", exact=False).click()
                expect(page.get_by_text("1 条正式记录 · 已分析 1", exact=False)).to_be_visible()
                page.get_by_label("群 Webhook").fill(TEST_HOOK)
                page.get_by_label("北京时间", exact=False).fill("11:30")
                b("保存设置").click()
                expect(page.get_by_text("推送设置已保存", exact=True)).to_be_visible()
                b("预览群消息").click()
                expect(page.get_by_role("region", name="群消息预览")).to_contain_text("电话录音日报")
                b("发送日报").click()
                expect(page.get_by_text("已发送 · 已送达 1/1 条", exact=False)).to_be_visible(timeout=25000)
                types.get_by_role("button", name="摄像头巡检", exact=False).click()
                b("编辑").click()
                expect(page.get_by_label("北京时间", exact=False)).to_have_value("10:15")
                expect(page.get_by_label("消息编辑要求（选填）")).to_have_value("先列整改事项，表达简明")
                # The legacy endpoint still returns the original voice settings.
                assert page.evaluate("async()=> (await (await fetch('/api/badge/wecom/settings')).json()).enabled")
                for kind, clock in (("camera","10:15"),("phone","11:30"),("voice","09:00")):
                    assert page.evaluate("async kind=> (await (await fetch('/api/wecom/'+kind+'/settings')).json()).clock",kind) == clock
                page.evaluate("window.scrollTo(0,0)")
                if screenshot:
                    path = Path(__file__).resolve().parents[1] / "guide" / "wecom-daily.png"
                    path.parent.mkdir(exist_ok=True)
                    page.screenshot(path=str(path))
                page.set_viewport_size({"width": 390, "height": 850})
                check_scroll_lists()
                expect(b("打开主导航")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                if screenshot:
                    page.set_viewport_size({"width": 1440, "height": 980})
                    card = page.locator('.wc-card').filter(has=page.get_by_label('数据日期'))
                    card.screenshot(path=str(path.with_name('wecom-five-rows.png')))
                browser.close()
            print(
                "PASS independent camera/voice/phone settings, DeepSeek mock previews, three mock deliveries, legacy settings, voice review/playback, five-row scrolling and mobile layout"
            )
        finally:
            service.should_exit = True
            worker.join(timeout=20)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshot", action="store_true")
    with tempfile.TemporaryDirectory() as temp:
        verify(temp, parser.parse_args().screenshot)
