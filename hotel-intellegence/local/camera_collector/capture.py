"""RTSP frame sampling shared by local and front-desk capture."""
import time

import av
from PIL import Image


def thumbnail(image: Image.Image):
    image.thumbnail((1120, 840))
    return image.convert('RGB')


def capture(url, sequence):
    # Keep the decoded image in memory until the stream has been closed.
    result = []
    with av.open(url, format='rtsp', options={'rtsp_transport': 'tcp', 'allowed_media_types': 'video'},
                 timeout=(5, 7)) as src:
        stream = src.streams.video[0]
        deadline = time.monotonic() + 9
        start_pts = None
        start_clock = time.monotonic()
        for frame in src.decode(stream):
            if time.monotonic() > deadline:
                break
            if frame.pts is not None and frame.time_base is not None:
                stamp = float(frame.pts * frame.time_base)
                if start_pts is None:
                    start_pts = stamp
                offset = stamp - start_pts
            else:
                offset = time.monotonic() - start_clock
            if result and offset < len(result) * .5:
                continue
            result.append((round(max(offset, 0), 3) if sequence else None, thumbnail(frame.to_image())))
            if not sequence or len(result) == 3:
                break
    if not result:
        raise ValueError('no video frame')
    return result
