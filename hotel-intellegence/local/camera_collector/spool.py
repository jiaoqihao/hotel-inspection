"""Capture one enrolled still image, or deliver queued images over an SSH session."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time


def capture_one(point_id, queue):
    from collector import collect

    points = Path.home() / '.config/hotel-camera-collector/points'
    for path in points.glob('*.json'):
        point = json.loads(path.read_text(encoding='utf-8'))
        if point['id'] == point_id:
            break
    else:
        raise ValueError('找不到已登记的采集点位')
    if shutil.disk_usage(queue).free < 2 * 1024**3:
        raise OSError('采集盘剩余空间不足 2 GB')
    result = collect({'id': point_id, 'url': point['url'], 'sequence': False})
    if 'failure' in result:
        raise RuntimeError('本轮摄像头抓拍失败')
    data = base64.b64decode(result['frames'][0]['jpeg'], validate=True)
    stamp = time.time_ns()
    with tempfile.NamedTemporaryFile(dir=queue, suffix='.part', delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    tmp.replace(queue / f'{stamp}.jpg')
    print(f'已缓存抓拍 {stamp}，{len(data)} 字节')


def send(queue, reader, writer):
    for path in sorted(queue.glob('*.jpg'))[:64]:
        stamp = int(path.stem)
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        header = {'stamp': stamp, 'size': len(data), 'sha256': digest}
        writer.write(json.dumps(header).encode() + b'\n' + data)
        writer.flush()
        if reader.readline(100) != digest.encode() + b'\n':
            raise ValueError('接收端未确认保存，保留本轮照片')
        path.unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('capture', 'send'))
    parser.add_argument('point_id')
    args = parser.parse_args()
    if not re.fullmatch('[0-9a-f]{32}', args.point_id):
        parser.error('无效点位编号')
    os.umask(0o077)
    queue = Path.home() / '.local/share/hotel-camera-collector/outbox' / args.point_id
    queue.mkdir(parents=True, exist_ok=True)
    if args.action == 'capture':
        capture_one(args.point_id, queue)
    else:
        send(queue, sys.stdin.buffer, sys.stdout.buffer)
