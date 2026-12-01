"""Verify interrupted delivery and replay with a temporary synthetic JPEG."""
import hashlib
from io import BytesIO
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from local.camera_collector.spool import send
from local.camera_collector.sync_spool import receive


class CameraSpoolTests(unittest.TestCase):
    def test_resume_after_lost_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / '1796110671067678330.jpg'
            Image.new('RGB', (32, 24), 'silver').save(source)
            data = source.read_bytes()
            wire = BytesIO()
            with self.assertRaises(ValueError):
                send(root, BytesIO(), wire)
            self.assertTrue(source.exists())
            target = root / 'received'
            for _ in range(2):
                wire.seek(0)
                ack = BytesIO()
                self.assertEqual(receive(wire, ack, target), 1)
            self.assertEqual([p.read_bytes() for p in target.iterdir()], [data])
            self.assertEqual(ack.getvalue().strip().decode(), hashlib.sha256(data).hexdigest())
            ack.seek(0)
            send(root, ack, BytesIO())
            self.assertFalse(source.exists())

    def test_incomplete_image_is_not_acknowledged(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = BytesIO()
            with self.assertRaises(ValueError):
                receive(BytesIO(b'{"stamp":1,"size":10,"sha256":""}\nabc'), output, Path(tmp))
            self.assertEqual(output.getvalue(), b'')
            self.assertFalse(list(Path(tmp).iterdir()))
