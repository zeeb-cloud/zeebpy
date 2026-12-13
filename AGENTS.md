# AGENTS.md

Guidance for every coding agent working in the **zeebpy** repository. This is the
single agent guide: there is no vendor-specific copy to keep in sync.

## Project Overview

zeebpy is a Django-like async framework in five packages, built and shipped together (`pyproject.toml`, hatchling):

- **zeeb_orm** — Django-style ORM wrapping SQLAlchemy 2.0 async + Alembic migrations
- **zeeb_api** — DRF-style API layer (serializers, viewsets, routers, JWT auth, permissions) on FastAPI/Pydantic v2
- **zeeb_agents** — ~130 async agent functions (`len(zeeb_agents.__all__)`: scaffolding, migrations, database, users, config, logs, deployment, introspection, the feature lifecycle), MCP-ready but with zero MCP dependency
- **zeeb_adapter** — zeebpy's adapter for a host's framework port: `adapter.py` translates the port's neutral operations (entities, resources, functions, migrations, the project snapshot) into `zeeb_agents` calls; `shapes.py` mirrors the port's neutral shapes, held identical by the host's parity test (change both together). It imports no `zeeb*` package but zeebpy's own (`tests/test_zeeb_adapter.py`) and may use zeebpy's internals directly
- **zeeb_fga** — optional relationship-based authorization against OpenFGA (extra `zeebpy[fga]`, deliberately not in `all`): the async `FGAClient` (chunking, deadline-capped calls, every failure one `FGAUnavailable`), the `FGAPermission` viewset class, `manage.py fga migrate|check-model` and test support (`zeeb_fga.testing`). It sits on zeeb_api and zeeb_orm; nothing in the framework but `zeeb_orm/cli/` imports it, and `import zeeb_api` never loads the SDK (`tests/test_fga_optional.py`)

Everything is async-first: all ORM operations are `await`ed, viewset methods are `async def`, tests run under `pytest-asyncio` with `asyncio_mode = "auto"`.

## Commands

```bash
pytest -n auto                          # all tests in parallel (tests/ — asyncio mode is auto)
pytest tests/test_orm.py -v             # single file
pytest tests/test_orm.py::test_name     # single test
pytest --cov=zeeb_orm --cov=zeeb_api    # coverage
ruff check .                            # lint (line-length 100, rules E,F,I,N,W,UP)
mypy zeeb_orm zeeb_api zeeb_agents zeeb_adapter zeeb_fga  # type check (advisory — metaclass-heavy internals;
                                        # CI fails if the count exceeds .mypy-baseline)
ZEEB_TEST_DATABASE_URL=postgresql+asyncpg://user:pw@host/db \
  pytest tests/test_dialect_conformance.py   # the same ORM checks on a real Postgres/MySQL
pip install -e ".[all,fga,dev]" -c requirements-ci.txt   # the exact versions CI runs
uv pip compile pyproject.toml --all-extras --universal --python-version 3.11 \
  -o requirements-ci.txt                # regenerate the CI pins after editing pyproject.toml
```

CI (`.github/workflows/ci.yml`) runs lint, the mypy ratchet, the suite on
Python 3.11/3.12/3.14, and the dialect conformance tests against PostgreSQL and
MySQL services — all installed from the pins in `requirements-ci.txt`, which a
`constraints` job checks against `pyproject.toml` (edit one, regenerate the
other). Dependabot checks those pins daily (a release waits out a 3-day
cooldown first); minor/patch PRs auto-merge once the gate is green, majors wait
for review. `dependency-review.yml` is a required check that fails a PR adding a
dependency version with a known advisory; `security.yml` runs `pip-audit` over
the pins daily, on Python 3.11 and 3.14. A weekly `dependencies.yml` canary runs
the suite against unpinned latest and against the lowest floors `pyproject.toml`
declares — raising a floor must keep the `lowest` job passing on Python 3.11.
`.github/CI.md` documents the setup and the one-time repository settings. Test
ids must be deterministic (xdist workers compare them): parametrize over objects
with an explicit `ids=`.

CLI entry points (both map to `zeeb_orm.cli.main:main`):

```bash
zeeb startproject <name>
zeeb-manage startapp <name> [--model <Name>] | init | makemigrations | migrate |
            showmigrations | squashmigrations | showurls | inspect |
            frontend-brief | generate-client | createsuperuser | check | shell |
            runserver | fga migrate|check-model
```

`zeeb_orm/cli/main.py` owns `build_parser()` and the `COMMANDS` tuple — the
documentation drift test compares `docs/cli/commands.md` against them, so a new
subcommand must be added to both. Commands that report a result take `--json`
and go through `zeeb_orm/cli/output.py`, which emits the same
`success`/`message`/`data` envelope as `AgentResult` and *requires* a
`next_command` on every failure.

Demo project: `cd demo_blog && python manage.py runserver`. Runnable examples live at the repo root (`example_basic.py`, `example_api.py`, `example_queries.py`, `example_relationships.py`, `example_migrations.py`).

## Architecture

### zeeb_orm

- `models/base.py` — `ModelBase` metaclass: collects fields, processes `class Meta`. Models get UUID PKs by default. Split-out helpers: `models/sa_builder.py` (SQLAlchemy table/DDL incl. Meta constraints + M2M through tables), `models/relations.py` (`resolve_relation`, pending-relation registry — `_process_pending_relations` must stay importable from `base`), `models/permissions_gen.py`, `models/deletion.py` (on_delete constants + `Collector`), `models/related_m2m.py` (`ManyRelatedManager`).
- `models/fields.py` — Django-style field types mapping to SQLAlchemy columns (incl. `ForeignKey` with all `on_delete` variants, `OneToOneField`, full `ManyToManyField`); `choices`/`validators` are enforced on save (see `validators.py`, `Model.full_clean`; `validate=False` opts out).
- `models/manager.py` + `query/queryset.py` — `Model.objects` manager returning async QuerySets (related-field traversal `author__name__gte`, datetime transforms `created__year`, `in_bulk`/`iterator`/`union`/`select_for_update`/`explain`, `Manager.from_queryset`/`as_manager`). Lookup compilation (`Q`/`field__lookup` → SQL condition, value coercion, LIKE escaping) in `query/lookups.py`, re-exported from `queryset`; join machinery in `query/joins.py` (`JoinContext`, aliases shared with `select_related`); path parsing in `query/q.py::parse_path`; datetime transforms in `query/transforms.py` (per-dialect `@compiles`).
- `query/expressions.py` — `F`, `Q`, `Case`/`When`, `Subquery`/`OuterRef`/`Exists`, window functions (`Window`, `Rank`, `Lag`, …), `Cast`, `StringAgg`, aggregates.
- `exceptions.py` — `ValidationError`, `FieldError`, `ProtectedError`, `NotSupportedError`, … (canonical; `DoesNotExist` also re-exported here).
- `db/connection.py` — `Database` wrapper around AsyncEngine/AsyncSession; configured via `configure(database={...})` or `DATABASE_URL` env var (asyncpg / aiomysql / aiosqlite).
- `signals.py` — Django-style signals (`pre_save`, `post_save`, `pre_delete`, `post_delete`); `pre_*` fires before flush and can abort, `post_*` fires after commit; `on_commit()` hook available.
- `migrations/` — Alembic-based: `autodetector.py` diffs models vs. the state the migration files *declare* (replayed in the executor's order), `writer.py` emits migration files through `serializer.py` (operations render from `Operation.deconstruct()`; every file must load back into the same operations or nothing is written — never hand-build migration source), `executor.py` applies them via `MigrationGraph` (dependency order, squash-aware, one `migrate` at a time), `optimizer.py` collapses operations. `autogen.make_migration` is the one makemigrations implementation and `executor.rollback`/`migrate_with_result` the one migrate/rollback — the CLI (`cli/commands/migrate.py`), `migrations/cli.py` and `zeeb_agents/migrations.py` only report.
- Feature-parity status vs. Django (incl. deliberate omissions): `docs/orm/feature-reference.md`.

### zeeb_api

- `serializers/` — `ModelSerializer` generates Pydantic validation from ORM models; `SerializerMethodField`, `read_only_fields` etc. follow DRF conventions.
- `viewsets/` + `routers/` — `ModelViewSet` (CRUD + a `POST /query/` endpoint accepting serialized `Q` filter strings, parsed in `query/`); `DefaultRouter.register()` generates FastAPI routes, routers nest via `router.include()`.
- `auth/` — JWT (PyJWT) with access/refresh tokens, `configure_jwt()`, `JWTAuthMiddleware` (sets `request.state.user`), bcrypt password hashing, Django-like `User`/`Permission` models, `auth_router` with login/refresh/logout/me endpoints. Insecure default secrets are refused when `DEBUG=false` (`InsecureSecretError`; `create_app` fails fast).
- `auth/oauth/` — OAuth2/OIDC layer (optional extra `zeebpy[oauth]`: httpx + pyjwt[crypto] + python-multipart): generic `OAuthProvider` (PKCE, discovery, async JWKS validation), `AzureADProvider`/`GoogleProvider`/`GitHubProvider` presets, `ExternalIdentity` model, `create_oauth_router` (browser + SPA flows), `ExternalTokenValidator` for externally-issued bearer tokens. All exports are PEP-562 lazy — plain `import zeeb_api` must not require httpx or register the `auth_external_identities` table.
- `permissions/` — DRF-style permission classes checked by viewsets (`IsAuthenticated`, `IsAdminUser`, ..., custom via `BasePermission`).
- `throttling/` — DRF-style rate limiting (`AnonRateThrottle`/`UserRateThrottle`/`ScopedRateThrottle`, `throttle_classes` on viewsets, `throttle()` dependency for plain routes); the default cache is in-memory **per process** — multi-worker deployments need a custom `BaseThrottleCache`.
- `versioning/` — `URLPathVersioning`/`HeaderVersioning`/`QueryParameterVersioning`/`AcceptHeaderVersioning`, `VersioningMiddleware` (sets `request.state.version` / `viewset.version`), `get_api_version` dependency.
- `exceptions.py` + `exception_handlers.py` — canonical, standardized error envelope with i18n-oriented error codes (`AUTH_*`, `PERM_*`, `FIELD_*`, `RESOURCE_*`, `QUERY_*`, `SERVER_*`). New error cases should use this hierarchy, not ad-hoc HTTPExceptions. `zeeb_api/response.py` is a deprecated shim — never import exceptions from it in new code.

### zeeb_agents

Every function returns `AgentResult(success, message, data)` (truthy on success) and must not raise — this is enforced by the `@agent_function` decorator (`_utils/decorators.py`: resolves `project_root`, logs failures to the `"zeeb_agents"` logger, wraps exceptions into `AgentResult`). All public functions use it; function signatures, names, and existing `data` keys are the MCP-facing contract — you may enrich docstrings additively (e.g. document the `data` shape, special cases) but must not break the contract (no renamed/removed functions or `data` keys, no signature changes; a *new optional* parameter must be appended, never inserted, so positional callers keep working). New `data` keys are fine when additive. Follow the `Returns data:`/`Notes:` docstring convention used across the modules, and document the return-shape conventions in `agent_docs/principles.md`. Functions operate on a generated Zeeb project on disk (scaffolding writes into `apps/<app>/`). `run_query` enforces a read-only SQL gate (lexed under every supported dialect's quoting/comment rules with literals blanked, single-statement, keyword + side-effecting-function denylist, `max_rows` cap, statement timeout, always-rollback transaction). Every caller-supplied path goes through `_utils/paths.confine_path` (not only `files.py`), and app names are validated as identifiers in `get_app_path`. Generated code is built from validated identifiers and `render_py_literal` — never by splicing a caller string between quotes or into an f-string (`raw` field values, `body=`, `imports=` are the deliberate verbatim exceptions) — and every generated `.py` edit goes through `code_gen.write_source` (atomic, refused with `syntax_error` if the result would not parse); locate blocks with the AST helpers in `code_gen`, never with a regex over the text. `resources.py` dispatches MCP resource docs from `agent_docs/*.md`; `capabilities.py::list_capabilities` introspects `__all__` for machine-readable tool discovery.

**Tiers — which tools an agent should see.** `tiers.py` is the single source of truth for *this library's* presentation: `CORE_TOOLS` (~20 declarative tools), `ESCAPE_HATCH_TOOLS` (8), and everything else implicitly `advanced`. `list_capabilities` reports a `tier` per tool and filters on `tier=`; an MCP server registers `DEFAULT_SURFACE` and keeps the rest dispatchable. **Advanced is not deprecated** — the feature compiler executes exactly those functions, and they stay importable and supported. Re-tiering a tool is a presentation change and is allowed; removing or renaming one is not. A host may call the per-object tools directly and ignore `tiers.py`, so every new export is new public surface.

**Features.** The intent layer — `intent.py`, the `feature_spec.py` compiler/executor, `feature_manifest.py`, `feature_archive.py`, `tiers.py`, `capabilities.py`, `resources.py` and `agent_docs/` — is public contract and supported. Other tools may keep their own feature manifest, in a newer format, in the same `.zeeb/features.json`; `feature_manifest.py` refuses to rewrite a manifest newer than its own format (`manifest_version_unsupported`) so the two never fight over that file. `intent.py` owns the lifecycle (`build_feature`/`change_feature`/`list_features`/`deactivate_feature`/`activate_feature`/`delete_feature`); `feature_spec.py` is the private compiler+executor; `feature_manifest.py` records per-artifact ownership in the project's `.zeeb/features.json`; `feature_archive.py` does the file surgery for archive/restore into `.zeeb/archive/<feature>/`. Two invariants: features may **share an app** (so archiving is surgical AST edits, never directory moves — ownership decides what moves), and **deactivate never touches `models.py`** (the schema stays, no migration is generated, no data can be lost — dropping tables is `delete_feature`'s job and needs `confirm=True`). `.zeeb/` is committed project state, not build output; keep it out of the scaffold's `.gitignore`. A FeatureSpec's `functions` block (`action`/`endpoint`/`hook`/`task`/`rule`) compiles to the same per-object tools; adding a kind means adding to `FUNCTION_KINDS`, `KNOWN_OPS`, `_OP_REQUIRED`, the executor dispatch, and `functions.py::FUNCTION_FILES`.

### Generated project layout (what scaffolding/CLI assume)

```
myproject/
├── manage.py
├── .env / .env.example          # env-driven config; .env holds a generated SECRET_KEY (0600)
├── AGENTS.md                    # what a coding agent reads; CLAUDE.md + .cursor/rules point here
├── .agents/skills/zeebpy/       # the on-demand framework skill; .claude/skills/ mirrors SKILL.md
├── pyproject.toml               # [tool.zeeb] identity marker + ruff config
├── pytest.ini
├── myproject/{settings.py, urls.py, asgi.py}
├── apps/accounts/               # scaffolded user model (AUTH_USER_MODEL = "accounts.User")
├── apps/<app>/{models.py, serializers.py, views.py, urls.py}   # 5 files, no apps.py
├── tests/{conftest.py, test_smoke.py, test_<app>.py}
├── logs/
└── migrations/                  # migration files live FLAT here, not under versions/
```

Templates and the AST wiring helpers live in `zeeb_orm/scaffold/` — one source
of truth for both the CLI and the agent layer. `zeeb_agents/_utils/wiring.py` is
a thin adapter that re-raises `ScaffoldError` as `AgentError` with the same
code. `zeeb_orm.scaffold.project.URLS_PY` *is*
`zeeb_orm.scaffold.wiring.STANDARD_URLS_TEMPLATE`; keep it that way.

`startproject` ships a batteries-on boilerplate: JWT auth endpoints mounted,
CORS, rate limiting, API versioning, health probes, error envelope and rotating
logs, all toggleable through `.env` via `zeeb_api.conf.env`
(`load_env` + `env_str`/`env_bool`/`env_int`/`env_list`). Keep every
env-driven setting on **one line** — `zeeb_agents.manage_settings` rewrites
settings with a single-line regex. `startapp` registers the app it creates
(`INSTALLED_APPS` + project `urls.py`); `--no-wire` opts out, `--model <Name>`
generates a complete working resource plus a passing test.

Three more pieces of `zeeb_orm/scaffold/` are load-bearing:

- `harness.py` owns `pytest.ini` + `tests/conftest.py` + `tests/test_smoke.py`.
  `zeeb_agents.test_scaffold` imports them rather than defining its own, so a
  feature generated by the agent layer runs against the fixtures the CLI shipped.
  A freshly scaffolded project passes `pytest` **before** its first migration —
  the `db` fixture builds the schema from the model registry. Keep that true.
- `agent_guide.py` owns `AGENTS.md`; `CLAUDE.md` and `.cursor/rules/zeebpy.mdc`
  are rendered from the same constant. `tests/test_scaffold_agent_docs.py`
  asserts every path, command and flag it names actually exists.
- `skill.py` owns the skill: `.agents/skills/zeebpy/` (`SKILL.md`,
  `references/*.md`, `scripts/zeeb_agent.py`) plus the byte-identical
  `.claude/skills/zeebpy/SKILL.md`. `tests/test_scaffold_skill.py` resolves
  every backticked name in it against the real code — paths, commands, flags,
  field classes, lookups, QuerySet methods, `zeeb_api` classes, settings, env
  keys, error codes, `zeeb_agents` functions — and runs the runner script and
  the FeatureSpec example against a scaffolded project. An unverifiable token
  fails the suite; extend the registries, not the allowlist.
- The app templates carry their example in the **module docstring**, not as
  commented-out code. That means anything inspecting a generated file must read
  the AST, never the text — see `code_gen.router_registrations` and
  `code_gen.imports_name`. A substring match sees the example and acts on it.

A generated project must stay `ruff check .` clean
(`tests/test_scaffold_boilerplate.py::test_a_generated_project_passes_its_own_lint`).

## Downstream consumers install from main

Projects and tools built on zeebpy may install it straight from this repository's
`main` branch, with no release in between, so a push to `main` is a release. Run this
suite before pushing. The `zeeb_agents` contract rules above are what keep downstream
callers safe: never rename or remove a function or a `data` key, and only append new
optional parameters. The same rules hold for `zeeb_adapter`'s operations and the names
its shapes export. `tests/test_agents_contract_snapshot.py` enforces them against golden
files, `tests/contract/zeeb_agents.json` and `tests/contract/zeeb_adapter.json`; after an
additive change refresh them with `ZEEB_UPDATE_CONTRACT=1 pytest
tests/test_agents_contract_snapshot.py` (it refuses while anything was removed, renamed or
reordered). The adapter is documented in `docs/cli/adapter.md`.

Documentation describes zeebpy on its own terms: never name a product built on it
(`tests/test_no_downstream_names.py`).

## Conventions

- Always update `/docs` when you add/change/remove features (`docs/orm/`, `docs/api/`, `docs/cli/`, `docs/configuration/`, `docs/reference/`).
- Configuration is layered: project `settings.py` is read by `zeeb_api.conf.settings` (LazySettings, canonical in-process reader); `zeeb_api.conf.orm.apply_orm_settings()` hands it down to `zeeb_orm.conf.settings` (low-level sink, also fed by env vars `DATABASE_URL`, `DATABASE_ECHO`, …); `zeeb_agents` reads *target* projects off disk by path (`load_project_settings`) and is process-independent by design.
- Finding a project on disk — its root, settings module (`[tool.zeeb] settings_module` first, then a sorted scan skipping `apps/`) and database URL — goes through `zeeb_orm.conf.project` (`find_project_root`, `find_settings_module`, `load_settings_module`, `resolve_database_url`). A settings.py that fails to import raises `SettingsImportError`; never fall back to a default database. Don't add another discovery loop.
- The packages layer strictly: zeeb_api depends on zeeb_orm; zeeb_agents depends on both; zeeb_fga on zeeb_api and zeeb_orm. Don't introduce reverse dependencies (`tests/test_package_layering.py`; only the `zeeb_orm/cli/` and `zeeb_orm/scaffold/` tooling may import upward). Tables a higher layer owns reach the ORM's model state through a model provider (`zeeb_orm.models.providers`, entry-point group `zeeb_orm.model_providers`) — `zeeb_api.auth.orm_models` is the one for the auth tables.
