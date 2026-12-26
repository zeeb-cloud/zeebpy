"""A standalone route lets in only whom it says: ``require_permissions``, ``create_route``."""

from __future__ import annotations

import ast
import random
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, Body, Depends, FastAPI
from fastapi.testclient import TestClient

import zeeb_agents as agents
from zeeb_adapter import adapter
from zeeb_api.exception_handlers import install_exception_handlers
from zeeb_api.permissions import (
    BasePermission,
    IsAdminUser,
    IsAuthenticated,
    IsAuthenticatedOrReadOnly,
    require_permissions,
)

WHO = {"anyone": None, "member": False, "admin": True}


def _client(router: APIRouter) -> TestClient:
    app = FastAPI()
    install_exception_handlers(app)

    @app.middleware("http")
    async def sign_in(request, call_next):
        staff = WHO[request.headers.get("x-who", "anyone")]
        request.state.user = (
            None if staff is None else SimpleNamespace(id=1, is_authenticated=True, is_staff=staff)
        )
        return await call_next(request)

    app.include_router(router)
    return TestClient(app)


def _answers(client: TestClient, path: str, method: str = "GET", **more) -> list[int]:
    return [client.request(method, path, headers={"x-who": who}, **more).status_code for who in WHO]


class Weekday(BasePermission):
    async def has_permission(self, request, view) -> bool:
        return view.kwargs.get("day") != "sunday"


@pytest.mark.parametrize(
    ("classes", "method", "statuses"),
    [
        pytest.param([IsAuthenticated], "GET", [401, 200, 200], id="signed-in"),
        pytest.param([IsAdminUser], "GET", [401, 403, 200], id="admin"),
        pytest.param([IsAuthenticatedOrReadOnly], "GET", [200, 200, 200], id="read"),
        pytest.param([IsAuthenticatedOrReadOnly], "POST", [401, 200, 200], id="write"),
        pytest.param([IsAuthenticated, IsAdminUser], "GET", [401, 403, 200], id="both"),
    ],
)
def test_a_route_answers_as_a_viewset_does(classes, method, statuses):
    router = APIRouter()
    guard = [Depends(require_permissions(*classes))]
    router.add_api_route("/x", lambda: {}, methods=[method], dependencies=guard)
    assert _answers(_client(router), "/x", method) == statuses


def test_a_class_sees_the_path_whatever_its_parameters_are_called():
    router = APIRouter()

    @router.get("/{day}/{request}", dependencies=[Depends(require_permissions(Weekday))])
    async def shop(day: str):
        return day

    client = _client(router)
    assert _answers(client, "/monday/1") == [200] * 3
    assert _answers(client, "/sunday/1") == [401, 403, 403]


def test_the_caller_is_asked_before_what_they_sent():
    router = APIRouter()

    @router.post("/x", dependencies=[Depends(require_permissions(IsAdminUser))])
    async def write(amount: int = Body(embed=True)):
        return amount

    client = _client(router)
    assert _answers(client, "/x", "POST", json={"amount": "many"}) == [401, 403, 422]
    assert client.app.openapi()["paths"]["/x"]["post"]["security"]


def test_a_guard_that_would_guard_nothing_is_a_mistake():
    with pytest.raises(ValueError):
        require_permissions()
    with pytest.raises(TypeError):
        require_permissions(IsAdminUser())


# -- the generator -----------------------------------------------------------


@pytest.fixture
async def project(tmp_path: Path) -> Path:
    res = await agents.create_project("demo", directory=str(tmp_path))
    assert res.success, res.message
    root = tmp_path / "demo"
    sys.path.insert(0, str(root))  # restored by conftest's _isolate_global_state
    assert (await adapter.create_app("blog", project_root=root)).success
    return root


def _views(root: Path) -> str:
    return (root / "apps" / "blog" / "views.py").read_text(encoding="utf-8")


def _served(root: Path) -> TestClient:
    names: dict = {}
    exec(compile(_views(root), "views.py", "exec"), names)
    return _client(names["router"])


async def _route(root: Path, permission=None, **more):
    return await agents.create_route(
        "blog",
        "/stats",
        "get",
        "stats",
        body="return {}",
        permission=permission,
        project_id=root,
        **more,
    )


@pytest.mark.parametrize(
    ("permission", "statuses"),
    [
        (None, [200, 200, 200]),
        ("AllowAny", [200, 200, 200]),
        ("IsAuthenticated", [401, 200, 200]),
        (["IsAuthenticated", "IsAdminUser"], [401, 403, 200]),
    ],
    ids=str,
)
async def test_the_written_route_lets_in_whom_it_says(project, permission, statuses):
    done = await _route(project, permission)
    assert done.success, done.message
    assert _answers(_served(project), "/stats") == statuses
    assert bool(done.data["permission"]) == (statuses[0] == 401)
    assert ("require_permissions" in _views(project)) == bool(done.data["permission"])


@pytest.mark.parametrize(
    "permission", ["IsOwner", ["IsAuthenticated", "ModelPermissions"], "IsAdmn"], ids=str
)
async def test_a_class_that_cannot_guard_a_route_is_refused_before_it_is_written(
    project, permission
):
    before = _views(project)
    refused = await _route(project, permission)
    assert not refused.success and refused.data["error_code"] == "invalid_permission"
    assert _views(project) == before


async def test_a_class_of_the_project_guards_a_route(project):
    made = await agents.create_permission_class(
        "blog", "OnlyUs", logic="deny_all", project_id=project
    )
    assert made.success, made.message
    assert (await _route(project, "OnlyUs")).success
    assert "from apps.blog.permissions import OnlyUs" in _views(project)
    assert "Depends(require_permissions(OnlyUs))" in _views(project)


async def test_one_that_is_there_gets_the_guard_and_keeps_the_rest(project):
    assert (await _route(project)).success
    path = project / "apps" / "blog" / "views.py"
    path.write_text(
        path.read_text()
        .replace("@router.get('/stats')", '@router.get("/stats")')
        .replace(
            '@router.get("/stats")',
            '@router.get("/stats", tags=["ours"], dependencies=[Depends(slow)])\n# ours',
        )
        .replace(
            "router = APIRouter()", "async def slow():\n    return None\n\n\nrouter = APIRouter()"
        )
        .replace("import APIRouter,", "import APIRouter, Depends,")
    )
    assert "Depends(slow)" in _views(project)
    changed = await _route(project, "IsAdminUser", if_exists="skip")
    assert changed.success and changed.data["guard_changed"] is True
    assert _answers(_served(project), "/stats") == [401, 403, 200]
    assert "Depends(slow)" in _views(project) and "tags=['ours']" in _views(project)
    assert "# ours" in _views(project)

    source = _views(project)
    again = await _route(project, "IsAdminUser", if_exists="skip")
    assert again.success and again.data["skipped"] is True and _views(project) == source
    assert (await _route(project, "AllowAny", if_exists="skip")).data["guard_changed"] is True
    assert _answers(_served(project), "/stats") == [200, 200, 200]
    assert "Depends(slow)" in _views(project)


async def test_one_that_is_there_keeps_its_guard_when_none_is_named(project):
    assert (await _route(project, "IsAdminUser")).success
    source = _views(project)
    assert (await _route(project, if_exists="skip")).data["skipped"] is True
    assert _views(project) == source


async def test_what_is_no_route_is_not_taken_for_a_guarded_one(project):
    path = project / "apps" / "blog" / "views.py"
    path.write_text(path.read_text() + "\n\nasync def stats():\n    return 1\n")
    refused = await _route(project, "IsAdminUser", if_exists="skip")
    assert not refused.success and "cannot be guarded" in refused.message


@pytest.mark.parametrize("seed", range(10))
async def test_any_order_of_guards_ends_as_the_last_one(project, seed):
    rng = random.Random(seed)
    expected = {
        "anyone": [200, 200, 200],
        "authenticated": [401, 200, 200],
        "admin": [401, 403, 200],
    }
    for number in range(6):
        actor = rng.choice(list(expected))
        function = {"name": "stats", "kind": "endpoint", "path": "/stats", "actor": actor}
        function["body"] = f"return {{'number': {number}}}"
        done = await adapter.define_function("blog", function, project_root=project)
        assert done.success, done.message
        client = _served(project)
        assert _answers(client, "/stats") == expected[actor]
        assert client.get("/stats", headers={"x-who": "admin"}).json() == {"number": number}
        if rng.random() < 0.3:
            gone = await adapter.remove_function("blog", "stats", "endpoint", project_root=project)
            assert gone.success and "stats" not in _views(project)
    tree = ast.parse(_views(project))
    assert sum(isinstance(each, ast.AsyncFunctionDef) for each in tree.body) <= 1


async def test_the_vocabulary_names_the_classes_that_can_guard_a_route(project):
    seen = (await adapter.describe_project(project_root=project)).data["vocabulary"]
    assert seen["endpoint_permission_classes"] == [
        "AllowAny",
        "IsAdminUser",
        "IsAuthenticated",
        "IsAuthenticatedOrReadOnly",
    ]
    owner = {"name": "stats", "kind": "endpoint", "path": "/stats", "actor": "owner"}
    refused = await adapter.define_function("blog", owner, project_root=project)
    assert not refused.success and refused.error_code == "invalid_permission"


async def test_a_feature_spec_guards_its_endpoint_functions(project):
    stats = {"name": "stats", "kind": "endpoint", "path": "/stats", "body": "return {}"}
    spec = {
        "name": "blog",
        "app": "blog",
        "entities": [{"name": "Post", "fields": [{"name": "title", "type": "string"}]}],
        "functions": [{**stats, "actor": "owner"}],
    }
    refused = await agents.build_feature(spec, project_id=project)
    assert not refused.success and "IsOwner" in str(refused.data)
    spec["functions"] = [{**stats, "actor": "admin"}]
    built = await agents.build_feature(spec, project_id=project)
    assert built.success, built.message
    assert "Depends(require_permissions(permissions.IsAdminUser))" in _views(project)
