"""``zeeb_fga.permissions.FGAPermission`` on a viewset.

The permission asks OpenFGA whether the caller holds a relation on the object
the route names. Four outcomes, and the last is the one that matters most: an
allowed caller passes, a denied one gets 403, an anonymous one 401, and when
OpenFGA cannot answer the request gets 503 — never 403 (a lie about access)
and never a pass.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from zeeb_api.exception_handlers import install_exception_handlers
from zeeb_api.routers.default import SimpleRouter
from zeeb_api.viewsets import ViewSet, action
from zeeb_fga.permissions import FGAPermission
from zeeb_fga.testing import RecordingFGA


class CanViewDocument(FGAPermission):
    relation = "viewer"
    object_type = "document"


class CanEditFolder(FGAPermission):
    relation = "editor"
    object_type = "folder"

    def subject(self, request):
        user = getattr(request.state, "user", None)
        return f"member:{user.id}" if user is not None else None

    async def object_id(self, request, view, obj=None):
        return request.headers.get("X-Folder")


class DocumentViewSet(ViewSet):
    permission_classes = [CanViewDocument]

    async def list(self, request):
        return {"results": []}

    async def retrieve(self, request, id: str):
        return {"id": id}

    @action(detail=False, methods=["post"], permission_classes=[CanEditFolder])
    async def file(self, request):
        return {"filed": True}


class _User:
    def __init__(self, user_id: str) -> None:
        self.id = user_id
        self.is_authenticated = True


def _client(fga, user_id: str | None = "1") -> AsyncClient:
    app = FastAPI()
    install_exception_handlers(app)
    app.state.fga = fga

    @app.middleware("http")
    async def _user(request, call_next):
        request.state.user = _User(user_id) if user_id is not None else None
        return await call_next(request)

    router = SimpleRouter()
    router.register("documents", DocumentViewSet)
    for api_router in router.get_urls():
        app.include_router(api_router)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_allowed_object_passes():
    fga = RecordingFGA()
    fga.allow("user:1", "viewer", "document:7")

    async with _client(fga) as client:
        response = await client.get("/documents/7")

    assert response.status_code == 200, response.text
    assert fga.calls == [("check", "user:1", "viewer", "document:7")]


async def test_denied_object_is_403():
    fga = RecordingFGA()
    fga.allow("user:2", "viewer", "document:7")

    async with _client(fga) as client:
        response = await client.get("/documents/7")

    assert response.status_code == 403
    assert response.json()["error"]["code"].startswith("PERM_")


@pytest.mark.parametrize("reason", ["timeout", "unreachable", "refused", "invalid"])
async def test_unavailable_is_503_not_403(reason):
    fga = RecordingFGA()
    fga.allow_all()
    fga.fail_with(reason)

    async with _client(fga) as client:
        response = await client.get("/documents/7")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVER_UNAVAILABLE"


async def test_subclass_configures_relation_and_type():
    fga = RecordingFGA()
    fga.allow("member:1", "editor", "folder:inbox")

    async with _client(fga) as client:
        allowed = await client.post("/documents/file", headers={"X-Folder": "inbox"})
        denied = await client.post("/documents/file", headers={"X-Folder": "archive"})

    assert allowed.status_code == 200, allowed.text
    assert denied.status_code == 403
    assert fga.calls == [
        ("check", "member:1", "editor", "folder:inbox"),
        ("check", "member:1", "editor", "folder:archive"),
    ]


async def test_no_user_is_401():
    fga = RecordingFGA()
    fga.allow_all()

    async with _client(fga, user_id=None) as client:
        response = await client.get("/documents/7")

    assert response.status_code == 401
    assert fga.calls == []


async def test_a_route_without_an_object_is_not_checked():
    """A list names no object: what it may show is the action's to filter."""
    fga = RecordingFGA()

    async with _client(fga) as client:
        response = await client.get("/documents")

    assert response.status_code == 200
    assert fga.calls == []


def _request(fga, user_id: str | None = "1"):
    user = _User(user_id) if user_id is not None else None
    app = SimpleNamespace(state=SimpleNamespace(fga=fga))
    return SimpleNamespace(state=SimpleNamespace(user=user), app=app)


async def test_has_object_permission_checks_the_object():
    fga = RecordingFGA()
    fga.allow("user:1", "viewer", "document:9")
    view = SimpleNamespace(kwargs={}, lookup_field="id", lookup_url_kwarg=None)
    permission = CanViewDocument()

    assert await permission.has_object_permission(_request(fga), view, SimpleNamespace(pk=9))
    assert not await permission.has_object_permission(_request(fga), view, SimpleNamespace(pk=8))
    assert fga.calls == [
        ("check", "user:1", "viewer", "document:9"),
        ("check", "user:1", "viewer", "document:8"),
    ]


async def test_the_object_is_checked_once_per_request():
    fga = RecordingFGA()
    fga.allow("user:1", "viewer", "document:9")
    view = SimpleNamespace(kwargs={"id": "9"}, lookup_field="id", lookup_url_kwarg=None)
    request = _request(fga)
    permission = CanViewDocument()

    assert await permission.has_permission(request, view)
    assert await permission.has_object_permission(request, view, SimpleNamespace(pk=9))
    assert fga.calls == [("check", "user:1", "viewer", "document:9")]


def test_a_permission_without_relation_or_type_is_refused():
    class Incomplete(FGAPermission):
        relation = "viewer"

    with pytest.raises(TypeError, match="object_type"):
        Incomplete()
