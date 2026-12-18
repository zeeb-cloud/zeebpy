"""Conditional relationship tuples and the context a query is evaluated in.

A tuple may carry a condition (``TupleCondition``: the name of a condition of
the model and the parameters stored with the tuple); every query may carry a
context (the parameters the caller supplies, such as the current time), given
per call or once for the client (``FGAClient(context=...)``).

The wire format is pinned in ``test_fga_client.py`` (against its HTTP stub);
here the value types, ``RecordingFGA`` and, in the tests marked
``requires_openfga``, what a real server does with them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from zeeb_fga import CheckItem, FGAUnavailable, TupleCondition, TupleKey
from zeeb_fga.testing import RecordingFGA, requires_openfga, temporary_store

LATER = "2030-01-01T00:00:00Z"


def _rfc3339(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------- the value types


def test_a_condition_is_hashable_and_ordered_by_name():
    a = TupleCondition.of("not_expired", expires_at=LATER, owner="x")
    b = TupleCondition("not_expired", (("owner", "x"), ("expires_at", LATER)))

    assert a == b
    assert hash(a) == hash(b)
    assert a.context == (("expires_at", LATER), ("owner", "x"))
    assert a.as_dict() == {"expires_at": LATER, "owner": "x"}


def test_the_condition_is_part_of_a_tuples_identity():
    plain = TupleKey("user:1", "viewer", "document:1")
    conditioned = TupleKey(
        "user:1", "viewer", "document:1", TupleCondition.of("not_expired", expires_at=LATER)
    )

    assert plain != conditioned
    assert len({plain, conditioned}) == 2
    assert plain.key == conditioned.key == ("user:1", "viewer", "document:1")
    assert conditioned.without_condition() == plain


def test_a_tuple_without_a_condition_reads_as_before():
    assert TupleKey("user:1", "viewer", "document:1").condition is None


# --------------------------------------------------------------- RecordingFGA


async def test_recording_fga_keeps_conditions_and_records_contexts():
    fga = RecordingFGA()
    conditioned = TupleKey(
        "user:1", "viewer", "document:1", TupleCondition.of("not_expired", expires_at=LATER)
    )

    await fga.write([conditioned])
    await fga.check("user:1", "viewer", "document:1", context={"current_time": LATER})

    assert [t async for t in fga.read(object="document:1")] == [conditioned]
    assert fga.contexts == [{"current_time": LATER}]


async def test_recording_fga_deletes_by_key_whatever_the_condition():
    fga = RecordingFGA()
    conditioned = TupleKey(
        "user:1", "viewer", "document:1", TupleCondition.of("not_expired", expires_at=LATER)
    )
    await fga.write([conditioned])

    await fga.write(deletes=[TupleKey("user:1", "viewer", "document:1")])

    assert fga.tuples == set()


async def test_recording_fga_refuses_a_second_tuple_with_the_same_key():
    fga = RecordingFGA()
    await fga.write([TupleKey("user:1", "viewer", "document:1")])

    with pytest.raises(FGAUnavailable):
        await fga.write(
            [
                TupleKey(
                    "user:1",
                    "viewer",
                    "document:1",
                    TupleCondition.of("not_expired", expires_at=LATER),
                )
            ],
            on_duplicate="ignore",
        )


# --------------------------------------------------------------- a real server

_TS = {"type_name": "TYPE_NAME_TIMESTAMP"}

MODEL = {
    "schema_version": "1.1",
    "type_definitions": [
        {"type": "user"},
        {
            "type": "document",
            "relations": {"viewer": {"this": {}}},
            "metadata": {
                "relations": {
                    "viewer": {
                        "directly_related_user_types": [
                            {"type": "user"},
                            {"type": "user", "condition": "not_expired"},
                        ]
                    }
                }
            },
        },
    ],
    "conditions": {
        "not_expired": {
            "name": "not_expired",
            "expression": "current_time < expires_at",
            "parameters": {"current_time": _TS, "expires_at": _TS},
        }
    },
}


@requires_openfga()
async def test_a_condition_decides_with_the_time_of_the_query():
    now = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
    ends = _rfc3339(now + timedelta(hours=1))
    async with temporary_store(MODEL) as fga:
        stored = TupleKey(
            "user:1", "viewer", "document:1", TupleCondition.of("not_expired", expires_at=ends)
        )
        await fga.write([stored])

        before = {"current_time": _rfc3339(now)}
        after = {"current_time": _rfc3339(now + timedelta(hours=2))}
        assert await fga.check("user:1", "viewer", "document:1", context=before) is True
        assert await fga.check("user:1", "viewer", "document:1", context=after) is False
        assert await fga.batch_check(
            [CheckItem("user:1", "viewer", "document:1", "a")], context=after
        ) == {"a": False}
        assert await fga.list_objects("user:1", "viewer", "document", context=before) == [
            "document:1"
        ]
        assert await fga.list_objects("user:1", "viewer", "document", context=after) == []
        assert await fga.list_users("document:1", "viewer", ["user"], context=before) == ["user:1"]
        assert await fga.list_users("document:1", "viewer", ["user"], context=after) == []
        assert [t async for t in fga.read(object="document:1")] == [stored]


@requires_openfga()
async def test_a_missing_parameter_never_allows():
    async with temporary_store(MODEL) as fga:
        await fga.write(
            [
                TupleKey(
                    "user:1",
                    "viewer",
                    "document:1",
                    TupleCondition.of("not_expired", expires_at=LATER),
                )
            ]
        )
        try:
            allowed = await fga.check("user:1", "viewer", "document:1")
        except FGAUnavailable:
            allowed = None
        assert allowed is not True


@requires_openfga()
async def test_the_clients_context_hook_serves_a_real_server():
    async with temporary_store(MODEL) as fga:
        await fga.write(
            [
                TupleKey(
                    "user:1",
                    "viewer",
                    "document:1",
                    TupleCondition.of("not_expired", expires_at="2020-01-01T00:00:00Z"),
                )
            ]
        )
        fga.context = lambda: {"current_time": _rfc3339(datetime.now(UTC))}
        assert await fga.check("user:1", "viewer", "document:1") is False


@requires_openfga()
async def test_a_deleted_conditioned_tuple_is_gone():
    async with temporary_store(MODEL) as fga:
        condition = TupleCondition.of("not_expired", expires_at=LATER)
        await fga.write([TupleKey("user:1", "viewer", "document:1", condition)])

        await fga.write(deletes=[TupleKey("user:1", "viewer", "document:1")])

        assert [t async for t in fga.read(object="document:1")] == []


@requires_openfga()
async def test_changing_a_condition_is_a_delete_and_a_write():
    """What a server does with a tuple written again under another condition.

    Pinned so a caller knows: a duplicate with another condition is refused
    even with ``on_duplicate="ignore"``, and the same key in the deletes and
    the writes of one request is refused too; changing a condition is a
    delete, then a write.
    """
    async with temporary_store(MODEL) as fga:
        first = TupleCondition.of("not_expired", expires_at=LATER)
        second = TupleCondition.of("not_expired", expires_at="2031-01-01T00:00:00Z")
        await fga.write([TupleKey("user:1", "viewer", "document:1", first)])

        with pytest.raises(FGAUnavailable):
            await fga.write(
                [TupleKey("user:1", "viewer", "document:1", second)], on_duplicate="ignore"
            )
        with pytest.raises(FGAUnavailable):
            await fga.write(
                [TupleKey("user:1", "viewer", "document:1", second)],
                [TupleKey("user:1", "viewer", "document:1")],
            )
        await fga.write(deletes=[TupleKey("user:1", "viewer", "document:1")])
        await fga.write([TupleKey("user:1", "viewer", "document:1", second)])

        assert [t async for t in fga.read(object="document:1")] == [
            TupleKey("user:1", "viewer", "document:1", second)
        ]
