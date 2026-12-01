"""Carry one hotel's collector traffic to a loopback Windows deployment over SSH."""
import argparse
from datetime import datetime, timezone, timedelta
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

PREFIX = '/api/patrol/collector/'
LIMIT = 6 * 1024 * 1024
LOG = logging.getLogger('desktop-collector')


def archive_receipt(config, receipt):
    """Maintain the existing JPEG archive for the previously standalone camera."""
    job = receipt.get('job')
    if not isinstance(job, str) or not re.fullmatch('[0-9a-f]{32}', job):
        return
    folder = Path(config['inspection_root']) / job
    report = json.loads((folder / 'report.json').read_text(encoding='utf-8'))
    if (report.get('hotel'), report.get('cameraId')) != (config['hotel'], config['point_id']):
        return
    dest = Path(config['output'])
    dest.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromisoformat(report['created']).astimezone(timezone(timedelta(hours=8)))
    for i, frame in enumerate(report['captureFrames']):
        if not re.fullmatch(r'frame-0-[0-2]\.jpg', frame['file']):
            raise ValueError('unexpected frame name')
        target = dest / f'{stamp:%Y%m%d-%H%M%S}-{job}-{i}.jpg'
        if not target.exists():
            tmp = None
            try:
                with (folder / frame['file']).open('rb') as source, tempfile.NamedTemporaryFile(
                        dir=dest, suffix='.part', delete=False) as out:
                    tmp = Path(out.name)
                    shutil.copyfileobj(source, out)
                    out.flush()
                    os.fsync(out.fileno())
                tmp.replace(target)
            finally:
                if tmp:
                    tmp.unlink(missing_ok=True)


class CollectorRelay(BaseHTTPRequestHandler):
    timeout = 25

    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        if self.path not in (PREFIX+'claim', PREFIX+'result'):
            return self.send_error(404)
        token = self.headers.get('Authorization', '')
        if self.headers.get('Origin') or not re.fullmatch(r'Bearer [A-Za-z0-9_-]{32,128}', token):
            return self.send_error(401)
        length = self.headers.get('Content-Length', '')
        if not length.isascii() or not length.isdigit() or len(length)>8 or int(length)>LIMIT:
            return self.send_error(413)
        if not self.authorized(token):
            return self.send_error(401)
        self.connection.settimeout(25)
        try:
            body = self.rfile.read(int(length))
            if len(body) != int(length):
                return self.send_error(400)
            status, data = self.dispatch(token, body)
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)
        except (OSError, ValueError, HTTPException):
            LOG.warning('本地巡检服务或照片归档暂时不可用')
            self.send_error(503)

    def authorized(self, token):
        # The desktop bridge passes this credential to the authenticated backend.
        return True

    def dispatch(self, token, body):
        config = self.server.config
        api = HTTPConnection('127.0.0.1', config['backend_port'], timeout=22)
        try:
            api.request('POST', self.path, body, {'Authorization': token, 'Content-Type':'application/json'})
            response = api.getresponse()
            data = response.read()
            if response.status == 200 and self.path == PREFIX+'result':
                archive_receipt(config, json.loads(data))
            return response.status, data
        finally:
            api.close()


def run(config):
    if 'launcher' in config:
        # The desktop session owns this temporary deployment. Use the ordinary
        # launcher so model ports and service PID bookkeeping stay consistent.
        subprocess.run([sys.executable, config['launcher'], '--no-browser'],
                       env={**os.environ, 'HOTEL_LOCAL_PORT':str(config['backend_port'])},
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0), check=True)
    with ThreadingHTTPServer(('127.0.0.1', 0), CollectorRelay) as relay:
        relay.config = config
        worker = threading.Thread(target=relay.serve_forever, daemon=True)
        worker.start()
        command = ['ssh', '-N', '-T', '-i', config['identity'], '-o', 'BatchMode=yes',
                   '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
                   '-o', 'ExitOnForwardFailure=yes', '-o', 'ServerAliveInterval=15',
                   '-o', 'ServerAliveCountMax=3', '-o', 'ConnectTimeout=8', '-R',
                   f'127.0.0.1:8765:127.0.0.1:{relay.server_port}', '-p', str(config['port']), config['host']]
        try:
            while True:
                result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                LOG.warning('SSH 连接退出（%s），10 秒后重连', result.returncode)
                time.sleep(10)
        finally:
            relay.shutdown()
            worker.join()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('config', type=Path)
    args = parser.parse_args()
    handler = RotatingFileHandler(args.config.with_suffix('.log'), maxBytes=256000, backupCount=1, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
    LOG.addHandler(handler)
    run(json.loads(args.config.read_text(encoding='utf-8-sig')))
