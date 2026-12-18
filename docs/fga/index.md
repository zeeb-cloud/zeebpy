# Authorization with OpenFGA (zeeb_fga)

`zeeb_fga` checks access against an [OpenFGA](https://openfga.dev) server:
relationship tuples such as "user 42 is an editor of document 7" live in
OpenFGA, and the application asks it whether a user holds a relation on an
object. The model (which relations exist and how they derive from each other)
is OpenFGA's DSL, tested with OpenFGA's own `fga model test`; `zeeb_fga` does
not evaluate it.

It is an optional extra, separate from `all`:

```bash
pip install "zeebpy[fga] @ git+https://github.com/zeeb-cloud/zeebpy.git"
```

`import zeeb_fga` works without the extra. Its names are loaded lazily, and
using `FGAClient` without the SDK raises an `ImportError` that names
`zeebpy[fga]`. Nothing else in zeebpy imports `zeeb_fga`, so `zeeb_api` and
`zeeb_orm` never load the OpenFGA SDK or its HTTP stack.

## Public names

| Name | What it is |
|---|---|
| `FGAClient` | The async client of one OpenFGA store |
| `client_from_settings` | An `FGAClient` built from the `FGA_*` settings |
| `FGAPermission` | A viewset permission class that checks the route's object |
| `canonical_model` | A model with the server's proto defaults dropped and types sorted, for comparing |
| `model_differences` | The types (and `schema_version`, `condition:<name>`) in which two models differ |
| `FGAUnavailable` | The one error the client raises: no usable answer |
| `TupleKey` | A relationship tuple: `user`, `relation`, `object`, and an optional `condition` |
| `TupleCondition` | A condition stored with a tuple: its `name` in the model and its parameters (`context`) |
| `CheckItem` | One check of a batch, answered under its `correlation_id` |
| `TupleChange` | One entry of the change log: `tuple_key`, `operation` (`write`/`delete`), `timestamp` |
| `ChangesPage` | A page of the change log: `changes` and the `continuation_token` for the next |

## The client

```python
from zeeb_fga import FGAClient, TupleKey

fga = FGAClient(
    api_url="https://fga.internal:8080",
    api_key="...",                 # the server's preshared key
    store_name="app",              # the store's id is looked up once, by name
    ca_file="/run/secrets/ca.pem", # a server behind a private CA
    timeout=2.0,                   # the longest one call may take, retries included
    max_retries=1,                 # the SDK's retry of a 429/5xx, inside the timeout
    deadline=lambda: seconds_left, # optional: what the caller has left
)

await fga.write([TupleKey("user:42", "editor", "document:7")])
if await fga.check("user:42", "editor", "document:7"):
    ...
await fga.aclose()
```

Or from settings (`FGA_API_URL`, `FGA_API_KEY`, `FGA_STORE_NAME`,
`FGA_CA_FILE`, `FGA_TIMEOUT_SECONDS`, `FGA_MAX_RETRIES`; see
[Settings](../configuration/settings.md)):

```python
from zeeb_fga import client_from_settings

app.state.fga = client_from_settings(deadline=current_deadline)
```

`client_from_settings` raises `ImproperlyConfigured` when `FGA_API_URL` or
`FGA_STORE_NAME` is empty. `transport_factory=` replaces the SDK client the
`FGAClient` is built on (it receives the SDK's `ClientConfiguration`).

### Methods

| Method | Does |
|---|---|
| `check(user, relation, object, *, consistency="MINIMIZE_LATENCY", context=None)` | `True` when the user holds the relation |
| `batch_check(items, *, context=None)` | `{correlation_id: bool}` for a sequence of `CheckItem`; sent in requests of `MAX_CHECKS_PER_BATCH` (50), concurrently |
| `list_objects(user, relation, type, *, context=None)` | The `"<type>:<id>"` objects the user holds the relation on (the server stops at 1000; check known ids with `batch_check` when there can be more) |
| `list_users(object, relation, user_types, *, context=None)` | The users holding the relation, among `user_types` such as `["user", "team#member"]`: `"user:<id>"`, `"team:<id>#member"`, `"user:*"` |
| `read(*, user=None, relation=None, object=None, page_size=100)` | An async iterator of the stored `TupleKey`s, following continuation tokens |
| `write(writes=(), deletes=(), *, on_duplicate="error", on_missing="error")` | One transaction of at most `MAX_TUPLES_PER_WRITE` (100) tuples; more raise `ValueError` |
| `write_chunked(writes=(), deletes=())` | Any number of tuples in chunks of 100, not transactional; returns `(done, total)` |
| `read_changes(type, continuation_token=None)` | One `ChangesPage` of the change log for a type |
| `store_id()` | The store's id (looked up by name once, then kept) |
| `ensure_store()` | The store's id, creating the store when none has the name |
| `delete_store()` | Delete the store (test support) |
| `latest_model()` | The newest authorization model as JSON, or `None` |
| `write_model(model)` | Write a model (the JSON of `fga model transform`); returns its id |
| `healthy()` | Whether `GET /healthz` answers 200 (sent without the key) |
| `aclose()` | Close the HTTP session |

`write_chunked` writes first, then deletes, chunk by chunk with
`on_duplicate`/`on_missing` set to `ignore`, so a chunk can safely be sent
again. It stops at the first chunk that fails: the first `done` tuples of
`[*writes, *deletes]` are in place and the rest are still to do.

`read` needs an object type with an object id, or a user: OpenFGA refuses
`object="document:"` alone, and accepts `user="team:7", object="document:"`.

Requests carry no `authorization_model_id`, so the server answers with its
newest model, and writing a model takes effect for every client at once.

### Conditions and context

A tuple may carry a condition of the model, with the parameters stored
beside it; a query supplies the rest of the parameters as its context, and
the condition decides whether the tuple counts. A grant that ends by itself:

```text
condition not_expired(current_time: timestamp, expires_at: timestamp) {
  current_time < expires_at
}
type document
  relations
    define viewer: [user, user with not_expired]
```

```python
from datetime import UTC, datetime

from zeeb_fga import FGAClient, TupleCondition, TupleKey


def now() -> dict[str, str]:
    return {"current_time": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}


fga = FGAClient(api_url=..., api_key=..., store_name="app", context=now)
ends = TupleCondition.of("not_expired", expires_at="2027-01-01T00:00:00Z")
await fga.write([TupleKey("user:42", "viewer", "document:7", ends)])
await fga.check("user:42", "viewer", "document:7")  # True until 2027
```

- `TupleCondition.of(name, **parameters)` builds one; `context` is a tuple of
  `(name, value)` pairs sorted by name, so equal conditions hash alike.
  Timestamps are RFC 3339 strings, durations strings such as `"1h"`.
- The condition is part of a `TupleKey`'s identity; `key` is the
  `(user, relation, object)` OpenFGA stores one tuple under, and
  `without_condition()` drops it. `read` returns each tuple with the condition
  it was stored with.
- The client's `context` hook (also `client_from_settings(context=...)`) is
  called anew for every check, batch check, list objects and list users, and
  a call's own `context=` is merged over it. A hook that raises is
  `FGAUnavailable("invalid")` and nothing is sent.
- A delete names the key alone. OpenFGA refuses a write of a key that is
  stored under another condition (even with `on_duplicate="ignore"`) and a
  request that deletes and writes the same key, so changing a tuple's
  condition is a delete, then a write.
- A check that meets a condition whose parameters it did not supply never
  allows: the server answers an error (`FGAUnavailable`) or `False`.

### Failures and time

Every failure to get an answer raises `FGAUnavailable`, whose `reason` is one
of `REASONS`, with the underlying exception as `error`:

| `reason` | When |
|---|---|
| `timeout` | No answer within the cap, or too little time left to send (under `MIN_SEND_SECONDS`, 0.05 s) |
| `unreachable` | No connection: refused, reset, DNS, TLS |
| `refused` | The server answered with an error: 5xx, 429, 401, 403, or an answer that could not be read |
| `invalid` | The request was wrong: 400 (an unknown relation or type, a malformed id), 404, no store by that name |

A caller deciding access must **fail closed** on it: never allow, and never
turn it into "denied" either (that would show a user a lie instead of an
outage).

Each call runs under `asyncio.timeout(min(timeout, deadline()))`. The SDK's
default timeout (300 s) and its retries both happen inside that cap. With no
`deadline`, `timeout` alone caps the call.

Nothing about access is cached: every `check` asks the server. Only the store
id is kept, because it is configuration.

## `FGAPermission`

A viewset permission that asks OpenFGA. Viewsets build permission classes
without arguments, so it is configured by subclassing:

```python
from zeeb_api.permissions import IsAuthenticated
from zeeb_fga.permissions import FGAPermission


class CanEditDocument(FGAPermission):
    relation = "editor"
    object_type = "document"


class DocumentViewSet(ModelViewSet):
    permission_classes = [IsAuthenticated, CanEditDocument]


app.state.fga = client_from_settings()   # the client it asks
```

For `/documents/{id}` it checks `user:<request.state.user.id>` `editor`
`document:<id>`, and checks the object again (`pk`) when the action loads it,
unless that same check already passed in this request. A route that names no
object (a list, a create) is not checked: the action decides what it may show,
for instance with `batch_check` over the ids it would return.

| Outcome | Response |
|---|---|
| allowed | the action runs |
| not allowed | 403 (401 when nobody is signed in; no check is sent then) |
| `FGAUnavailable` | 503 `SERVER_UNAVAILABLE` (`ServiceUnavailableException`): never a pass, never a 403 |

Override any part on the subclass:

| Method | Default |
|---|---|
| `subject(request)` | `f"user:{request.state.user.id}"`, `None` when signed out |
| `object_id(request, view, obj=None)` | `obj.pk`, else the route's lookup value (`lookup_url_kwarg` or `lookup_field`) |
| `client(request)` | `request.app.state.fga` |

A subclass without `relation` or `object_type` raises `TypeError` when the
viewset builds it.

## The model: `manage.py fga`

`python manage.py fga migrate` makes the store hold the model file
(`FGA_MODEL_FILE`, the JSON of `fga model transform`): it creates the store
when none has the name and writes the model only when the store's newest
model differs. `python manage.py fga check-model` fails when they differ and
names the differing types. Run `migrate` in the deploy step that precedes the
services that check; see [Commands](../cli/commands.md#fga).

A model read back from the server is not what was written byte for byte: the
server adds empty proto defaults (`condition: ""`, `module: ""`) and keeps the
written type order. `canonical_model(model)` drops both (keeping the
meaningful empty `this: {}` and `wildcard: {}`), and
`model_differences(current, wanted)` lists what differs.

## Testing

`zeeb_fga.testing` has a fake for unit tests and a real store for integration
tests. Neither starts a server: zeebpy has no Docker fixtures.

### `RecordingFGA`

A stand-in with the methods of `FGAClient`. Checks are answered from an
allow-set; every call is recorded in `calls`, every written tuple in
`tuples`. It evaluates no model: a written tuple does not make a check pass,
only `allow()` does. What the model means is tested with OpenFGA's
`fga model test`, not re-implemented in Python.

```python
from zeeb_fga.testing import RecordingFGA

fga = RecordingFGA()
fga.allow("user:42", "editor", "document:7")   # one triple
fga.allow_all()                                # or every check
fga.fail_with("unreachable")                   # every call raises FGAUnavailable
fga.fail_with(None)                            # and back

app.state.fga = fga
...
assert ("check", "user:42", "editor", "document:7") in fga.calls
```

Its `write` keeps the server's rules: at most 100 tuples, a duplicate write
or a missing delete refused unless `on_duplicate`/`on_missing` is `ignore`,
and nothing of a refused write applied. Tuples keep their condition, a delete
names the key, and a key written under another condition (or written and
deleted in one request) is refused. The context of every query that carried
one is recorded in `contexts`.

### `temporary_store` and `requires_openfga`

```python
from zeeb_fga.testing import requires_openfga, temporary_store

pytestmark = requires_openfga()   # skipped unless ZEEB_TEST_OPENFGA_URL is set

async def test_viewer_can_read():
    async with temporary_store(MODEL_JSON) as fga:   # a uniquely named store
        await fga.write([TupleKey("user:1", "viewer", "document:1")])
        assert await fga.check("user:1", "viewer", "document:1")
```

`temporary_store` creates a store with a unique name on the server
`TEST_OPENFGA_URL_ENV` (`ZEEB_TEST_OPENFGA_URL`) names, with the preshared
key in `TEST_OPENFGA_KEY_ENV` (`ZEEB_TEST_OPENFGA_KEY`), writes the model,
yields a client and deletes the store. Each test has a store of its own, so
test files can run in parallel. Start the server yourself:

```bash
docker run --rm -d -p 127.0.0.1:18080:8080 openfga/openfga:v1.23.1 \
    run --authn-method=preshared --authn-preshared-keys=test-key
ZEEB_TEST_OPENFGA_URL=http://127.0.0.1:18080 ZEEB_TEST_OPENFGA_KEY=test-key pytest
```
