"""One authenticated SSH connection and optional collector tunnel per named hotel."""
import asyncio
from contextlib import asynccontextmanager
from http.server import ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time
from typing import Literal

import asyncssh
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from local import access, collector_api, workspaces
from local.camera_collector.desktop_bridge import CollectorRelay, PREFIX

COLLECTOR_PORT = 8765


class Endpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    host: str = Field(min_length=1, max_length=253)
    port: int = Field(ge=1, le=65535)
    username: str = Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}$")
    hostKey: str = Field(min_length=16, max_length=4096)

    @field_validator("host")
    @classmethod
    def hostname(cls, value):
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            if not all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                       for label in value.split(".")):
                raise ValueError("请输入 IP 地址或主机名")
            return value.lower()

    @field_validator("hostKey")
    @classmethod
    def public_key(cls, value):
        fields = value.split()
        if len(fields) < 2 or not fields[0].startswith(("ssh-", "ecdsa-")):
            raise ValueError("请输入前台 SSH 服务的 OpenSSH 主机公钥")
        try:
            key = asyncssh.import_public_key(" ".join(fields[:2]))
        except asyncssh.KeyImportError:
            raise ValueError("主机公钥格式无效") from None
        return key.export_public_key().decode().strip()


class Settings(BaseModel):
    version: Literal[1] = 1
    endpoint: Endpoint
    enabled: bool = False


def atomic_write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def connect(endpoint, identity):
    host_key = asyncssh.import_public_key(endpoint.hostKey)
    return asyncssh.connect(endpoint.host, port=endpoint.port, username=endpoint.username,
                            known_hosts=([host_key], [], []), client_keys=[identity],
                            config=None, agent_path=None, preferred_auth="publickey",
                            connect_timeout=10, keepalive_interval=15, keepalive_count_max=3)


def connection_error(exc):
    if isinstance(exc, asyncssh.HostKeyNotVerifiable):
        return "前台主机公钥不匹配，请在该机核对主机公钥和转发端口。"
    if isinstance(exc, asyncssh.PermissionDenied):
        return "SSH 登录被拒绝，请核对用户名及其 authorized_keys 中的本店登录公钥。"
    if isinstance(exc, asyncssh.ChannelListenError):
        return "SSH 已认证，但前台回环端口转发失败，请检查 8765 占用和 sshd 的转发权限。"
    if isinstance(exc, (FileNotFoundError, asyncssh.KeyImportError, PermissionError)):
        return "无法读取本店登录私钥，请检查服务器上的密钥文件和权限。"
    return "连接中断或未能建立，请检查从服务器到该 SSH 地址和端口的网络。"


class HotelCollectorRelay(CollectorRelay):
    def authorized(self, token):
        return secrets.compare_digest(token, "Bearer " + self.server.hub.token)

    def dispatch(self, token, body):
        hub = self.server.hub
        try:
            if self.path == PREFIX + "claim":
                result = collector_api.claim_task(hub.patrol, hub.hotel)
            else:
                result = collector_api.accept_result(hub.patrol, body, hub.hotel)
            hub.last_contact = time.time()
            return 200, json.dumps(result).encode()
        except HTTPException as exc:
            return exc.status_code, json.dumps({"detail": exc.detail}).encode()


@asynccontextmanager
async def relay_port(hub):
    with ThreadingHTTPServer(("127.0.0.1", 0), HotelCollectorRelay) as relay:
        relay.hub = hub
        thread = threading.Thread(target=relay.serve_forever, args=(0.1,), daemon=True)
        thread.start()
        try:
            yield relay.server_port
        finally:
            await asyncio.to_thread(relay.shutdown)
            thread.join()


class HubConnection:
    def __init__(self, hotel, root, token, patrol):
        self.hotel, self.token, self.patrol = hotel, token, patrol
        folder = workspaces.directory(root, hotel) / "ssh"
        self.config_path = folder / "connection.json"
        self.identity = folder / "id_ed25519"
        self.settings = None
        self.task = None
        self.lock = asyncio.Lock()
        self.state, self.message = "已断开", ""
        self.last_contact = None

    def start(self):
        try:
            self.settings = Settings.model_validate_json(self.config_path.read_bytes())
        except FileNotFoundError:
            return
        except (OSError, ValidationError):
            self.state, self.message = "配置不可用", "请检查本店 SSH 配置文件或重新保存连接配置。"
            return
        if self.settings.enabled:
            self.launch()

    def snapshot(self):
        public = ""
        if self.identity.is_file():
            try:
                public = asyncssh.read_private_key(self.identity).export_public_key().decode().strip()
            except (OSError, asyncssh.KeyImportError):
                pass
        return dict(endpoint=self.settings.endpoint if self.settings else None, publicKey=public,
                    enabled=bool(self.settings and self.settings.enabled), state=self.state,
                    message=self.message, collector=bool(self.token), lastContact=self.last_contact)

    def generate(self):
        if not self.identity.exists():
            key = asyncssh.generate_private_key("ssh-ed25519")
            atomic_write(self.identity, key.export_private_key())
        status = self.snapshot()
        if not status["publicKey"]:
            raise HTTPException(409, "本店登录密钥无法读取，请由部署人员检查私钥")
        return status

    def persist(self, settings):
        atomic_write(self.config_path, settings.model_dump_json().encode())
        self.settings = settings

    def save(self, endpoint):
        if self.settings and self.settings.enabled:
            raise HTTPException(409, "请先断开本店连接，再修改 SSH 配置")
        self.persist(Settings(endpoint=endpoint))
        self.state, self.message, self.last_contact = "已断开", "", None
        return self.snapshot()

    def require_ready(self):
        if not self.settings or not self.identity.is_file():
            raise HTTPException(409, "请先保存 SSH 地址并准备本店登录密钥")

    async def probe(self):
        self.require_ready()
        try:
            async with connect(self.settings.endpoint, self.identity):
                return {"message": "已从平台服务器验证主机身份并成功登录。"}
        except (OSError, asyncssh.Error, ValueError) as exc:
            raise HTTPException(502, connection_error(exc)) from None

    def launch(self):
        self.state, self.message = "连接中", ""
        self.task = asyncio.create_task(self.maintain())

    def enable(self):
        self.require_ready()
        if self.task is None or self.task.done():
            self.persist(self.settings.model_copy(update={"enabled": True}))
            self.launch()
        return self.snapshot()

    async def stop(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        self.state, self.message = "已断开", ""

    async def disable(self):
        if self.settings:
            self.persist(self.settings.model_copy(update={"enabled": False}))
        await self.stop()
        return self.snapshot()

    async def maintain(self):
        while True:
            try:
                async with connect(self.settings.endpoint, self.identity) as conn:
                    if self.token:
                        async with relay_port(self) as port:
                            listener = await asyncio.wait_for(conn.forward_remote_port(
                                "127.0.0.1", COLLECTOR_PORT, "127.0.0.1", port), 10)
                            self.state, self.message = "采集隧道已连接", ""
                            try:
                                await conn.wait_closed()
                            finally:
                                listener.close()
                    else:
                        self.state, self.message = "SSH 已连接", ""
                        await conn.wait_closed()
                self.message = "SSH 连接已关闭，等待重连。"
            except (OSError, asyncssh.Error, ValueError) as exc:
                self.message = connection_error(exc)
                if isinstance(exc, (asyncssh.HostKeyNotVerifiable, asyncssh.PermissionDenied,
                                    asyncssh.KeyImportError, FileNotFoundError, PermissionError)):
                    self.state = "连接失败"
                    return
            self.state = "等待重连"
            await asyncio.sleep(15)
            self.state = "连接中"


def current_hub(request: Request):
    user = access.identity(request)
    if not user or user["role"] != "管理员" or "hotel.agent_actor" in request.scope:
        raise HTTPException(403, "只有本店管理员可以管理 SSH 主机")
    if not request.app.state.hotel:
        raise HTTPException(409, "请先进入具名酒店工作台")
    return request.app.state.hub_ssh


router = APIRouter(prefix="/api/hub-ssh")


@router.get("")
async def status(hub=Depends(current_hub)):
    return hub.snapshot()


@router.put("")
async def save(endpoint: Endpoint, hub=Depends(current_hub)):
    async with hub.lock:
        return hub.save(endpoint)


@router.post("/key")
async def key(hub=Depends(current_hub)):
    async with hub.lock:
        return hub.generate()


@router.post("/test")
async def test(hub=Depends(current_hub)):
    async with hub.lock:
        return await hub.probe()


@router.post("/connect")
async def enable(hub=Depends(current_hub)):
    async with hub.lock:
        return hub.enable()


@router.post("/disconnect")
async def disable(hub=Depends(current_hub)):
    async with hub.lock:
        return await hub.disable()
