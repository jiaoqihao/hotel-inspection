"""Real SSH authentication and reverse forwarding on loopback, using ephemeral keys."""
import asyncio
from concurrent.futures import Future
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch

import asyncssh
from fastapi import HTTPException
import httpx
from PIL import Image

from local import hub_ssh
from local.camera_collector.collector import collect
from local.patrol import Camera, Patrol


class FixtureServer(asyncssh.SSHServer):
    def __init__(self, key):
        self.key = key

    def begin_auth(self, username):
        return True

    def public_key_auth_supported(self):
        return True

    def validate_public_key(self, username, key):
        return username == "hub" and key == self.key

    def server_requested(self, listen_host, listen_port):
        return listen_host == "127.0.0.1"


class HubTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.result = Future()
        self.submit = Mock(side_effect=lambda cam, samples, captured, run: (run, self.result))
        self.patrol = Patrol(root, self.submit, frontdesk_capture=True)
        self.hub = hub_ssh.HubConnection("测试甲店", root, "a"*32, self.patrol)
        self.addAsyncCleanup(self.hub.stop)
        self.host_key = asyncssh.generate_private_key("ssh-ed25519")
        pub = asyncssh.import_public_key(self.hub.generate()["publicKey"])
        self.ssh = await asyncssh.create_server(lambda: FixtureServer(pub), "127.0.0.1", 0,
                                               server_host_keys=[self.host_key])
        self.addAsyncCleanup(self.close_ssh)
        self.endpoint = hub_ssh.Endpoint(host="127.0.0.1", port=self.ssh.get_port(), username="hub",
                                        hostKey=self.host_key.export_public_key().decode())
        self.hub.save(self.endpoint)

    async def close_ssh(self):
        self.ssh.close()
        await self.ssh.wait_closed()

    async def wait_state(self, expected):
        async with asyncio.timeout(8):
            while self.hub.state != expected:
                await asyncio.sleep(.02)

    async def test_tunnel_claim_upload_and_restore(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.enterContext(patch.object(hub_ssh, "COLLECTOR_PORT", port))
        self.patrol.add([Camera(hotel=h, name="合成点位", url="rtsp://test.invalid/camera")
                         for h in ("测试甲店", "测试乙店")])
        self.hub.enable()
        try:
            await self.wait_state("采集隧道已连接")
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                headers = {"Authorization":"Bearer " + self.hub.token}
                prefix = "/api/patrol/collector/"
                rejected = await client.post(prefix+"claim", json={}, headers={"Authorization":"Bearer "+"b"*32})
                self.assertEqual(rejected.status_code, 401)
                self.assertEqual((await client.post("/api/upload", json={}, headers=headers)).status_code, 404)
                task = (await client.post(prefix+"claim", json={}, headers=headers)).json()["task"]
                with patch("local.camera_collector.collector.capture", return_value=[(None, Image.new("RGB", (32,24)))]):
                    payload = collect(task)
                response = await client.post(prefix+"result", json=payload, headers=headers)
                self.assertEqual(response.json(), {"job":task["id"]})
                self.result.set_result("合成测试完成")
                self.assertEqual(self.submit.call_args.args[0]["hotel"], "测试甲店")
                self.assertEqual(self.patrol.overview("测试乙店")["history"], [])
                self.assertTrue(self.hub.last_contact)
            with self.assertRaises(HTTPException):
                self.hub.save(self.endpoint)
            # Simulate a service restart, retaining the stored intent.
            await self.hub.stop()
            self.hub.start()
            await self.wait_state("采集隧道已连接")
        finally:
            await self.hub.disable()
        self.hub.start()
        self.assertEqual(self.hub.state, "已断开")

    async def test_pinning_and_authentication(self):
        self.assertIn("成功", (await self.hub.probe())["message"])
        self.hub.save(self.endpoint.model_copy(update={"username":"wrong"}))
        with self.assertRaisesRegex(HTTPException, "登录被拒绝"):
            await self.hub.probe()
        other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
        self.hub.save(self.endpoint.model_copy(update={"hostKey":other}))
        with self.assertRaisesRegex(HTTPException, "公钥不匹配"):
            await self.hub.probe()
