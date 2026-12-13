"""``zeeb_fga`` against a real OpenFGA server.

Skipped unless ``ZEEB_TEST_OPENFGA_URL`` names one (``ZEEB_TEST_OPENFGA_KEY``
its preshared key). CI's ``dialects`` job starts one; locally::

    docker run --rm -d -p 127.0.0.1:18080:8080 openfga/openfga:v1.23.1 \\
        run --authn-method=preshared --authn-preshared-keys=test-key
    ZEEB_TEST_OPENFGA_URL=http://127.0.0.1:18080 ZEEB_TEST_OPENFGA_KEY=test-key \\
        pytest tests/test_fga_real_server.py

Each test gets a store of its own (``temporary_store``), so the file is safe
under ``pytest -n``.
"""

from __future__ import annotations

import pytest

from zeeb_fga import CheckItem, FGAClient, FGAUnavailable, TupleKey
from zeeb_fga.testing import requires_openfga, temporary_store

pytestmark = requires_openfga()

MODEL = {
    "schema_version": "1.1",
    "type_definitions": [
        {"type": "user"},
        {
            "type": "team",
            "relations": {"member": {"this": {}}},
            "metadata": {
                "relations": {"member": {"directly_related_user_types": [{"type": "user"}]}}
            },
        },
        {
            "type": "document",
            "relations": {"viewer": {"this": {}}},
            "metadata": {
                "relations": {
                    "viewer": {
                        "directly_related_user_types": [
                            {"type": "user"},
                            {"type": "team", "relation": "member"},
                        ]
                    }
                }
            },
        },
    ],
}


async def test_round_trip_check_batch_list_read():
    async with temporary_store(MODEL) as fga:
        await fga.write(
            [
                TupleKey("user:1", "viewer", "document:1"),
                TupleKey("user:2", "member", "team:7"),
                TupleKey("team:7#member", "viewer", "document:2"),
            ]
        )

        assert await fga.check("user:1", "viewer", "document:1") is True
        assert await fga.check("user:2", "viewer", "document:2") is True
        assert await fga.check("user:2", "viewer", "document:1") is False
        assert await fga.batch_check(
            [
                CheckItem("user:1", "viewer", "document:1", "a"),
                CheckItem("user:1", "viewer", "document:2", "b"),
            ]
        ) == {"a": True, "b": False}
        assert sorted(await fga.list_objects("user:2", "viewer", "document")) == ["document:2"]
        assert sorted(await fga.list_users("document:2", "viewer", ["user", "team#member"])) == [
            "team:7#member",
            "user:2",
        ]
        assert [t async for t in fga.read(user="team:7#member", object="document:")] == [
            TupleKey("team:7#member", "viewer", "document:2")
        ]
        page = await fga.read_changes("document")
        assert {c.operation for c in page.changes} == {"write"}


async def test_write_chunked_250():
    tuples = [TupleKey("user:1", "viewer", f"document:{i}") for i in range(250)]
    async with temporary_store(MODEL) as fga:
        await fga.write(tuples[:10])  # already there: the ignore mode must absorb them

        assert await fga.write_chunked(tuples) == (250, 250)
        stored = [t async for t in fga.read(user="user:1", object="document:", page_size=100)]
        assert len(stored) == 250

        assert await fga.write_chunked(deletes=tuples + tuples[:5]) == (255, 255)
        assert [t async for t in fga.read(user="user:1", object="document:")] == []


async def test_an_unknown_relation_is_invalid_not_denied():
    async with temporary_store(MODEL) as fga:
        with pytest.raises(FGAUnavailable) as info:
            await fga.check("user:1", "owner", "document:1")
        assert info.value.reason == "invalid"


async def test_a_plain_duplicate_write_is_invalid():
    async with temporary_store(MODEL) as fga:
        await fga.write([TupleKey("user:1", "viewer", "document:1")])
        with pytest.raises(FGAUnavailable) as info:
            await fga.write([TupleKey("user:1", "viewer", "document:1")])
        assert info.value.reason == "invalid"


async def test_a_wrong_key_is_refused():
    async with temporary_store(MODEL) as fga:
        stranger = FGAClient(
            api_url=fga.api_url, api_key="not-the-key", store_name=fga.store_name, max_retries=0
        )
        try:
            with pytest.raises(FGAUnavailable) as info:
                await stranger.check("user:1", "viewer", "document:1")
            assert info.value.reason == "refused"
            assert await stranger.healthy() is True  # /healthz needs no key
        finally:
            await stranger.aclose()


async def test_the_model_round_trips():
    async with temporary_store(MODEL) as fga:
        latest = await fga.latest_model()
        assert latest is not None
        assert latest["schema_version"] == "1.1"
        assert [t["type"] for t in latest["type_definitions"]] == ["user", "team", "document"]
        # The server fills in proto defaults (an empty "condition", "module").
        viewer = latest["type_definitions"][2]["metadata"]["relations"]["viewer"]
        related = viewer["directly_related_user_types"]
        assert [(t["type"], t.get("relation") or None) for t in related] == [
            ("user", None),
            ("team", "member"),
        ]


#: Every shape the server stores with defaults of its own: a wildcard, a
#: computed userset, a tuple-to-userset, a union and a condition.
RICH_MODEL = {
    "schema_version": "1.1",
    "type_definitions": [
        {"type": "user"},
        {
            "type": "folder",
            "relations": {"viewer": {"this": {}}},
            "metadata": {
                "relations": {
                    "viewer": {
                        "directly_related_user_types": [
                            {"type": "user"},
                            {"type": "user", "wildcard": {}},
                            {"type": "user", "condition": "in_office_hours"},
                        ]
                    }
                }
            },
        },
        {
            "type": "document",
            "relations": {
                "parent": {"this": {}},
                "owner": {"this": {}},
                "viewer": {
                    "union": {
                        "child": [
                            {"computedUserset": {"relation": "owner"}},
                            {
                                "tupleToUserset": {
                                    "tupleset": {"relation": "parent"},
                                    "computedUserset": {"relation": "viewer"},
                                }
                            },
                        ]
                    }
                },
            },
            "metadata": {
                "relations": {
                    "parent": {"directly_related_user_types": [{"type": "folder"}]},
                    "owner": {"directly_related_user_types": [{"type": "user"}]},
                    "viewer": {"directly_related_user_types": []},
                }
            },
        },
    ],
    "conditions": {
        "in_office_hours": {
            "name": "in_office_hours",
            "expression": "hour >= 8 && hour < 18",
            "parameters": {"hour": {"type_name": "TYPE_NAME_INT"}},
        }
    },
}


def test_fga_migrate_round_trips_through_a_real_server(tmp_path, capsys):
    import asyncio
    import json
    import os
    import uuid

    from zeeb_api.conf import settings
    from zeeb_orm.cli.commands.fga import run_fga

    model_file = tmp_path / "model.json"
    model_file.write_text(json.dumps(RICH_MODEL))
    store = f"zeeb-test-cli-{uuid.uuid4().hex}"
    settings.FGA_API_URL = os.environ["ZEEB_TEST_OPENFGA_URL"]
    settings.FGA_API_KEY = os.environ.get("ZEEB_TEST_OPENFGA_KEY", "")
    settings.FGA_STORE_NAME = store
    settings.FGA_TIMEOUT_SECONDS = 10.0

    def run(action: str) -> tuple[int, dict]:
        code = run_fga(action, str(model_file), None, json_output=True)
        return code, json.loads(capsys.readouterr().out)

    try:
        assert run("check-model")[0] == 1  # no store yet
        code, first = run("migrate")
        assert code == 0, first
        assert first["data"]["changed"] is True
        code, second = run("migrate")
        assert code == 0, second
        # What the server stores back must compare equal, or every deploy writes a model.
        assert second["data"] == {**first["data"], "changed": False}
        code, checked = run("check-model")
        assert code == 0, checked
    finally:

        async def cleanup() -> None:
            fga = FGAClient(
                api_url=settings.FGA_API_URL, api_key=settings.FGA_API_KEY, store_name=store
            )
            try:
                await fga.delete_store()
            except FGAUnavailable:
                pass
            finally:
                await fga.aclose()

        asyncio.run(cleanup())
