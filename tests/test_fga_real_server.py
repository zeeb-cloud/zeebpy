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
