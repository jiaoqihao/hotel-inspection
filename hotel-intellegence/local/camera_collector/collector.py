"""Windows front-desk RTSP collector. Run this directory independently of the server."""
import argparse
import base64
from contextlib import nullcontext
import getpass
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit

import av
import requests

if __package__:
    from .capture import capture
    from .credentials import protect
    from .linux_point import camera_endpoint
else:
    from capture import capture
    from credentials import protect
    from linux_point import camera_endpoint

LOG = logging.getLogger('camera-collector')
CAPTURE_TIMEOUT = 30


def endpoint(server):
    server = server.strip().rstrip('/')
    parts = urlsplit(server)
    local = server == 'http://127.0.0.1:8765'
    if (not parts.hostname or (parts.scheme != 'https' and not local)
            or parts.username is not None or parts.password is not None or parts.query or parts.fragment):
        raise ValueError('请输入服务器的 HTTPS 应用地址，本机联调使用 http://127.0.0.1:8765')
    return server + '/api/patrol/collector/'


def settings(configure):
    server = os.environ.get('HOTEL_COLLECTOR_SERVER', '')
    token = os.environ.get('HOTEL_COLLECTOR_TOKEN', '')
    if not configure and (server or token):
        if not server or not token:
            raise ValueError('运行采集端需要同时设置 HOTEL_COLLECTOR_SERVER 和 HOTEL_COLLECTOR_TOKEN')
    else:
        path = Path(os.environ['LOCALAPPDATA']) / 'HotelCameraCollector' / 'connection.bin'
        if configure or not path.exists():
            server = input('栖鉴服务器地址（含应用路径）：').strip()
            token = getpass.getpass('采集密钥（输入不回显）：').strip()
            validate(server, token)
            path.parent.mkdir(exist_ok=True, parents=True)
            temp = path.with_suffix('.tmp')
            temp.write_bytes(protect(json.dumps([server, token]).encode()))
            temp.replace(path)
        else:
            server, token = json.loads(protect(path.read_bytes(), decrypt=True))
    return validate(server, token)


def validate(server, token):
    url = endpoint(server)
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', token):
        raise ValueError('采集密钥格式无效，请核对服务器配置')
    return url, token


def collect(task):
    try:
        url = task['url']
        route = camera_endpoint(url) if sys.platform == 'linux' else nullcontext(url)
        with route as stream_url, av.logging.Capture(local=True):
            frames = capture(stream_url, task['sequence'])
        captured = time.time()
        images = []
        for seconds, frame in frames:
            buffer = BytesIO()
            frame.save(buffer, format='JPEG', quality=90)
            images.append({'seconds': seconds, 'jpeg': base64.b64encode(buffer.getvalue()).decode('ascii')})
        return {'id': task['id'], 'captured': captured, 'frames': images}
    except Exception:
        # Decoder exceptions may include RTSP credentials.
        LOG.warning('点位抓帧失败，请在服务器点位列表核对设备连接和凭据')
        return {'id': task['id'], 'failure': 'capture'}


class ServerError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(f'服务器返回 HTTP {status}')


def bounded_collect(task):
    # FFmpeg's I/O timeout cannot bound a decoder that keeps receiving packets
    # without producing a frame. Kill the child, leaving time to report failure.
    command = [sys.executable]
    if not getattr(sys, 'frozen', False):
        command.append(str(Path(__file__).resolve()))
    for attempt in range(2):
        try:
            result = subprocess.run(
                [*command, '--capture-once'], input=json.dumps(task).encode(),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=CAPTURE_TIMEOUT, check=True,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            payload = json.loads(result.stdout)
            if 'failure' not in payload:
                return payload
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        if attempt == 0:
            LOG.warning('抓帧未完成，重新连接摄像头重试一次')
    LOG.warning('本轮抓帧失败，已结束抓帧并回报服务器')
    return {'id': task['id'], 'failure': 'capture'}


def post(session, url, payload):
    response = session.post(url, json=payload, allow_redirects=False, timeout=(5, 20))
    if response.status_code != 200:
        raise ServerError(response.status_code)
    return response.json()


def cycle(session, url):
    task = post(session, url + 'claim', {})['task']
    if not task:
        return False
    deadline = time.monotonic() + task['timeout']
    payload = bounded_collect(task)
    while time.monotonic() < deadline:
        try:
            receipt = post(session, url + 'result', payload)
            if receipt['job']:
                LOG.info('抓拍已上传，巡检编号 %s', receipt['job'])
                return True
            return None
        except ServerError as exc:
            if exc.status < 500 and exc.status != 429:
                raise
        except requests.RequestException:
            pass
        LOG.warning('上传暂未确认，5 秒后重试本次抓拍')
        time.sleep(5)
    raise TimeoutError('本轮采集已超时')


def main():
    parser = argparse.ArgumentParser(description='栖鉴前台摄像头采集程序')
    parser.add_argument('--capture-once', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--configure', action='store_true', help='重新填写服务器地址和采集密钥')
    parser.add_argument('--once', action='store_true', help='领取并完成至多一轮任务后退出')
    args = parser.parse_args()
    if args.capture_once:
        # Credentials travel through stdin, never process arguments or logs.
        sys.stdout.write(json.dumps(collect(json.load(sys.stdin))))
        return 0
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    url, token = settings(args.configure)
    with requests.Session() as session:
        session.headers['Authorization'] = 'Bearer ' + token
        LOG.info('前台采集已启动，等待服务器上的到期点位')
        while True:
            try:
                worked = cycle(session, url)
            except (ServerError, TimeoutError, requests.RequestException, ValueError, KeyError) as exc:
                message = str(exc) if isinstance(exc, (ServerError, TimeoutError)) else '服务器连接或响应异常'
                LOG.warning('%s，请核对服务器地址、密钥及网络', message)
                if args.once:
                    return 1
                time.sleep(10)
                continue
            if args.once:
                return int(worked is None)
            if not worked:
                time.sleep(3)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, RuntimeError) as exc:
        logging.error('无法启动采集端，请使用 --configure 核对连接设置。%s', exc)
        raise SystemExit(1)
