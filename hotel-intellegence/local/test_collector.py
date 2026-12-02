"""Front-desk capture protocol with synthetic camera frames and isolated storage."""
from concurrent.futures import Future, ThreadPoolExecutor
import json
from io import StringIO
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from PIL import Image

from local.camera_collector import collector
from local.patrol import Camera, Patrol


class CollectorTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        with patch.dict(os.environ, HOTEL_VOICE_DATA=root.name):
            from local import access, platform_db, server
        self.future = Future()
        self.submit = Mock(side_effect=lambda c, frames, t, key: (key, self.future))
        self.patrol = Patrol(Path(root.name), self.submit, frontdesk_capture=True, submit_event=Mock())
        self.assertIsNone(self.patrol.watchers)
        self.patrol.add([Camera(name='测试前台', url='rtsp://synthetic.invalid/test', scene='前台接待')])
        token = 'synthetic-collector-token-for-tests-only'
        for change in (patch.object(platform_db, 'DB', Path(root.name) / 'platform.sqlite3'),
                       patch.object(access, 'STORE', True), patch.object(access, 'ORIGIN', 'https://test.invalid'),
                       patch.object(server.app.state, 'patrol', self.patrol, create=True),
                       patch.object(server.app.state, 'collector_tokens', {'': token}, create=True)):
            change.start()
            self.addCleanup(change.stop)
        platform_db.migrate()
        self.client = TestClient(server.app, base_url='https://test.invalid')
        self.addCleanup(self.client.close)
        self.headers = {'Authorization': 'Bearer ' + token}

    def post(self, action, body):
        return self.client.post('/api/patrol/collector/' + action, json=body, headers=self.headers)

    def test_scoped_auth_and_idempotent_upload(self):
        path = '/api/patrol/collector/claim'
        for headers in ({}, {'Authorization': 'Bearer wrong'}, {**self.headers, 'Origin': 'https://test.invalid'}):
            self.assertEqual(self.client.post(path, headers=headers).status_code, 401)
        self.assertEqual(self.client.get('/api/patrol', headers=self.headers).status_code, 401)
        task = self.post('claim', {}).json()['task']
        self.assertTrue(task['sequence'])
        self.assertIsNone(self.post('claim', {}).json()['task'])
        images = [(t, Image.new('RGB', (64, 48))) for t in (0, .5, 1)]
        with patch.object(collector, 'capture', return_value=images):
            payload = collector.collect(task)
        self.assertEqual(self.post('result', {**payload, 'frames': []}).status_code, 400)
        for _ in range(2):
            self.assertEqual(self.post('result', payload).json(), {'job': task['id']})
        self.submit.assert_called_once()
        camera, samples, stamp, key = self.submit.call_args.args
        self.assertEqual((camera['name'], stamp, key), ('测试前台', payload['captured'], task['id']))
        self.assertEqual([offset for offset, _ in samples], [0, .5, 1])
        self.future.set_result('未见异常')
        self.assertEqual(self.post('result', payload).json(), {'job': key})
        overview = self.patrol.overview()
        self.assertEqual(overview['captureMode'], 'frontdesk')
        self.assertEqual(overview['history'][0]['outcome'], '未见异常')
        self.assertNotIn('synthetic.invalid', str(overview))

    def test_lease_expiry_and_failed_capture(self):
        task = self.post('claim', {}).json()['task']
        with self.patrol.connection() as db:
            db.execute('UPDATE cameras SET started=0')
        self.patrol.expire_claims()
        payload = {'id': task['id'], 'failure': 'capture'}
        self.assertEqual(self.post('result', payload).status_code, 409)
        self.assertEqual(self.patrol.overview()['history'][0]['outcome'], '前台采集超时')
        with self.patrol.connection() as db:
            db.execute('UPDATE cameras SET due=0')
        payload['id'] = self.post('claim', {}).json()['task']['id']
        for _ in range(2):
            self.assertEqual(self.post('result', payload).json(), {'job': None})
        self.assertEqual(self.patrol.overview()['cameras'][0]['phase'], 'idle')
        self.submit.assert_not_called()

    def test_https_and_application_prefix(self):
        self.assertEqual(collector.endpoint('https://store.invalid/qijian/'),
                         'https://store.invalid/qijian/api/patrol/collector/')
        with self.assertRaises(ValueError):
            collector.endpoint('http://store.invalid')

    def test_hung_decoder_is_killed_and_failure_releases_task(self):
        task = self.post('claim', {}).json()['task']
        # Run a real blocked child, with no camera traffic or credentials on argv.
        script = self.patrol.root / 'blocked.py'
        script.write_text('import time\ntime.sleep(60)\n', encoding='utf-8')
        started = time.monotonic()
        with patch.object(collector, '__file__', str(script)), patch.object(collector, 'CAPTURE_TIMEOUT', .2):
            payload = collector.bounded_collect(task)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(payload, {'id': task['id'], 'failure': 'capture'})
        self.assertEqual(self.post('result', payload).json(), {'job': None})
        with self.patrol.connection() as db:
            db.execute('UPDATE cameras SET due=0')
        next_task = self.post('claim', {}).json()['task']
        self.assertNotEqual(next_task['id'], task['id'])

    def test_cycle_retries_same_payload_after_lost_upload_receipt(self):
        task = {'id': 'a'*32, 'timeout': 120}
        payload = {'id': task['id'], 'failure': 'capture'}
        with (patch.object(collector, 'bounded_collect', return_value=payload),
              patch.object(collector, 'post', side_effect=[{'task': task},
                    collector.requests.ReadTimeout(), {'job': None}]) as post,
              patch.object(collector.time, 'sleep')):
            self.assertIsNone(collector.cycle(Mock(), 'http://127.0.0.1:8765/api/patrol/collector/'))
        self.assertEqual(post.call_args_list[1].args[2], payload)
        self.assertEqual(post.call_args_list[2].args[2], payload)

    def test_capture_child_uses_stdin_without_loading_connection_settings(self):
        task = {'id': 'a'*32, 'url': 'rtsp://synthetic.invalid/test', 'sequence': False}
        with (patch.object(collector.sys, 'argv', ['collector.py', '--capture-once']),
              patch.object(collector.sys, 'stdin', StringIO(json.dumps(task))),
              patch.object(collector.sys, 'stdout', StringIO()) as output,
              patch.object(collector, 'settings') as settings,
              patch.object(collector, 'capture', return_value=[(None, Image.new('RGB', (64,48)))])):
            self.assertEqual(collector.main(), 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload['id'], task['id'])
        self.assertEqual(len(payload['frames']), 1)
        settings.assert_not_called()

    def test_capture_reconnects_after_timeout_without_leaking_credentials(self):
        task = {'id': 'a'*32, 'url': 'rtsp://synthetic:private@camera.invalid/test', 'sequence': False}
        payload = dict(id=task['id'], captured=time.time(), frames=[{'seconds': None, 'jpeg': 'synthetic'}])
        with patch.object(collector.subprocess, 'run', side_effect=[
                collector.subprocess.TimeoutExpired('child', 30),
                collector.subprocess.CompletedProcess('child', 0, json.dumps(payload).encode())]) as run:
            self.assertEqual(collector.bounded_collect(task), payload)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertNotIn('private', str(call.args))
            self.assertEqual(json.loads(call.kwargs['input']), task)

    def test_two_hotels_share_camera_address_but_not_tasks_or_receipts(self):
        from local import server
        tokens = {'测试甲店': 'a' * 32, '测试乙店': 'b' * 32}
        self.patrol.collector_hotels = tuple(tokens)
        cameras = [Camera(hotel=h, name='同名大堂', url=f'rtsp://{i}:test@synthetic.invalid/test')
                   for i,h in enumerate(tokens)]
        self.patrol.add(cameras)
        with self.assertRaises(sqlite3.IntegrityError):
            self.patrol.add([cameras[0]])
        with self.patrol.connection() as db:
            db.execute("UPDATE cameras SET due=0")
        def post(hotel, action, body):
            return self.client.post('/api/patrol/collector/'+action, json=body,
                                    headers={'Authorization': 'Bearer '+tokens[hotel]})
        a,b = tokens
        with patch.object(server.app.state, 'collector_tokens', tokens):
            with ThreadPoolExecutor(max_workers=2) as pool:
                tasks = list(pool.map(lambda h: post(h,'claim',{'hotel':b}).json()['task'], tokens))
            self.assertEqual([task['url'] for task in tasks],
                             [camera.url.get_secret_value() for camera in cameras])
            self.assertIsNone(post(a,'claim',{}).json()['task'])
            key = tasks[0]['id']
            with patch.object(collector, 'capture', return_value=[(None, Image.new('RGB',(32,24)))]):
                payload = collector.collect(tasks[0])
            self.assertEqual(post(b,'result',payload).status_code,409)
            self.assertEqual(post(b,'result',{'id':key,'failure':'capture'}).status_code,409)
            self.assertEqual(post(a,'result',payload).json(),{'job':key})
            self.future.set_result('未见异常')
            self.assertEqual(post(b,'result',payload).status_code,409)
            self.assertEqual(post(a,'result',payload).json(),{'job':key})
            self.assertEqual([r['hotel'] for r in self.patrol.overview(a)['history']], [a])
            self.assertEqual(self.patrol.overview(b)['cameras'][0]['last_job'],None)

    def test_no_shared_or_ambiguous_deployment_keys(self):
        from local.collector_api import configured_tokens
        with patch.dict(os.environ, HOTEL_PATROL_CAPTURE_MODE='frontdesk', HOTEL_COLLECTOR_TOKEN='',
                        HOTEL_COLLECTOR_TOKENS=json.dumps({'甲':'a'*32,'乙':'a'*32})):
            with self.assertRaises(ValueError):
                configured_tokens()
            os.environ['HOTEL_COLLECTOR_TOKENS']=json.dumps({'甲':'a'*32,'乙':'b'*32})
            self.assertEqual(set(configured_tokens()),{'甲','乙'})
            os.environ['HOTEL_COLLECTOR_TOKEN']='c'*32
            with self.assertRaises(ValueError):
                configured_tokens()

    def test_assign_old_point_and_keep_historical_hotel(self):
        from local import access, server
        client = TestClient(server.app, base_url='http://127.0.0.1:8765')
        self.addCleanup(client.close)
        old = self.patrol.overview()['cameras'][0]
        path = '/api/patrol/cameras/'+old['id']
        body = dict(name=old['name'],scene=old['scene'],hotel='甲店')
        with patch.object(access,'STORE',False):
            def edit(payload):
                return client.put(path,json=payload,headers={'x-local-token':server.TOKEN})
            self.assertEqual(edit(body).status_code,200)
            self.patrol.add([Camera(name=old['name'],scene=old['scene'],hotel='乙店',
                                    url='rtsp://synthetic.invalid/test')])
            # A legacy editor omitting hotel retains the assignment.
            self.assertEqual(edit({'name':old['name'],'scene':old['scene']}).status_code,200)
            with self.patrol.connection() as db:
                db.execute('UPDATE cameras SET due=0 WHERE id=?',(old['id'],))
            camera,run = self.patrol.claim('甲店')
            self.assertEqual(camera['id'],old['id'])
            self.assertEqual(edit({**body,'hotel':'丙店'}).status_code,409)
            with self.patrol.connection() as db:
                self.patrol.finish(db,old['id'],run,run,'未见异常',1)
            self.assertEqual(edit({**body,'hotel':'乙店'}).status_code,409)
            self.assertEqual(edit({**body,'hotel':'丙店'}).status_code,200)
            self.assertEqual(self.patrol.overview('甲店')['history'][0]['job'],run)
            self.assertEqual(self.patrol.overview('丙店')['history'],[])

    def test_legacy_report_index_and_hotel_pagination(self):
        from local import vision_api as vision
        with patch.object(vision,'INDEX',self.patrol.root/'reports.sqlite3'):
            with vision.report_index() as db:
                db.execute('CREATE TABLE jobs(id PRIMARY KEY,filename,created,scene,state,review)')
                db.execute("INSERT INTO jobs VALUES('old','旧点位','2025','公区卫生','已完成','待整改')")
            with vision.report_index() as db:
                vision.migrate_report_index(db)
            for key,hotel in [('a','甲'),('b','乙'),('c','甲')]:
                vision.index_report(dict(id=key,hotel=hotel,created=key,filename='大堂',
                                         scene='公区卫生',state='已完成',review='待整改'))
            self.assertEqual([r['id'] for r in vision.jobs(1,1,True,'甲')],['a'])
            self.assertEqual([r['id'] for r in vision.jobs(hotel='乙')],['b'])
            self.assertEqual([r['id'] for r in vision.jobs(hotel='')],['old'])

    def test_collector_endpoint_stays_protected_in_local_mode(self):
        from local import access, server
        client = TestClient(server.app, base_url='http://127.0.0.1:8765')
        self.addCleanup(client.close)
        path = '/api/patrol/collector/claim'
        with patch.object(access, 'STORE', False):
            self.assertEqual(client.post(path, headers={'x-local-token': server.TOKEN}).status_code, 401)
            with patch.object(server.app.state, 'collector_tokens', {}):
                self.assertEqual(client.post(path, headers=self.headers).status_code, 401)
            self.assertEqual(client.post(path, headers=self.headers).status_code, 200)
