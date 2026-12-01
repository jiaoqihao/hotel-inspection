"""Machine-only endpoints for one hotel's front-desk collector."""
import base64
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from PIL import Image
from starlette.concurrency import run_in_threadpool

from local.patrol import COLLECTOR_TIMEOUT, MIN_FREE, protect, valid_hotel
from local.vision_model import PROFILES

PREFIX = '/api/patrol/collector'
ENDPOINTS = {PREFIX + '/claim', PREFIX + '/result'}
MAX_BODY = 6 * 1024 * 1024


def configured_tokens():
    mode = os.environ.get('HOTEL_PATROL_CAPTURE_MODE')
    mapping = os.environ.get('HOTEL_COLLECTOR_TOKENS', '')
    if mode is None and os.name == 'nt':
        root = Path(os.environ.get('HOTEL_VOICE_DATA', Path(os.environ['LOCALAPPDATA']) / 'HotelVoice'))
        saved = root / 'collector-tokens.dpapi'
        if saved.is_file():
            mapping = protect(saved.read_bytes(), decrypt=True).decode('utf-8')
            mode = 'frontdesk'
    mode = mode or 'server'
    if mode == 'server':
        return {}
    if mode != 'frontdesk':
        raise ValueError('HOTEL_PATROL_CAPTURE_MODE 仅支持 server 或 frontdesk')
    legacy = os.environ.get('HOTEL_COLLECTOR_TOKEN', '')
    if mapping:
        if legacy:
            raise ValueError('多酒店模式请仅设置 HOTEL_COLLECTOR_TOKENS')
        tokens = json.loads(mapping)
        if not isinstance(tokens, dict) or not tokens or not all(h and valid_hotel(h) for h in tokens):
            raise ValueError('请为每家酒店提供独立的采集密钥')
    else:
        tokens = {'': legacy}
    if not all(isinstance(t, str) and re.fullmatch(r'[A-Za-z0-9_-]{32,128}', t) for t in tokens.values()):
        raise ValueError('采集密钥格式无效')
    if len(set(tokens.values())) != len(tokens):
        raise ValueError('酒店之间不能共用采集密钥')
    return tokens


def require_collector(request: Request):
    header = request.headers.get('authorization', '')
    if not request.headers.get('origin') and header.isascii():
        for hotel, token in getattr(request.app.state, 'collector_tokens', {}).items():
            if secrets.compare_digest(header, 'Bearer ' + token):
                return hotel
    raise HTTPException(401, '采集端鉴权失败')


router = APIRouter(prefix=PREFIX)


@router.post('/claim')
def claim(request: Request, hotel: str = Depends(require_collector)):
    return claim_task(request.app.state.patrol, hotel)


def claim_task(patrol, hotel):
    task = patrol.claim(hotel)
    if not task:
        return {'task': None}
    camera, run_id = task
    try:
        url = protect(camera['secret'], decrypt=True).decode()
    except Exception:
        with patrol.connection() as db:
            patrol.finish(db, camera['id'], run_id, None, '无法读取点位凭据，请重新保存视频流地址', time.time())
        raise HTTPException(503, '点位凭据不可用') from None
    return {'task': {'id': run_id, 'url': url, 'sequence': '双手递物' in PROFILES[camera['scene']],
                     'timeout': COLLECTOR_TIMEOUT}}


def decode_samples(body):
    frames = body['frames']
    if not isinstance(frames, list) or not 1 <= len(frames) <= 3:
        raise ValueError
    samples = []
    for frame in frames:
        stamp = frame['seconds']
        if stamp is None:
            if len(frames) != 1:
                raise ValueError
        elif type(stamp) not in (float, int) or not math.isfinite(stamp) or stamp < 0:
            raise ValueError
        elif samples and stamp <= samples[-1][0]:
            raise ValueError
        raw = base64.b64decode(frame['jpeg'], validate=True)
        with Image.open(BytesIO(raw), formats=['JPEG']) as image:
            if image.width > 1120 or image.height > 840:
                raise ValueError
            samples.append((stamp, image.convert('RGB')))
    return samples


def accept_result(patrol, payload, hotel):
    try:
        body = json.loads(payload)
        run_id = body['id']
        if not isinstance(run_id, str) or not re.fullmatch('[0-9a-f]{32}', run_id):
            raise ValueError
        failed = body.get('failure') == 'capture'
        if not failed:
            captured = body['captured']
            if type(captured) not in (int, float) or not 946684800 <= captured <= time.time() + 86400:
                raise ValueError
            samples = decode_samples(body)
    except (TypeError, KeyError, ValueError, OverflowError, OSError, Image.DecompressionBombError, RecursionError):
        raise HTTPException(400, '采集编号、时间或 JPEG 画面无效') from None

    # Serialize competing deliveries with the scheduler. A repeated POST after a
    # lost response must return the first receipt without starting analysis again.
    with patrol.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        attempt = db.execute('SELECT job,outcome FROM attempts WHERE id=? AND hotel=?', (run_id, hotel)).fetchone()
        if not attempt:
            raise HTTPException(409, '无有效的本店采集任务')
        if attempt['job'] or attempt['outcome'] == '前台抓帧失败，请检查设备连接及凭据':
            return {'job': attempt['job']}
        camera = db.execute("SELECT * FROM cameras WHERE active_job=? AND hotel=? AND phase='capture'",
                            (run_id, hotel)).fetchone()
        if not camera or camera['started'] + COLLECTOR_TIMEOUT < time.time():
            raise HTTPException(409, '本轮采集已过期')
        key = camera['id']
        if failed:
            patrol.finish(db, key, run_id, None, '前台抓帧失败，请检查设备连接及凭据', time.time())
            return {'job': None}
        if shutil.disk_usage(patrol.root).free < MIN_FREE:
            raise HTTPException(507, '服务器剩余磁盘不足 2 GB')
        job, future = patrol.submit(dict(camera), samples, captured, run_id)
        db.execute("UPDATE cameras SET phase='analysis',last_job=? WHERE id=?", (job, key))
        db.execute("UPDATE attempts SET job=?,outcome='等待分析' WHERE id=?", (job, run_id))

    def finished(result):
        try:
            outcome = result.result()
        except Exception:
            outcome = '服务器分析失败'
        with patrol.connection() as db:
            patrol.finish(db, key, run_id, job, outcome, time.time())

    future.add_done_callback(finished)
    return {'job': job}


@router.post('/result')
async def result(request: Request, hotel: str = Depends(require_collector)):
    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > MAX_BODY:
            raise HTTPException(413, '采集画面过大')
        payload.extend(chunk)
    return await run_in_threadpool(accept_result, request.app.state.patrol, payload, hotel)
