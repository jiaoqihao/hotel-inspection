"""Request and worker scope for the hotel selected in the application URL."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os


current = ContextVar("hotel_workspace", default=None)


def key(name):
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:32]


def directory(root, hotel):
    return root / "hotels-v1" / key(hotel)


def data_path(original):
    hotel = current.get()
    return directory(original.parent, hotel) / original.name if hotel else original


def names(known_hotels):
    extra = json.loads(os.environ.get("HOTEL_WORKSPACES", "[]"))
    if not isinstance(extra, list) or any(
        not isinstance(h, str) or not h or h != h.strip() or len(h) > 80
        or not h.isprintable() or "://" in h for h in extra
    ):
        raise ValueError("HOTEL_WORKSPACES 应为酒店名称的 JSON 数组")
    return sorted(set(extra).union(h for h in known_hotels if h))


# The original URL still serves historical records with no assigned hotel.
legacy_camera = ContextVar("hotel_legacy_camera", default=False)


def camera_scope():
    return "" if legacy_camera.get() else current.get()


def assigned(value):
    hotel = camera_scope()
    if hotel is not None and value and value != hotel:
        from fastapi import HTTPException
        raise HTTPException(403, "请求中的酒店与当前工作台不一致")
    return hotel if hotel is not None else value


@contextmanager
def select(hotel):
    token = current.set(hotel)
    try:
        yield
    finally:
        current.reset(token)


class WorkspaceRoutes:
    """Strip only the registered hotel prefix before ordinary auth and routing."""
    def __init__(self, app, hotels):
        self.app = app
        self.hotels = hotels

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/hotels/"):
            return await self.app(scope, receive, send)
        _, _, slug, *rest = scope["path"].split("/", 3)
        child = self.hotels.get(slug)
        if child is None:
            from starlette.responses import JSONResponse
            return await JSONResponse({"detail": "酒店不存在"}, 404)(scope, receive, send)
        if not rest:
            from starlette.responses import RedirectResponse
            return await RedirectResponse(slug + "/")(scope, receive, send)
        path = "/" + rest[0]
        raw_path = scope.get("raw_path", scope["path"].encode())
        scoped = dict(scope, path=path, raw_path=b"/" + raw_path.split(b"/", 3)[-1])
        with select(child.state.hotel):
            return await child(scoped, receive, send)
