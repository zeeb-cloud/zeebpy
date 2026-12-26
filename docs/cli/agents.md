# zeeb_agents — Agent Function Library

`zeeb_agents` is a standalone async Python library that exposes all Zeeb
scaffolding and management operations as importable functions.  It has no MCP
dependency — you can use it from any Python code, and plug it into an MCP
server, CLI tool, or AI agent externally.

## Installation / Usage

```python
from zeeb_agents import (
    create_project, create_app,
    create_model, add_field, generate_crud,
    run_migrations, get_migration_status,
    read_logs, search_logs,
    get_env, set_env,
    read_file, write_file, search_code,
    list_tables, run_query,
    run_tests,
    run_management_command,
)
```

All functions are `async` and return an `AgentResult`:

```python
@dataclass
class AgentResult:
    success: bool          # True / False
    message: str           # Human-readable summary
    data: dict | None      # Structured output (model names, paths, etc.)
```

The host addresses projects by an opaque `project_id`. Register a resolver once
at startup so the library can map an id to a location:

```python
import zeeb_agents
zeeb_agents.configure(project_resolver=lambda pid: Path("/srv/projects") / pid)
```

Every project-scoped call then takes a trailing `project_id`:

```python
result = await create_model("blog", "Post", [
    {"name": "title", "type": "CharField", "max_length": 200},
    {"name": "body",  "type": "TextField"},
    {"name": "author", "type": "ForeignKey", "to": "User", "on_delete": "CASCADE"},
], project_id="<id>")
if result:   # AgentResult is truthy on success
    print(result.message)
```

### Error handling & logging

Agent functions **never raise**. *Expected* failures (bad input, a missing
app/model, invalid SQL, …) return a plain actionable message — often with a
"Did you mean: …?" suggestion — and populate `data["error_code"]` (a closed
vocabulary: `app_not_found`, `model_not_found`, `already_exists`,
`invalid_field_spec`, `invalid_field_type`, `invalid_identifier`,
`invalid_input`, `invalid_permission`, `invalid_meta`, `invalid_sql`,
`invalid_regex`, `table_not_found`, `user_not_found`, `no_user_table`,
`setting_not_found`, `settings_error`, `syntax_error`, `env_key_not_found`, `field_not_found`, `field_in_use`,
`function_not_found`, `file_not_found`, `log_file_not_found`,
`manifest_version_unsupported`, `feature_in_use`, `filterset_in_use`, `model_referenced`,
`delete_pending`, `delete_migration_missing`, `delete_incomplete`, `verification_failed`,
`outside_project_root`, `query_timeout`, `server_not_running`, `server_not_reachable`,
`dependency_missing`, `permission_denied`, `no_project_root`,
`no_project_id`, `project_not_found`, `runtime_not_configured`) plus
`data["suggestions"]` (close-match candidates) where applicable. Any
*unexpected* exception is caught and returned as
`AgentResult(success=False, message="ExceptionType: details")`.
Full tracebacks are logged via the `"zeeb_agents"` logger
(`logging.getLogger("zeeb_agents")`); attach a handler or raise the level to
see/silence them:

```python
import logging
logging.getLogger("zeeb_agents").setLevel(logging.ERROR)
```

### Return-shape conventions

`data` shapes vary per function (each function's docstring documents its keys
under a `Returns data:` block), but they follow consistent conventions:

- **List / inventory functions** return the plural entity key **and** a
  `count`: `{"apps": [...], "count": 3}`, `{"models": [...], "count": 5}`.
- **File / scaffold functions** return affected paths **relative to the
  project root** (`data["path"]`).
- **Multi-step functions** return a list of what happened
  (`generate_crud` → `data["steps"]`; `update_model` → `data["changes"]`;
  `run_migrations` → `data["applied"]`).
- **On failure** `data` carries `error_code` (and often `suggestions` or
  other context like `read_logs` → `{"searched_in": ...}`) for expected
  failures, and may be `None` for unexpected ones. Always guard with
  `if result.success and result.data:` before indexing.

### `project_id`

Every project-scoped function takes a trailing `project_id` — the opaque id the
host assigns to a project. **Always pass it.** The `@agent_function` decorator
resolves the id to a location through a resolver the host registers once
(`configure(project_resolver=…)`); you never deal in filesystem paths. A missing
id fails with `no_project_id`; an id no project is registered under fails with
`project_not_found`. (Creating a project is the one bootstrapping exception —
see `create_project`.)

### Several projects in one process

A host that serves many projects from one long-lived process (an MCP server)
can call any tool on any project. The decorator keeps them apart:

- A project-scoped call reads the project's own `.env` and nothing else: the
  host process's environment (its `DATABASE_URL`, `SECRET_KEY`, …) is not the
  project's.
- Calls on the same project run concurrently; a call on another project waits
  until they finish. On the switch, the previous project's imported code and
  models are dropped — every project names its packages `apps.*`, so they would
  otherwise be read as the next project's.
- `verify_project`'s `endpoints` check only smokes a server whose OpenAPI
  document lists this project's endpoints; anything else on the port fails the
  check with `not_served`.

### Special cases & gotchas

| Function | Behavior to know |
|---|---|
| `read_logs(level=...)` | `level` matches the level as a whole token (`[ERROR]`, ` ERROR `), not as a substring — so it won't match `NOTANERROR`; `min_level=` returns that severity or above, tracebacks included. |
| `create_route(path=..., body=...)` | Generates a FastAPI `APIRouter` handler and auto-wires it into `urls.py`; pass logic via `body=`. `{name}` path segments (`/items/{item_id}`) become typed `str` handler params. |
| `get_env()` | A missing `.env` is reported as `success=False` (with an empty `env` dict). |
| `make_migrations()` | "No changes detected" is `success=True` with `data["created"] = None`. A non-empty `data["possible_renames"]` means the migration drops a column that may have been renamed — see `accept_renames`. |
| `manage_settings(key, value=...)` | Read mode = only `key`; write mode = `key` + `value`. Write only updates keys that already exist. |
| `replace_model_fields(...)` | Destructive — replaces **all** fields. Use `add_field`/`remove_field` for incremental edits. |
| `run_query(sql)` | Read-only: SELECT/WITH/EXPLAIN only, single statement, always rolled back. |
| `export_openapi(...)` | Writes a static snapshot of the spec. For the live contract use `get_openapi_url()` / `get_project_reference()` (on a hosted preview). |
| Relation field specs | `to` is **required**; `on_delete="SET_NULL"` needs `null=True`; M2M rejects `on_delete`/`null`. Invalid specs are rejected before anything is written. |
| Field spec `"raw"` key | Escape hatch for non-literal kwargs (validators, callables): a dict of kwarg → verbatim Python source. The *values* are the one place (with `body=`/`imports=`) where caller text becomes code verbatim, by design; the *keys* must still be kwargs the field accepts. |
| Structural edits | Classes, methods and functions are located through the AST (decorators included), never by text; each generated edit is written atomically and only if the module still parses — otherwise nothing changes and the call fails with `syntax_error`. |
| Generated-code inputs | Names (apps, models, fields, kwarg keys, actions, handlers, workflow fields/transitions) must be Python identifiers; route paths and router prefixes must match a strict URL shape; every other string is emitted as a complete escaped literal (never spliced between quotes or into an f-string) and docstring text is escaped. A bad value fails with `invalid_identifier` / `invalid_input` / `invalid_field_spec` before anything is written. |
| `setup_auth` / `setup_oauth` | Idempotent — re-running reports `already_wired` instead of duplicating includes. |

### Tool discovery — `list_capabilities()`

For programmatic discovery of the entire tool surface, call
`list_capabilities()`. It introspects everything exported from
`zeeb_agents.__all__`, so the inventory always matches the installed code:

```python
result = await list_capabilities(include_docstrings=True)
for tool in result.data["tools"]:
    print(tool["category"], tool["tier"], tool["name"], tool["signature"])
    # Also per tool: "summary", "params" [{name, annotation, default, required}],
    # "returns" [{key, type, description}] (parsed from the Returns data: block),
    # and "doc" (full docstring, when include_docstrings=True).
# result.data also carries "count", "modules", "categories", and "tiers"
# (tool count per tier across the whole surface).
```

Pass `module="models"` to filter to one module. This is the function an MCP
server typically registers so an agent can discover available tools at runtime.

### Tiers — the surface an agent should actually see

Every tool carries a `tier`, and `tier=` filters by it. The split exists
because a hundred equally-weighted tools is a selection problem: an agent picks
a long low-level sequence where one declarative call would do.

| tier | count | what it is |
|---|---|---|
| `core` | 22 | The default surface: discovery, project setup, feature lifecycle, migrations, tests, verification. |
| `escape_hatch` | 8 | `read_file`, `write_file`, `edit_file`, `delete_file`, `search_code`, `run_query`, `run_management_command`, `add_dependency`. |
| `advanced` | the rest | One tool per object (`create_model`, `add_field`, `create_viewset`, …). |

```python
core = await list_capabilities(tier="core")        # start here
rest = await list_capabilities(tier="advanced")    # the long tail
```

Advanced tools are **not deprecated**: the feature compiler executes exactly
these, and calling one directly behaves as it always has. The tier is a
statement about where to start, not about what is supported. The canonical
lists live in `zeeb_agents/tiers.py` (`CORE_TOOLS`, `ESCAPE_HATCH_TOOLS`,
`tier_for`), which an MCP server can import to decide what to register.

### `list_capabilities(include_docstrings=False, module=None, tier=None, project_id=None)`
Return a machine-readable inventory of every `zeeb_agents` tool.

### `configure(project_resolver=None)`
Configure library-level hooks — currently only the `project_id` resolver.

### `set_project_resolver(resolver)`
Register the vendor's `project_id` → path resolver (`None` resets). Every tool
takes an opaque `project_id`; this is how the host maps it to a directory.

---

## Intent Layer

The intent tools work at the level of a *feature* rather than a file. One call
compiles a spec into a plan, applies every step, runs migrations and verifies
the result — instead of a dozen `create_model` / `create_serializer` /
`create_viewset` / `register_route` calls whose ordering the agent has to get
right.

> **Shared manifests**: a host may drive zeebpy projects through the
> per-object tools below and keep its own feature manifest in
> `.zeeb/features.json`. On a project whose manifest is in a newer format than
> this library's, the lifecycle tools refuse to act
> (`manifest_version_unsupported`) rather than rewrite it.

All of them return `affected` (`{"apps", "entities", "files"}`) so the caller
knows what was touched, and the executing ones return `verified`. A partial
failure returns `success=False` with `error_code="partial_failure"` and enough
metadata to re-run and resume — see
[error-recovery](#mcp-resource-content).

### `plan_feature(spec, tests=True, project_id=None)`
Validate a FeatureSpec and return the execution plan — **writes nothing**. The
dry run: it reports every problem in the spec at once (in `problems`), so a
malformed spec is fixed in one pass instead of one call per error.

```python
result = await plan_feature({
    "name": "blog",
    "entities": [{"name": "Article", "fields": [
        {"name": "title", "type": "string", "max_length": 200},
    ]}],
})
result.data["plan"]           # the operations that would run
result.data["preconditions"]  # what must already be true
```

### `build_feature(spec, migrate=True, verify=True, tests=True, project_id=None)`
Build a complete feature from a FeatureSpec — compile, apply, verify. The
one-shot path from spec to served endpoints.

### `apply_plan(plan, migrate=True, verify=True, project_id=None)`
Execute a plan produced by `plan_feature()`. Use this when you want the agent
(or a human) to review the plan before anything is written. Re-applying a plan
whose spec has since changed is refused — the result carries `drift`.

### `change_feature(changes, app=None, migrate=True, verify=True, tests=True, feature=None, project_id=None)`
Apply semantic changes to existing features — add/alter/drop fields, add
relations, add or remove functions, rename or remove entities — with the
serializer, viewset, route and migration consequences handled together. Pass
`feature=` to attribute the changes to a recorded feature and keep its stored
spec current.

### `edit_feature(changes, app=None, migrate=True, verify=True, tests=True, feature=None, project_id=None)`
Alias of `change_feature()`, so the `edit_*` verb works alongside
`delete_feature` / `activate_feature` / `deactivate_feature`.

### `list_features(status=None, project_id=None)`
List the features a project is made of — name, app, status, entities,
endpoints, functions. Projects built before features were recorded still list:
theirs are reconstructed from disk, one per app, and marked `inferred`.

A `.zeeb/features.json` in a newer format than this library's (format 2 and up,
written by another tool) is never rewritten: the lifecycle tools
(`build_feature`, `change_feature`, `apply_plan` with a feature,
`deactivate_feature`, `activate_feature`, `delete_feature`) fail with
`manifest_version_unsupported` before touching any file, and `list_features`
lists only what it can infer from disk, with a `manifest_warning`.

```python
result = await list_features(project_id="<id>")
[f["name"] for f in result.data["features"]]
```

### `deactivate_feature(feature, verify=True, project_id=None)`
Take a feature off the API without touching its data. The viewsets,
serializers, routes, functions and generated tests are archived verbatim under
`.zeeb/archive/<feature>/`; **`models.py` and the tables are left alone**, so
no migration is generated and nothing is lost. Reversible with
`activate_feature`.

Features may share an app, so the app-mates must keep importing: imports
other modules hold of an archived class (`from .serializers import
PostSerializer` in `views.py`) are removed with it and recorded in the archive,
and the call refuses with `feature_in_use` — before changing anything — when
code that stays would still use something the feature owns
(`data["dependents"]`). A generated test file another *active* feature also
owns is left in place. With `verify=True`, a failed verification makes the
call `success=False` with `error_code="verification_failed"` (the feature is
archived; every data key is still present); an OpenAPI check that only found
no server running does not count.

### `activate_feature(feature, migrate=True, verify=True, project_id=None)`
Restore an archived feature — code, routes and tests exactly as they were,
including edits made after generation and every import statement
`deactivate_feature` took out, in its original place. Falls back to rebuilding
from the stored spec when an archived fragment is missing (`data["rebuilt"]`).
Verification failures are reported as for `deactivate_feature`.

### `delete_feature(feature, confirm=False, migrate=True, verify=True, project_id=None)`
Remove a feature **and its data**: the models go and a migration drops their
tables. Requires `confirm=True`; without it the call refuses and reports the
exact scope under `data["would_delete"]`.

It refuses, before changing anything, with `model_referenced` when a model the
feature does not own still has a relation to one it would drop
(`data["references"]`). Migration detection reads the files as they are now,
even in a process that imported the project's models earlier. Fail-safe: when
no migration file drops the tables after the run, the archive and the manifest
entry are kept (`delete_pending`) and the call fails with
`delete_migration_missing` — run `make_migrations()` and `run_migrations()`,
then `delete_feature(..., confirm=True)` again; `activate_feature` refuses a
`delete_pending` feature. A model that cannot be removed from `models.py` keeps
the archive the same way and fails with `delete_incomplete`
(`data["models_not_removed"]`), before any migration runs.

Generated test files are per feature: a feature named after its app writes
`tests/test_<app>_generated.py`, any other feature in that app
`tests/test_<app>_feature_<feature>_generated.py`, so no two features own one
file. Archive records store POSIX paths (records written with backslashes
still restore).

### `bootstrap_project(auth=True, registration=True, health_endpoint=True, user_model=None, migrate=True, project_id=None)`
Bootstrap the bound project into a production-ready baseline: auth wired,
registration on, health endpoints, migrations applied.

### `configure_auth(providers=None, registration=True, user_model=None, migrate=True, project_id=None)`
Configure authentication as one coherent setup — password and/or OAuth
providers, the user model, and the migration that backs them.

### `verify_project(checks=None, port=8000, project_id=None)`
Run the deterministic acceptance gate — **the call to make before reporting
"done"**. `checks` selects among the available groups (e.g.
`["security", "runtime"]`); with none given it runs the standard set.

```python
result = await verify_project(checks=["security", "runtime"])
result.data["verified"]              # the verdict
result.data["verification"]["checks"]  # per-check detail
```

### `diagnose_problem(symptom='', endpoint='', lines=200, project_id=None)`
Diagnose a misbehaving project in one read-only call instead of five —
correlates settings, wiring, migrations and recent logs against the reported
`symptom`.

### `regenerate_tests(feature, project_id=None)`
Rewrite a feature's generated test file from its stored spec. `build_feature`
writes the feature's test file (`tests/test_<app>_generated.py`, or
`tests/test_<app>_feature_<feature>_generated.py` for a feature not named after
its app) once and never overwrites it, so after
the feature's fields change the suite can fail on assertions that were true
when it was written; this is the refresh. Only the generated test file is
rewritten. An `inferred` feature has no stored spec and is refused.

---

## Project & App Management

### `create_project(name, project_id=None, framework='zeebpy', directory='.')`
Create a new Zeeb project.  Delegates to the CLI `startproject` command so
the structure is always in sync.  `framework` is recorded in the project's
`pyproject.toml` (`[tool.zeeb]`) and drives framework-aware doc serving.

```python
await create_project("myapp", directory="/projects")
```

### `create_app(name, wire=True, project_id=None)`
Ensure an app exists — **scaffolded, wired and served**. Besides scaffolding
`apps/<name>/`, it appends `"apps.<name>"` to `INSTALLED_APPS` and includes the
app's router in the project `urls.py`, so its models migrate and its endpoints
are routed with no manual step. Both edits are idempotent.

**Ensure-semantics, not create-or-fail.** For an app that already exists the
files are left untouched and only the wiring is re-applied — so this is also
the *repair* for an app whose models never migrate, or whose endpoints 404,
because it was never registered. `data["created"]` says which it was.

Returns `created`, `installed_apps_updated` and `urls_wired` in `data`. Pass
`wire=False` to scaffold files only.

```python
await create_app("blog")              # scaffolded + wired
await create_app("blog")              # again: no-op except wiring repair
await create_app("blog", wire=False)  # files only
```

Prefer this over calling `install_app` + `wire_app_urls` by hand; those remain
available for an app deliberately scaffolded with `wire=False`.

### `install_app(app, project_id=None)`
Register a pre-existing app in `INSTALLED_APPS` (idempotent). `create_app` does
this automatically; use it to wire an app created with `wire=False`.

### `wire_app_urls(app, prefix=None, project_id=None)`
Include a pre-existing app's router in the project `urls.py` (idempotent). Leave
`prefix` unset — registered ViewSets carry their own segment and `include` nests
prefixes.

### `delete_app(name, project_id=None)`
Delete an app directory, and the `tests/test_<name>.py` `startapp` wrote for it
(`data.removed`) — unless that file was edited, in which case it stays and is
reported in `data.kept`. The app is unregistered first: `"apps.<name>"` leaves
`INSTALLED_APPS` and its router import/include leave the project `urls.py`
(`data.unwired`), so the project still boots; a wiring file that cannot be
edited is reported in `data.warnings`.

### `rename_app(old_name, new_name, project_id=None)`
Rename an app directory.

### `get_project_info(project_id=None)`
Returns project root, app list, installed apps, and database URL.

### `describe_project(project_id=None)`
One computed snapshot of the whole project: apps (`installed` / `urls_included` /
`model_count`), models, endpoints (`served`), migrations, runtime, overall
`served`, and `warnings` for any wiring/migration gap. The fastest way to orient
and confirm everything is actually served.

### `get_started(project_id=None)`
Returns the canonical zero-to-served build recipe and, when a `project_id` is
given, the recommended next action. The one call to make first.

---

## Model Management

### `create_model(app, model_name, fields, meta=None, if_exists='error', project_id=None)`
Append a `Model` subclass to `apps/<app>/models.py`.

**Field spec dicts:**

| Key | Required | Notes |
|-----|----------|-------|
| `name` | ✅ | Python attribute name (validated as an identifier) |
| `type` | ✅ | See [Field Types](#field-types) |
| `max_length` | CharField | |
| `null` | | `True` / `False` |
| `default` | | Any literal value (str/num/bool/None/list/dict) |
| `choices` | | List of `[value, label]` pairs |
| `help_text`, `verbose_name`, `db_column`, `unique`, `index` | | Pass through as literals |
| any other key | | Must be a keyword the field class's constructor accepts (read off zeeb_orm) — anything else fails with `invalid_field_spec` instead of a `TypeError` at import |
| `to` | FK / O2O / M2M | Target model name — **required** on relation fields |
| `on_delete` | FK / O2O | One of CASCADE/PROTECT/RESTRICT/SET_NULL/SET_DEFAULT/DO_NOTHING; `SET_NULL` requires `null=True` |
| `through`, `through_fields`, `related_name`, `db_table` | M2M | Custom through table support |
| `raw` | | Escape hatch: dict of kwarg → **verbatim Python source** for validators, callables, etc. Raw entries win over same-named keys. |

All specs are validated up front — invalid types get "Did you mean" suggestions
and nothing is written on failure.

```python
await create_model("blog", "Post", [
    {"name": "title",   "type": "CharField",  "max_length": 200},
    {"name": "body",    "type": "TextField"},
    {"name": "slug",    "type": "SlugField",  "unique": True},
    {"name": "status",  "type": "CharField",  "max_length": 10,
     "choices": [["draft", "Draft"], ["pub", "Published"]], "default": "draft"},
    {"name": "score",   "type": "IntegerField", "default": 0,
     "raw": {"validators": "[validators.MinValueValidator(0)]"}},
    {"name": "author",  "type": "ForeignKey", "to": "User"},
], meta={
    "ordering": ["-created_at"],
    "unique_together": [["author", "slug"]],
    "indexes": [{"fields": ["created_at"], "name": "idx_post_created"}],
    "constraints": [{"check": "score >= 0", "name": "ck_score_positive"}],
})
```

Valid `meta` keys: `table_name`/`db_table`, `abstract`, `managed`, `ordering`,
`unique_together`, `index_together`, `indexes`, `constraints`,
`default_permissions`, `app_label`.

### `update_model(app, model_name, rename_to=None, meta_changes=None, project_id=None)`
Rename a model and/or update its `class Meta` options.

### `delete_model(app, model_name, project_id=None)`
Remove a model class from `models.py`.

### `list_models(project_id=None)`
Return all models across all apps. Each entry carries `app`, `model`, `fields`
(names) and `field_types` (name → declared type), so a caller can reason about
a model without reading `models.py`.

### `add_field(app, model_name, field, project_id=None)`
Add a single field to an existing model.

### `remove_field(app, model_name, field_name, project_id=None)`
Remove a field from an existing model.

### `delete_field(app, model_name, field_name, project_id=None)`
Drop a single field from a model — alias of `remove_field`.

### `alter_field(app, model_name, field, project_id=None)`
Redefine an existing field **in place** — type, length, nullability, default.
Pass the complete new definition; it replaces the old line rather than merging.
An unknown field name fails with close-match `suggestions`.

```python
await alter_field("blog", "Article", "title = fields.CharField(max_length=500)")
```

### `rename_field(app, model_name, old_name, new_name, project_id=None)`
Rename a field and every generated list that names it, together or not at all:
the definition in `models.py` (plus `self.<old>` and `Meta` entries such as
`ordering`), and the entries `"<old>"`, `"<old>_id"`, `"<old>__x"` (behind an
ordering/search marker) in `<Model>Serializer`, `<Model>ViewSet` and
`<Model>Filter`. Code the rename cannot follow — `instance.<old>` in an action,
`filter(<old>_id=...)` — refuses it with `field_in_use`, naming each
`{"file", "line"}`. Then `make_migrations(accept_renames=True)` writes a
`RenameField`, which keeps the column's data.

```python
await rename_field("blog", "Article", "body", "content")
await make_migrations(accept_renames=True)
```

### `add_relationship(app, model_name, rel, project_id=None)`
Convenience wrapper around `add_field` for relation fields.

```python
await add_relationship("blog", "Post", {
    "name": "category",
    "type": "ForeignKey",
    "to": "Category",
    "on_delete": "SET_NULL",
    "null": True,
})
```

---

## Serializer Management

### `create_serializer(app, model_name, fields=None, read_only_fields=None, extra_fields=None, validate_fields=None, if_exists='error', project_id=None)`
Append a `ModelSerializer` to `apps/<app>/serializers.py`. `extra_fields`
declares serializer fields (`SerializerMethodField` entries get a `get_<name>`
stub, `{"type": "nested", "serializer": "UserSerializer"}` renders a nested
serializer, other types take kwargs like `write_only`/`source`/`max_length`);
`validate_fields` emits `validate_<field>(self, value)` stubs.

```python
await create_serializer("blog", "Post",
    fields=["id", "title", "body", "created_at"],
    read_only_fields=["id", "created_at"],
    extra_fields=[
        {"name": "summary", "type": "SerializerMethodField"},
        {"name": "author", "type": "nested", "serializer": "UserSerializer",
         "read_only": True},
    ],
    validate_fields=["title"])
```

### `update_serializer(app, model_name, fields=None, read_only_fields=None, project_id=None)`
Update the `fields` / `read_only_fields` of an existing serializer.

### `sync_serializer_field(app, model_name, field_name, present=True, project_id=None)`
Add or drop **one** field name in an existing serializer's `Meta.fields`.
The surgical counterpart to `update_serializer`, which rewrites the whole list —
use this when a model field was added or dropped and the serializer must follow.

### `delete_serializer(app, model_name, project_id=None)`
Remove `<ModelName>Serializer` and the model import only it used.

---

## ViewSet & Route Management

### `create_viewset(app, model_name, serializer_class=None, permission='IsAuthenticatedOrReadOnly', read_only=False, lookup_field=None, pagination=None, throttles=None, search_fields=None, ordering_fields=None, filterset=None, authentication=None, operations=None, owner_field=None, owner_scoped_reads=False, if_exists='error', register=False, url_prefix=None, project_id=None, query_fields=None)`
Append a `ModelViewSet` (or `ReadOnlyModelViewSet` with `read_only=True`) to
`apps/<app>/views.py`, with the full viewset option surface:

```python
await create_viewset("shop", "Product",
    permission="IsAuthenticated",
    lookup_field="slug",
    pagination="page",                 # "page" | "limit_offset" | "cursor"
    throttles=["UserRateThrottle"],    # Anon/User/ScopedRateThrottle
    search_fields=["name"],            # ?search=…
    ordering_fields=["price"],         # ?ordering=…
    filterset="ProductFilter",         # from apps/shop/filters.py
    query_fields=["name", "price", "category__name"])  # what POST /query may filter/order by
```

Permissions are validated against `zeeb_api.permissions` (`AllowAny`,
`IsAuthenticated`, `IsAdminUser`, `IsAuthenticatedOrReadOnly`, `IsOwner`,
`IsOwnerOrReadOnly`, `ModelPermissions`); imports for pagination,
throttling, and filters are added automatically. `query_fields` sets the
viewset's `POST /query` allow-list (see [ViewSets](../api/viewsets.md#which-fields-a-client-may-use)):
omitted, the fields the serializer returns decide; a path through a relation
is reachable only when listed in full; an empty list allows none.

### `update_viewset(app, model_name, permission=None, lookup_field=None, pagination=None, throttles=None, search_fields=None, ordering_fields=None, authentication=None, project_id=None, query_fields=None)`
Set or update class attributes on an existing ViewSet (same option names as
`create_viewset`); `filter_backends` is kept in sync when
`search_fields`/`ordering_fields` are given, and `query_fields` (an empty list
included) replaces the `/query` allow-list.

### `add_viewset_action(app, model_name, action_name, detail=True, methods=None, body=None, url_path=None, request_serializer=None, response_serializer=None, request_schema=None, response_schema=None, permission=None, imports=None, if_exists='error', project_id=None)`
Add a custom `@action` method to an existing ViewSet. Pass the method body via
`body=` (dedented/indented automatically) so you don't have to edit `views.py`
by hand.

Wire the request/response contract so the endpoint validates and shapes its
payload: `request_serializer=`/`request_schema=` validate the request body (read
it inside the action with `self.get_action_request_body()`),
`response_serializer=`/`response_schema=` set the OpenAPI response model, and
`permission=` restricts this action only. Override the URL segment with
`url_path=`. Referenced serializer/schema classes are imported from the app's
`serializers.py`. Omit `body=` for a serializer-aware scaffold (or a `pass  #
TODO` placeholder when nothing is wired).

```python
await add_viewset_action("blog", "Post", "publish",
    detail=True, methods=["post"],
    response_serializer="PostSerializer", permission="IsAdminUser",
    body="""
        post = await self.get_object()
        post.published = True
        await post.save()
        return PostSerializer(post).data
    """)
```

### `register_route(app, model_name, url_prefix=None, if_exists='error', project_id=None)`
Add a `router.register(...)` line to `apps/<app>/urls.py`. `create_viewset`
does **not** do this unless you pass `register=True`.

### `unregister_route(app, model_name, project_id=None)`
Remove a ViewSet's `router.register(...)` line and its import.

### `delete_viewset(app, model_name, project_id=None)`
Remove `<ModelName>ViewSet` and the imports only it used. Call
`unregister_route` first, or the router will reference a missing class.

### `generate_crud(app, model_name, fields, serializer_fields=None, read_only_fields=None, permission='IsAuthenticatedOrReadOnly', meta=None, extra_fields=None, validate_fields=None, read_only=False, lookup_field=None, pagination=None, throttles=None, search_fields=None, ordering_fields=None, filterset=None, authentication=None, url_prefix=None, migrate=False, project_id=None)`
**One-shot scaffold** — creates model + serializer + viewset + registers route.
Forwards `meta` to `create_model`, `extra_fields`/`validate_fields` to
`create_serializer`, and all viewset options to `create_viewset`.

```python
await generate_crud("blog", "Post", fields=[
    {"name": "title", "type": "CharField", "max_length": 200},
    {"name": "body",  "type": "TextField"},
])
```

### `list_endpoints(project_id=None)`
Return all `router.register(...)` calls found across all apps.

---

## Migrations

### `make_migrations(name=None, project_id=None, accept_renames=False)`
Detect model changes and write a migration file. A removed and an added field
with the same definition on one model are reported in `data["possible_renames"]`
(and in the message): written as RemoveField + AddField they **drop the old
column's data**. If a pair is a rename, delete the migration just written and run
again with `accept_renames=True`, which writes `RenameField` instead.

### `run_migrations(target=None, fake=False, fake_initial=False, project_id=None)`
Apply all pending migrations — or move the schema to a named migration.
`target="0003_x"` (or a unique prefix, `"0003"`) walks forward or backward to it
(`"zero"` unapplies everything); `fake=True` records migrations as applied
without running them. An unknown target fails with `file_not_found` and applies
nothing.

### `get_migration_status(project_id=None)`
Return list of migrations with `applied: bool` for each.

### `rollback_migration(steps=1, project_id=None)`
Roll back the last N migration(s). A squashed migration counts as the migrations
it replaces while their files are on disk (one step back unapplies only the last
of them), and as one migration once they have been deleted.

### `show_migration(name, project_id=None)`
Read one migration — its source, parsed operations, dependencies, `replaces`
and whether the database has it. Accepts a name, a number (`"0003"`) or a
file name. The step before repairing a migration.

### `squash_migrations(start, end, name=None, project_id=None)`
Squash a range of migrations into one file whose `replaces` lists the
originals; the executor never applies them twice. Delete the originals with
`delete_file` once the squashed migration is deployed everywhere.

---

## Hosted Runtime

A host that runs the project for you (a hosted preview) can publish its
URLs into the project's `.env`; these tools read them. Without one, run
`zeeb-manage runserver` yourself — the API serves `/openapi.json` and `/docs`.

### `get_project_reference(project_id=None)`
Return `{project_id, preview_url, runtime_api_base_url, openapi_url}` from the
`ZEEB_*` variables a host published. Fails with `runtime_not_configured` when
none are set.

### `get_openapi_url(project_id=None)`
Return `{openapi_url}` — the live OpenAPI document URL to build a client against.

---

## Field Types

Friendly aliases accepted by the `type` key in field specs:

| Alias(es) | zeeb_orm Field |
|-----------|---------------|
| `str`, `char`, `string`, `varchar` | `CharField` |
| `text` | `TextField` |
| `email` | `EmailField` |
| `url` | `URLField` |
| `slug` | `SlugField` |
| `int`, `integer` | `IntegerField` |
| `smallint` | `SmallIntegerField` |
| `bigint` | `BigIntegerField` |
| `posint` | `PositiveIntegerField` |
| `possmallint` | `PositiveSmallIntegerField` |
| `posbigint` | `PositiveBigIntegerField` |
| `float` | `FloatField` |
| `decimal` | `DecimalField` |
| `bool`, `boolean` | `BooleanField` |
| `date` | `DateField` |
| `datetime`, `timestamp` | `DateTimeField` |
| `time` | `TimeField` |
| `duration` | `DurationField` |
| `json` | `JSONField` |
| `uuid` | `UUIDField` |
| `binary`, `bytes` | `BinaryField` |
| `ip`, `ipaddress` | `GenericIPAddressField` |
| `auto` | `AutoField` |
| `bigauto` | `BigAutoField` |
| `uuidauto` | `UUIDAutoField` |
| `fk`, `foreignkey` | `ForeignKey` |
| `o2o`, `onetoone` | `OneToOneField` |
| `m2m`, `manytomany` | `ManyToManyField` |

The exact zeeb_orm class name is always accepted too (e.g. `"CharField"`).

---

## Logs

### `read_logs(lines=200, level=None, log_file=None, project_id=None, min_level=None)`
Return the last *lines* lines from the project log file.  Auto-detects log files in a `logs/` subdirectory or `*.log` files in the project root.

- `level`: Optional filter — only lines containing exactly this level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL`).
- `min_level`: Optional filter — the records at this severity **or above**, each with its continuation lines (tracebacks). Mutually exclusive with `level`.
- `log_file`: Explicit path to a log file inside the project (relative, or absolute within it).

```python
result = await read_logs(lines=50, level="ERROR")
# result.data == {"path": "logs/app.log", "lines": [...], "total_lines": 1200}
```

### `search_logs(pattern, log_file=None, project_id=None)`
Search all log files for lines matching a regular expression.

```python
result = await search_logs(r"TimeoutError")
# result.data == {"matches": [{"file": "logs/app.log", "line_no": 42, "content": "..."}], "count": 3}
```

### `clear_logs(log_file=None, project_id=None)`
Truncate log file(s) to zero bytes.

---

## Configuration & Environment

### `get_settings(project_id=None)`
Return the parsed project settings as a dictionary.

```python
result = await get_settings()
# result.data == {"settings": {"DATABASE": {"url": "..."}, "DEBUG": True, ...}}
```

### `get_env(project_id=None)`
Read the project `.env` file and return it as a key-value dict — parsed exactly
as the project reads it (`zeeb_api.conf.env.parse_env`: quotes removed,
`export` prefixes and inline comments understood).

```python
result = await get_env()
# result.data == {"path": ".env", "env": {"SECRET_KEY": "...", "DEBUG": "1"}}
```

### `set_env(key, value, project_id=None)`
Set (or create) an environment variable in `.env`.  Creates the file (mode
`0600`) if it does not exist. Only the key's own line changes — comments, blank
lines and other variables are preserved. A value with a line break or NUL is
refused (`invalid_input`): it would inject further assignments. A value that
would not read back unchanged bare (surrounding spaces, ` #`) is quoted.

```python
await set_env("SECRET_KEY", "my-secret")
```

### `delete_env(key, project_id=None)`
Remove a key from `.env`, leaving comments and every other line as they were.

---

## File System

> **Safety**: file paths (relative or absolute) must resolve to a location
> **inside the project root**.  Paths that escape it (e.g. `../secret.txt` or
> an absolute path outside the project) return
> `AgentResult(success=False, message="...outside the project root")` without
> touching the file. The same check (`error_code="outside_project_root"`)
> applies to every path parameter of every tool — `log_file`, `output_path`,
> `generate_tests(filename=)`, `set_class_method(file=)` — and app names must be
> identifiers, so no app-scoped tool can reach outside `apps/<app>/`. The
> built-in `project_id` resolver accepts only a single path segment
> (`invalid_input` otherwise).

### `read_file(path, project_id=None)`
Read any project file and return its content.

```python
result = await read_file("myapp/apps/post/models.py")
# result.data == {"path": "...", "content": "...", "size": 512}
```

### `write_file(path, content, project_id=None)`
Write (or overwrite) a file.  Creates parent directories as needed.

```python
await write_file("myapp/apps/post/utils.py", "# utilities\n")
```

### `list_files(directory=".", pattern="*", project_id=None)`
List files and directories with an optional glob pattern.

```python
result = await list_files("myapp/apps", pattern="*.py")
# result.data == {"entries": [{"name": "models.py", "path": "...", "type": "file", "size": 512}, ...]}
```

### `search_code(pattern, glob="**/*.py", project_id=None)`
Search for a regex pattern across project source files.

```python
result = await search_code(r"class Post", glob="**/*.py")
# result.data == {"files": [{"file": "...", "matches": [{"line_no": 5, "content": "class Post(Model):"}]}], "total_matches": 1}
```

### `edit_file(path, find, replace, count=1, project_id=None)`
Replace an exact text span in one file — the surgical alternative to
`write_file`. `find` must occur exactly `count` times; any other number is
refused rather than guessed at. For code inside a generated class prefer
`edit_function` / `set_class_method` / `set_class_attribute`, which locate the
span by parsing.

### `delete_file(path, project_id=None)`
Delete one file — a stray test, a bad migration, an orphaned module. Refuses
the project skeleton (`manage.py`, every `__init__.py`, the settings package,
`.zeeb/`, `.git/`). Generated artifacts have their own removal tools that also
unwire them.

---

## Database Introspection

### `list_tables(project_id=None)`
Return the names of all tables in the project database.

```python
result = await list_tables()
# result.data == {"tables": ["auth_user", "post_post", "migrations"]}
```

### `describe_table(table_name, project_id=None)`
Return column names, types, nullability, and defaults for a table.

```python
result = await describe_table("post_post")
# result.data == {"table": "post_post", "columns": [{"name": "id", "type": "INTEGER", ...}, ...]}
```

### `run_query(sql, project_id=None, max_rows=1000, timeout=30.0)`
Execute a read-only SQL query (`SELECT`, `WITH`, `EXPLAIN`) and return rows as a
list of dicts — at most `max_rows` of them (`truncated` says whether there were
more). The statement is cancelled after `timeout` seconds (`None`: no limit)
with `error_code="query_timeout"`: PostgreSQL `statement_timeout`, MySQL
`max_execution_time` / MariaDB `max_statement_time`, an interrupting progress
handler on SQLite.

```python
result = await run_query("SELECT id, title FROM post_post LIMIT 5")
# result.data == {"rows": [{"id": 1, "title": "Hello World"}], "count": 1,
#                 "truncated": False, "max_rows": 1000}
```

> **Safety**: `run_query` is gated to read-only queries:
>
> - The check runs on the statement's *code*: comments (`--`, `/* */`, MySQL
>   `#`) are removed and string literals blanked, under every quoting
>   convention of the supported databases (backslash escapes everywhere or
>   only in PostgreSQL `E''` strings, `$$` dollar quoting, SQLite `[…]`
>   identifiers, nested PostgreSQL comments, MySQL's rule that `--` starts a
>   comment only before whitespace so `1--1` is code) — a literal that ends
>   earlier in one dialect cannot hide a second statement. An unterminated
>   literal, a MySQL `/*! */` or MariaDB `/*M! */` (executed) comment and a
>   bare carriage return inside a `--` comment are rejected outright.
>   Keywords inside string literals no longer false-positive.
> - Exactly **one** statement is allowed (a single trailing `;` is tolerated;
>   `SELECT 1; DROP TABLE x` is rejected).
> - The first keyword must be `SELECT`, `WITH`, or `EXPLAIN`.
> - The mutating keywords `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`,
>   `CREATE`, `TRUNCATE`, `REPLACE`, `GRANT`, `REVOKE`, `ATTACH`, `DETACH`,
>   `PRAGMA`, `VACUUM`, `COPY`, `MERGE`, `UPSERT` and `INTO` are rejected
>   **anywhere** in the statement (so `WITH ... DELETE`, `EXPLAIN ANALYZE
>   DELETE`, `SELECT ... INTO OUTFILE/DUMPFILE` and `SELECT ... INTO
>   new_table` fail too). Calls with side effects outside the query are
>   rejected as well: `pg_sleep`, `pg_read_file`/`pg_ls_dir`, `lo_import`/
>   `lo_export`, `dblink*`, `set_config`, `nextval`/`setval`,
>   `query_to_xml`, advisory locks, backend/server control, MySQL `sleep`/
>   `benchmark`/`load_file`, SQLite `load_extension`/`readfile`/`writefile`.  The check uses word
>   boundaries, so column names like `created_at` / `updated_at` are fine —
>   but a bare `REPLACE(...)` string function call will be rejected; rename or
>   avoid it in ad-hoc queries.
> - Defense in depth: the *database* enforces read-only — SQLite
>   `PRAGMA query_only = ON` plus an explicit `BEGIN` (pysqlite opens no
>   transaction of its own before a `WITH`/`SELECT`), PostgreSQL
>   `SET TRANSACTION READ ONLY`, MySQL/MariaDB `START TRANSACTION READ ONLY` —
>   and the transaction is **always rolled back**, so even a statement that
>   slipped through the gate writes nothing. A write the database refuses
>   fails with `invalid_sql`.

---

## Testing

### `run_tests(path=None, verbose=False, project_id=None, timeout=600.0)`
Run the project test suite via pytest and return pass/fail counts and output.

- `path`: A test file, directory or node id inside the project.  Runs all
  tests if `None`. A value starting with `-` (a pytest option such as
  `--basetemp=…`) is refused with `invalid_input`, one outside the project with
  `outside_project_root`; the path is passed after `--`.
- `verbose`: Pass `-v` for detailed test names.
- `timeout`: Seconds before the run — its whole process group — is killed
  (`timed_out=True`, `returncode=None`, `success=False`). `None` waits.

`success` means the run completed and reported a result: pytest exit codes 0
(all passed), 1 (some failed) and 5 (nothing collected) are all
`success=True`. Read `all_passed` (`returncode == 0`) or the `failed`/`errors`
counts for the verdict on the tests.

```python
result = await run_tests()
# result.success == True
# result.message == "114 passed, 0 failed"
# result.data == {"passed": 114, "failed": 0, "errors": 0, "skipped": 0,
#                 "output": "...", "returncode": 0,
#                 "failed_tests": [],      # node ids of failures, for direct re-run
#                 "no_tests": False,       # True when the run collected nothing
#                 "all_passed": True, "timed_out": False}
```

### `generate_tests(app, entities, filename=None, overwrite=False, project_id=None)`
Write generated smoke tests for a feature app. Idempotent, and never
overwrites an existing file unless `overwrite=True` — and then only the
generated test file, never `conftest.py`/`pytest.ini`. Pass `filename` to
write alongside an existing suite. `build_feature` calls this when
`tests=True`; `regenerate_tests` calls it with `overwrite=True`. With
`overwrite=True` a regeneration that produces the same text is not written and
is listed under `skipped`, not `overwritten`.

### `check_code(paths=None, imports=True, project_id=None)`
Read-only. Compile every project file and import every project module in a
subprocess; report each failure with `kind` (`syntax` | `import`), `file`,
`line`, `col`, `message` and, for a `ModuleNotFoundError`, `missing_module`.
`verify_project` runs it as the `code` check; `diagnose_problem` turns its
findings into a `syntax_error` / `import_error` root cause.

---

## Shell / Management Commands

### `run_management_command(command, args=None, project_id=None, timeout=300.0)`
Run any `manage.py` command and capture its output. stdin is closed, so a
prompting command fails instead of hanging, and the command's whole process
group is killed after `timeout` seconds (`timed_out=True`; `None` waits).

```python
result = await run_management_command("showmigrations")
result = await run_management_command("createsuperuser", args=["--no-input", "--username=admin"])
# result.data == {"command": "...", "args": [...], "returncode": 0, "output": "...",
#                 "timed_out": False}
```

---

## Signals Scaffolding

Manage `@receiver` decorated functions in `{app}/signals.py` files.

### `create_signal_receiver(app, signal_name, model_name, function_name, project_id=None, if_exists="error")`
Create an async receiver stub. Creates `signals.py` if it doesn't exist.
`if_exists="skip"` makes a retry a no-op that succeeds with `skipped=True`; the default `"error"` fails with `already_exists`, as before.

- `signal_name`: One of `pre_save`, `post_save`, `pre_delete`, `post_delete`.

```python
result = await create_signal_receiver("blog", "post_save", "Article", "on_article_saved")
# result.data == {"path": "blog/signals.py", "signal": "post_save", "action": "created", ...}
```

### `list_signal_receivers(app, project_id=None)`
List all `@receiver(...)` decorated functions in `{app}/signals.py`.

```python
result = await list_signal_receivers("blog")
# result.data == {"receivers": [{"func_name": "on_article_saved", "signal": "post_save", "sender": "Article"}], "count": 1}
```

### `read_signal_receiver(app, function_name, project_id=None)`
Return the full source (decorator + body) of a specific receiver.

```python
result = await read_signal_receiver("blog", "on_article_saved")
# result.data == {"source": "@receiver(post_save, sender=Article)\nasync def on_article_saved(...): ...", ...}
```

### `edit_signal_receiver(app, function_name, new_body, project_id=None)`
Replace the body of an existing receiver function (decorator is preserved).

```python
result = await edit_signal_receiver("blog", "on_article_saved", "    await notify(instance)")
```

### `update_signal_receiver(app, function_name, new_body, project_id=None)`
Replace a receiver's body — alias of `edit_signal_receiver`.

### `delete_signal_receiver(app, function_name, project_id=None)`
Remove a receiver function and its `@receiver(...)` decorator from `signals.py`.

```python
result = await delete_signal_receiver("blog", "on_article_saved")
```

### `list_model_signals(app, model_name, project_id=None)`
Filter receivers by `sender=<model_name>` — shows all signals for one model.

```python
result = await list_model_signals("blog", "Article")
# result.data == {"model": "Article", "receivers": [{"func_name": "...", "signal": "post_save"}], "count": 1}
```

---

## Project Introspection

### `list_apps(project_id=None)`
Return all app directory names found under `apps/`.

```python
result = await list_apps()
# result.data == {"apps": ["blog", "users"], "count": 2}
```

### `get_project_structure(project_id=None, max_depth=3)`
Return a nested directory tree for the project. Skips `__pycache__`, `.git`, `.venv`, etc.
(Like every project tool, it takes a trailing `project_id`.)

```python
result = await get_project_structure(max_depth=2)
# result.data == {"root": "/path/to/project", "file_count": 42, "tree": {...}}
# tree == {"name": "myproject", "type": "dir", "children": [...]}
```

---

## Standalone Routes

### `create_route(app, path, method, function_name, response_model=None, body=None, imports=None, if_exists='error', project_id=None, permission=None)`
Append a standalone `@router.<method>(path)` async handler to `{app}/views.py`
**and** auto-wire it into `{app}/urls.py` so it is actually served. Unlike
`create_viewset`, this creates a plain function — not a class-based ViewSet. The
handler lives on a FastAPI `router = APIRouter()` (note: `zeeb_api` exposes no
`Router`) and always receives a typed `request: Request`.

- `method`: One of `get`, `post`, `put`, `patch`, `delete`.
- `response_model`: Optional Pydantic model name added as `response_model=...`.
- `body`: Handler implementation as Python source (dedented/indented for you).
  Put the real logic here — no `write_file` needed. Omit for a placeholder.
- `imports`: Import lines the body needs (added to `views.py` if absent).
- `permission`: The class or classes a caller must pass (`"IsAuthenticated"`,
  `"IsAdminUser"`, a class of the app's `permissions.py`). **Without it anyone can
  call the route.** `IsOwner`, `IsOwnerOrReadOnly` and `ModelPermissions` decide by a
  viewset's object or model and are refused. With `if_exists="skip"`, a handler that
  is there and guarded otherwise gets this guard; its other dependencies stay.

```python
result = await create_route(
    "blog", "/posts/featured", "get", "get_featured_posts",
    imports=["from .models import Post"],
    body="""
        posts = await Post.objects.filter(featured=True).all()
        return [{"id": str(p.id), "title": p.title} for p in posts]
    """,
)
# result.data == {"app": "blog", "path": "/posts/featured", "method": "get",
#                 "function_name": "get_featured_posts", "response_model": None,
#                 "permission": [], "guard_changed": False, "wired": True}
```

## Custom Logic

A FeatureSpec's `functions` block declares business logic inline — see
[the backend-generation guide](../../zeeb_agents/agent_docs/zeebpy/backend-generation.md)
for the full shape — and compiles each entry to the tool above it in this page.
Removal speaks the same vocabulary:

### `delete_function(app, name, kind='action', entity=None, project_id=None)`
Remove one generated function: an `action`, `endpoint`, `hook`, `task`, or
`rule`. Each kind is removed from wherever that kind lives, and nothing else in
the file is touched — an `action` is cut from its own ViewSet's body, so a
same-named action on another entity survives. A function that is already gone
reports `removed: False`, `skipped: True` and a `reason` (`file_not_found` /
`function_not_found`) with `success: True`.

```python
await delete_function("blog", "publish", kind="action", entity="Post")
```

### `edit_function(app, name, body, kind='action', entity=None, imports=None, project_id=None)`
Replace the body of one generated function — the mirror of `delete_function`.
The decorator and signature stay exactly as they are, so an endpoint keeps its
route, methods and permissions while its logic is fixed in place. `body` may
be indented however you like — nested blocks are re-indented, never flattened.
For `kind="rule"` the permission class's `has_permission` body is replaced.

```python
await edit_function("blog", "publish", entity="Post", body='''
    post = await self.get_object()
    if post.published:
        raise ResourceConflictException("already published")
    post.published = True
    await post.save()
    return PostSerializer(post).data
''', imports=["from zeeb_api.exceptions import ResourceConflictException"])
```

---

## Class-Level Surgery

One method or one attribute of a generated class, without touching the rest
of the file — the layer between the per-object tools (whole artifacts) and the
field tools (one field).

### `set_class_method(app, class_name, method_name, source=None, file=None, remove=False, imports=None, project_id=None)`
Add, replace or remove one method on a model, serializer, viewset or
permission class: a `get_queryset` / `perform_create` override, a
`validate_<field>`, a `__str__` or `save`. `source` is the whole method
(decorators, `def`, body) and must define exactly `method_name`. The class is
found across `models.py`, `serializers.py`, `views.py`, `permissions.py`,
`filters.py` unless `file` names one.

```python
await set_class_method("blog", "PostViewSet", "get_queryset", source='''
    def get_queryset(self):
        return Post.objects.filter(author=self.request.user)
''')
```

### `set_class_attribute(app, class_name, attribute, value=None, file=None, meta=False, remove=False, imports=None, project_id=None)`
Set or unset one class attribute — or, with `meta=True`, one `Meta` key,
creating the `Meta` class when the model has none. `value` is Python source
written verbatim: `queryset`, `filterset_class`, `filter_backends`,
`ordering`, `Meta.table_name`, a serializer's `Meta.extra_kwargs`. Fields have
their own migration-aware tools (`alter_field`, `remove_field`).

```python
await set_class_attribute("blog", "PostViewSet", "filterset_class", "PostFilter",
                          imports=["from .filters import PostFilter"])
await set_class_attribute("blog", "Post", "ordering", '["-created_at"]', meta=True)
```

---

## Model Field Replacement

### `replace_model_fields(app, model_name, fields, project_id=None)`
Destructively replace **all** field lines in a model with a new set.
`class Meta:` is preserved. Use `add_field`/`remove_field` for incremental changes.

```python
result = await replace_model_fields("blog", "Post", [
    {"name": "title", "type": "CharField", "max_length": 200},
    {"name": "body",  "type": "TextField"},
    {"name": "published", "type": "BooleanField", "default": False},
])
# result.data == {"model": "Post", "fields": ["title", "body", "published"]}
```

---

## Settings Management

### `manage_settings(key, value=None, *, read_only=False, project_id=None)`
Read or update a top-level scalar setting in `settings.py`.

**Read a setting:**
```python
result = await manage_settings("DEBUG")
# result.data == {"key": "DEBUG", "value": True}
```

**Update a setting:**
```python
result = await manage_settings("DEBUG", False)
result = await manage_settings("SECRET_KEY", "new-secret-value")
# result.data == {"key": "DEBUG", "value": False}
```

Supports scalar types only (`str`, `int`, `float`, `bool`, `None`).
For complex types (dict, list), use `read_file`/`write_file` to edit `settings.py` directly.

---

## Seed Data

### `generate_seed_script(app, models=None, count=5, output_path=None, project_id=None)`
Generate a Python seed script that populates the database with sample records.
Reads model definitions from `{app}/models.py` and writes `seeds/{app}_seed.py`.

- `models`: List of model names to include. Defaults to all models in the app.
- `count`: Number of records to create per model (default: 5).
- `output_path`: Override the output file path (relative to project root).

Placeholders are typed per field (ints stay ints, booleans stay booleans,
JSON fields get dict literals, `DurationField` gets `timedelta`); fields with
`choices` use the first choice value. Auto-generated fields (PKs, `auto_now`
timestamps, M2M) and nullable relations are omitted; non-null relations are
emitted as `None` with a `# TODO` comment to fill in.

```python
result = await generate_seed_script("blog", count=10)
# result.data == {"path": "seeds/blog_seed.py", "models_seeded": ["Post", "Comment"], "count": 10}

# Run the generated script
# python seeds/blog_seed.py
```

---

## User Management

Functions for runtime user CRUD against the project's live database.
Passwords are always hashed via zeeb_api's bcrypt hasher.

### `create_user(email, password, is_staff=False, is_superuser=False, project_id=None)`
Create a new user.  The user table is auto-detected (first table with `email` + `password` columns).

```python
result = await create_user("alice@example.com", "s3cr3t")
result = await create_user("admin@example.com", "admin123", is_staff=True, is_superuser=True)
```

### `list_users(limit=50, offset=0, project_id=None)`
List users (passwords omitted from results).

```python
result = await list_users(limit=20)
# result.data == {"users": [...], "total": 42, "limit": 20, "offset": 0}
```

### `get_user(email_or_id, project_id=None)`
Fetch a single user by email or primary key. `email_or_id` is an email when it
contains `@`; an `int`, a UUID string (dashed or 32-hex) or a digit string is
the primary key. The same rule applies to `update_user`, `delete_user` and
`set_user_password`. Every `password` column is removed from returned rows.

```python
result = await get_user("alice@example.com")
result = await get_user(1)
result = await get_user("3f2b8c1e-0d4a-4c55-9a1e-2c7b1d9e8f00")
```

### `update_user(email_or_id, changes, project_id=None)`
Update user fields.  Pass `password` through `set_user_password` instead.
Returns the updated row keyed by its own column names; a user that does not
exist fails with `user_not_found`.

```python
result = await update_user("alice@example.com", {"is_staff": True, "is_active": False})
```

### `delete_user(email_or_id, project_id=None)`
Delete a user by email or primary key (see `get_user`).

```python
result = await delete_user("alice@example.com")
```

### `set_user_password(email_or_id, new_password, project_id=None)`
Set a new hashed password for an existing user.

```python
result = await set_user_password("alice@example.com", "n3wP@ssword!")
```

---

## CORS Configuration

### `configure_cors(origins, methods=None, allow_credentials=True, allow_headers=None, expose_headers=None, project_id=None)`
Write CORS settings to `settings.py`.  `zeeb_api.middleware.CORSMiddleware`
reads these keys automatically.

```python
result = await configure_cors(
    origins=["https://myapp.com", "http://localhost:3000"],
    methods=["GET", "POST", "PUT", "DELETE"],
)
# Writes: CORS_ALLOW_ORIGINS, CORS_ALLOW_METHODS, CORS_ALLOW_CREDENTIALS, CORS_ALLOW_HEADERS
```

Add middleware in `settings.py`:
```python
MIDDLEWARE = [
    "zeeb_api.middleware.CORSMiddleware",
]
```

### `get_cors_config(project_id=None)`
Read the current CORS settings from the project.

```python
result = await get_cors_config()
# result.data == {"cors": {"CORS_ALLOW_ORIGINS": [...], ...}}
```

---

## Background Tasks

### `create_task(app, function_name, schedule=None, project_id=None, if_exists="error")`
Scaffold an async task function in `apps/{app}/tasks.py`.
Creates the file with a header if it does not exist.
`if_exists="skip"` makes a retry a no-op that succeeds with `skipped=True`; the default `"error"` fails with `already_exists`, as before.

- `schedule`: Cron expression (e.g. `"0 9 1 * *"`) used as a comment in the stub.

```python
result = await create_task("billing", "send_monthly_invoices", schedule="0 9 1 * *")
result = await create_task("notifications", "cleanup_old_notifications")
```

### `list_tasks(app, project_id=None)`
List all async task functions in `apps/{app}/tasks.py`.

```python
result = await list_tasks("billing")
# result.data == {"tasks": ["send_monthly_invoices", "retry_failed_payments"], "count": 2}
```

### `delete_task(app, function_name, project_id=None)`
Remove a task function from `apps/{app}/tasks.py`.

```python
result = await delete_task("billing", "send_monthly_invoices")
```

---

## Health Endpoints

### `create_health_endpoint(project_id=None)`
Scaffold `/health` (liveness) and `/ready` (readiness + DB ping) route handlers
in `health.py` at the project root.

```python
result = await create_health_endpoint()
# Creates health.py with GET /health and GET /ready

# Register in your main app:
# from health import router as health_router
# app.include_router(health_router)
```

### `check_system_health(project_id=None)`
Run runtime health checks: settings load, DB connectivity, table inventory.

```python
result = await check_system_health()
# result.success == True  (overall healthy)
# result.data == {
#   "checks": {"settings": "ok", "db": "ok", "tables": [...], "overall": "healthy"}
# }
```

---

## API Schema & Route Introspection

### `get_model_json_schema(app, model_name, project_id=None)`
Return a JSON Schema object for a zeeb_orm model — useful for client SDK
generation or frontend form validation.

```python
result = await get_model_json_schema("blog", "Post")
# result.data["schema"] == {
#   "$schema": "...", "title": "Post", "type": "object",
#   "properties": {"id": ..., "title": ..., "body": ...},
#   "required": ["title"]
# }
```

### `list_all_routes(project_id=None)`
Scan all apps for both ViewSet registrations and standalone route decorators.

```python
result = await list_all_routes()
# result.data["routes"] == [
#   {"app": "blog", "type": "viewset", "prefix": "posts", "viewset": "PostViewSet"},
#   {"app": "blog", "type": "route",   "method": "GET",   "path": "/posts/featured"},
# ]
```

### `export_openapi(output_path=None, port=8000, project_id=None)`
Fetch the live OpenAPI spec from the running dev server and save to `openapi.json`.
The dev server must be running (`zeeb runserver`).

```python
result = await export_openapi(port=8000)
# Saves openapi.json in project root
```

---

## Deployment Scaffolding

### `generate_dockerfile(python_version="3.12", port=8000, project_id=None, if_exists="error")`
Generate a multi-stage production `Dockerfile` and `.dockerignore`. An existing
`Dockerfile` fails the call (`already_exists`) unless `if_exists="skip"` (leave
it — it may hold hand edits — and succeed with `skipped=True`) or
`if_exists="replace"` (regenerate it).

```python
result = await generate_dockerfile(python_version="3.12", port=8080)
# result.data == {"files_written": ["Dockerfile", ".dockerignore"], ...}
```

### `generate_requirements(output_path="requirements.txt", project_id=None)`
Run `<sys.executable> -m pip freeze` — the interpreter running the tools, which
is the project's own environment, never whatever `pip` is
first on `PATH` — and write `requirements.txt` (filters out editable installs).

```python
result = await generate_requirements()
# result.data == {"path": "requirements.txt", "package_count": 42}
```

### `check_production_readiness(project_id=None)`
Validate that the project is ready for production.  Checks:

- `DEBUG = False`
- `SECRET_KEY` is set and not a placeholder
- Database is not SQLite
- `requirements.txt` exists
- `Dockerfile` exists

```python
result = await check_production_readiness()
# result.success == False  (has issues)
# result.data == {
#   "ready": False,
#   "issues": ["DEBUG is True ...", "Database is SQLite ..."],
#   "passed": ["SECRET_KEY is set."]
# }
```

### `add_dependency(requirement, remove=False, requirements_file='requirements.txt', project_id=None)`
Add, update or remove one requirement line — the fix for a
`dependency_missing` failure or an `import_error` root cause.
`generate_requirements` snapshots what is installed; this declares what the
generated code needs, and the runtime installs it on the next deploy. A line
for the same package (any spelling) is replaced. `requirements_file` is
confined to the project like every other path argument: an absolute path or
`..` fails with `invalid_input`, a symlink pointing out of the project with
`outside_project_root`.

---

## Permission Class Scaffolding

### `create_permission_class(app, class_name, logic="deny_all", project_id=None, if_exists="error")`
Scaffold a `BasePermission` subclass in `apps/{app}/permissions.py`.
`if_exists="skip"` makes a retry a no-op that succeeds with `skipped=True`; the default `"error"` fails with `already_exists`, as before.

Available `logic` presets:
- `"deny_all"` — reject all (safe default during development)
- `"allow_all"` — accept all unconditionally
- `"owner_only"` — allow if `obj.user_id == request.user.id`
- `"staff_only"` — allow if `request.user.is_staff`
- `"authenticated"` — allow any authenticated user

```python
result = await create_permission_class("blog", "IsPostOwner", logic="owner_only")
result = await create_permission_class("admin", "IsStaffUser", logic="staff_only")

# Use in a ViewSet:
# class PostViewSet(ModelViewSet):
#     permission_classes = [IsPostOwner]
```

### `list_permission_classes(app, project_id=None)`
List all permission classes in `apps/{app}/permissions.py`.

```python
result = await list_permission_classes("blog")
# result.data == {"permissions": ["IsPostOwner", "IsPublicRead"], "count": 2}
```

---

## Auth Scaffolding

### `setup_auth(enable_registration=True, url_prefix="/auth", access_token_minutes=None, refresh_token_days=None, project_id=None)`
Wire zeeb_api's JWT auth router into the project `urls.py` — exposes
`POST {prefix}/login`, `/refresh`, `/logout`, `GET /me`, and (optionally)
`POST /register`. Idempotent: re-running reports `data["already_wired"]=True`.
Optionally writes `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` /
`JWT_REFRESH_TOKEN_EXPIRE_DAYS`.

```python
await setup_auth(enable_registration=True, access_token_minutes=30)
```

### `setup_oauth(provider, client_id_env=None, client_secret_env=None, scopes=None, redirect_uri=None, project_id=None)`
Configure an OAuth/OIDC provider preset (`"azure"`, `"github"`, `"google"`)
in `OAUTH_PROVIDERS` and wire `create_oauth_router()` into `urls.py`.
Credentials are read from environment variables (default
`<PROVIDER>_CLIENT_ID` / `<PROVIDER>_CLIENT_SECRET`) — set them with
`set_env`. Requires the `zeebpy[oauth]` extra at runtime.

```python
await setup_oauth("google")
await set_env("GOOGLE_CLIENT_ID", "…")
await set_env("GOOGLE_CLIENT_SECRET", "…")
```

### `create_user_model(app, model_name="User", extra_fields=None, set_auth_user_model=True, project_id=None, if_exists="error")`
Create a custom user model extending `zeeb_api.auth.models.AbstractUser` and
set `AUTH_USER_MODEL`. Run migrations afterwards; `create_user` etc. then work
against the new table.
`if_exists="skip"` makes a retry a no-op that succeeds with `skipped=True`; the default `"error"` fails with `already_exists`, as before.

```python
await create_user_model("accounts", "Member", extra_fields=[
    {"name": "phone", "type": "CharField", "max_length": 20, "null": True},
])
```

---

## FilterSet Scaffolding

### `create_filterset(app, model_name, filter_fields, project_id=None, if_exists="error")`
Create a `FilterSet` class in `apps/{app}/filters.py` for declarative
query-parameter filtering; attach it to a viewset via
`create_viewset(filterset=...)`.
`if_exists="skip"` makes a retry a no-op that succeeds with `skipped=True`; the default `"error"` fails with `already_exists`, as before.

```python
await create_filterset("shop", "Product", {
    "price": ["gte", "lte"],       # ?price__gte=10&price__lte=50
    "status": ["exact", "in"],     # ?status=live or ?status__in=live,draft
})
```

Valid lookups: `exact`, `iexact`, `contains`, `icontains`, `in`, `gt`, `gte`,
`lt`, `lte`, `startswith`, `istartswith`, `endswith`, `iendswith`, `isnull`.

### `set_filterset(app, model_name, filter_fields, project_id=None)`
Make an existing `FilterSet` filter by exactly `filter_fields`. Only `Meta.fields`
is written: a declared filter, a method or a remark in the class stays. One that is
not there is created, and an empty mapping removes the class — refused with
`filterset_in_use` while code still uses it. `previous` in the result is what it
filtered by.

```python
await set_filterset("shop", "Product", {"status": ["exact"]})   # ?price__gte= is gone
await set_filterset("shop", "Product", {})                      # the class is gone
```

---

## API Configuration

### `configure_throttling(default_classes=None, rates=None, project_id=None)`
Write project-wide rate-limit defaults (`DEFAULT_THROTTLE_CLASSES` as
`zeeb_api.throttling` dotted paths, `DEFAULT_THROTTLE_RATES`). Rate format:
`"<number>/<period>"` with period `s/sec`, `m/min`, `h/hour`, `d/day`.

```python
await configure_throttling(
    default_classes=["AnonRateThrottle"],
    rates={"anon": "100/hour", "user": "1000/day"},
)
```

> The default throttle cache is in-memory **per process** — multi-worker
> deployments need a custom `BaseThrottleCache`.

### `configure_versioning(scheme="url", default_version=None, allowed_versions=None, project_id=None)`
Write API-versioning settings (`DEFAULT_VERSIONING_CLASS`, `DEFAULT_VERSION`,
`ALLOWED_VERSIONS`). Schemes: `"url"` (`/v1/…`), `"header"`
(`X-API-Version`), `"query"` (`?version=`), `"accept"`.

```python
await configure_versioning(scheme="header", default_version="1.0",
                           allowed_versions=["1.0", "2.0"])
```

---

## MCP Resource Content

Functions that return rich markdown documentation for use as MCP resource
bodies.  Each function maps to one `mcp://` URI and returns an
`AgentResult` with:

- `data["content"]`   — markdown string (serve as resource body)
- `data["uri"]`       — the canonical `mcp://` URI
- `data["mime_type"]` — always `"text/markdown"`

When `project_id` is supplied, live project context (app list, migration
status, readiness check, etc.) is appended to the static documentation, and the
doc set is chosen by the project's framework (`framework=` overrides it).

### Tool name prefix

All documentation files use `{prefix}` as a placeholder before every tool
name.  When the markdown is rendered, `{prefix}` is replaced with the
`tool_prefix` argument you pass — matching whatever prefix your MCP server
registered the tools under.

```python
# MCP server that registers tools as "zeeb_create_model", "zeeb_list_apps", …
result = await get_resource("mcp://docs/capabilities", tool_prefix="zeeb_")
# → docs show zeeb_create_model, zeeb_list_apps, …

# MCP server with no prefix (tools keep their Python function names)
result = await get_resource("mcp://docs/capabilities", tool_prefix="")
# → docs show create_model, list_apps, …
```

The `tool_prefix` parameter is available on every individual doc function and
on `get_resource()`.

### `get_resource(uri, project_id=None, tool_prefix="", framework=None)` — URI dispatcher

```python
from zeeb_agents import get_resource, RESOURCE_URIS

# RESOURCE_URIS maps short names → full URIs
# {
#   "principles":         "mcp://docs/principles",
#   "capabilities":       "mcp://docs/capabilities",
#   "project-lifecycle":  "mcp://docs/project-lifecycle",
#   "backend-generation": "mcp://docs/backend-generation",
#   "frontend-generation":"mcp://docs/frontend-generation",
#   "deployment":         "mcp://docs/deployment",
#   "recipes":            "mcp://docs/recipes",
#   "error-recovery":     "mcp://docs/error-recovery",
# }

result = await get_resource("mcp://docs/capabilities", tool_prefix="zeeb_")
print(result.data["content"])   # markdown with zeeb_* tool names

# With live project context (framework auto-detected from the project)
result = await get_resource("mcp://docs/deployment", project_id="<id>", tool_prefix="zeeb_")
```

### `get_capabilities_doc(project_id=None, tool_prefix='', framework=None)` → `mcp://docs/capabilities`

Complete inventory of all public `zeeb_agents` functions (128), grouped by
tier — core first — with signatures and descriptions. Auto-generated — regenerate with
`python -m zeeb_agents._utils.capabilities_doc --write`.  Tool names use `{prefix}` in
the source file — rendered with the given `tool_prefix` at call time.

### `get_project_lifecycle_doc(project_id=None, tool_prefix='', framework=None)` → `mcp://docs/project-lifecycle`

Step-by-step guide from `create_project` → apps → models → migrations →
API → users → server → tasks → monitoring.  Dynamic context: current app
list and migration status.

### `get_backend_generation_doc(project_id=None, tool_prefix='', framework=None)` → `mcp://docs/backend-generation`

How to generate models, serializers, viewsets, routes, migrations, signals,
permissions, tasks, and seeds.  Includes field type reference table.

### `get_frontend_generation_doc(project_id=None, tool_prefix='', framework=None)` → `mcp://docs/frontend-generation`

Frontend integration: CORS setup, JWT authentication, OpenAPI export, JSON
Schema for models, route inventory, health endpoints, WebSocket notes.
Dynamic context: configured CORS origins and registered route count.

### `get_deployment_doc(project_id=None, tool_prefix='', framework=None)` → `mcp://docs/deployment`

Production deployment: readiness check, Dockerfile generation,
requirements.txt, health probes (k8s/Docker Compose examples), migrations
in CI/CD, environment variable reference, recommended stack.  Dynamic
context: live readiness check result.

### `get_principles_doc(project_id=None, tool_prefix='', framework=None)` → `mcp://docs/principles`

Operating principles, return-shape conventions, the `error_code` vocabulary and
the special cases an agent needs before it starts writing. The doc to read first.

### `get_recipes_doc(project_id=None, tool_prefix='', framework=None)` → `mcp://docs/recipes`

Copy-paste task recipes — the shortest correct call sequence for the common
jobs (add an entity, add a field, wire auth, ship a feature).

### `get_error_recovery_doc(project_id=None, tool_prefix='', framework=None)` → `mcp://docs/error-recovery`

The error-recovery playbook: the failure envelope, what `recoverable` and
`state_changed` mean, how to resume a `partial_failure`, and how to read a
failed verification.

### MCP server integration example

```python
# In your MCP server (using mcp-python or similar):
from mcp.server import Server
from mcp.types import Resource
from zeeb_agents import get_resource, RESOURCE_URIS

server = Server("zeebpy-mcp")

# The prefix your server uses when registering zeeb_agents tools
TOOL_PREFIX = "zeeb_"

@server.list_resources()
async def list_resources():
    return [
        Resource(uri=uri, name=name.replace("-", " ").title(), mimeType="text/markdown")
        for name, uri in RESOURCE_URIS.items()
    ]

@server.read_resource()
async def read_resource(uri: str):
    result = await get_resource(uri, tool_prefix=TOOL_PREFIX)
    if not result.success:
        raise ValueError(result.message)
    return result.data["content"]
```

Two things an MCP host should know. Resources are application-driven: no
agent reads `mcp://docs/*` on its own, so register `get_started` and
`get_resource` as tools and say in the server's instructions to call
`get_started` first. And register `DEFAULT_SURFACE`, not all 128 functions —
a hundred equally weighted tools is the selection problem the tiers exist to
avoid; `list_capabilities(tier="advanced")` discovers the rest on demand.

### Agents without an MCP server

A coding agent working with plain file and shell tools in a generated project
reaches the same functions through the skill `startproject` writes to
`.agents/skills/zeebpy/` (mirrored to `.claude/skills/zeebpy/`). Its
`references/lifecycle.md` documents the feature lifecycle, and
`scripts/zeeb_agent.py` runs any public function on that project from the
shell and prints the `AgentResult` as JSON:

```bash
python .agents/skills/zeebpy/scripts/zeeb_agent.py describe_project
python .agents/skills/zeebpy/scripts/zeeb_agent.py build_feature '{"spec": {...}}'
```

Everything the skill names is verified against the code by
`tests/test_scaffold_skill.py`, so it is the documentation an agent can trust
to copy from. See [Commands](commands.md) for what else a generated project
contains.
