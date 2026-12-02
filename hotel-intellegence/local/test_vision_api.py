"""Cloud vision routing with synthetic images and mocked API replies."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from local.vision_model import api_config, ask_vision, object_schema, TEXT


CONFIG = {'HOTEL_VISION_PROVIDER': 'remote', 'HOTEL_VISION_API_BASE': 'https://vision.example/v1',
          'HOTEL_VISION_MODEL': 'qwen3-vl-plus', 'HOTEL_VISION_API_KEY': 'synthetic-test-key'}


class VisionApiTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, CONFIG)
        self.env.start()
        self.addCleanup(self.env.stop)

    def reply(self, content, finish='stop'):
        return Mock(json=lambda: {'choices': [{'message': {'content': content}, 'finish_reason': finish}]})

    def test_images_schema_and_credentials_go_to_configured_cloud_api(self):
        schema = object_schema({'detail': TEXT})
        with patch('local.vision_model.requests.post', return_value=self.reply('{"detail":"合成测试"}')) as post:
            self.assertEqual(ask_vision('检查画面', iter(['data:image/jpeg;base64,test']), schema, 128), {'detail': '合成测试'})
        args, kwargs = post.call_args
        self.assertEqual(args, ('https://vision.example/v1/chat/completions',))
        self.assertEqual(kwargs['headers']['Authorization'], 'Bearer synthetic-test-key')
        body = kwargs['json']
        self.assertEqual(body['model'], CONFIG['HOTEL_VISION_MODEL'])
        self.assertEqual(body['response_format'], {'type': 'json_object'})
        self.assertFalse(body['enable_thinking'])
        self.assertIn(json.dumps(schema, ensure_ascii=False), body['messages'][0]['content'][0]['text'])
        self.assertEqual(body['messages'][0]['content'][1]['image_url']['url'], 'data:image/jpeg;base64,test')

    def test_missing_configuration_never_falls_back_to_local_inference(self):
        for settings in [{'HOTEL_VISION_API_KEY': ''}, {'HOTEL_VISION_PROVIDER': 'local'},
                         {'HOTEL_VISION_API_BASE': 'http://127.0.0.1:8767/v1'}]:
            with self.subTest(settings=settings), patch.dict(os.environ, settings), patch('local.vision_model.requests.post') as post:
                with self.assertRaises(ValueError):
                    ask_vision('测试', [], object_schema({'detail': TEXT}), 128)
                post.assert_not_called()

    def test_invalid_or_truncated_output_is_rejected(self):
        for content, finish in [('not-json', 'stop'), ('{}', 'stop'), ('{"detail":12}', 'stop'),
                                ('{"detail":"截断"}', 'length')]:
            with self.subTest(content=content, finish=finish), patch('local.vision_model.requests.post', return_value=self.reply(content, finish)):
                with self.assertRaises(ValueError):
                    ask_vision('测试', [], object_schema({'detail': TEXT}), 128)

    def test_cloud_errors_do_not_expose_credentials_or_response_body(self):
        for status in (401, 403, 429, 500):
            response = Mock(status_code=status)
            error = requests.HTTPError('synthetic-test-key private upstream body', response=response)
            with self.subTest(status=status), patch('local.vision_model.requests.post', side_effect=error):
                with self.assertRaises(ValueError) as raised:
                    ask_vision('测试', [], object_schema({'detail': TEXT}), 128)
                self.assertNotIn('synthetic-test-key', str(raised.exception))
                self.assertNotIn('private upstream', str(raised.exception))

    def test_cloud_configuration_requires_no_local_weights_or_process(self):
        from local import vision_api
        with tempfile.TemporaryDirectory() as directory, patch.object(vision_api, 'ROOT', Path(directory)), patch('subprocess.Popen') as launch:
            self.assertTrue(vision_api.installed())
            vision_api.ensure_model()
            launch.assert_not_called()
        with patch.dict(os.environ, {'HOTEL_VISION_API_KEY': ''}):
            self.assertFalse(vision_api.installed())

    def test_timeout_is_reported_without_local_fallback(self):
        with patch('local.vision_model.requests.post', side_effect=requests.Timeout('private upstream')) as post:
            with self.assertRaisesRegex(ValueError, '超时'):
                ask_vision('测试', [], object_schema({'detail': TEXT}), 128)
            self.assertEqual(post.call_count, 1)
