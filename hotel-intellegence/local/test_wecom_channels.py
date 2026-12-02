"""Synthetic daily facts, v7 fixtures and mocked outbound APIs in temporary stores."""

from contextlib import contextmanager
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from local import access, badge_archive, wecom_api, wecom_daily, workspaces
from local.badge_analysis import AnalysisError
from local.agent_catalog import needs_confirmation
from local import test_badge_wecom as fixtures
from local.test_badge_wecom import DAY, TEST_HOOK, sample


class ChannelTests(unittest.TestCase):
    connection = fixtures.WecomTests.connection
    edit_record = fixtures.WecomTests.edit_record
    add = fixtures.WecomTests.add
    configure = fixtures.WecomTests.configure

    def setUp(self):
        fixtures.WecomTests.setUp(self)
        app = FastAPI()
        for channel in wecom_daily.CHANNELS:
            app.include_router(wecom_api.router(self.worker, channel, "/api/wecom/" + channel))
        self.channels = TestClient(app, base_url="http://127.0.0.1:8765/api/wecom/")
        self.addCleanup(self.channels.close)

    def settings(self, channel, **values):
        response = self.channels.put(channel + "/settings", json=dict(
            webhook=TEST_HOOK, clock="00:00", **values))
        response.raise_for_status()
        return response.json()

    def test_v7_fixture_preserves_secret_ids_receipts_and_parts(self):
        with self.connection() as db:
            db.executescript("""DROP TABLE badge_wecom_config; DROP TABLE badge_wecom_runs;
                PRAGMA user_version=6;""")
            db.executescript(Path(badge_archive.__file__).with_name("wecom_schema.sql").read_text(encoding="utf-8"))
            db.execute("UPDATE badge_wecom_config SET secret=?,clock='08:37',enabled=1", (b"old-secret",))
            db.execute("""INSERT INTO badge_wecom_runs(id,day,revision,snapshot,parts,sent,state,updated)
                VALUES(17,?,2,'{}','["旧格式已发送消息"]',1,'已发送','legacy')""", (DAY,))
            db.commit()
            badge_archive.migrate(db)
            badge_archive.migrate(db)
            row = db.execute("SELECT * FROM badge_wecom_config WHERE channel='voice'").fetchone()
            self.assertEqual((row["secret"], row["clock"], row["enabled"]), (b"old-secret", "08:37", 1))
            self.assertEqual(db.execute("SELECT sum(enabled) FROM badge_wecom_config WHERE channel<>'voice'").fetchone()[0], 0)
        self.assertEqual(self.client.get("history/17").json()["parts"], ["旧格式已发送消息"])
        self.assertEqual(self.channels.get("voice/history").json()[0]["id"], 17)
        self.assertEqual(self.channels.get("camera/history/17").status_code, 404)

    def test_independent_settings_and_webhook_cancellation(self):
        self.settings("camera", enabled=True, instructions="重点列整改")
        self.settings("phone", enabled=False, instructions="关注客需")
        self.assertFalse(self.channels.get("voice/settings").json()["configured"])
        self.client.put("settings", json={"clock":"09:00", "instructions":"简明客观"}).raise_for_status()
        legacy = self.client.put("settings", json={"clock":"08:00"})
        self.assertEqual(legacy.json()["instructions"], "简明客观")
        self.assertTrue(self.channels.get("camera/settings").json()["enabled"])
        self.assertFalse(self.channels.get("phone/settings").json()["enabled"])
        cam = self.worker.enqueue(DAY, channel="camera")
        phone = self.worker.enqueue(DAY, channel="phone")
        self.settings("camera", enabled=True)
        with self.connection() as db:
            self.assertEqual(db.execute("SELECT state FROM badge_wecom_runs WHERE id=?", (cam,)).fetchone()[0], "已取消")
            self.assertEqual(db.execute("SELECT state FROM badge_wecom_runs WHERE id=?", (phone,)).fetchone()[0], "待生成")
        self.assertEqual(self.channels.post(f"camera/history/{phone}", json={"action":"重试"}).status_code, 404)

    def test_schedule_is_per_channel_and_preview_does_not_send(self):
        self.settings("camera", enabled=True)
        self.settings("phone", enabled=True)
        self.configure(True)
        snap = dict(channel="camera", day=DAY, hotel="", count=0, done=0, pending=0, failed=0,
                    undated=0, events=[], tasks=[], people={})
        def report(db, day, channel):
            return dict(snap, channel=channel)
        with (patch("local.wecom_daily.report", side_effect=report),
              patch("local.wecom_delivery.post_text", return_value=("已发送", "", False)) as post,
              patch("local.badge_daily.checked_text", side_effect=lambda v:v)):
            self.channels.post("camera/message-preview", json={"day":DAY}).raise_for_status()
            self.assertEqual(post.call_count, 0)
            for _ in range(9):
                self.worker.tick()
            self.assertEqual(post.call_count, 3)
            with self.connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM badge_wecom_runs").fetchone()[0], 3)
            self.assertEqual(len(self.channels.get("camera/history").json()), 1)
            self.assertEqual(len(self.channels.get("phone/history").json()), 1)
        self.assertEqual(self.channels.get("camera/preview", params={"day":date.today().isoformat()}).status_code, 400)

    def test_missing_key_and_invalid_editor_fail_without_delivery(self):
        self.configure()
        with (patch("local.wecom_daily.request_json", side_effect=AnalysisError("DeepSeek 密钥未配置")),
              patch("local.wecom_delivery.post_text") as post):
            response = self.channels.post("voice/message-preview", json={"day":DAY})
            self.assertEqual(response.status_code, 503)
            run = self.worker.enqueue(DAY)
            self.worker.tick()
            self.assertEqual(self.client.get("history").json()[0]["state"], "生成失败")
            post.assert_not_called()
        self.client.post(f"history/{run}", json={"action":"重试"}).raise_for_status()
        self.worker.tick()
        self.assertEqual(self.client.get("history").json()[0]["state"], "待发送")

    def test_voice_projection_excludes_test_raw_quotes_and_identifiers(self):
        self.add(sample())
        self.add(sample("test-record", test=True))
        with self.connection() as db:
            snap = wecom_daily.report(db, DAY, "voice")
        self.assertEqual(snap["count"], 1)
        with patch("local.badge_daily.checked_text", return_value="脱敏事件"):
            data = json.dumps(wecom_daily.projection(snap), ensure_ascii=False)
        for private in ("synthetic", "欢迎光临", "segments", "测试员工", "recordedAt"):
            self.assertNotIn(private, data)

    def test_permissions(self):
        for channel in wecom_daily.CHANNELS:
            root = "/api/wecom/" + channel
            for role in ("前台", "质检员", "部门员工"):
                self.assertFalse(access.allowed({"role":role}, root+"/preview", "GET"))
                self.assertFalse(access.allowed({"role":role}, root+"/send", "POST"))
            self.assertTrue(access.allowed({"role":"经理"}, root+"/message-preview", "POST"))
            self.assertFalse(access.allowed({"role":"经理"}, root+"/settings", "PUT"))
            self.assertTrue(access.allowed({"role":"管理员"}, root+"/send", "POST"))
            for action in ("send", "test", "resolve", "configure", "prepare"):
                self.assertTrue(needs_confirmation(f"wecom_{channel}_{action}", {}))
            self.assertFalse(needs_confirmation(f"wecom_{channel}_message_preview", {}))

    def test_camera_beijing_day_and_hotel_scope(self):
        camera_db = sqlite3.connect(":memory:")
        self.addCleanup(camera_db.close)
        camera_db.execute("CREATE TABLE jobs(id,created,hotel)")
        # 16:30 UTC is the following calendar day in Beijing.
        previous = (date.fromisoformat(DAY)-timedelta(days=1)).isoformat()
        rows = [("own", previous+"T16:30:00Z", "合成酒店"),
                ("other", previous+"T16:30:00Z", "另一酒店"),
                ("testing", DAY+"T08:00:00+08:00", "合成酒店"),
                ("false", DAY+"T09:00:00+08:00", "合成酒店")]
        camera_db.executemany("INSERT INTO jobs VALUES(?,?,?)", rows)
        @contextmanager
        def index():
            yield camera_db
        def read(path):
            return dict(hotel="合成酒店", test=path.name=="testing", state="已完成",
                        review="已标误报" if path.name=="false" else "待整改",
                        groups=[dict(findings=[dict(name="地面垃圾", status="发现异常")])])
        fake = SimpleNamespace(report_index=index, read=read, STORE=Path("synthetic-only"))
        with patch.dict(sys.modules, {"local.vision_api":fake}), patch("local.vision_api", fake, create=True), workspaces.select("合成酒店"):
            snap = wecom_daily.camera_report(DAY)
        self.assertEqual(snap["count"], 2)
        self.assertEqual(len(snap["events"]), 1)
        self.assertEqual(snap["tasks"][0]["record"], "own")

    def test_phone_day_test_exclusion_and_closed_orders(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE calls(id,started,test,status,revision,category,summary,review_state);
            CREATE TABLE items(id,call_id,title,state); CREATE TABLE orders(id,item,state,department);
            CREATE TABLE phone_order_links(item,order_id);""")
        db.executemany("INSERT INTO calls VALUES(?,?,?,?,?,?,?,?)", [
            ("own",DAY+"T08:00",0,"已转写",1,"客需","送物需求","待复核"),
            ("testing",DAY+"T08:00",1,"已转写",1,"客诉","测试投诉","待复核"),
            ("old","2000-01-01T08:00",0,"已转写",1,"客需","历史需求","待复核")])
        db.executemany("INSERT INTO items VALUES(?,?,?,?)", [(1,"own","送物","已派单"),(2,"own","维修","已派单")])
        db.executemany("INSERT INTO orders VALUES(?,?,?,?)", [(1,1,"处理中","客房部"),(2,2,"已关闭","工程部")])
        db.execute("INSERT INTO items VALUES(3,'own','重复来电','已关联')")
        db.execute("INSERT INTO phone_order_links VALUES(3,2)")
        @contextmanager
        def database():
            yield db
        with patch("local.platform_db.database", database):
            snap = wecom_daily.phone_report(DAY)
        self.assertEqual((snap["count"], snap["done"]), (1,1))
        self.assertEqual(snap["categories"], {"客需":1})
        self.assertEqual(len(snap["tasks"]), 1)
        self.assertEqual(snap["tasks"][0]["state"], "处理中")

    def test_invalid_editor_output_and_byte_limits(self):
        self.assertIn("json", wecom_daily.EDIT_PROMPT.lower())
        snap = dict(channel="camera", day=DAY, hotel="合成酒店", count=1, done=1, pending=0,
                    failed=0, undated=0, events=[], tasks=[])
        with patch("local.badge_daily.checked_text", side_effect=lambda v:v):
            for result in (None, {}, {"findings":[]},
                           {"findings":["联系 13800138000"], "tasks":["待办"], "notes":["说明"]}):
                with self.subTest(result=result), patch("local.wecom_daily.request_json", return_value=result):
                    with self.assertRaises(AnalysisError):
                        wecom_daily.outbound(snap, 1)
            with patch("local.wecom_daily.request_json", return_value={
                    k:["合成脱敏条目"*30]*20 for k in ("findings","tasks","notes")}):
                parts = wecom_daily.outbound(snap, 2)
            self.assertGreater(len(parts), 1)
            self.assertTrue(all(len(part.encode()) <= 2048 for part in parts))
            self.assertIn("正式记录 1", parts[0])
            with patch("local.wecom_daily.request_json", return_value={
                    "findings":["暂无发现"], "tasks":["暂无待办"], "notes":["数据日期为"+DAY]}):
                text = "\n".join(wecom_daily.outbound(snap, 1))
            self.assertIn("数据日期为当日", text)


if __name__ == "__main__":
    unittest.main()
