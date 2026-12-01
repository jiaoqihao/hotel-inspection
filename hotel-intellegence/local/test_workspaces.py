"""Two real ASGI workspaces with isolated synthetic audio, accounts and camera reports."""
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import wave

from fastapi.testclient import TestClient
from local import access, phone, platform_db, server, vision_api, workspaces


def sample_audio():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", ""))
        audio.writeframes(bytes(1600))
    return buf.getvalue()


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.root = root
        self.names = ("测试甲店", "测试乙店")
        stack.enter_context(patch.dict(os.environ, HOTEL_WORKSPACES=json.dumps(self.names),
                                       HOTEL_PATROL_CAPTURE_MODE="server", HOTEL_PHONE_INBOX=""))
        for module, attrs in [
            (server, dict(ROOT=root, DB=root/"records.sqlite3", AUDIO=root/"recordings", MODELS=root/"models")),
            (phone, dict(ROOT=root, MEDIA=root/"phone-recordings")),
            (platform_db, dict(DB=root/"platform.sqlite3")),
            (vision_api, dict(STORE=root/"inspections", INDEX=root/"inspection-index.sqlite3")),
            (access, dict(STORE=True, ORIGIN="https://test.invalid", COOKIE_PATH="/")),
        ]:
            stack.enter_context(patch.multiple(module, **attrs))
        server.migrate_recordings()
        with vision_api.report_index() as db:
            vision_api.migrate_report_index(db)
        # A v5 DB and an unlabelled recording predate hotel workspaces.
        platform_db.migrate()
        with platform_db.database() as db:
            db.execute("DROP TABLE workspace_identity")
            db.execute("PRAGMA user_version=5")
        server.save(dict(id="legacy", filename="历史合成录音", status="done", reviewed=False))
        self.client = stack.enter_context(TestClient(server.app, base_url=access.ORIGIN,
                                                    headers={"Origin": access.ORIGIN}))
        self.a, self.b = ["/hotels/" + workspaces.key(h) + "/api/" for h in self.names]
        for h in (*self.names, None):
            with workspaces.select(h):
                access.set_user("合成经理", "test-hotel-password", "管理员", "")
        self.login(self.a)

    def login(self, base):
        self.client.post(base + "session/login", json={"name":"合成经理", "password":"test-hotel-password"}).raise_for_status()

    def test_sessions_media_and_assistant(self):
        self.assertEqual(platform_db.registered_hotels(self.root), set(self.names))
        self.assertEqual(self.client.get(self.b + "records").status_code, 401)
        self.assertEqual(self.client.get("/hotels/unknown/api/records").status_code, 404)
        audio = sample_audio()
        response = self.client.post(self.a + "upload", files={"file": ("测试合成.wav", audio)},
                                    data={"test":"true", "diarization":"false", "source":"胸牌"})
        response.raise_for_status()
        item = response.json()
        self.assertEqual((item["hotel"], item["test"]), (self.names[0], True))
        self.login(self.b)
        for suffix in ("", "/audio", "/export"):
            self.assertEqual(self.client.get(self.b + "records/" + item["id"] + suffix).status_code, 404)
        self.assertEqual(self.client.get(self.a + "records/" + item["id"] + "/audio").content, audio)
        self.assertEqual(self.client.get(self.b + "records").json(), [])
        for endpoint, count in [(self.a, 1), (self.b, 0)]:
            result = self.client.post(endpoint + "agent/tools/call",
                                      json={"name":"recording_list", "arguments":{}, "requestKey":"same-test-request"})
            result.raise_for_status()
            self.assertEqual(len(result.json()["data"]["records"]), count)
        self.login("/api/")
        self.assertEqual([r["id"] for r in self.client.get("/api/records").json()], ["legacy"])
        self.client.post(self.b + "session/logout").raise_for_status()
        self.assertEqual(self.client.get(self.b + "reports").status_code, 401)
        self.assertEqual(self.client.get(self.a + "reports").status_code, 200)

    def test_background_phone_and_settings(self):
        self.login(self.b)
        for name, base in zip(self.names, (self.a, self.b)):
            self.client.put(base + "phone/extensions", json={"number":"8100", "kind":"客房", "label":name}).raise_for_status()
            self.assertEqual(self.client.get(base+"phone/extensions").json()[0]["label"], name)
        self.assertEqual(self.client.get(self.a+"phone/extensions").json()[0]["label"], self.names[0])
        self.client.put(self.a + "badge/wecom/settings", json={"clock":"07:43"}).raise_for_status()
        self.assertNotEqual(self.client.get(self.b + "badge/wecom/settings").json()["clock"], "07:43")

        folder = Path(self.client.get(self.a + "phone/health").json()["test_inbox"])
        (folder/"测试合成.wav").write_bytes(sample_audio())
        (folder/"test.ready.json").write_text(json.dumps(dict(file="测试合成.wav", call_id="same-pbx-id",
            caller="8100", callee="0", started="2026-11-25T10:00")), encoding="utf-8")
        deadline = time.monotonic() + 12
        while not (calls := self.client.get(self.a+"phone/calls").json()) and time.monotonic() < deadline:
            time.sleep(.15)
        self.assertEqual(len(calls), 1)
        key = calls[0]["id"]
        self.assertEqual(calls[0]["test"], 1)
        self.assertEqual(self.client.get(self.a+"phone/calls/"+key+"/export").json()["hotel"], self.names[0])
        self.assertEqual(self.client.get(self.b+"phone/calls").json(), [])
        self.assertEqual(self.client.get(self.b+"phone/calls/"+key+"/audio").status_code, 404)

        self.client.post(self.a+"phone/calls/"+key+"/items", json=dict(title="测试送物", department="客房部",
                         quote="合成测试", start=0)).raise_for_status()
        item = self.client.get(self.a+"phone/calls/"+key).json()["items"][0]
        dispatched = self.client.post(self.a+"phone/items/"+str(item["id"])+"/dispatch",
                                      json=dict(title="测试送物", department="客房部", room="测试房"))
        dispatched.raise_for_status()
        order = str(dispatched.json()["id"])
        self.assertEqual(self.client.get(self.b+"phone/orders").json(), [])
        self.assertEqual(self.client.post(self.b+"phone/orders/"+order, json={"state":"处理中"}).status_code, 404)

    def test_ssh_settings_belong_to_hotel_administrators(self):
        self.login(self.b)
        self.assertEqual(self.client.get("/api/hub-ssh").status_code, 401)
        self.login("/api/")
        self.assertEqual(self.client.get("/api/hub-ssh").status_code, 409)
        key = self.client.post(self.a+"hub-ssh/key").json()["publicKey"]
        self.assertTrue(key.startswith("ssh-ed25519 "))
        self.assertEqual(self.client.get(self.b+"hub-ssh").json()["publicKey"], "")
        response = self.client.put(self.a+"hub-ssh", json=dict(host="example.invalid", port=2201,
                                                               username="hub", hostKey=key))
        response.raise_for_status()
        self.assertIsNone(self.client.get(self.b+"hub-ssh").json()["endpoint"])
        with workspaces.select(self.names[0]):
            access.set_user("测试前台", "test-hotel-password", "前台", "")
        self.client.post(self.a+"session/login", json={"name":"测试前台","password":"test-hotel-password"}).raise_for_status()
        for method, suffix in (("get",""), ("post","/test"), ("post","/connect"), ("post","/key")):
            self.assertEqual(getattr(self.client, method)(self.a+"hub-ssh"+suffix).status_code, 403)

    def test_camera_scope_and_old_link(self):
        self.login(self.b)
        self.login("/api/")
        key = "a" * 32
        folder = vision_api.STORE/key
        folder.mkdir(parents=True)
        vision_api.save(folder, dict(id=key, hotel=self.names[0], filename="合成图片", created="2026-11-25",
                                     state="已完成", review="待整改", scene="公区卫生"))
        self.assertEqual(self.client.get(self.a+"overview").json()["camera"], 1)
        self.assertEqual(self.client.get(self.b+"overview").json()["camera"], 0)
        self.assertEqual(self.client.get(self.b+"vision/jobs/"+key).status_code, 404)
        self.assertEqual(self.client.get("/api/vision/jobs/"+key).status_code, 404)
        self.assertEqual(self.client.get("/api/session?report="+key).json()["reportHotel"], workspaces.key(self.names[0]))
        self.assertEqual(self.client.get(self.b+"vision/jobs", params={"hotel":self.names[0]}).status_code, 403)
        self.assertEqual(self.client.post(self.b+"patrol/cameras", json=[dict(hotel=self.names[0], name="合成点位",
                        url="rtsp://test.invalid/fixture")]).status_code, 403)
