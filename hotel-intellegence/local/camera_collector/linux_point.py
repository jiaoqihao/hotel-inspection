"""Select the outgoing NIC for an enrolled Linux camera with an overlapping subnet."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import select
import socket
import socketserver
import threading
from urllib.parse import urlsplit


def point_file(url):
    parts = urlsplit(url)
    endpoint = f'{parts.hostname}:{parts.port or 554}{parts.path}?{parts.query}'
    key = hashlib.sha256(endpoint.encode()).hexdigest()
    return Path.home() / '.config/hotel-camera-collector/points' / (key + '.json')


@contextmanager
def camera_endpoint(url):
    try:
        point = json.loads(point_file(url).read_text(encoding='utf-8'))
    except FileNotFoundError:
        point = {}
    interface = point.get('interface') or os.environ.get('HOTEL_CAMERA_INTERFACE')
    if not interface:
        yield url
        return

    parts = urlsplit(url)
    # PyAV uses interleaved RTSP/TCP. Bind only the camera-side connection,
    # leaving the host routing table and the collector's upload path untouched.
    class Relay(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                for family, kind, proto, _, addr in socket.getaddrinfo(
                        parts.hostname, parts.port or 554, type=socket.SOCK_STREAM):
                    with socket.socket(family, kind, proto) as camera:
                        camera.settimeout(5)
                        camera.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode() + b'\0')
                        try:
                            camera.connect(addr)
                        except OSError:
                            continue
                        self.request.settimeout(7)
                        peers = {self.request: camera, camera: self.request}
                        while ready := select.select(list(peers), [], [], 12)[0]:
                            for source in ready:
                                data = source.recv(65536)
                                if not data:
                                    return
                                peers[source].sendall(data)
                        return
            except OSError:
                return

    with socketserver.ThreadingTCPServer(('127.0.0.1', 0), Relay) as relay:
        relay.daemon_threads = True
        thread = threading.Thread(target=relay.serve_forever, args=(0.1,), daemon=True)
        thread.start()
        try:
            userinfo, sep, _ = parts.netloc.rpartition('@')
            yield parts._replace(netloc=f'{userinfo}{sep}127.0.0.1:{relay.server_address[1]}').geturl()
        finally:
            relay.shutdown()
            thread.join()
