"""Test support for code that authorizes through OpenFGA.

Two tools, for two kinds of test:

- :class:`RecordingFGA` — a fake with the methods of
  :class:`~zeeb_fga.client.FGAClient`, for unit tests. Checks are answered
  from an allow-set the test fills; every call, every written tuple (with its
  condition) and every query's context is recorded;
  :meth:`RecordingFGA.fail_with` makes every call fail as an unreachable
  server would. It does **not** evaluate a model: what a model
  means is tested with OpenFGA's own ``fga model test``, not re-implemented
  here.
- :func:`temporary_store` — a store of its own on a real server, for
  integration tests. The server is started by whoever runs the tests (CI, or a
  developer's ``docker run``), not by the fixture; ``requires_openfga()``
  skips the test when no server is named. Each test gets a uniquely named
  store, so parallel test files never see each other's tuples.

Neither needs the SDK until a real server is used.
"""

from __future__ import annotations

import itertools
import os
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from zeeb_fga.errors import REASONS, FGAUnavailable
from zeeb_fga.types import ChangesPage, CheckItem, TupleChange, TupleKey

if TYPE_CHECKING:
    from zeeb_fga.client import FGAClient

__all__ = [
    "RecordingFGA",
    "temporary_store",
    "requires_openfga",
    "TEST_OPENFGA_URL_ENV",
    "TEST_OPENFGA_KEY_ENV",
]

#: The environment variable naming the OpenFGA server integration tests use.
TEST_OPENFGA_URL_ENV = "ZEEB_TEST_OPENFGA_URL"

#: The environment variable holding that server's preshared key (may be unset).
TEST_OPENFGA_KEY_ENV = "ZEEB_TEST_OPENFGA_KEY"

#: The most tuples one write may carry, as on the server.
_MAX_TUPLES_PER_WRITE = 100


def _matches(pattern: str | None, value: str) -> bool:
    """A read filter: absent matches all, ``"type:"`` matches every id of the type."""
    if pattern is None:
        return True
    if pattern.endswith(":"):
        return value.startswith(pattern)
    return value == pattern


class RecordingFGA:
    """A stand-in for :class:`~zeeb_fga.client.FGAClient` in unit tests.

    Attributes:
        calls: Every call, in order, as ``(method, *arguments)``.
        tuples: The tuples written and not deleted since, with their conditions.
        contexts: The context of every query that carried one, in order
            (the client's would-be hook is the test's to pass per call).
        store_name: The store name the fake pretends to serve.
    """

    def __init__(self, *, store_name: str = "test") -> None:
        self.store_name = store_name
        self.calls: list[tuple[Any, ...]] = []
        self.tuples: set[TupleKey] = set()
        self.contexts: list[dict[str, Any]] = []
        self._allowed: set[tuple[str, str, str]] = set()
        self._allow_all = False
        self._failure: str | None = None
        self._changes: list[TupleChange] = []
        self._models: list[dict] = []
        self._store_id = f"recording-{store_name}"
        self._ids = itertools.count(1)

    # ----------------------------------------------------------------- set up

    def allow(self, user: str, relation: str, object: str) -> None:
        """Answer ``check(user, relation, object)`` with ``True`` from now on."""
        self._allowed.add((user, relation, object))

    def allow_all(self) -> None:
        """Answer every check with ``True``."""
        self._allow_all = True

    def fail_with(self, reason: str | None) -> None:
        """Make every call raise ``FGAUnavailable(reason)``; ``None`` stops it."""
        if reason is not None and reason not in REASONS:
            raise ValueError(f"Unknown FGAUnavailable reason: {reason!r}")
        self._failure = reason

    def _record(self, *call: Any) -> None:
        self.calls.append(call)
        if self._failure is not None:
            raise FGAUnavailable(self._failure, "RecordingFGA was told to fail")

    def _is_allowed(self, user: str, relation: str, object: str) -> bool:
        return self._allow_all or (user, relation, object) in self._allowed

    def _saw(self, context: Mapping[str, Any] | None) -> None:
        if context:
            self.contexts.append(dict(context))

    def _stored(self, key: tuple[str, str, str]) -> TupleKey | None:
        return next((t for t in self.tuples if t.key == key), None)

    # ----------------------------------------------------------------- checks

    async def check(
        self,
        user: str,
        relation: str,
        object: str,
        *,
        consistency: str = "MINIMIZE_LATENCY",
        context: Mapping[str, Any] | None = None,
    ) -> bool:
        """``True`` when the triple was allowed (or every check is)."""
        self._record("check", user, relation, object)
        self._saw(context)
        return self._is_allowed(user, relation, object)

    async def batch_check(
        self, items: Sequence[CheckItem], *, context: Mapping[str, Any] | None = None
    ) -> dict[str, bool]:
        """Each item's answer, keyed by its ``correlation_id``."""
        self._record("batch_check", tuple(items))
        self._saw(context)
        return {i.correlation_id: self._is_allowed(i.user, i.relation, i.object) for i in items}

    async def list_objects(
        self, user: str, relation: str, type: str, *, context: Mapping[str, Any] | None = None
    ) -> list[str]:
        """The allowed objects of *type* for *user* and *relation*."""
        self._record("list_objects", user, relation, type)
        self._saw(context)
        prefix = f"{type}:"
        return sorted(
            o for u, r, o in self._allowed if u == user and r == relation and o.startswith(prefix)
        )

    async def list_users(
        self,
        object: str,
        relation: str,
        user_types: Sequence[str],
        *,
        context: Mapping[str, Any] | None = None,
    ) -> list[str]:
        """The allowed users of *object* and *relation*, among *user_types*."""
        self._record("list_users", object, relation, tuple(user_types))
        self._saw(context)

        def wanted(user: str) -> bool:
            kind = user.split(":", 1)[0]
            relation_part = user.split("#", 1)[1] if "#" in user else None
            name = f"{kind}#{relation_part}" if relation_part else kind
            return name in user_types

        return sorted(u for u, r, o in self._allowed if o == object and r == relation and wanted(u))

    # ----------------------------------------------------------------- tuples

    async def read(
        self,
        *,
        user: str | None = None,
        relation: str | None = None,
        object: str | None = None,
        page_size: int = 100,
    ) -> AsyncIterator[TupleKey]:
        """The written tuples matching the filter (``object="type:"`` matches the type)."""
        self._record("read", user, relation, object)
        for t in sorted(self.tuples, key=lambda t: (t.object, t.relation, t.user)):
            if _matches(user, t.user) and _matches(object, t.object):
                if relation is None or relation == t.relation:
                    yield t

    async def write(
        self,
        writes: Sequence[TupleKey] = (),
        deletes: Sequence[TupleKey] = (),
        *,
        on_duplicate: str = "error",
        on_missing: str = "error",
    ) -> None:
        """Apply one transaction, refusing it whole as the server would.

        As on the server, a tuple is identified by its key (user, relation,
        object): a delete names the key, a write of a key stored under another
        condition is refused even with ``ignore``, and so is a key both
        deleted and written in one request.
        """
        if len(writes) + len(deletes) > _MAX_TUPLES_PER_WRITE:
            raise ValueError(
                f"write: {len(writes) + len(deletes)} tuples, at most "
                f"{_MAX_TUPLES_PER_WRITE} per transaction; use write_chunked()"
            )
        self._record("write", tuple(writes), tuple(deletes))
        if {t.key for t in writes} & {t.key for t in deletes}:
            raise FGAUnavailable("invalid", "a tuple is both written and deleted")
        for t in writes:
            stored = self._stored(t.key)
            if stored is not None and stored != t:
                raise FGAUnavailable("invalid", "the tuple exists with another condition")
        if on_duplicate == "error" and any(t in self.tuples for t in writes):
            raise FGAUnavailable("invalid", "a tuple to write already exists")
        if on_missing == "error" and any(self._stored(t.key) is None for t in deletes):
            raise FGAUnavailable("invalid", "a tuple to delete does not exist")
        for t in writes:
            if t not in self.tuples:
                self.tuples.add(t)
                self._changes.append(TupleChange(t, "write", None))
        for t in deletes:
            stored = self._stored(t.key)
            if stored is not None:
                self.tuples.discard(stored)
                self._changes.append(TupleChange(stored, "delete", None))

    async def write_chunked(
        self, writes: Sequence[TupleKey] = (), deletes: Sequence[TupleKey] = ()
    ) -> tuple[int, int]:
        """Apply everything in chunks with the ignore modes; ``(done, total)``."""
        total = len(writes) + len(deletes)
        done = 0
        size = _MAX_TUPLES_PER_WRITE
        for i in range(0, len(writes), size):
            try:
                await self.write(writes[i : i + size], on_duplicate="ignore", on_missing="ignore")
            except FGAUnavailable:
                return done, total
            done += len(writes[i : i + size])
        for i in range(0, len(deletes), size):
            try:
                await self.write(
                    deletes=deletes[i : i + size], on_duplicate="ignore", on_missing="ignore"
                )
            except FGAUnavailable:
                return done, total
            done += len(deletes[i : i + size])
        return done, total

    async def read_changes(self, type: str, continuation_token: str | None = None) -> ChangesPage:
        """The recorded writes and deletes of *type*'s objects after *continuation_token*."""
        self._record("read_changes", type, continuation_token)
        start = int(continuation_token or 0)
        changes = [c for c in self._changes[start:] if c.tuple_key.object.startswith(f"{type}:")]
        return ChangesPage(changes, str(len(self._changes)))

    # ---------------------------------------------------------- stores, models

    async def store_id(self) -> str:
        """A fixed id for the fake's store."""
        self._record("store_id")
        return self._store_id

    async def ensure_store(self) -> str:
        """The same id as :meth:`store_id`: the fake's store always exists."""
        self._record("ensure_store")
        return self._store_id

    async def delete_store(self) -> None:
        """Forget every tuple, change and model."""
        self._record("delete_store")
        self.tuples.clear()
        self._changes.clear()
        self._models.clear()

    async def latest_model(self) -> dict | None:
        """The last model written, with its ``id``, or ``None``."""
        self._record("latest_model")
        return dict(self._models[-1]) if self._models else None

    async def write_model(self, model: dict) -> str:
        """Keep *model* as the newest; returns its id."""
        self._record("write_model", model)
        model_id = f"model-{next(self._ids)}"
        self._models.append({**model, "id": model_id})
        return model_id

    async def healthy(self) -> bool:
        """``False`` while told to fail, else ``True``."""
        self.calls.append(("healthy",))
        return self._failure is None

    async def aclose(self) -> None:
        """Nothing to close."""
        self.calls.append(("aclose",))


def requires_openfga(url: str | None = None) -> Any:
    """``pytest.mark.skipif`` for a test that needs a real OpenFGA server.

    The server is the one *url* or ``ZEEB_TEST_OPENFGA_URL`` names.
    """
    import pytest

    return pytest.mark.skipif(
        not (url or os.environ.get(TEST_OPENFGA_URL_ENV)),
        reason=f"needs an OpenFGA server; set {TEST_OPENFGA_URL_ENV} (and {TEST_OPENFGA_KEY_ENV})",
    )


@asynccontextmanager
async def temporary_store(model: dict, *, url: str | None = None) -> AsyncIterator[FGAClient]:
    """A fresh store holding *model* on a real server; deleted on exit.

    Args:
        model: The authorization model JSON to write into the store.
        url: The server; default ``ZEEB_TEST_OPENFGA_URL``. Its preshared key
            is ``ZEEB_TEST_OPENFGA_KEY`` (empty for a server without one).

    Yields:
        An :class:`~zeeb_fga.client.FGAClient` of the new store.
    """
    from zeeb_fga.client import FGAClient

    api_url = url or os.environ.get(TEST_OPENFGA_URL_ENV)
    if not api_url:
        raise RuntimeError(f"temporary_store needs a server: set {TEST_OPENFGA_URL_ENV}")
    client = FGAClient(
        api_url=api_url,
        api_key=os.environ.get(TEST_OPENFGA_KEY_ENV, ""),
        store_name=f"zeeb-test-{uuid.uuid4().hex}",
        timeout=10.0,
    )
    try:
        await client.ensure_store()
        await client.write_model(model)
        yield client
    finally:
        try:
            if client._store_id is not None:
                await client.delete_store()
        finally:
            await client.aclose()
