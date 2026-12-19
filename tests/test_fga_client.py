"""``zeeb_fga.FGAClient`` against a stub of OpenFGA's HTTP API.

The SDK does the HTTP; these tests stand an aiohttp server where OpenFGA would
be, so every assertion is about what goes over the wire: the preshared key, no
model id, the chunk sizes, the conflict modes, and above all that every
failure — slow, unreachable, refused, invalid — comes back as
``FGAUnavailable`` and never as an answer.

The behaviour of a real server is pinned in ``test_fga_real_server.py``.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from zeeb_fga import CheckItem, FGAClient, FGAUnavailable, TupleCondition, TupleKey
from zeeb_fga.client import client_from_settings

STORE_ID = "01" + "0" * 20 + "STRE"
OTHER_STORE_ID = "01" + "0" * 20 + "STRF"
MODEL_ID = "01" + "0" * 20 + "MDL0"
KEY = "test-key"
NOW = "2026-12-13T10:00:00Z"


def _store(store_id: str, name: str) -> dict:
    return {"id": store_id, "name": name, "created_at": NOW, "updated_at": NOW}


@dataclass
class Request:
    method: str
    path: str
    headers: dict[str, str]
    query: dict[str, str]
    body: Any


@dataclass
class Stub:
    """OpenFGA's HTTP API, as far as the tests need it."""

    url: str = ""
    requests: list[Request] = field(default_factory=list)
    stores: list[dict] = field(default_factory=lambda: [_store(STORE_ID, "app")])
    handlers: dict[tuple[str, str], Any] = field(default_factory=dict)

    def on(self, method: str, endpoint: str, handler) -> None:
        """Answer ``METHOD /stores/<id>/<endpoint>`` with ``handler(request) -> (status, json)``."""
        self.handlers[(method, endpoint)] = handler

    def sent(self, endpoint: str) -> list[Request]:
        return [r for r in self.requests if r.path.rsplit("/", 1)[-1] == endpoint]

    async def handle(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else None
        recorded = Request(
            request.method, request.path, dict(request.headers), dict(request.query), body
        )
        self.requests.append(recorded)
        parts = request.path.strip("/").split("/")
        if request.path == "/healthz":
            return web.json_response({"status": "SERVING"})
        if parts == ["stores"] and request.method == "GET":
            name = request.query.get("name")
            stores = [s for s in self.stores if name is None or s["name"] == name]
            return web.json_response({"stores": stores, "continuation_token": ""})
        if parts == ["stores"] and request.method == "POST":
            store = _store(OTHER_STORE_ID, body["name"])
            self.stores.append(store)
            return web.json_response(store, status=201)
        endpoint = parts[2] if len(parts) > 2 else ""
        handler = self.handlers.get((request.method, endpoint))
        if handler is None:
            return web.json_response({"code": "undefined_endpoint", "message": "no"}, status=404)
        result = handler(recorded)
        if asyncio.iscoroutine(result):
            result = await result
        status, payload = result
        return web.json_response(payload, status=status)


@pytest.fixture
async def stub():
    s = Stub()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", s.handle)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    s.url = str(server.make_url("")).rstrip("/")
    yield s
    await server.close()


@pytest.fixture
async def make_client(stub):
    clients: list[FGAClient] = []

    def make(**overrides: Any) -> FGAClient:
        options: dict[str, Any] = {"api_url": stub.url, "api_key": KEY, "store_name": "app"}
        options.update(overrides)
        client = FGAClient(**options)
        clients.append(client)
        return client

    yield make
    for client in clients:
        await client.aclose()


def _allowed(value: bool):
    return lambda request: (200, {"allowed": value, "resolution": ""})


async def test_check_sends_the_preshared_key_and_no_model_id(stub, make_client):
    stub.on("POST", "check", _allowed(True))

    assert await make_client().check("user:1", "viewer", "document:7") is True

    (sent,) = stub.sent("check")
    assert sent.path == f"/stores/{STORE_ID}/check"
    assert sent.headers["Authorization"] == f"Bearer {KEY}"
    assert "authorization_model_id" not in sent.body
    assert sent.body["tuple_key"] == {
        "user": "user:1",
        "relation": "viewer",
        "object": "document:7",
    }
    assert sent.body["consistency"] == "MINIMIZE_LATENCY"


async def test_a_denied_check_is_false(stub, make_client):
    stub.on("POST", "check", _allowed(False))

    assert await make_client().check("user:1", "viewer", "document:7") is False


async def test_batch_check_splits_at_fifty_and_maps_correlation_ids(stub, make_client):
    def answer(request):
        return 200, {
            "result": {
                item["correlation_id"]: {"allowed": item["tuple_key"]["object"].endswith("0")}
                for item in request.body["checks"]
            }
        }

    stub.on("POST", "batch-check", answer)
    items = [CheckItem("user:1", "viewer", f"document:{i}", f"c{i}") for i in range(120)]

    result = await make_client().batch_check(items)

    sizes = sorted(len(r.body["checks"]) for r in stub.sent("batch-check"))
    assert sizes == [20, 50, 50]
    assert all("authorization_model_id" not in r.body for r in stub.sent("batch-check"))
    assert result == {f"c{i}": i % 10 == 0 for i in range(120)}


async def test_a_batch_item_with_an_error_fails_the_batch(stub, make_client):
    stub.on(
        "POST",
        "batch-check",
        lambda request: (
            200,
            {"result": {"a": {"error": {"input_error": "validation_error", "message": "x"}}}},
        ),
    )

    with pytest.raises(FGAUnavailable) as info:
        await make_client().batch_check([CheckItem("user:1", "nope", "document:1", "a")])
    assert info.value.reason == "invalid"


async def test_an_empty_batch_sends_nothing(stub, make_client):
    assert await make_client().batch_check([]) == {}
    assert stub.requests == []


async def test_write_refuses_more_than_one_hundred_tuples(stub, make_client):
    stub.on("POST", "write", lambda request: (200, {}))
    tuples = [TupleKey("user:1", "viewer", f"document:{i}") for i in range(60)]

    with pytest.raises(ValueError, match="100"):
        await make_client().write(writes=tuples, deletes=tuples[:41])
    assert stub.sent("write") == []


async def test_write_is_one_transactional_request(stub, make_client):
    stub.on("POST", "write", lambda request: (200, {}))
    client = make_client()

    await client.write(
        writes=[TupleKey("user:1", "viewer", "document:1")],
        deletes=[TupleKey("user:2", "viewer", "document:1")],
        on_duplicate="ignore",
    )

    (sent,) = stub.sent("write")
    assert sent.body["writes"]["tuple_keys"] == [
        {"user": "user:1", "relation": "viewer", "object": "document:1"}
    ]
    assert sent.body["writes"]["on_duplicate"] == "ignore"
    assert sent.body["deletes"]["tuple_keys"][0]["user"] == "user:2"
    assert "authorization_model_id" not in sent.body


async def test_write_chunked_ignores_duplicates_and_missing(stub, make_client):
    stub.on("POST", "write", lambda request: (200, {}))
    writes = [TupleKey("user:1", "viewer", f"document:{i}") for i in range(150)]
    deletes = [TupleKey("user:2", "viewer", f"document:{i}") for i in range(30)]

    done, total = await make_client().write_chunked(writes, deletes)

    assert (done, total) == (180, 180)
    bodies = [r.body for r in stub.sent("write")]
    assert [len(b.get("writes", {}).get("tuple_keys", [])) for b in bodies] == [100, 50, 0]
    assert [len(b.get("deletes", {}).get("tuple_keys", [])) for b in bodies] == [0, 0, 30]
    assert all(b["writes"]["on_duplicate"] == "ignore" for b in bodies if "writes" in b)
    assert all(b["deletes"]["on_missing"] == "ignore" for b in bodies if "deletes" in b)


async def test_write_chunked_stops_at_the_first_failed_chunk(stub, make_client):
    calls = []

    def answer(request):
        calls.append(request)
        if len(calls) == 2:
            return 400, {"code": "validation_error", "message": "bad tuple"}
        return 200, {}

    stub.on("POST", "write", answer)
    writes = [TupleKey("user:1", "viewer", f"document:{i}") for i in range(250)]

    assert await make_client().write_chunked(writes) == (100, 250)
    assert len(calls) == 2


async def test_a_call_past_the_deadline_is_not_sent(stub, make_client):
    stub.on("POST", "check", _allowed(True))

    with pytest.raises(FGAUnavailable) as info:
        await make_client(deadline=lambda: 0.01).check("user:1", "viewer", "document:7")

    assert info.value.reason == "timeout"
    assert stub.requests == []


async def test_the_deadline_caps_the_timeout(stub, make_client):
    async def slow(request):
        await asyncio.sleep(1)
        return 200, {"allowed": True}

    stub.on("POST", "check", slow)
    client = make_client(timeout=5.0, deadline=lambda: 0.2)

    started = time.monotonic()
    with pytest.raises(FGAUnavailable) as info:
        await client.check("user:1", "viewer", "document:7")
    assert info.value.reason == "timeout"
    assert time.monotonic() - started < 0.5


async def test_a_slow_answer_is_cut_at_the_cap(stub, make_client):
    async def slow(request):
        await asyncio.sleep(1)
        return 200, {"allowed": True}

    stub.on("POST", "check", slow)

    started = time.monotonic()
    with pytest.raises(FGAUnavailable) as info:
        await make_client(timeout=0.2).check("user:1", "viewer", "document:7")
    assert info.value.reason == "timeout"
    assert time.monotonic() - started < 0.5


@pytest.mark.parametrize(
    ("status", "code", "reason"),
    [
        (500, "internal_error", "refused"),
        (400, "validation_error", "invalid"),
        (401, "unauthenticated", "refused"),
    ],
    ids=["server-error", "bad-request", "wrong-key"],
)
async def test_server_errors_and_refusals_are_unavailable(stub, make_client, status, code, reason):
    stub.on("POST", "check", lambda request: (status, {"code": code, "message": "no"}))

    with pytest.raises(FGAUnavailable) as info:
        await make_client().check("user:1", "viewer", "document:7")
    assert info.value.reason == reason
    assert info.value.error is not None


async def test_an_unreachable_server_is_unavailable():
    client = FGAClient(api_url="http://127.0.0.1:9", api_key=KEY, store_name="app", timeout=1.0)
    try:
        with pytest.raises(FGAUnavailable) as info:
            await client.check("user:1", "viewer", "document:7")
    finally:
        await client.aclose()
    assert info.value.reason in {"unreachable", "timeout"}


async def test_a_missing_store_is_invalid(stub, make_client):
    stub.stores.clear()

    with pytest.raises(FGAUnavailable, match="app") as info:
        await make_client().check("user:1", "viewer", "document:7")
    assert info.value.reason == "invalid"


async def test_read_follows_continuation_tokens(stub, make_client):
    pages = {
        None: ([("user:1", "document:1"), ("user:2", "document:1")], "t1"),
        "t1": ([("user:3", "document:1")], ""),
    }

    def answer(request):
        rows, token = pages[request.body.get("continuation_token")]
        tuples = [
            {"key": {"user": u, "relation": "viewer", "object": o}, "timestamp": NOW}
            for u, o in rows
        ]
        return 200, {"tuples": tuples, "continuation_token": token}

    stub.on("POST", "read", answer)

    found = [t async for t in make_client().read(object="document:1", page_size=2)]

    assert found == [
        TupleKey("user:1", "viewer", "document:1"),
        TupleKey("user:2", "viewer", "document:1"),
        TupleKey("user:3", "viewer", "document:1"),
    ]
    sent = stub.sent("read")
    assert len(sent) == 2
    assert sent[0].body["page_size"] == 2
    assert sent[0].body["tuple_key"] == {"object": "document:1"}


async def test_store_id_is_resolved_by_name_once(stub, make_client):
    stub.on("POST", "check", _allowed(True))
    stub.stores.append(_store(OTHER_STORE_ID, "other"))
    client = make_client()

    await client.check("user:1", "viewer", "document:7")
    await client.check("user:1", "viewer", "document:8")

    assert await client.store_id() == STORE_ID
    listings = [r for r in stub.requests if r.path == "/stores"]
    assert len(listings) == 1
    assert listings[0].query.get("name") == "app"


async def test_ensure_store_creates_a_missing_store(stub, make_client):
    stub.stores.clear()
    client = make_client()

    assert await client.ensure_store() == OTHER_STORE_ID
    assert await client.ensure_store() == OTHER_STORE_ID
    assert [r.body for r in stub.requests if r.method == "POST"] == [{"name": "app"}]


async def test_list_objects_and_list_users(stub, make_client):
    stub.on(
        "POST", "list-objects", lambda request: (200, {"objects": ["document:1", "document:2"]})
    )
    answers = {
        "user": [{"object": {"type": "user", "id": "1"}}, {"wildcard": {"type": "user"}}],
        "team": [{"userset": {"type": "team", "id": "7", "relation": "member"}}],
    }
    stub.on(
        "POST",
        "list-users",
        lambda request: (200, {"users": answers[request.body["user_filters"][0]["type"]]}),
    )
    client = make_client()

    assert await client.list_objects("user:1", "viewer", "document") == [
        "document:1",
        "document:2",
    ]
    users = await client.list_users("document:1", "viewer", ["user", "team#member"])

    assert users == ["user:1", "user:*", "team:7#member"]
    sent = stub.sent("list-users")
    assert all(r.body["object"] == {"type": "document", "id": "1"} for r in sent)
    # OpenFGA takes exactly one user filter per request.
    assert sorted(str(r.body["user_filters"]) for r in sent) == sorted(
        [str([{"type": "user"}]), str([{"type": "team", "relation": "member"}])]
    )


async def test_read_changes_returns_a_page(stub, make_client):
    stub.on(
        "GET",
        "changes",
        lambda request: (
            200,
            {
                "changes": [
                    {
                        "tuple_key": {"user": "user:1", "relation": "viewer", "object": "doc:1"},
                        "operation": "TUPLE_OPERATION_DELETE",
                        "timestamp": "2026-12-13T10:00:00Z",
                    }
                ],
                "continuation_token": "next",
            },
        ),
    )

    page = await make_client().read_changes("doc")

    assert page.continuation_token == "next"
    (change,) = page.changes
    assert change.tuple_key == TupleKey("user:1", "viewer", "doc:1")
    assert change.operation == "delete"
    assert stub.sent("changes")[0].query["type"] == "doc"


async def test_models_are_read_and_written_as_plain_json(stub, make_client):
    model = {
        "schema_version": "1.1",
        "type_definitions": [
            {"type": "user"},
            {
                "type": "document",
                "relations": {"viewer": {"this": {}}},
                "metadata": {
                    "relations": {"viewer": {"directly_related_user_types": [{"type": "user"}]}}
                },
            },
        ],
    }
    stub.on(
        "POST", "authorization-models", lambda request: (201, {"authorization_model_id": MODEL_ID})
    )
    stub.on(
        "GET",
        "authorization-models",
        lambda request: (200, {"authorization_models": [dict(model, id=MODEL_ID)]}),
    )
    client = make_client()

    assert await client.write_model(model) == MODEL_ID
    (written,) = [r for r in stub.sent("authorization-models") if r.method == "POST"]
    assert written.body == model

    latest = await client.latest_model()
    assert latest["id"] == MODEL_ID
    assert latest["type_definitions"][1]["relations"] == {"viewer": {"this": {}}}


async def test_latest_model_is_none_for_an_empty_store(stub, make_client):
    stub.on("GET", "authorization-models", lambda request: (200, {"authorization_models": []}))

    assert await make_client().latest_model() is None


async def test_healthy_asks_without_the_key(stub, make_client):
    assert await make_client().healthy() is True
    (probe,) = [r for r in stub.requests if r.path == "/healthz"]
    assert "Authorization" not in probe.headers


async def test_an_unreachable_server_is_not_healthy():
    client = FGAClient(api_url="http://127.0.0.1:9", api_key=KEY, store_name="app", timeout=0.5)
    try:
        assert await client.healthy() is False
    finally:
        await client.aclose()


def test_client_from_settings_reads_the_fga_settings():
    class Settings:
        FGA_API_URL = "https://fga.internal:8080"
        FGA_API_KEY = "k"
        FGA_STORE_NAME = "app"
        FGA_CA_FILE = ""
        FGA_TIMEOUT_SECONDS = 1.5
        FGA_MAX_RETRIES = 0

    def deadline() -> float | None:
        return None

    client = client_from_settings(Settings(), deadline=deadline)

    assert client.api_url == "https://fga.internal:8080"
    assert client.store_name == "app"
    assert client.ca_file is None
    assert client.timeout == 1.5
    assert client.max_retries == 0
    assert client.deadline is deadline


def test_client_from_settings_needs_a_url_and_a_store():
    from zeeb_api.exceptions import ImproperlyConfigured

    class Settings:
        FGA_API_URL = ""
        FGA_API_KEY = ""
        FGA_STORE_NAME = "app"
        FGA_CA_FILE = ""
        FGA_TIMEOUT_SECONDS = 2.0
        FGA_MAX_RETRIES = 1

    with pytest.raises(ImproperlyConfigured, match="FGA_API_URL"):
        client_from_settings(Settings())


# ------------------------------------------------- conditions and contexts

LATER = "2030-01-01T00:00:00Z"


async def test_a_written_tuple_carries_its_condition_and_a_deleted_one_none(stub, make_client):
    stub.on("POST", "write", lambda request: (200, {}))
    condition = TupleCondition.of("not_expired", expires_at=LATER)

    await make_client().write(
        writes=[TupleKey("user:1", "viewer", "document:1", condition)],
        deletes=[TupleKey("user:2", "viewer", "document:1", condition)],
    )

    (sent,) = stub.sent("write")
    assert sent.body["writes"]["tuple_keys"] == [
        {
            "user": "user:1",
            "relation": "viewer",
            "object": "document:1",
            "condition": {"name": "not_expired", "context": {"expires_at": LATER}},
        }
    ]
    assert sent.body["deletes"]["tuple_keys"] == [
        {"user": "user:2", "relation": "viewer", "object": "document:1"}
    ]


async def test_read_returns_the_stored_condition(stub, make_client):
    stub.on(
        "POST",
        "read",
        lambda request: (
            200,
            {
                "tuples": [
                    {
                        "key": {
                            "user": "user:1",
                            "relation": "viewer",
                            "object": "document:1",
                            "condition": {"name": "not_expired", "context": {"expires_at": LATER}},
                        },
                        "timestamp": "2026-12-13T10:00:00Z",
                    },
                    {
                        "key": {"user": "user:2", "relation": "viewer", "object": "document:1"},
                        "timestamp": "2026-12-13T10:00:00Z",
                    },
                ],
                "continuation_token": "",
            },
        ),
    )

    read = [t async for t in make_client().read(object="document:1")]

    assert read == [
        TupleKey(
            "user:1", "viewer", "document:1", TupleCondition.of("not_expired", expires_at=LATER)
        ),
        TupleKey("user:2", "viewer", "document:1"),
    ]


async def test_the_clients_context_goes_with_every_query(stub, make_client):
    stub.on("POST", "check", lambda request: (200, {"allowed": True}))
    stub.on(
        "POST",
        "batch-check",
        lambda request: (
            200,
            {"result": {i["correlation_id"]: {"allowed": True} for i in request.body["checks"]}},
        ),
    )
    stub.on("POST", "list-objects", lambda request: (200, {"objects": ["document:1"]}))
    stub.on("POST", "list-users", lambda request: (200, {"users": []}))
    calls = []

    def context():
        calls.append(1)
        return {"current_time": "2026-12-18T10:00:00Z"}

    client = make_client(context=context)

    await client.check("user:1", "viewer", "document:1")
    await client.batch_check([CheckItem("user:1", "viewer", "document:1", "a")])
    await client.list_objects("user:1", "viewer", "document")
    await client.list_users("document:1", "viewer", ["user"])

    for endpoint in ("check", "list-objects", "list-users"):
        (sent,) = stub.sent(endpoint)
        assert sent.body["context"] == {"current_time": "2026-12-18T10:00:00Z"}, endpoint
    (batch,) = stub.sent("batch-check")
    assert batch.body["checks"][0]["context"] == {"current_time": "2026-12-18T10:00:00Z"}
    assert len(calls) == 4  # read anew for every query, never kept


async def test_a_calls_context_is_merged_over_the_clients(stub, make_client):
    stub.on("POST", "check", lambda request: (200, {"allowed": False}))
    client = make_client(context=lambda: {"current_time": "2026-12-18T10:00:00Z", "ip": "a"})

    await client.check("user:1", "viewer", "document:1", context={"ip": "b"})

    (sent,) = stub.sent("check")
    assert sent.body["context"] == {"current_time": "2026-12-18T10:00:00Z", "ip": "b"}


async def test_without_any_context_none_is_sent(stub, make_client):
    stub.on("POST", "check", lambda request: (200, {"allowed": True}))

    await make_client().check("user:1", "viewer", "document:1")

    (sent,) = stub.sent("check")
    assert "context" not in sent.body


async def test_a_context_hook_that_fails_is_unavailable_not_an_answer(stub, make_client):
    stub.on("POST", "check", lambda request: (200, {"allowed": True}))

    def broken():
        raise RuntimeError("no clock")

    with pytest.raises(FGAUnavailable) as info:
        await make_client(context=broken).check("user:1", "viewer", "document:1")
    assert info.value.reason == "invalid"
    assert stub.sent("check") == []


async def test_read_keeps_a_list_parameter_hashable(stub, make_client):
    # A condition's parameter may be a list (``list<string>``): the tuple read back must still
    # be usable as a set member, as every other one is.
    stub.on(
        "POST",
        "read",
        lambda request: (
            200,
            {
                "tuples": [
                    {
                        "key": {
                            "user": "user:1",
                            "relation": "viewer",
                            "object": "document:1",
                            "condition": {"name": "from_ips", "context": {"cidrs": ["10.0.0.0/8"]}},
                        },
                        "timestamp": "2026-12-13T10:00:00Z",
                    }
                ],
                "continuation_token": "",
            },
        ),
    )

    read = [t async for t in make_client().read(object="document:1")]

    assert {*read} == {
        TupleKey(
            "user:1",
            "viewer",
            "document:1",
            TupleCondition("from_ips", (("cidrs", ("10.0.0.0/8",)),)),
        )
    }
    assert read[0].condition.as_dict() == {"cidrs": ["10.0.0.0/8"]}
