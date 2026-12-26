# Framework Port Adapter

`zeeb_adapter` lets a host drive a zeebpy project through a neutral *framework
port*: the host asks for an entity, a resource, a function or a migration in
terms that name no framework, and reads back a neutral snapshot of the project.
The adapter is the one place that translates between that vocabulary and
zeebpy's own. A neutral `string` field becomes a `CharField`, an exposed
resource becomes a serializer, a viewset and a router registration, and
`read_only_public` becomes `IsAuthenticatedOrReadOnly`.

It has two modules:

- `zeeb_adapter.adapter` holds the operations: async functions that take plain
  data and return an `OpResult`. Each one validates its payload against a shape,
  translates it and delegates to the [agent functions](agents.md).
- `zeeb_adapter.shapes` holds the shapes: pydantic models and vocabulary
  constants for what crosses the port.

The package imports nothing outside zeebpy and its dependencies, so it runs
wherever a zeebpy project runs. No other zeebpy package imports it.

## Finding the adapter

The distribution advertises the adapter module in the entry-point group
`framework_port.adapters`: the entry's name is the framework key (`zeebpy`) and
its value is the module path `zeeb_adapter.adapter`. A host looks the adapter
up with `importlib.metadata.entry_points(group="framework_port.adapters")` and
`load()`s the module; every operation is an `async def` on it.

## The manifest

`framework-port.toml` declares what a host reads about zeebpy without importing
any of its code: `[framework]` (the key, the port groups the adapter implements,
`entry_point` = the adapter module, and `client_template`), `[runtime]` (how a
project boots; `database_driver` and `migration_database_driver`, the drivers the
app and the migrator connect with; and `package_extras`, the extras a host
installs with the adapter so the app has them, since the base package carries
no driver), `[guards]` (generated files, foreign import roots, the
skeleton files a project keeps, the idiom hint and the message-name table) and
`[docs.supplements]` (markdown a host appends to its guides). The sdist carries
it at the repository root and the wheel as `zeeb_adapter/framework-port.toml`.
`entry_point` and the `framework_port.adapters` entry point name the same module
(`tests/test_framework_manifest.py`).

## Agent functions with no port operation

Every `zeeb_agents` export is either called by the adapter or listed in
`zeeb_adapter.AGENT_FUNCTIONS_WITHOUT_PORT_OPERATION`. A new export fails
`tests/test_agents_exports_partition.py` until it is placed, and a listed name
that is no longer an export, or that the adapter now calls, fails it too.

## Calling an operation

```python
from zeeb_adapter import adapter

result = await adapter.define_entity(
    "shop",
    {"name": "Order", "fields": [{"name": "total", "type": "decimal"}]},
    project_root=project_root,
)
assert result.success and result.status in ("created", "skipped")
```

Every operation takes `project_root` last and hands it to the agent functions
as their `project_id`. Payloads are plain dicts and lists, which the adapter
validates with the matching shape: a malformed one raises pydantic's
`ValidationError` before anything is written.

## Results and convergence

`OpResult` is the envelope every operation returns: `success`, `message`, a
`status` from `OP_STATUSES`, `data`, the `files` it wrote and its `warnings`. A
failure also carries an `error_code` and `suggestions`. Writes converge: asking
for something that already exists reports `skipped`, and removing something
already gone reports `absent`. Both are in `OP_STATUSES_UNCHANGED`, so
`OpResult.changed` is false and a host can repeat a write without a second
effect.

An operation made of several steps reports `partial` when one fails after
another has already changed the project.

## Operations

| Area | Operations |
|---|---|
| Apps and entities | `create_app`, `remove_app`, `define_entity`, `add_field`, `alter_field`, `remove_field`, `remove_entity`, `rename_field` |
| Resources | `expose_resource`, `update_resource`, `unexpose_resource` |
| Functions | `define_function`, `remove_function` |
| Migrations | `make_migrations`, `make_migrations_with_renames`, `run_migrations`, `squash_migrations`, `plan_rollback`, `rollback_migrations` |
| Reading the project | `describe_project`, `check_code`, `read_logs`, `get_settings` |
| Tests | `generate_tests`, `run_tests` |
| Auth and users | `configure_auth`, `create_user`, `list_users`, `update_user`, `delete_user` |
| Settings and API | `set_setting`, `configure_cors`, `configure_api` |
| Deployment | `generate_dockerfile`, `generate_requirements`, `check_production_readiness`, `generate_seed_script` |

Each function's docstring states what it does.

## Type checking a project

`adapter.type_check_profile(project_root)` is an optional hook, not a port operation:
a host that runs a type checker over a project calls it if the adapter has it. It
returns a plain dict and changes no file:

| Key | Meaning |
|---|---|
| `exclude` | directories, relative to the project, whose generated code is not worth checking (`migrations`) |
| `packages` | import names that must resolve, or the checker's result means nothing (`zeeb_orm`, `zeeb_api`) |
| `runtime_attributes` | sorted names zeebpy adds to the project's models at run time: `<foreign key>_id`, reverse accessors (`orders`, `order_set`) and the methods generated from permission rules (`check_read_permission`, `get_read_filter`) |

No annotation can declare the attributes in the last row, so a checker reports each use
of one as unknown although the code is right. A host drops the attribute errors on
exactly those names. Every other error in a project's code is worth reading: a scaffolded
project with a feature has none in pyright's basic mode
(`tests/test_type_check_generated_project.py`).

The names are read off the models, so the hook imports the project as its files are now.
A project without models has none; one that cannot be imported raises.

## Shapes

What a host asks for:

- `EntitySpec`: a data model with its `FieldSpec` columns, an optional
  `OwnershipSpec` and an optional `WorkflowSpec` made of `TransitionSpec` edges.
- `ResourceSpec`: how an entity is exposed over HTTP. `ResourceChanges` is what
  may change about an exposed resource without exposing it again.
- `FunctionSpec`: code beyond CRUD, of a kind in `FUNCTION_KINDS`.
- `AuthSpec`, with its `AuthProviderSpec` entries and an optional
  `UserModelSpec`: how the project authenticates. `UserSpec` is one account.

What the adapter reports:

- `ProjectSnapshot`, the payload of `describe_project`: the `AppSnapshot`,
  `EntitySnapshot` (with `FieldSnapshot` entries), `ResourceSnapshot` and
  `FunctionSnapshot` of every app, plus `AuthState`, `MigrationState` (made of
  `MigrationEntry` rows), the adapter's `Vocabulary`, and a `Problem` for each
  wiring or state gap it noticed, with a fix a host can apply.
- The `data` of particular operations: `MigrationData` for `make_migrations` and
  `run_migrations`. `RollbackPlan` for `plan_rollback`, with a `RollbackStep` per
  migration and a `RollbackDrop` per table or column lost. `RollbackData` for
  `rollback_migrations`, `TestReport` for `run_tests`, and a `CodeDiagnostic` per
  error from `check_code`.

## Vocabulary

The constants pin the values a shape accepts:

| Constant | What it lists |
|---|---|
| `NEUTRAL_FIELD_TYPES` | field types (`string`, `int`, `relation`, …); `NEUTRAL_FIELD_TYPE_ALIASES` maps common synonyms onto them |
| `RELATION_CARDINALITIES` | `many-to-one`, `one-to-one`, `many-to-many` |
| `RESOURCE_OPERATIONS` | `list`, `retrieve`, `create`, `update`, `delete`; `RESOURCE_OPERATION_ALIASES` maps synonyms |
| `AUTHENTICATION_MODES` | `required`, `read_only_public`, `public` |
| `ACTORS` | who may drive a workflow transition or call a declared function |
| `FUNCTION_KINDS`, `HOOK_TRIGGERS`, `HTTP_METHODS` | a function's kind, a hook's trigger, an endpoint's method |
| `RULE_LOGIC_PRESETS` | presets a `rule` function may be generated from when it has no body |
| `OP_STATUSES`, `OP_STATUSES_UNCHANGED` | an operation's statuses, and those that changed nothing |

The models accept keys they do not declare and pass them through to the
adapter, so a host can send zeebpy-specific options without a change to the
shapes. A host that holds its own copy of these shapes must keep it in step:
the JSON schema of every model and the value of every constant must match.
