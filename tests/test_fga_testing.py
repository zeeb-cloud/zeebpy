"""``zeeb_fga.testing.RecordingFGA``: the fake a project's unit tests use.

It answers checks from an allow-set the test fills, records every call and
every written tuple, and can be told to fail every call the way an unreachable
server would. It evaluates no model: what a model means is ``fga model
test``'s job, not this fake's.
"""

from __future__ import annotations

import pytest

from zeeb_fga import CheckItem, FGAUnavailable, TupleKey
from zeeb_fga.testing import RecordingFGA, requires_openfga


async def test_recording_fga_answers_from_its_allow_set():
    fga = RecordingFGA()
    fga.allow("user:1", "viewer", "document:1")

    assert await fga.check("user:1", "viewer", "document:1") is True
    assert await fga.check("user:1", "editor", "document:1") is False
    assert await fga.check("user:2", "viewer", "document:1") is False
    assert await fga.batch_check(
        [
            CheckItem("user:1", "viewer", "document:1", "a"),
            CheckItem("user:2", "viewer", "document:1", "b"),
        ]
    ) == {"a": True, "b": False}
    assert await fga.list_objects("user:1", "viewer", "document") == ["document:1"]
    assert await fga.list_users("document:1", "viewer", ["user"]) == ["user:1"]
    assert fga.calls[0] == ("check", "user:1", "viewer", "document:1")


async def test_allow_all_allows_every_check():
    fga = RecordingFGA()
    fga.allow_all()

    assert await fga.check("user:9", "owner", "anything:1") is True


async def test_written_tuples_are_recorded_and_not_evaluated():
    fga = RecordingFGA()
    tuple_key = TupleKey("user:1", "viewer", "document:1")

    await fga.write([tuple_key])

    assert fga.tuples == {tuple_key}
    assert await fga.check("user:1", "viewer", "document:1") is False
    assert [t async for t in fga.read(object="document:1")] == [tuple_key]
    assert [t async for t in fga.read(user="user:1", object="document:")] == [tuple_key]

    await fga.write(deletes=[tuple_key])
    assert fga.tuples == set()
    page = await fga.read_changes("document")
    assert [c.operation for c in page.changes] == ["write", "delete"]


async def test_write_keeps_the_servers_rules():
    fga = RecordingFGA()
    tuple_key = TupleKey("user:1", "viewer", "document:1")
    await fga.write([tuple_key])

    with pytest.raises(FGAUnavailable) as duplicate:
        await fga.write([tuple_key, TupleKey("user:2", "viewer", "document:1")])
    assert duplicate.value.reason == "invalid"
    assert len(fga.tuples) == 1  # a transaction: nothing of a refused write lands

    await fga.write([tuple_key], on_duplicate="ignore")
    with pytest.raises(ValueError, match="100"):
        await fga.write([TupleKey("user:1", "viewer", f"document:{i}") for i in range(101)])

    many = [TupleKey("user:1", "viewer", f"document:{i}") for i in range(250)]
    assert await fga.write_chunked(many) == (250, 250)
    assert await fga.write_chunked(deletes=many + many[:1]) == (251, 251)


async def test_recording_fga_fails_every_call_when_told():
    fga = RecordingFGA()
    fga.allow_all()
    fga.fail_with("unreachable")

    for call in (
        fga.check("user:1", "viewer", "document:1"),
        fga.batch_check([CheckItem("user:1", "viewer", "document:1", "a")]),
        fga.list_objects("user:1", "viewer", "document"),
        fga.write([TupleKey("user:1", "viewer", "document:1")]),
        fga.latest_model(),
    ):
        with pytest.raises(FGAUnavailable) as info:
            await call
        assert info.value.reason == "unreachable"
    assert await fga.healthy() is False
    assert fga.tuples == set()

    fga.fail_with(None)
    assert await fga.check("user:1", "viewer", "document:1") is True


def test_fail_with_takes_only_a_known_reason():
    with pytest.raises(ValueError):
        RecordingFGA().fail_with("on fire")


async def test_models_and_stores():
    fga = RecordingFGA(store_name="app")

    assert await fga.latest_model() is None
    model_id = await fga.write_model({"schema_version": "1.1", "type_definitions": []})
    assert (await fga.latest_model())["id"] == model_id
    assert await fga.ensure_store() == await fga.store_id()


def test_requires_openfga_skips_without_a_url(monkeypatch):
    monkeypatch.delenv("ZEEB_TEST_OPENFGA_URL", raising=False)
    assert requires_openfga().args == (True,)
    assert requires_openfga("http://127.0.0.1:1").args == (False,)
