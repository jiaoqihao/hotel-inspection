"""Loopback endpoints for the local app and its two model services."""
import os

APP_PORT = int(os.environ.get('HOTEL_LOCAL_PORT', '8765'))
if not 1 <= APP_PORT <= 65533:
    raise ValueError('HOTEL_LOCAL_PORT must be between 1 and 65533')

TEXT_PORT = APP_PORT + 1
VISION_PORT = APP_PORT + 2
APP_URL = f'http://127.0.0.1:{APP_PORT}'
TEXT_URL = f'http://127.0.0.1:{TEXT_PORT}'
VISION_URL = f'http://127.0.0.1:{VISION_PORT}'
LOCAL_ORIGINS = (APP_URL, f'http://localhost:{APP_PORT}')
