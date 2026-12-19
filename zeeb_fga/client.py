"""Async client of an OpenFGA store, built on the official SDK.

The SDK is imported here and nowhere else in the package, so that
``import zeeb_fga`` works without the "fga" extra.

Three rules shape every call:

- **One error.** Whatever goes wrong — a timeout, no connection, a 5xx, a 401,
  a 400 for an unknown relation — the call raises :class:`FGAUnavailable`
  with a ``reason``. A caller deciding access fails closed on it: it neither
  allows nor reports "denied".
- **A cap on time.** Each call runs under ``asyncio.timeout`` of the smaller of
  ``timeout`` and what the caller's ``deadline()`` has left. With less than
  :data:`MIN_SEND_SECONDS` left the call is not sent at all. The SDK's own
  retry (``max_retries``) happens inside the cap, never after it.
- **No model id.** Requests name no ``authorization_model_id``, so the server
  answers with its latest model: writing a new model takes effect for every
  client at once.

A tuple may carry a condition (:class:`~zeeb_fga.types.TupleCondition`); a
query (check, batch check, list objects, list users) may carry a *context*,
the parameters the caller supplies to the conditions it meets. The client's
own ``context`` hook is read anew for every query and merged under the
call's, so a value such as the current time is never kept from one query to
the next.

The store is addressed by name. Its id is looked up on first use and kept for
the life of the client (it is configuration, not access data: nothing about
who may do what is ever cached here).
"""

from __future__ import annotations

import asyncio
import enum
import logging
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from typing import Any, TypeVar

try:
    import aiohttp
    from openfga_sdk.client import ClientConfiguration, OpenFgaClient
    from openfga_sdk.client.models import (
        ClientBatchCheckItem,
        ClientBatchCheckRequest,
        ClientCheckRequest,
        ClientListObjectsRequest,
        ClientReadChangesRequest,
        ClientTuple,
        ClientWriteRequest,
    )
    from openfga_sdk.client.models.list_users_request import ClientListUsersRequest
    from openfga_sdk.client.models.write_conflict_opts import (
        ClientWriteRequestOnDuplicateWrites,
        ClientWriteRequestOnMissingDeletes,
        ConflictOptions,
    )
    from openfga_sdk.configuration import RetryParams
    from openfga_sdk.credentials import CredentialConfiguration, Credentials
    from openfga_sdk.exceptions import ApiException, OpenApiException
    from openfga_sdk.models import CreateStoreRequest, FgaObject, UserTypeFilter
    from openfga_sdk.models.read_request_tuple_key import ReadRequestTupleKey
    from openfga_sdk.models.relationship_condition import RelationshipCondition
except ImportError as e:
    raise ModuleNotFoundError(
        "openfga-sdk is required for OpenFGA support. Install it with: pip install zeebpy[fga]",
        name="openfga_sdk",
    ) from e

from zeeb_fga.errors import FGAUnavailable
from zeeb_fga.types import ChangesPage, CheckItem, TupleChange, TupleCondition, TupleKey

__all__ = [
    "FGAClient",
    "client_from_settings",
    "MAX_TUPLES_PER_WRITE",
    "MAX_CHECKS_PER_BATCH",
    "MIN_SEND_SECONDS",
]

logger = logging.getLogger("zeeb_fga")

#: OpenFGA refuses a write of more tuples than this (``MaxTuplesPerWrite``).
MAX_TUPLES_PER_WRITE = 100

#: OpenFGA refuses a BatchCheck of more checks than this (``MaxChecksPerBatchCheck``).
MAX_CHECKS_PER_BATCH = 50

#: Below this many seconds left, a call is refused without being sent.
MIN_SEND_SECONDS = 0.05

#: HTTP statuses that mean the request itself was wrong.
_INVALID_STATUSES = frozenset({400, 404, 409, 422})

_OPERATIONS = {"TUPLE_OPERATION_WRITE": "write", "TUPLE_OPERATION_DELETE": "delete"}

#: What a call translates into FGAUnavailable. A ValueError is an answer the SDK
#: could not read (a malformed body). Anything else is a bug and propagates.
_TRANSLATED = (TimeoutError, OpenApiException, aiohttp.ClientError, OSError, ValueError)

T = TypeVar("T")


def _unavailable(exc: BaseException) -> FGAUnavailable:
    """Translate whatever a call raised into the one error callers handle."""
    if isinstance(exc, FGAUnavailable):
        return exc
    if isinstance(exc, TimeoutError):
        return FGAUnavailable("timeout", "no answer within the time allowed", error=exc)
    if isinstance(exc, ApiException):
        status = exc.status or 0
        if status == 0:
            return FGAUnavailable("unreachable", error=exc)
        if status in _INVALID_STATUSES:
            return FGAUnavailable("invalid", error=exc)
        return FGAUnavailable("refused", error=exc)
    if isinstance(exc, OpenApiException):
        # Raised by the SDK before sending: a malformed argument or configuration.
        return FGAUnavailable("invalid", error=exc)
    if isinstance(exc, ValueError):
        return FGAUnavailable("refused", "the server's answer could not be read", error=exc)
    return FGAUnavailable("unreachable", error=exc)


def _plain(value: Any) -> Any:
    """An SDK model as the JSON the HTTP API speaks (``None`` fields dropped)."""
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if hasattr(value, "openapi_types") and hasattr(value, "attribute_map"):
        return {
            value.attribute_map[attr]: _plain(getattr(value, attr))
            for attr in value.openapi_types
            if getattr(value, attr) is not None
        }
    return value


def _split_object(obj: str) -> tuple[str, str]:
    object_type, sep, object_id = obj.partition(":")
    if not sep or not object_type or not object_id:
        raise FGAUnavailable("invalid", f"not an object of the form <type>:<id>: {obj!r}")
    return object_type, object_id


def _user_filter(user_type: str) -> Any:
    object_type, sep, relation = user_type.partition("#")
    if sep:
        return UserTypeFilter(type=object_type, relation=relation)
    return UserTypeFilter(type=object_type)


def _user_string(user: Any) -> str | None:
    if user.object is not None:
        return f"{user.object.type}:{user.object.id}"
    if user.userset is not None:
        return f"{user.userset.type}:{user.userset.id}#{user.userset.relation}"
    if user.wildcard is not None:
        return f"{user.wildcard.type}:*"
    return None


def _condition(condition: TupleCondition | None) -> Any:
    if condition is None:
        return None
    return RelationshipCondition(name=condition.name, context=condition.as_dict() or None)


def _tuples(keys: Sequence[TupleKey], *, conditions: bool = True) -> list[Any] | None:
    """The SDK's tuples; a delete names the key alone (OpenFGA deletes by it)."""
    return [
        ClientTuple(
            user=k.user,
            relation=k.relation,
            object=k.object,
            condition=_condition(k.condition) if conditions else None,
        )
        for k in keys
    ] or None


def _stored_condition(key: Any) -> TupleCondition | None:
    """The condition a stored tuple came back with, if any."""
    stored = getattr(key, "condition", None)
    if stored is None or not getattr(stored, "name", None):
        return None
    context = getattr(stored, "context", None) or {}
    return TupleCondition(stored.name, tuple(dict(context).items()))


class FGAClient:
    """The async client of one OpenFGA store, addressed by name.

    Args:
        api_url: The server's HTTP API, e.g. ``https://fga.internal:8080``.
        api_key: The preshared key, sent as ``Authorization: Bearer``. Empty
            sends none (a server run without authentication).
        store_name: The store's name; its id is looked up on first use.
        ca_file: A CA bundle to verify the server's certificate with, for a
            server behind a private CA. ``None`` uses the system's trust.
        timeout: The longest any one call may take, retries included (seconds).
        max_retries: How often the SDK retries a 429/5xx or a lost connection.
        deadline: Returns the seconds the caller has left, or ``None`` for no
            deadline. Each call is capped by it as well as by *timeout*.
        transport_factory: Builds the SDK client from its ``ClientConfiguration``
            (default ``openfga_sdk.client.OpenFgaClient``); a seam for tests and
            for wrapping the transport.
        context: Returns the context every query carries (e.g. the current
            time for a time-bound condition), read anew for each query; a
            call's own ``context=`` is merged over it.
    """

    def __init__(
        self,
        *,
        api_url: str,
        api_key: str,
        store_name: str,
        ca_file: str | None = None,
        timeout: float = 2.0,
        max_retries: int = 1,
        deadline: Callable[[], float | None] | None = None,
        transport_factory: Callable[..., Any] | None = None,
        context: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key
        self.store_name = store_name
        self.ca_file = ca_file or None
        self.timeout = float(timeout)
        self.max_retries = int(max_retries)
        self.deadline = deadline
        self._transport_factory = transport_factory or OpenFgaClient
        self.context = context
        self._sdk: Any = None
        self._store_id: str | None = None

    def __repr__(self) -> str:
        return f"<FGAClient {self.api_url} store={self.store_name!r}>"

    # ------------------------------------------------------------------ plumbing

    def _client(self) -> Any:
        """The SDK client, built on first use (it needs a running event loop)."""
        if self._sdk is None:
            credentials = None
            if self.api_key:
                credentials = Credentials(
                    method="api_token",
                    configuration=CredentialConfiguration(api_token=self.api_key),
                )
            configuration = ClientConfiguration(
                api_url=self.api_url,
                credentials=credentials,
                ssl_ca_cert=self.ca_file,
                timeout_millisec=max(1, int(self.timeout * 1000)),
                retry_params=RetryParams(max_retry=self.max_retries),
            )
            self._sdk = self._transport_factory(configuration)
            if self._store_id is not None:
                self._sdk.set_store_id(self._store_id)
        return self._sdk

    def _cap(self) -> float:
        """Seconds this call may take; refuses to send when too few are left."""
        cap = self.timeout
        if self.deadline is not None:
            left = self.deadline()
            if left is not None:
                cap = min(cap, left)
        if cap < MIN_SEND_SECONDS:
            raise FGAUnavailable("timeout", f"{max(cap, 0.0):.3f}s left, not sent")
        return cap

    def _query_context(self, extra: Mapping[str, Any] | None) -> dict[str, Any] | None:
        """The context of one query: the client's hook, then the call's own; ``None`` if empty.

        A hook that fails is :class:`FGAUnavailable` (``invalid``) and nothing is sent: a
        condition evaluated without its parameters must never be what decides.
        """
        merged: dict[str, Any] = {}
        if self.context is not None:
            try:
                merged.update(self.context() or {})
            except Exception as exc:
                raise FGAUnavailable("invalid", "the query context could not be built", error=exc)
        if extra:
            merged.update(extra)
        return merged or None

    async def _call(
        self, operation: Callable[[Any], Awaitable[T]], *, needs_store: bool = True
    ) -> T:
        """Run *operation* on the SDK client under the cap, translating every failure."""
        cap = self._cap()
        try:
            async with asyncio.timeout(cap):
                sdk = self._client()
                if needs_store and self._store_id is None:
                    await self._resolve_store(sdk, create=False)
                return await operation(sdk)
        except _TRANSLATED as exc:
            raise _unavailable(exc) from exc

    async def _find_store(self, sdk: Any) -> str | None:
        token = None
        found: list[str] = []
        while True:
            options: dict[str, Any] = {"name": self.store_name, "page_size": 100}
            if token:
                options["continuation_token"] = token
            page = await sdk.list_stores(options)
            found += [s.id for s in page.stores or () if s.name == self.store_name]
            token = page.continuation_token
            if not token:
                break
        if len(found) > 1:
            raise FGAUnavailable(
                "invalid", f"{len(found)} stores are named {self.store_name!r}; name one store"
            )
        return found[0] if found else None

    async def _resolve_store(self, sdk: Any, *, create: bool) -> str:
        store_id = await self._find_store(sdk)
        if store_id is None:
            if not create:
                raise FGAUnavailable("invalid", f"no store named {self.store_name!r}")
            created = await sdk.create_store(CreateStoreRequest(name=self.store_name))
            store_id = created.id
        self._store_id = store_id
        sdk.set_store_id(store_id)
        return store_id

    # -------------------------------------------------------------------- stores

    async def store_id(self) -> str:
        """The id of the store named ``store_name`` (looked up once, then kept)."""
        if self._store_id is None:
            await self._call(lambda sdk: self._resolve_store(sdk, create=False), needs_store=False)
        assert self._store_id is not None
        return self._store_id

    async def ensure_store(self) -> str:
        """The store's id, creating a store named ``store_name`` when there is none."""
        if self._store_id is None:
            await self._call(lambda sdk: self._resolve_store(sdk, create=True), needs_store=False)
        assert self._store_id is not None
        return self._store_id

    async def delete_store(self) -> None:
        """Delete the store and everything in it (test support; never used to serve)."""

        async def run(sdk: Any) -> None:
            await sdk.delete_store()

        await self._call(run)
        self._store_id = None

    # -------------------------------------------------------------------- models

    async def latest_model(self) -> dict | None:
        """The store's newest authorization model as JSON, or ``None`` if it has none."""

        async def run(sdk: Any) -> dict | None:
            response = await sdk.read_latest_authorization_model()
            model = response.authorization_model
            return _plain(model) if model is not None else None

        return await self._call(run)

    async def write_model(self, model: dict) -> str:
        """Write *model* (the JSON of ``fga model transform``) as the newest; returns its id."""
        body = {key: value for key, value in model.items() if key != "id"}

        async def run(sdk: Any) -> str:
            response = await sdk.write_authorization_model(body)
            return str(response.authorization_model_id)

        return await self._call(run)

    # -------------------------------------------------------------------- checks

    async def check(
        self,
        user: str,
        relation: str,
        object: str,
        *,
        consistency: str = "MINIMIZE_LATENCY",
        context: Mapping[str, Any] | None = None,
    ) -> bool:
        """Whether *user* has *relation* on *object* (conditions evaluated in *context*)."""
        request = ClientCheckRequest(
            user=user, relation=relation, object=object, context=self._query_context(context)
        )

        async def run(sdk: Any) -> bool:
            response = await sdk.check(request, {"consistency": consistency})
            return bool(response.allowed)

        return await self._call(run)

    async def batch_check(
        self, items: Sequence[CheckItem], *, context: Mapping[str, Any] | None = None
    ) -> dict[str, bool]:
        """Answer many checks at once, keyed by each item's ``correlation_id``.

        Sent in requests of :data:`MAX_CHECKS_PER_BATCH`, concurrently. One
        item the server could not answer fails the whole batch: a missing
        answer must never read as "denied".
        """
        if not items:
            return {}
        if len({item.correlation_id for item in items}) != len(items):
            raise ValueError("batch_check: correlation ids must be unique")
        query_context = self._query_context(context)
        request = ClientBatchCheckRequest(
            checks=[
                ClientBatchCheckItem(
                    user=i.user,
                    relation=i.relation,
                    object=i.object,
                    correlation_id=i.correlation_id,
                    context=query_context,
                )
                for i in items
            ]
        )
        chunks = (len(items) + MAX_CHECKS_PER_BATCH - 1) // MAX_CHECKS_PER_BATCH
        options = {"max_batch_size": MAX_CHECKS_PER_BATCH, "max_parallel_requests": chunks}

        async def run(sdk: Any) -> dict[str, bool]:
            response = await sdk.batch_check(request, options)
            answers: dict[str, bool] = {}
            for single in response.result:
                if single.error is not None:
                    internal = getattr(single.error, "internal_error", None)
                    raise FGAUnavailable(
                        "refused" if internal else "invalid",
                        f"check {single.correlation_id!r}: {_plain(single.error)}",
                    )
                answers[single.correlation_id] = bool(single.allowed)
            missing = {i.correlation_id for i in items} - set(answers)
            if missing:
                raise FGAUnavailable("invalid", f"no answer for {sorted(missing)}")
            return answers

        return await self._call(run)

    async def list_objects(
        self, user: str, relation: str, type: str, *, context: Mapping[str, Any] | None = None
    ) -> list[str]:
        """Every object of *type* on which *user* has *relation* (``"<type>:<id>"``).

        The server stops at its ``ListObjectsMaxResults`` (1000 by default);
        for a set that can be larger, check known ids with :meth:`batch_check`.
        """
        request = ClientListObjectsRequest(
            user=user, relation=relation, type=type, context=self._query_context(context)
        )

        async def run(sdk: Any) -> list[str]:
            response = await sdk.list_objects(request)
            return list(response.objects or ())

        return await self._call(run)

    async def list_users(
        self,
        object: str,
        relation: str,
        user_types: Sequence[str],
        *,
        context: Mapping[str, Any] | None = None,
    ) -> list[str]:
        """Every user with *relation* on *object*, among *user_types*.

        A user type is ``"user"`` or a userset type such as ``"team#member"``.
        Results come back as ``"user:<id>"``, ``"team:<id>#member"`` and, for a
        public grant, ``"user:*"``. OpenFGA takes one user type per request,
        so each type is its own request, sent concurrently under one cap.
        """
        object_type, object_id = _split_object(object)
        query_context = self._query_context(context)
        requests = [
            ClientListUsersRequest(
                object=FgaObject(type=object_type, id=object_id),
                relation=relation,
                user_filters=[_user_filter(user_type)],
                context=query_context,
            )
            for user_type in dict.fromkeys(user_types)
        ]

        async def run(sdk: Any) -> list[str]:
            responses = await asyncio.gather(*(sdk.list_users(r) for r in requests))
            users = (_user_string(u) for response in responses for u in response.users or ())
            return list(dict.fromkeys(u for u in users if u))

        return await self._call(run)

    # -------------------------------------------------------------------- tuples

    async def read(
        self,
        *,
        user: str | None = None,
        relation: str | None = None,
        object: str | None = None,
        page_size: int = 100,
    ) -> AsyncIterator[TupleKey]:
        """Yield the stored tuples matching the filter, following continuation tokens.

        OpenFGA needs an object type with an object id or a user: ``object=
        "document:"`` alone is refused, ``user="team:7", object="document:"``
        reads every document tuple of that team. Each page is its own call
        under the cap.
        """
        key = ReadRequestTupleKey(user=user, relation=relation, object=object)
        token: str | None = None
        while True:
            options: dict[str, Any] = {"page_size": page_size}
            if token:
                options["continuation_token"] = token

            async def run(sdk: Any, options: dict[str, Any] = options) -> Any:
                return await sdk.read(key, options)

            page = await self._call(run)
            for stored in page.tuples or ():
                found = stored.key
                yield TupleKey(found.user, found.relation, found.object, _stored_condition(found))
            token = page.continuation_token
            if not token:
                return

    async def write(
        self,
        writes: Sequence[TupleKey] = (),
        deletes: Sequence[TupleKey] = (),
        *,
        on_duplicate: str = "error",
        on_missing: str = "error",
    ) -> None:
        """Write and delete tuples in one transaction: all of them or none.

        At most :data:`MAX_TUPLES_PER_WRITE` tuples in all; more raise
        ``ValueError`` (use :meth:`write_chunked`). ``on_duplicate="ignore"``
        lets a write of an existing tuple succeed, ``on_missing="ignore"`` a
        delete of an absent one.

        A written tuple carries its condition; a deleted one is named by its
        key alone. OpenFGA holds one tuple per key: writing a key that is
        stored under another condition is refused even with ``ignore``, and
        so is one request that deletes and writes the same key. Changing a
        tuple's condition is a delete, then a write.
        """
        if len(writes) + len(deletes) > MAX_TUPLES_PER_WRITE:
            raise ValueError(
                f"write: {len(writes) + len(deletes)} tuples, at most "
                f"{MAX_TUPLES_PER_WRITE} per transaction; use write_chunked()"
            )
        if not writes and not deletes:
            return
        conflict = ConflictOptions(
            on_duplicate_writes=ClientWriteRequestOnDuplicateWrites(on_duplicate),
            on_missing_deletes=ClientWriteRequestOnMissingDeletes(on_missing),
        )
        request = ClientWriteRequest(
            writes=_tuples(writes), deletes=_tuples(deletes, conditions=False)
        )

        async def run(sdk: Any) -> None:
            await sdk.write(request, {"conflict": conflict})

        await self._call(run)

    async def write_chunked(
        self, writes: Sequence[TupleKey] = (), deletes: Sequence[TupleKey] = ()
    ) -> tuple[int, int]:
        """Write, then delete, any number of tuples in chunks of :data:`MAX_TUPLES_PER_WRITE`.

        Not a transaction: each chunk commits on its own, with
        ``on_duplicate``/``on_missing`` set to ``ignore`` so a chunk can be
        sent again safely. The chunks go in order and stop at the first that
        fails. Returns ``(done, total)``: the first *done* tuples of
        ``[*writes, *deletes]`` are in place, the rest still to do.
        """
        total = len(writes) + len(deletes)
        done = 0
        size = MAX_TUPLES_PER_WRITE
        chunks: list[tuple[Sequence[TupleKey], Sequence[TupleKey]]] = [
            (writes[i : i + size], ()) for i in range(0, len(writes), size)
        ]
        chunks += [((), deletes[i : i + size]) for i in range(0, len(deletes), size)]
        for chunk_writes, chunk_deletes in chunks:
            try:
                await self.write(
                    chunk_writes, chunk_deletes, on_duplicate="ignore", on_missing="ignore"
                )
            except FGAUnavailable as exc:
                logger.warning("OpenFGA write stopped after %d of %d tuples: %s", done, total, exc)
                break
            done += len(chunk_writes) + len(chunk_deletes)
        return done, total

    async def read_changes(self, type: str, continuation_token: str | None = None) -> ChangesPage:
        """One page of the change log for *type*; pass the returned token to continue."""
        options: dict[str, Any] = {}
        if continuation_token:
            options["continuation_token"] = continuation_token

        async def run(sdk: Any) -> ChangesPage:
            response = await sdk.read_changes(ClientReadChangesRequest(type=type), options)
            changes = []
            for change in response.changes or ():
                key = change.tuple_key
                operation = _plain(change.operation)
                changes.append(
                    TupleChange(
                        tuple_key=TupleKey(
                            key.user, key.relation, key.object, _stored_condition(key)
                        ),
                        operation=_OPERATIONS.get(operation, str(operation)),
                        timestamp=change.timestamp,
                    )
                )
            return ChangesPage(changes, response.continuation_token or None)

        return await self._call(run)

    # ------------------------------------------------------------------- health

    async def healthy(self) -> bool:
        """Whether the server answers ``GET /healthz`` (sent without the key)."""
        try:
            cap = self._cap()
        except FGAUnavailable:
            return False
        context: ssl.SSLContext | bool = (
            ssl.create_default_context(cafile=self.ca_file) if self.ca_file else True
        )
        try:
            async with asyncio.timeout(cap):
                async with aiohttp.ClientSession() as session:
                    async with session.get(f"{self.api_url}/healthz", ssl=context) as response:
                        return response.status == 200
        except _TRANSLATED:
            return False

    async def aclose(self) -> None:
        """Close the HTTP session. The client may not be used afterwards."""
        if self._sdk is not None:
            sdk, self._sdk = self._sdk, None
            await sdk.close()


def client_from_settings(
    settings: Any = None,
    *,
    deadline: Callable[[], float | None] | None = None,
    context: Callable[[], Mapping[str, Any]] | None = None,
) -> FGAClient:
    """An :class:`FGAClient` configured from the ``FGA_*`` settings.

    Args:
        settings: An object with the ``FGA_*`` attributes; default the
            project's settings (``zeeb_api.conf.settings``).
        deadline: The caller's deadline hook, passed to the client.
        context: The context hook every query carries, passed to the client.

    Raises:
        ImproperlyConfigured: ``FGA_API_URL`` or ``FGA_STORE_NAME`` is empty.
    """
    from zeeb_api.exceptions import ImproperlyConfigured

    if settings is None:
        from zeeb_api.conf import settings as project_settings

        settings = project_settings
    for name in ("FGA_API_URL", "FGA_STORE_NAME"):
        if not getattr(settings, name, ""):
            raise ImproperlyConfigured(f"{name} must be set to use OpenFGA")
    return FGAClient(
        api_url=settings.FGA_API_URL,
        api_key=getattr(settings, "FGA_API_KEY", "") or "",
        store_name=settings.FGA_STORE_NAME,
        ca_file=getattr(settings, "FGA_CA_FILE", "") or None,
        timeout=getattr(settings, "FGA_TIMEOUT_SECONDS", 2.0),
        max_retries=getattr(settings, "FGA_MAX_RETRIES", 1),
        deadline=deadline,
        context=context,
    )
