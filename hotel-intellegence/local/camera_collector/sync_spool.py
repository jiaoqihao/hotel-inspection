"""Receive the saved stills from one front desk without opening a port on the PC."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

from PIL import Image


def receive(reader, writer, folder):
    folder.mkdir(parents=True, exist_ok=True)
    count = 0
    while line := reader.readline(512):
        header = json.loads(line)
        size, stamp = header['size'], header['stamp']
        if type(size) is not int or not 0 < size <= 6 * 1024**2 or type(stamp) is not int:
            raise ValueError('无效抓拍数据')
        data = reader.read(size)
        digest = hashlib.sha256(data).hexdigest()
        if len(data) != size or digest != header['sha256']:
            raise ValueError('照片传输不完整')
        with Image.open(BytesIO(data), formats=['JPEG']) as picture:
            picture.verify()
        seconds, ns = divmod(stamp, 10**9)
        local = datetime.fromtimestamp(seconds, timezone(timedelta(hours=8)))
        target = folder / f'{local:%Y%m%d-%H%M%S}-{ns:09d}.jpg'
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                raise ValueError('本机已有同名但内容不同的照片')
        else:
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(dir=folder, suffix='.part', delete=False) as f:
                    tmp = Path(f.name)
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                tmp.replace(target)
            finally:
                if tmp:
                    tmp.unlink(missing_ok=True)
        writer.write(digest.encode() + b'\n')
        writer.flush()
        count += 1
    return count


def sync(config):
    remote = shlex.join([config['remote_python'], config['remote_script'], 'send', config['point_id']])
    command = ['ssh', '-T', '-i', config['identity'], '-o', 'BatchMode=yes',
               '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
               '-o', 'ClearAllForwardings=yes', '-o', 'ConnectTimeout=10',
               '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=3',
               '-p', str(config['port']), config['host'], remote]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as proc:
        try:
            count = receive(proc.stdout, proc.stdin, Path(config['output']))
        finally:
            proc.stdin.close()
            if proc.poll() is None:
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if proc.wait() != 0:
            raise RuntimeError('采集主机回传连接中断，下次继续')
    return count


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('config', type=Path)
    args = parser.parse_args()
    print(f'收到 {sync(json.loads(args.config.read_text(encoding="utf-8-sig")))} 张照片')
