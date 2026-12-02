"""Local audio transcription and evidence-backed scene reports."""
import asyncio
import concurrent.futures
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from contextvars import copy_context
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shutil
import secrets
import sqlite3
import threading
import time
import uuid

import av
from fastapi import APIRouter, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
import numpy as np
from pydantic import BaseModel, Field, field_validator
import requests
import sherpa_onnx
from starlette.concurrency import run_in_threadpool
from local.badge_sync import BadgeSync, SyncError
from local import workspaces, access, badge_archive, badge_scripts, wecom_api
from local.wecom_delivery import Delivery
from local.badge_analysis import MODEL, REPORT_VERSION, SCENES, analyze_segments
from local.local_ports import LOCAL_ORIGINS
from local.platform_db import migrate, database, registered_hotels
from local.phone import PhoneWorker, router as phone_router
from local.speech import recognize_turns, speakers_ready

ROOT = Path(os.environ.get('HOTEL_VOICE_DATA', str(Path(os.environ['LOCALAPPDATA']) / 'HotelVoice')))
ROOT.mkdir(parents=True, exist_ok=True)
AUDIO = ROOT / 'recordings'
AUDIO.mkdir(exist_ok=True)
DB = ROOT / 'records.sqlite3'
MODELS = Path(os.environ.get('HOTEL_VOICE_MODELS', ROOT / 'models'))
FRONTEND = Path(__file__).resolve().parents[1] / 'dist-local'
TOKEN = secrets.token_urlsafe(32)
POOL = concurrent.futures.ThreadPoolExecutor(max_workers=1)
ASR = None
from local.audio import decode, SAMPLE_RATE, MAX_SECONDS
MAX_BYTES = 150 * 1024 * 1024

@contextmanager
def connection():
    c = sqlite3.connect(workspaces.data_path(DB), timeout=30)
    c.row_factory = sqlite3.Row
    try:
        with c:
            yield c
    finally:
        c.close()

def migrate_recordings():
    workspaces.data_path(AUDIO).mkdir(parents=True, exist_ok=True)
    with connection() as c:
        c.execute('CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
        badge_archive.migrate(c)
        for row in c.execute('SELECT * FROM records').fetchall():
            item = json.loads(row['data'])
            if item['status'] in ['queued', 'diarizing', 'transcribing', 'analyzing']:
                if item.get('autoAnalyze'):
                    item.update(status='uploaded', error=None, progress=0)
                else:
                    item.update(status='error', error='上次服务已中断。请重新分析。')
                c.execute('UPDATE records SET data=? WHERE id=?', (json.dumps(item, ensure_ascii=False), item['id']))


migrate_recordings()

def all_records():
    with connection() as c:
        return [json.loads(r['data']) for r in c.execute('SELECT data FROM records ORDER BY rowid DESC')]

def record(id):
    with connection() as c:
        row = c.execute('SELECT data FROM records WHERE id=?', (id,)).fetchone()
    if not row:
        raise HTTPException(404, '录音不存在')
    return json.loads(row['data'])

def save(item):
    with connection() as c:
        c.execute('INSERT INTO records(id,data) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data', (item['id'], json.dumps(item, ensure_ascii=False)))

@contextmanager
def edit_record(id):
    """Serialize reads and edits so concurrent reviews cannot overwrite each other."""
    with connection() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT data FROM records WHERE id=?',(id,)).fetchone()
        if not row:
            raise HTTPException(404,'录音不存在')
        item = json.loads(row[0])
        yield db,item
        db.execute('UPDATE records SET data=? WHERE id=?',(json.dumps(item,ensure_ascii=False),id))

def update(id, **values):
    with edit_record(id) as (_, item):
        item.update(values)

def model_status():
    sense = (MODELS / 'sensevoice/model.int8.onnx').exists() and (MODELS / 'sensevoice/tokens.txt').exists()
    return {'asr': sense, 'diarization': speakers_ready(MODELS), 'analysis': True,
            'semantic': bool(os.environ.get('DEEPSEEK_API_KEY', '').strip()), 'provider': 'deepseek',
            'storage': str(workspaces.data_path(DB).parent), 'asrModel': 'SenseVoice · 连续发言转写',
            'speakerModel': 'Pyannote + 3D-Speaker · 本地声纹聚类',
            'analysisModel': MODEL, 'badgeReportVersion': REPORT_VERSION, 'maxMinutes': 30, 'maxMB': 150}


from local.patrol import Patrol, router as patrol_router
from local import collector_api, hub_ssh
from local.vision_api import repair_gesture_times, submit_capture, submit_event


@asynccontextmanager
async def business_workers(app):
    migrate()
    with database() as db:
        db.execute("UPDATE agent_messages SET state='interrupted' WHERE state='running'")
        db.execute("""UPDATE agent_calls SET state='interrupted',result=?
            WHERE state='running'""",(json.dumps({"error":"服务重启，执行结果待核对。请查阅业务记录。"},ensure_ascii=False),))
    badge_sync = app.state.badge_sync
    delivery = app.state.delivery
    phones = PhoneWorker()
    app.state.phones=phones
    phones.start()
    badge_sync.stop.clear()
    sync_thread = threading.Thread(target=copy_context().run, args=(badge_sync.run,), name='badge-sync', daemon=True)
    sync_thread.start()
    delivery.start()
    alerts=asyncio.create_task(duty_clock(app))
    try:
        yield
    finally:
        delivery.stop.set()
        alerts.cancel()
        await asyncio.gather(alerts,return_exceptions=True)
        badge_sync.stop.set()
        badge_sync.wake.set()
        await asyncio.to_thread(sync_thread.join)
        await asyncio.to_thread(delivery.close)
        phones.stop()



async def close_workspace(resources, hotel):
    with workspaces.select(hotel):
        await resources.aclose()


async def attach_workspace(root, hotel):
    resources = AsyncExitStack()
    with workspaces.select(hotel):
        try:
            migrate_recordings()
            child = build_app(hotel)
            child.state.workspace_root = root
            child.state.hotels = root.state.hotels
            tokens = root.state.collector_tokens
            child.state.collector_tokens = {hotel: tokens[hotel]} if hotel in tokens else {}
            child.state.patrol = root.state.patrol
            hub = hub_ssh.HubConnection(hotel, ROOT, tokens.get(hotel), root.state.patrol)
            child.state.hub_ssh = hub
            hub.start()
            resources.push_async_callback(hub.stop)
            await resources.enter_async_context(business_workers(child))
        except BaseException:
            await resources.aclose()
            raise
    root.state.workspace_stack.push_async_callback(close_workspace, resources, hotel)
    root.state.workspaces[workspaces.key(hotel)] = child


@asynccontextmanager
async def lifespan(app):
    tokens = collector_api.configured_tokens()
    scheduler = Patrol(ROOT, submit_capture, submit_event=submit_event,
                       frontdesk_capture=bool(tokens), collector_hotels=tokens.keys())
    from local.vision_api import report_index
    with report_index() as db:
        recorded = {row[0] for row in db.execute("SELECT DISTINCT hotel FROM jobs")}
    with scheduler.connection() as db:
        recorded.update(row[0] for row in db.execute("SELECT hotel FROM cameras UNION SELECT hotel FROM attempts"))
    hotels = workspaces.names(recorded.union(tokens, registered_hotels(ROOT)))
    repair_gesture_times(scheduler)
    app.state.collector_tokens = tokens
    app.state.patrol = scheduler
    async with AsyncExitStack() as stack:
        app.state.workspace_stack = stack
        app.state.workspace_lock = asyncio.Lock()
        scheduler.start()
        stack.callback(scheduler.stop)
        await stack.enter_async_context(business_workers(app))
        app.state.hotels = hotels
        try:
            for hotel in hotels:
                await attach_workspace(app, hotel)
            yield
        finally:
            app.state.workspaces.clear()
            app.state.hotels = []


business = APIRouter()
business.include_router(patrol_router)
business.include_router(collector_api.router)
business.include_router(hub_ssh.router)
business.include_router(access.router)
business.include_router(badge_archive.router(connection,edit_record))
from local.phone_insights import router as phone_insights_router
from local.phone_reports import router as phone_reports_router
from local.phone_desk import router as desk_router, duty_clock
business.include_router(desk_router)
business.include_router(phone_insights_router)
business.include_router(phone_reports_router)
business.include_router(phone_router)


class HotelSetup(BaseModel):
    hotel: str = Field(min_length=1, max_length=80)
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=12, max_length=512, repr=False)

    @field_validator("hotel", "username")
    @classmethod
    def valid_name(cls, value):
        if not value.strip() or value != value.strip() or not value.isprintable() or "://" in value:
            raise ValueError("名称不能为空、含首尾空格或控制字符")
        return value


@business.post('/api/hotels')
async def create_hotel(body: HotelSetup, request: Request):
    user = access.identity(request)
    if not user or user['role'] != '管理员' or 'hotel.agent_actor' in request.scope:
        raise HTTPException(403, '只有管理员可以在设置页添加酒店')
    root = request.app.state.workspace_root
    async with root.state.workspace_lock:
        folder = workspaces.directory(ROOT, body.hotel).resolve()
        if folder.parent != (ROOT / 'hotels-v1').resolve():
            raise HTTPException(409, '酒店数据目录不在当前运行目录内')
        if body.hotel in root.state.hotels or folder.exists():
            raise HTTPException(409, '该酒店已登记，请进入现有酒店；不会覆盖已有账号或数据')
        folder.mkdir(parents=True)
        try:
            with workspaces.select(body.hotel):
                migrate()
                access.set_user(body.username, body.password, '管理员', '')
            await attach_workspace(root, body.hotel)
        except BaseException:
            # Only this request's newly created hashed hotel directory is removed.
            shutil.rmtree(folder)
            raise
        root.state.hotels.append(body.hotel)
        root.state.hotels.sort()
    return {'name': body.hotel, 'key': workspaces.key(body.hotel)}

@business.get('/api/ping')
def ping():
    return {'service': 'hotel-voice', 'ok': True}

async def local_boundary(request: Request, call_next):
    # This ASGI scope value is set only by the authenticated agent dispatcher.
    if "hotel.agent_actor" in request.scope and request.url.path not in collector_api.ENDPOINTS:
        return await call_next(request)
    # Reject cross-site writes and DNS-rebinding. API operations require a per-process token.
    path = request.url.path
    writing = request.method not in ('GET','HEAD','OPTIONS')
    origin = request.headers.get('origin')
    if access.STORE:
        if request.headers.get('host') != access.ORIGIN.split('://',1)[1]:
            return JSONResponse({'detail':'门店地址不匹配'},status_code=403)
    elif request.url.hostname not in ('127.0.0.1','localhost','testserver'):
        return JSONResponse({'detail':'仅允许本机访问'},status_code=403)
    # Machine routes authenticate their bearer credential in a router dependency.
    collector_request = path in collector_api.ENDPOINTS and request.method == 'POST'
    if access.STORE and not collector_request:
        if writing and origin != access.ORIGIN:
            return JSONResponse({'detail':'请求来源无效'},status_code=403)
        if path.startswith('/api/') and path not in ('/api/session','/api/session/login','/api/ping'):
            user = access.identity(request)
            if not user:
                return JSONResponse({'detail':'请登录门店账号'},status_code=401)
            if not access.allowed(user,path,request.method):
                return JSONResponse({'detail':'当前岗位无权操作'},status_code=403)
    elif not collector_request and writing and path.startswith('/api/'):
        if origin and origin not in LOCAL_ORIGINS:
            return JSONResponse({'detail':'拒绝跨站请求'},status_code=403)
        if not secrets.compare_digest(request.headers.get('x-local-token',''), TOKEN):
            return JSONResponse({'detail':'页面已过期，请刷新'},status_code=403)
    legacy = request.app.state.hotel is None and bool(request.app.state.hotels) and not collector_request
    scope_token = workspaces.legacy_camera.set(legacy)
    try:
        response = await call_next(request)
    finally:
        workspaces.legacy_camera.reset(scope_token)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    if request.url.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    return response

@business.get('/api/status')
def status():
    return {**model_status(), 'token': 'session' if access.STORE else TOKEN}

@business.get('/api/overview')
def overview(request:Request):
    from local.vision_api import report_index
    user=access.identity(request)
    stats={}
    if user['role'] in access.QUALITY:
        with report_index() as db:
            stats['camera']=db.execute("SELECT count(*) FROM jobs WHERE review='待整改' AND (? IS NULL OR hotel=?)", (workspaces.camera_scope(),)*2).fetchone()[0]
        stats['badge']=sum(r['status']=='done' and not r.get('reviewed') for r in all_records())
    with database() as db:
        if user['role'] in access.PHONE:
            stats['duty']=db.execute("SELECT count(*) FROM phone_alert_tasks t JOIN calls c ON c.id=t.call_id JOIN phone_alerts a ON a.call_id=c.id WHERE c.test=0 AND t.state='待接手' AND a.level IN ('S','A') AND a.state<>'已排除'").fetchone()[0]
            stats['phone']=db.execute("SELECT count(*) FROM items i JOIN calls c ON c.id=i.call_id WHERE i.state='待确认' AND c.test=0").fetchone()[0]
        if user['role'] in access.PHONE or user['role']=='部门员工':
            clause,args=('',()) if user['role'] in access.PHONE else (' AND o.department=?',(user['department'],))
            stats['overdue']=db.execute("SELECT count(*) FROM orders o JOIN items i ON i.id=o.item JOIN calls c ON c.id=i.call_id WHERE o.state!='已关闭' AND o.due<? AND c.test=0"+clause,(time.time(),*args)).fetchone()[0]
    return stats

@business.get('/api/reports')
def reports(request:Request):
    from local.vision_api import report_index
    role=access.identity(request)['role']
    report={}
    if role in access.QUALITY:
        with report_index() as db:
            report['摄像头巡检']={k:v for k,v in db.execute("SELECT review,count(*) FROM jobs WHERE (? IS NULL OR hotel=?) GROUP BY review", (workspaces.camera_scope(),)*2)}
        with connection() as db:
            report['胸牌语音']={k:v for k,v in db.execute(
                "SELECT CASE json_extract(data,'$.source') WHEN '胸牌' THEN '胸牌归档' WHEN '挂牌' THEN '挂牌归档' ELSE '历史导入' END,count(*) FROM records GROUP BY 1")}
    if role in access.PHONE:
        with database() as db:
            report['前台电话']={k:v for k,v in db.execute('SELECT direction,count(*) FROM calls WHERE test=0 GROUP BY direction')}
            report['电话工单']={k:v for k,v in db.execute('SELECT o.state,count(*) FROM orders o JOIN items i ON i.id=o.item JOIN calls c ON c.id=i.call_id WHERE c.test=0 GROUP BY o.state')}
    return report

@business.get('/api/records')
def list_records():
    return all_records()

@business.get('/api/badge/record-index')
def badge_record_index(offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    with connection() as db:
        rows = db.execute("""SELECT id, data->>'$.filename' AS filename, data->>'$.status' AS status,
            data->>'$.report.scene' AS scene, data->>'$.recordedAt' AS recordedAt,
            data->>'$.test' AS test FROM records ORDER BY rowid DESC LIMIT ? OFFSET ?""", (limit + 1, offset)).fetchall()
    return dict(records=[dict(r) for r in rows[:limit]], nextOffset=offset + limit if len(rows) > limit else None)

@business.get('/api/records/{id}')
def get_record(id: str):
    return record(id)

@business.get('/api/records/{id}/export')
def export_record(id:str):
    item = record(id)
    if (item.get('report') or {}).get('reportVersion', 1) >= 3:
        return {k:item[k] for k in ('id','hotel','filename','source','duration','test','reviewed','report') if k in item}
    return item

@business.post('/api/upload')
async def upload(file: UploadFile = File(...), employee: str = Form(''), scene: str = Form('自动识别'), note: str = Form(''), language: str = Form('zh'), diarization: bool | None = Form(None), speakerCount: int = Form(2), badge: str = Form(''), recordedAt: str = Form(''), source: str = Form('历史导入'), test: bool = Form(False), position: str = Form('')):
    item = await run_in_threadpool(store_recording, iter(lambda: file.file.read(1024 * 1024), b''),
                                   file.filename or '', employee, scene, note, language, diarization,
                                   speakerCount, badge, recordedAt, source, test, position=position)
    await run_in_threadpool(queue_badge_analysis)
    return record(item['id'])


def store_recording(chunks, filename, employee, scene, note, language, diarization, speakerCount,
                    badge, recordedAt, source, test, remote_key=None, position=''):
    extension = Path(filename).suffix.lower()
    if extension not in ('.wav', '.mp3', '.m4a', '.aac', '.ogg', '.flac', '.mp4', '.webm'):
        raise HTTPException(400, '请选择 WAV、MP3、M4A、AAC、OGG、FLAC、MP4 或 WEBM 音频')
    if scene == '其他':  # Older upload forms used this as their unassigned hint.
        scene = '自动识别'
    if scene != '自动识别' and scene not in SCENES:
        raise HTTPException(400, '场景无效')
    if language not in ('zh','auto') or not 0 <= speakerCount <= 8:
        raise HTTPException(400, '转写语言或说话人数无效')
    if diarization is None:
        diarization = speakers_ready(MODELS)
    if recordedAt:
        try:
            datetime.fromisoformat(recordedAt)
        except ValueError:
            raise HTTPException(400,'录制时间无效')
    id = uuid.uuid4().hex
    path = workspaces.data_path(AUDIO) / (id + extension)
    size = 0
    try:
        with path.open('wb') as out:
            for chunk in chunks:
                size += len(chunk)
                if size > MAX_BYTES:
                    raise HTTPException(413, '单个文件不能超过 150 MB')
                out.write(chunk)
        if not size:
            raise HTTPException(400, '录音文件为空')
        with av.open(str(path)) as container:
            if not container.streams.audio:
                raise HTTPException(400, '文件中没有音轨')
            duration = float(container.duration / av.time_base) if container.duration else None
            if duration and duration > MAX_SECONDS:
                raise HTTPException(400, '第一版支持单段最多 30 分钟，请分段上传')
    except (HTTPException, SyncError, requests.RequestException):
        path.unlink(missing_ok=True)
        raise
    except Exception:
        path.unlink(missing_ok=True)
        raise HTTPException(400, '无法读取音频，请检查文件是否损坏')
    item = {'id': id, 'filename': Path(filename).name, 'extension': extension, 'size': size, 'duration': duration, 'employee': employee.strip()[:80] or '未指定员工', 'sceneHint': scene, 'note': note[:1500], 'createdAt': datetime.now(timezone.utc).isoformat(), 'status': 'uploaded', 'progress': 0, 'segments': [], 'report': None, 'reviewed': False, 'language':language, 'diarization':diarization,'speakerCount':speakerCount,'asrRevision':3}
    item.update(hotel=workspaces.current.get() or '', position='前台' if position == '前台' else '', source=source if source in ('胸牌','挂牌') else '历史导入', test=bool(test), autoAnalyze=True, badge=badge.strip()[:80], recordedAt=recordedAt[:40])
    try:
        with connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if remote_key:
                device = db.execute('''SELECT d.id,d.position FROM badge_devices d JOIN badge_sync_config c ON d.app=c.app
                    WHERE d.app=? AND d.number=? AND d.enabled AND NOT d.retired AND c.enabled''',remote_key[:2]).fetchone()
                if not device:
                    raise SyncError('设备同步已暂停')
                item.update(deviceId=device['id'], position=device['position'])
                accepted = db.execute('INSERT OR IGNORE INTO badge_sync_files VALUES(?,?,?,?)', (*remote_key, id))
                if not accepted.rowcount:
                    path.unlink(missing_ok=True)
                    return None
                item['importedFrom'] = '悦航益'
            elif item['badge']:
                device = db.execute('''SELECT d.id,d.position FROM badge_devices d JOIN badge_sync_config c ON d.app=c.app
                    WHERE d.number=? AND d.source=?''',(item['badge'],item['source'])).fetchone()
                if device:
                    item.update(deviceId=device['id'], position=device['position'])
            stamp = badge_scripts.recording_time(recordedAt)
            if stamp and item.get('deviceId') and not employee.strip():
                name = badge_scripts.wearer(db, item['deviceId'], stamp.date().isoformat())
                if name:
                    item.update(employee=name, employeeSource='device')
            db.execute('INSERT INTO records VALUES(?,?)', (id, json.dumps(item, ensure_ascii=False)))
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return item


def ingest_badge(chunks, filename, device, metadata, config):
    key = (config['app'], device['number'], filename)
    return store_recording(chunks, filename, '', '自动识别', '', 'zh', None, 2, device['number'],
                           metadata.get('startTime') or '', device['source'], bool(config['test']), key)


def queue_badge_analysis():
    health = model_status()
    with connection() as db:
        pending = db.execute("""SELECT id FROM records WHERE data->>'$.autoAnalyze'=1 AND data->>'$.status'='uploaded'
                                AND (json_array_length(data,'$.segments')>0 OR (? AND (NOT coalesce(data->>'$.diarization',0) OR ?)))
                                ORDER BY rowid LIMIT 5""", (health['asr'], health.get('diarization', False))).fetchall()
    for row in pending:
        try:
            analyze(row[0])
        except HTTPException as exc:
            if exc.status_code == 429:
                break
            if exc.status_code not in (409, 503):
                raise





class Review(BaseModel):
    reviewed: bool
    note: str | None = Field(default=None,max_length=1500)

@business.patch('/api/records/{id}/review')
def review(id: str, body: Review):
    with edit_record(id) as (_,item):
        if item['status'] != 'done':
            raise HTTPException(409, '分析完成后才可复核')
        if body.note is not None:
            item['reviewNote']=body.note
        item.update(reviewed=body.reviewed, reviewedAt=datetime.now(timezone.utc).isoformat() if body.reviewed else None)
    return item

class TaskUpdate(BaseModel):
    done: bool

@business.patch('/api/records/{id}/tasks/{index}')
def task_update(id: str, index: int, body: TaskUpdate):
    with edit_record(id) as (_,item):
        tasks = (item.get('report') or {}).get('todos', [])
        if not 0 <= index < len(tasks):
            raise HTTPException(404, '待办不存在')
        tasks[index]['done'] = body.done
    return item

class SpeakerLabel(BaseModel):
    name: str = Field(min_length=1,max_length=40)

@business.patch('/api/records/{id}/speakers/{speaker_id}')
def speaker_label(id: str, speaker_id: str, body: SpeakerLabel):
    with edit_record(id) as (_,item):
        if item['status'] not in ('done','error'):
            raise HTTPException(409,'请等待本次分析结束后再命名说话人')
        if speaker_id not in item.get('speakers',{}):
            raise HTTPException(404,'说话人分组不存在')
        name=body.name.strip()
        if not name:
            raise HTTPException(400,'名称不能为空')
        item['speakers'][speaker_id].update(name=name,source='manual')
        for segment in item['segments']:
            if segment.get('speakerId')==speaker_id:
                segment['speaker']=name
        item['reviewed']=False
        item.pop('reviewedAt',None)
    return item

class RetrySpeech(BaseModel):
    language: str = 'zh'
    diarization: bool = True
    speakerCount: int = Field(default=2,ge=0,le=8)

@business.post('/api/records/{id}/retranscribe')
def retranscribe(id: str, body: RetrySpeech):
    item=record(id)
    if item['status'] in ('queued','diarizing','transcribing','analyzing'):
        raise HTTPException(409,'本次分析尚未完成')
    if body.language not in ('zh','auto'):
        raise HTTPException(400,'语言选项无效')
    if body.diarization and not speakers_ready(MODELS):
        raise HTTPException(503,'本地声纹模型尚未就绪')
    if sum(r['status'] in ('queued','diarizing','transcribing','analyzing') for r in all_records())>=5:
        raise HTTPException(429,'队列已满，请稍后重试')
    child={k:v for k,v in item.items() if k in ('hotel','extension','size','duration','employee','sceneHint','note','source','badge','recordedAt','test','wasMarkedTest','employeeSource','deviceId','position')}
    child.update(id=uuid.uuid4().hex,filename=Path(item['filename']).stem+('-双人对话复核' if body.speakerCount==2 else '-对话复核')+item['extension'],sourceId=id,createdAt=datetime.now(timezone.utc).isoformat(),status='queued',progress=0,segments=[],report=None,reviewed=False,language=body.language,diarization=body.diarization,speakerCount=body.speakerCount,asrRevision=3)
    shutil.copyfile(workspaces.data_path(AUDIO)/(id+item['extension']),workspaces.data_path(AUDIO)/(child['id']+child['extension']))
    save(child)
    POOL.submit(copy_context().run, process,child['id'])
    return child

class RecordingMetadata(BaseModel):
    filename: str = Field(min_length=1, max_length=240)
    employee: str = Field(max_length=80)
    note: str = Field(max_length=1500)


@business.patch('/api/records/{id}/metadata')
def update_metadata(id: str, body: RecordingMetadata):
    name = body.filename.strip()
    if not name or Path(name).name != name or any(ord(c) < 32 or c in '/\\' for c in name):
        raise HTTPException(400, '请输入有效的录音名称')
    with edit_record(id) as (_, item):
        if item['status'] in ('queued', 'diarizing', 'transcribing', 'analyzing'):
            raise HTTPException(409, '请等待分析结束后编辑')
        if body.employee.strip() != item.get('employee'):
            item['employeeSource'] = 'manual'
        item.update(filename=name, employee=body.employee.strip() or '未指定员工', note=body.note.strip())
    return item


@business.delete('/api/records/{id}')
def remove(id: str):
    with connection() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT data FROM records WHERE id=?', (id,)).fetchone()
        if not row:
            raise HTTPException(404, '录音不存在')
        item = json.loads(row[0])
        if item['status'] in ('queued', 'diarizing', 'transcribing', 'analyzing'):
            raise HTTPException(409, '请等待分析结束后删除')
        db.execute('DELETE FROM records WHERE id=?', (id,))
    # Keep the vendor file receipt so the next poll cannot reimport a deleted recording.
    for path in (workspaces.data_path(AUDIO) / (id + item['extension']), workspaces.data_path(AUDIO) / (id + '.play.wav')):
        path.unlink(missing_ok=True)
    return {'ok': True}

@business.get('/api/records/{id}/audio')
def audio(id: str):
    item = record(id)
    preview = workspaces.data_path(AUDIO) / (id + '.play.wav')
    path = preview if preview.exists() else workspaces.data_path(AUDIO) / (id + item['extension'])
    if not path.is_file():
        raise HTTPException(404,'本机录音文件不存在')
    return FileResponse(path)

def transcribe(id):
    global ASR
    item = record(id)
    values = decode(workspaces.data_path(AUDIO) / (id + item['extension']))
    duration = len(values) / SAMPLE_RATE
    # Browser-compatible playback; raw audio is preserved separately.
    import wave
    with wave.open(str(workspaces.data_path(AUDIO) / (id + '.play.wav')), 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes((np.clip(values, -1, 1) * 32767).astype('<i2').tobytes())
    rms = float(np.sqrt(np.mean(values ** 2)))
    clipped = float(np.mean(np.abs(values) >= .995))
    warnings = ['声纹分组不等于员工身份确认；同一分组仍可能混入其他人，标签仅在本次录音内有效。', '单声道重叠讲话尚未做声音分离；检测结果也不能排除未发现的重叠。', '未计算客户可听清率或背景噪声信噪比；请回听确认轻声与口音内容。']
    if rms < .006:
        warnings.append('整体音量较低，可能存在漏字。')
    if clipped > .002:
        warnings.append('检测到较多接近满幅的采样点，可能存在失真。')
    quality = {'rmsDb': round(20 * math.log10(max(rms, 1e-8)), 1), 'clippedPercent': round(clipped * 100, 3), 'warnings': warnings}
    update(id, duration=duration, quality=quality)
    def progress(stage,fraction):
        update(id,status=stage,progress=round(10+20*fraction if stage=='diarizing' else 30+30*fraction))
    result=recognize_turns(values,MODELS,language=item.get('language','zh'),expected_speakers=item.get('speakerCount',2),use_speakers=item.get('diarization',False),progress=progress)
    segments=result['segments']
    quality['warnings'].extend(result['warnings'])
    quality['detectedOverlapSeconds']=result['overlapSeconds']
    update(id,quality=quality,segments=segments,speakers=result['speakers'],speakerTurns=result['speakerTurns'],asrRevision=3)
    if not segments:
        raise ValueError('未识别到可用语音。请检查是否静音或严重噪声。')
    return segments

def process(id):
    try:
        item = record(id)
        segments = item.get('segments')
        if not segments:
            update(id, status='transcribing', progress=5)
            segments = transcribe(id)
        update(id, status='analyzing', progress=65)
        # Version 5 recordings predate the upload-time position snapshot.
        if 'position' not in item and item.get('deviceId'):
            with connection() as db:
                device = db.execute('SELECT position FROM badge_devices WHERE id=?', (item['deviceId'],)).fetchone()
            item['position'] = device['position'] if device else ''
            update(id, position=item['position'])
        report = analyze_segments(segments, item, lambda value: update(id, progress=value),
                                  lambda scenes: update(id, detectedScenes=scenes, progress=72))
        update(id, status='done', progress=100, report=report)
    except Exception as exc:
        # Never expose transcript contents in errors or logs.
        update(id, status='error', error=str(exc)[:300])

    else:
        # Daily script checks can retry from this transcript without invalidating the scene report.
        try:
            badge_scripts.prepare_record(connection, edit_record, record(id))
        except (ValueError, RuntimeError, requests.RequestException, HTTPException):
            pass


def ensure_queue_space(db):
    active = db.execute("""SELECT count(*) FROM records WHERE json_extract(data,'$.status')
                        IN ('queued','diarizing','transcribing','analyzing')""").fetchone()[0]
    if active >= 5:
        raise HTTPException(429, '队列已满，请等待已有任务完成')


@business.post('/api/records/{id}/deepseek-copy')
def deepseek_copy(id: str):
    child_id = uuid.uuid4().hex
    files = []
    try:
        with edit_record(id) as (db, original):
            if original['status'] != 'done' or not original.get('segments') or (original.get('report') or {}).get('reportVersion', 1) >= REPORT_VERSION:
                raise HTTPException(409, '请选择已有转写的历史报告')
            prior = db.execute("""SELECT data FROM records WHERE json_extract(data,'$.deepseekSource')=? AND data->>'$.deepseekVersion'=?""", (id, REPORT_VERSION)).fetchone()
            if prior:
                return json.loads(prior[0])
            ensure_queue_space(db)
            child = {k: original[k] for k in ('hotel','extension','size','duration','employee','sceneHint','note',
                     'source','badge','recordedAt','test','wasMarkedTest','employeeSource','deviceId','position','language','diarization','speakerCount',
                     'asrRevision','segments','speakers','speakerTurns','quality') if k in original}
            title = original['filename']
            if original.get('deepseekSource'):
                title = title.removesuffix(f" · DeepSeek 分析 v{original.get('deepseekVersion')}").removesuffix(' · DeepSeek 分析')
            else:
                title = Path(title).stem
            child.update(id=child_id, sourceId=id, deepseekSource=id, deepseekVersion=REPORT_VERSION, filename=f'{title} · DeepSeek 分析 v{REPORT_VERSION}',
                         createdAt=datetime.now(timezone.utc).isoformat(), status='queued', progress=0, report=None, reviewed=False)
            for suffix in (original['extension'], '.play.wav'):
                source = workspaces.data_path(AUDIO) / (id + suffix)
                if suffix == '.play.wav' and not source.exists():
                    continue
                target = workspaces.data_path(AUDIO) / (child_id + suffix)
                files.append(target)
                shutil.copyfile(source, target)
            db.execute('INSERT INTO records VALUES(?,?)', (child_id, json.dumps(child, ensure_ascii=False)))
    except Exception:
        for target in files:
            target.unlink(missing_ok=True)
        raise
    POOL.submit(copy_context().run, process, child_id)
    return child


def empty_report_can_retry(item):
    report = item.get('report') or {}
    return (item['status'] == 'done' and item.get('segments') and report.get('mode') == 'noEvidence'
            and not report.get('scene') and not item.get('reviewed') and not item.get('reviewNote')
            and not any(report.get(group) for group in badge_archive.GROUPS)
            and report.get('reportVersion', 1) < REPORT_VERSION)


@business.post('/api/records/{id}/analyze')
def analyze(id: str):
    item = record(id)
    if item['status'] in ('queued', 'diarizing', 'transcribing', 'analyzing'):
        raise HTTPException(409, '这条录音已在分析队列中')
    if item['status'] == 'done' and not empty_report_can_retry(item):
        raise HTTPException(409, '已有分析报告，请保留复核与待办结果')
    health = model_status()
    if not item.get('segments') and not health['asr']:
        raise HTTPException(503, '本地模型尚未就绪，请等待模型下载或启动完成')
    if not item.get('segments') and item.get('diarization') and not health['diarization']:
        raise HTTPException(503,'本地声纹模型尚未就绪')
    with edit_record(id) as (db, latest):
        ensure_queue_space(db)
        if latest['status'] not in ('error', 'uploaded') and not empty_report_can_retry(latest):
            raise HTTPException(409, '录音状态已变更，请刷新重试')
        latest.update(status='queued', progress=0, error=None, detectedScenes=[], report=None)
    POOL.submit(copy_context().run, process, id)
    return record(id)

from local.vision_api import router as vision_router
business.include_router(vision_router)

from local.agent_api import router as agent_router
business.include_router(agent_router)

def build_app(hotel=None):
    instance = FastAPI(title='栖鉴 · 酒店智能巡检与服务分析', lifespan=lifespan if hotel is None else None)
    instance.state.hotel = hotel
    instance.state.workspace_root = instance
    instance.state.hotels = []
    sync = BadgeSync(connection, ingest_badge, queue_badge_analysis)
    instance.state.badge_sync = sync
    instance.state.delivery = Delivery(connection, edit_record)
    instance.middleware('http')(local_boundary)
    instance.include_router(business)
    instance.include_router(sync.router())
    instance.include_router(sync.directory.router())
    instance.include_router(wecom_api.router(instance.state.delivery))
    for channel in ("camera", "voice", "phone"):
        instance.include_router(wecom_api.router(instance.state.delivery, channel, "/api/wecom/" + channel))
    if FRONTEND.exists():
        instance.mount('/', StaticFiles(directory=FRONTEND, html=True), name='frontend')
    return instance


app = build_app()
badge_sync = app.state.badge_sync
app.state.workspaces = {}
app.add_middleware(workspaces.WorkspaceRoutes, hotels=app.state.workspaces)
