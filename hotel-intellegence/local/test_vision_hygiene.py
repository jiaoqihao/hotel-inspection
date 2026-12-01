from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from local.vision_model import FACILITIES, PROFILES, VISIBILITY, finding, inspect_floor, inspect_group


class HygieneTests(unittest.TestCase):
    def test_public_area_fire_checks_report_independently(self):
        checks = PROFILES['公区卫生']
        self.assertEqual(checks, ['地面垃圾', '桌面未清理', '垃圾桶满溢', '物品乱堆', '明火', '烟雾'])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'scene.jpg'
            frame = Image.new('RGB', (320, 240), 'white')
            frame.paste('gray', (0, 120, 320, 240))
            frame.save(path)
            for flame, smoke in [('发现异常', '未见异常'), ('无法判断', '发现异常')]:
                with self.subTest(flame=flame, smoke=smoke):
                    answers = {name: dict(status='未见异常', detail='合成测试观察') for name in checks}
                    for name in FACILITIES:
                        answers[name]['visibility'] = VISIBILITY[0]
                    answers['明火']['status'] = flame
                    answers['烟雾']['status'] = smoke
                    with patch('local.vision_model.ask_vision', side_effect=[{'detail': '未见异常'}, answers]) as ask:
                        findings = inspect_group(checks, [path], [None], '')
                    self.assertEqual(set(ask.call_args.args[2]['required']), set(checks) - {'地面垃圾'})
                    self.assertEqual([(f['name'], f['status'], f['level']) for f in findings[-2:]], [
                        (name, status, '优先核实' if status == '发现异常' else '')
                        for name, status in [('明火', flame), ('烟雾', smoke)]
                    ])

    def test_absent_obstructed_and_visible_facilities(self):
        for name in FACILITIES:
            for visibility, proposed, expected in [
                (VISIBILITY[0], '无法判断', '未见异常'),
                (VISIBILITY[2], '未见异常', '无法判断'),
                (VISIBILITY[1], '发现异常', '发现异常'),
            ]:
                with self.subTest(name=name, visibility=visibility):
                    status, _ = finding(dict(visibility=visibility, status=proposed, detail='模型说明'), name)
                    self.assertEqual(status, expected)

    def test_unobservable_is_not_equivalent_to_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory) / 'offline.jpg'
            Image.new('RGB', (320,240)).save(p)
            result = inspect_group(PROFILES['公区卫生'], [p], [None], '')
        self.assertTrue(all(r['status']=='无法判断' for r in result))

    def test_video_litter_visible_only_in_later_sample(self):
        answers = [{'detail':'未见异常'}, {'detail':'一张纸散落在地面上。'}, {'observation':'有垃圾'}]
        with patch('local.vision_model.ask_vision', side_effect=answers):
            status, detail = inspect_floor([Path('a.jpg'), Path('b.jpg')], [0, .5], '')
        self.assertEqual(status,'发现异常')
        self.assertIn('0.5 秒', detail)
