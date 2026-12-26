"""zeebpy's adapter for a host's framework port.

A host drives a project through a neutral port: it asks for an entity, a
resource, a function, a migration, and reads back a neutral snapshot. Every
operation here takes such a neutral payload (the shapes in :mod:`.shapes`),
translates it into zeebpy's own vocabulary, and delegates to ``zeeb_agents``.
Nothing above this module knows that a zeebpy resource is a serializer plus a
viewset plus a router registration, that a neutral ``string`` field is a
``CharField``, or that ``read_only_public`` means ``IsAuthenticatedOrReadOnly``;
this file is where the translation is allowed to happen.

The adapter speaks plain data at its boundary and imports nothing of the
host (``tests/test_zeeb_adapter.py``): it runs where only the framework is
installed. It lives in zeebpy so it can use zeebpy's internals directly: the
field compiler, the authentication tables and the settings loader are the same
objects zeebpy's own feature compiler uses, so a resource built through the port
and one built by ``zeeb_agents`` come out the same.
"""

from __future__ import annotations

import ast
import asyncio
import difflib
import io
import re
import sys
import tokenize
from pathlib import Path
from typing import Any

import zeeb_agents
from zeeb_agents._utils.code_gen import PAGINATION_ALIASES, VIEWSET_PERMISSIONS
from zeeb_agents._utils.errors import AgentError
from zeeb_agents._utils.isolation import project_scope
from zeeb_agents._utils.project import (
    _is_project_module,
    forget_loaded_project_code,
    load_project_settings,
    require_project_root,
)
from zeeb_agents.auth_scaffold import KNOWN_OAUTH_PROVIDERS
from zeeb_agents.feature_spec import (
    _OWNERSHIP_PERMISSIONS,
    AUTHENTICATION_MAP,
    _compile_field,
    _transition_action_op,
)
from zeeb_agents.permissions_scaffold import _LOGIC_PRESETS
from zeeb_agents.routes import ROUTE_PERMISSIONS_REFUSED
from zeeb_orm.scaffold.naming import pluralize

from .shapes import (
    NEUTRAL_FIELD_TYPES,
    RULE_LOGIC_PRESETS,
    AppSnapshot,
    AuthSpec,
    AuthState,
    EntitySnapshot,
    EntitySpec,
    FieldSnapshot,
    FieldSpec,
    FunctionSnapshot,
    FunctionSpec,
    MigrationEntry,
    MigrationState,
    OpResult,
    Problem,
    ProjectSnapshot,
    ResourceChanges,
    ResourceSnapshot,
    ResourceSpec,
    RollbackData,
    RollbackDrop,
    RollbackPlan,
    RollbackStep,
    UserSpec,
    Vocabulary,
)

#: zeebpy's native field class -> the neutral type it stands for. The reverse of
#: ``FIELD_TYPE_MAP``, which is many-to-one; this picks the neutral name the
#: host documents. A class absent here yields ``None``, which the compiler
#: reads as "no drift information" rather than "the type changed".
_NEUTRAL_BY_NATIVE: dict[str, str] = {
    "CharField": "string",
    "TextField": "text",
    "EmailField": "email",
    "URLField": "url",
    "SlugField": "slug",
    "IntegerField": "int",
    "SmallIntegerField": "smallint",
    "BigIntegerField": "bigint",
    "PositiveIntegerField": "int",
    "PositiveSmallIntegerField": "smallint",
    "PositiveBigIntegerField": "bigint",
    "FloatField": "float",
    "DecimalField": "decimal",
    "BooleanField": "bool",
    "DateField": "date",
    "DateTimeField": "datetime",
    "TimeField": "time",
    "DurationField": "duration",
    "JSONField": "json",
    "UUIDField": "uuid",
    "BinaryField": "binary",
    "GenericIPAddressField": "ip",
    "ForeignKey": "relation",
    "OneToOneField": "relation",
    "ManyToManyField": "relation",
    "AutoField": "int",
    "BigAutoField": "bigint",
    "UUIDAutoField": "uuid",
}

#: Neutral relation cardinality -> zeebpy's field-type alias.
_CARDINALITY_ALIAS = {"many-to-one": "fk", "one-to-one": "o2o", "many-to-many": "m2m"}

#: Error codes that mean "the thing was not there", which the port reports as a
#: successful ``absent`` rather than a failure: removal has ensure semantics.
_ABSENT_CODES = frozenset(
    {
        "app_not_found",
        "model_not_found",
        "field_not_found",
        "serializer_not_found",
        "viewset_not_found",
        "route_not_found",
        "function_not_found",
        "user_not_found",
        "not_found",
    }
)


# ---------------------------------------------------------------------------
# Calling zeeb_agents
# ---------------------------------------------------------------------------


def _agent_data(exc: AgentError) -> dict[str, Any]:
    return (getattr(exc, "result", None) and exc.result.data) or {}


async def _call(
    operation: Any,
    /,
    *args: Any,
    project_root: Path | None = None,
    status: str = "created",
    absent: bool = False,
    exists_ok: bool = False,
    **kwargs: Any,
) -> OpResult:
    """Run one ``zeeb_agents`` operation and shape the result for the port.

    Expected failures never propagate: a raised ``AgentError`` becomes a failed
    :class:`OpResult` carrying the library's machine-readable ``error_code`` and
    close-match suggestions, and a not-found code becomes a successful
    ``absent`` when *absent* is set.
    """
    try:
        result = await operation(*args, project_id=project_root, **kwargs)
    except AgentError as exc:
        data = _agent_data(exc)
        code = data.get("error_code")
        if absent and code in _ABSENT_CODES:
            return OpResult(success=True, message=str(exc), status="absent", data=dict(data))
        if exists_ok and code == "already_exists":
            return OpResult(success=True, message=str(exc), status="skipped", data=dict(data))
        return OpResult(
            success=False,
            message=str(exc),
            status=None,
            error_code=code,
            suggestions=list(data.get("suggestions") or []),
            data=dict(data),
        )
    except Exception as exc:
        return OpResult(success=False, message=str(exc), status=None, error_code=type(exc).__name__)

    data = dict(result.data or {})
    if not result.success:
        code = data.get("error_code")
        if absent and code in _ABSENT_CODES:
            return OpResult(success=True, message=result.message, status="absent", data=data)
        if exists_ok and code == "already_exists":
            return OpResult(success=True, message=result.message, status="skipped", data=data)
        return OpResult(
            success=False,
            message=result.message,
            status=None,
            error_code=code,
            suggestions=list(data.get("suggestions") or []),
            data=data,
        )
    # ``skipped`` is a boolean flag on most operations and a *list of paths left
    # alone* on the test generator, so only an explicit ``True`` means "nothing
    # happened" — reading it as truthy made a run that wrote one file and kept
    # another report that it had done nothing at all.
    resolved = "skipped" if data.get("skipped") is True else status
    return OpResult(
        success=True,
        message=result.message,
        status=resolved,
        files=_files_from(data),
        warnings=list(data.get("warnings") or []),
        data=data,
    )


def _files_from(data: dict[str, Any]) -> list[str]:
    """The files an agent result says it touched, under any of its spellings."""
    for key in ("files", "files_changed", "paths"):
        value = data.get(key)
        if isinstance(value, list):
            return [str(item) for item in value]
    for key in ("file", "path", "output_path"):
        value = data.get(key)
        if isinstance(value, str):
            return [value]
    return []


def _fail(message: str, code: str, suggestions: list[str] | None = None, **data: Any) -> OpResult:
    return OpResult(
        success=False,
        message=message,
        status=None,
        error_code=code,
        suggestions=list(suggestions or []),
        data=data,
    )


def _composite(message: str, parts: dict[str, OpResult], *, present: str, missing: str) -> OpResult:
    """Fold sub-results into one result whose ``parts`` name every step.

    The status a caller reads is the *aggregate*: ``present`` when at least one
    part did something, ``missing`` when every part found nothing to do, and
    ``partial`` when one failed after another had already changed the tree —
    which is exactly the state a re-run has to be able to converge from.
    """
    statuses = {name: (result.status or "failed") for name, result in parts.items()}
    failed = {name: result for name, result in parts.items() if not result.success}
    changed = [name for name, result in parts.items() if result.changed]
    files: list[str] = []
    warnings: list[str] = []
    for result in parts.values():
        files.extend(result.files)
        warnings.extend(result.warnings)
    if failed:
        first = next(iter(failed.values()))
        return OpResult(
            success=False,
            message=f"{message}: {first.message}",
            status="partial",
            parts=statuses,
            files=files,
            warnings=warnings,
            error_code=first.error_code or "partial_failure",
            suggestions=first.suggestions,
            data={"failed_parts": sorted(failed)},
        )
    return OpResult(
        success=True,
        message=message,
        status=present if changed else missing,
        parts=statuses,
        files=sorted(dict.fromkeys(files)),
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Translating the neutral vocabulary
# ---------------------------------------------------------------------------


def _field_payload(field: FieldSpec) -> dict[str, Any]:
    """The FeatureSpec-dialect dict ``_compile_field`` expects for one field.

    Only what the author actually declared is passed through: a defaulted
    ``unique=False`` or ``max_length=None`` would reach the generator as an
    explicit field option and show up in the emitted code as noise.
    """
    payload: dict[str, Any] = {"name": field.name, "type": field.type}
    if not field.required:
        payload["required"] = False
    if field.default is not None:
        payload["default"] = field.default
    if field.unique:
        payload["unique"] = True
    if field.max_length is not None:
        payload["max_length"] = field.max_length
    if field.values:
        payload["values"] = list(field.values)
    if field.type == "relation":
        payload["target"] = field.target
        payload["cardinality"] = field.cardinality or "many-to-one"
        if field.on_delete:
            payload["on_delete"] = field.on_delete
        if field.related_name:
            payload["related_name"] = field.related_name
    payload.update(field.options())
    return payload


async def _existing_models(project_root: Path | None) -> list[dict[str, Any]]:
    result = await _call(zeeb_agents.list_models, project_root=project_root)
    return list((result.data or {}).get("models") or [])


def _compile_fields(
    fields: list[FieldSpec],
    app: str,
    entity_names: list[str],
    existing: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Neutral fields -> zeebpy's native field dicts, collecting every problem."""
    problems: list[dict[str, Any]] = []
    warnings: list[str] = []
    native: list[dict[str, Any]] = []
    for index, field in enumerate(fields):
        compiled = _compile_field(
            _field_payload(field),
            f"fields[{index}]",
            entity_names,
            existing,
            app,
            problems,
            warnings,
        )
        if compiled is not None:
            native.append(compiled)
    return native, problems, warnings


def _field_problem_result(problems: list[dict[str, Any]]) -> OpResult:
    messages = [str(problem.get("message") or problem) for problem in problems]
    codes = [str(problem.get("code")) for problem in problems if problem.get("code")]
    suggestions: list[str] = []
    for problem in problems:
        suggestions.extend(problem.get("suggestions") or [])
    return _fail(
        "; ".join(messages) or "the field definitions are not valid",
        codes[0] if codes else "invalid_field_spec",
        suggestions,
        problems=problems,
    )


#: The native columns ``EntitySpec.timestamps`` (on by default) adds. The intent
#: layer already counts them as fields — ``ordering: ["-created_at"]`` passes
#: validation — so a model written without them fails at query time instead
#: (``Cannot resolve keyword 'created_at'``, first on a cascading delete).
_TIMESTAMP_FIELDS: tuple[dict[str, Any], ...] = (
    {"name": "created_at", "type": "DateTimeField", "auto_now_add": True},
    {"name": "updated_at", "type": "DateTimeField", "auto_now": True},
)


def _with_timestamps(entity: EntitySpec, native: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*native* plus the timestamp columns the entity asks for and does not declare."""
    if not entity.timestamps:
        return native
    declared = {field["name"] for field in native}
    return [*native, *(dict(stamp) for stamp in _TIMESTAMP_FIELDS if stamp["name"] not in declared)]


def _entity_meta(entity: EntitySpec) -> dict[str, Any] | None:
    meta: dict[str, Any] = {}
    if entity.ordering:
        meta["ordering"] = list(entity.ordering)
    if entity.unique_together:
        meta["unique_together"] = [list(group) for group in entity.unique_together]
    if entity.indexes:
        meta["indexes"] = [{"fields": list(index)} for index in entity.indexes]
    return meta or None


def _resource_permission(
    resource: ResourceSpec | ResourceChanges, *, owned: bool
) -> str | list[str] | None:
    """The zeebpy permission classes one resource declaration resolves to.

    Explicit ``permissions`` are layered on top of the mode rather than
    replacing it (the port's contract), so an author who names ``IsAdminUser``
    on a private resource keeps the authentication requirement as well.
    """
    authentication = resource.authentication
    if authentication is None and not resource.permissions:
        return None
    base: list[str]
    if authentication is None:
        base = []
    elif owned:
        base = list(_OWNERSHIP_PERMISSIONS[authentication])
    else:
        base = [AUTHENTICATION_MAP[authentication]]
    for name in resource.permissions or []:
        if name not in base:
            base.append(name)
    if not base:
        return None
    return base[0] if len(base) == 1 else base


#: The permission class each authentication mode resolves to *first* (see
#: :func:`_resource_permission`), read backwards. Ownership's read-only and
#: public modes resolve to the same class, so they are not listed: which one
#: a resource was declared with cannot be told from its code.
_AUTHENTICATION_BY_LEADING_PERMISSION: dict[str, str] = {
    **{permission: mode for mode, permission in AUTHENTICATION_MAP.items()},
    _OWNERSHIP_PERMISSIONS["required"][0]: "required",
}


def _authentication_of(permissions: list[str]) -> str | None:
    """The neutral authentication mode a viewset's permission classes express, if one does."""
    return _AUTHENTICATION_BY_LEADING_PERMISSION.get(permissions[0]) if permissions else None


def _scope_reads(resource: ResourceSpec | ResourceChanges) -> bool:
    ownership = resource.ownership
    if ownership is None:
        return False
    # Undeclared: hide other people's rows, whatever the authentication mode
    # (the compiler resolves it the same way; this covers a caller that did not).
    return True if ownership.scope_reads is None else ownership.scope_reads


#: The classes ownership puts beside (or in place of) an authentication mode's
#: class: ``IsOwner``, ``IsOwnerOrReadOnly``.
_OWNER_PERMISSIONS: frozenset[str] = frozenset(
    name for names in _OWNERSHIP_PERMISSIONS.values() for name in names
) - frozenset(AUTHENTICATION_MAP.values())
#: The ``perform_create`` line ``create_viewset(owner_field=...)`` writes: the
#: owner stamped server-side, which only an owned endpoint has.
_OWNER_STAMP_RE = re.compile(r"""validated_data\[\s*["']\w+_id["']\s*\]\s*=\s*user\.id""")


def _current_access(root: Path, app: str, entity_name: str) -> tuple[list[str], bool]:
    """The permission classes *entity_name*'s endpoint has now, and whether it is owned."""
    if not (app.isidentifier() and entity_name.isidentifier()):
        return [], False  # zeeb_agents refuses the call itself
    body = _Sources(root).viewset(app, entity_name)
    match = _PERMISSION_RE.search(body)
    current = (
        [part.strip().split(".")[-1] for part in match.group(1).split(",") if part.strip()]
        if match
        else []
    )
    owned = bool(_OWNER_PERMISSIONS & set(current)) or _OWNER_STAMP_RE.search(body) is not None
    return current, owned


def _mode_classes(mode: str | None, *, owned: bool) -> list[str]:
    """The classes an authentication mode resolves to on an owned or an unowned endpoint."""
    if mode is None:
        return []
    return list(_OWNERSHIP_PERMISSIONS[mode]) if owned else [AUTHENTICATION_MAP[mode]]


def _current_mode(current: list[str], *, owned: bool) -> str | None:
    """The authentication mode whose classes *current* starts with, if one's do."""
    for mode in AUTHENTICATION_MAP:
        classes = _mode_classes(mode, owned=owned)
        if current[: len(classes)] == classes:
            return mode
    return None


def _changed_permission(
    spec: ResourceChanges, current: list[str], *, owned: bool
) -> str | list[str] | None:
    """The permission classes *spec* leaves an exposed endpoint with; ``None`` when it changes none.

    ``update_viewset`` replaces ``permission_classes`` whole, while a
    ``ResourceChanges`` field left ``None`` means "leave as is". So what the
    change does not name is read off the endpoint's *current* classes: its
    authentication mode, the permissions declared on top of it, and its
    ownership. Resolving the change alone turned ``set_authentication`` on an
    owned endpoint into a plain mode — ``IsOwnerOrReadOnly`` became
    ``AllowAny`` or ``IsAuthenticated``, letting anyone change or delete every
    row — and ``set_permissions`` into the named classes alone, without the
    authentication requirement or the ownership check.
    """
    if spec.authentication is None and spec.permissions is None:
        return None
    owned = owned or spec.ownership is not None
    now = _current_mode(current, owned=owned)
    # An owned endpoint whose mode cannot be read back keeps the strictest one.
    mode = spec.authentication or now or ("required" if owned else None)
    if spec.permissions is not None:
        declared = list(spec.permissions)
    else:
        declared = current[len(_mode_classes(now, owned=owned)) :] if now else list(current)
    resolved = _mode_classes(mode, owned=owned)
    resolved.extend(name for name in dict.fromkeys(declared) if name not in resolved)
    if not resolved:
        return None
    return resolved[0] if len(resolved) == 1 else resolved


def _filterset_name(entity_name: str) -> str:
    return f"{entity_name}Filter"


def _transition_payload(entity_name: str, status_field: str, transition: Any) -> dict[str, Any]:
    """The ``add_viewset_action`` kwargs one workflow transition compiles to."""
    op = _transition_action_op(
        "",
        entity_name,
        status_field,
        {
            "name": transition.name,
            "from": list(transition.from_states),
            "to": transition.to,
            "actor": transition.actor,
            "permission": transition.permission,
        },
    )
    for key in ("op", "app", "model", "action_name"):
        op.pop(key, None)
    return op


# ---------------------------------------------------------------------------
# core — apps
# ---------------------------------------------------------------------------


async def create_app(name: str, project_root: Path | None = None) -> OpResult:
    """Create the app, or repair the wiring of one that exists."""
    result = await _call(zeeb_agents.create_app, name, project_root=project_root)
    if result.success:
        data = result.data or {}
        if data.get("created"):
            result.status = "created"
        elif data.get("installed_apps_updated") or data.get("urls_wired"):
            result.status = "repaired"
        else:
            result.status = "skipped"
    return result


def _unwire_app(root: Path, name: str) -> list[str]:
    """Take *name* out of ``INSTALLED_APPS`` and the project ``urls.py``; the files changed.

    zeebpy's ``delete_app`` removes the directory and nothing else, which leaves
    a project that imports a module that is gone and fails to boot. This is the
    reverse of the wiring ``create_app`` does (``zeeb_orm.scaffold.wiring``).
    """
    changed: list[str] = []
    settings = _settings_file(root)
    if settings is None:
        return changed
    module = f"apps.{name}"

    source = settings.read_text(encoding="utf-8")
    node = _assignment_of(ast.parse(source), "INSTALLED_APPS")
    if node is not None and isinstance(node.value, (ast.List, ast.Tuple)):
        kept = [
            element
            for element in node.value.elts
            if not (
                isinstance(element, ast.Constant)
                and isinstance(element.value, str)
                and (element.value == module or element.value.startswith(f"{module}."))
            )
        ]
        if len(kept) != len(node.value.elts):
            # Rewritten whole (as a list) only when an entry actually goes.
            lines = source.splitlines(keepends=True)
            entries = "".join(
                f"    {ast.get_source_segment(source, element)},\n" for element in kept
            )
            rendered = f"INSTALLED_APPS = [\n{entries}]\n"
            source = "".join([*lines[: node.lineno - 1], rendered, *lines[node.end_lineno :]])
            settings.write_text(source, encoding="utf-8")
            changed.append(str(settings.relative_to(root)))

    urls = settings.parent / "urls.py"
    if urls.exists():
        alias = re.escape(f"{name}_router")
        wiring = re.compile(
            rf"^\s*(?:from\s+{re.escape(module)}\.urls\s+import\s+router\s+as\s+{alias}"
            rf"|router\.include\(\s*{alias}\b[^)]*\))\s*(?:#.*)?$"
        )
        text = urls.read_text(encoding="utf-8")
        lines = text.splitlines(keepends=True)
        kept_lines = [line for line in lines if not wiring.fullmatch(line.rstrip("\r\n"))]
        if len(kept_lines) != len(lines):
            urls.write_text("".join(kept_lines), encoding="utf-8")
            changed.append(str(urls.relative_to(root)))
    return changed


async def remove_app(name: str, project_root: Path | None = None) -> OpResult:
    """Delete the app and unregister it; ``absent`` when there was nothing of it left.

    Wiring left behind without the directory (a half-finished earlier removal)
    is cleaned up too, and that counts as ``removed``. So does the test file
    zeebpy's ``startapp`` wrote to ``tests/``, outside the app directory — unless
    it was edited by hand, which leaves it in place with a warning.
    """
    root = Path(project_root) if project_root else Path.cwd()
    unwired = _unwire_app(root, name)
    result = await _call(
        zeeb_agents.delete_app, name, project_root=project_root, status="removed", absent=True
    )
    if result.success:
        data = result.data or {}
        stub = [path for path in data.get("removed") or [] if isinstance(path, str)]
        result.files = [*result.files, *stub]
        result.warnings = [
            *result.warnings,
            *(
                f"{path} was edited by hand, so it was left in place; "
                "it tests an app that no longer exists."
                for path in data.get("kept") or []
                if isinstance(path, str)
            ),
        ]
    if result.success and unwired:
        result.status = "removed"
        result.files = [*result.files, *unwired]
        result.data = {**(result.data or {}), "unwired": unwired}
    return result


# ---------------------------------------------------------------------------
# core — entities
# ---------------------------------------------------------------------------


async def define_entity(
    app: str, entity: dict[str, Any], project_root: Path | None = None
) -> OpResult:
    """Create the model a neutral :class:`EntitySpec` describes; one that exists is ``skipped``."""
    spec = EntitySpec.model_validate(entity)
    existing = await _existing_models(project_root)
    native, problems, warnings = _compile_fields(spec.fields, app, [spec.name], existing)
    if problems:
        return _field_problem_result(problems)
    result = await _call(
        zeeb_agents.create_model,
        app,
        spec.name,
        _with_timestamps(spec, native),
        meta=_entity_meta(spec),
        if_exists="skip",
        project_root=project_root,
    )
    result.warnings.extend(warnings)
    return result


async def add_field(
    app: str, entity_name: str, field: dict[str, Any], project_root: Path | None = None
) -> OpResult:
    """Add a neutral field (a relation included) and keep the entity's serializer in step."""
    spec = FieldSpec.model_validate(field)
    existing = await _existing_models(project_root)
    native, problems, _ = _compile_fields([spec], app, [entity_name], existing)
    if problems:
        return _field_problem_result(problems)
    payload = native[0]
    if spec.type == "relation":
        result = await _call(
            zeeb_agents.add_relationship, app, entity_name, payload, project_root=project_root
        )
    else:
        result = await _call(
            zeeb_agents.add_field, app, entity_name, payload, project_root=project_root
        )
    if result.success and result.changed:
        # The port promises an exposed entity's representation keeps up with its
        # fields; in zeebpy that is a second file, and an entity with no
        # serializer simply has nothing to sync.
        await _call(
            zeeb_agents.sync_serializer_field,
            app,
            entity_name,
            spec.name,
            present=True,
            project_root=project_root,
            absent=True,
        )
    return result


async def alter_field(
    app: str, entity_name: str, field: dict[str, Any], project_root: Path | None = None
) -> OpResult:
    """Change a field to the neutral :class:`FieldSpec` given, under the same name."""
    spec = FieldSpec.model_validate(field)
    existing = await _existing_models(project_root)
    native, problems, _ = _compile_fields([spec], app, [entity_name], existing)
    if problems:
        return _field_problem_result(problems)
    return await _call(
        zeeb_agents.alter_field,
        app,
        entity_name,
        native[0],
        project_root=project_root,
        status="updated",
    )


async def remove_field(
    app: str, entity_name: str, field_name: str, project_root: Path | None = None
) -> OpResult:
    """Remove a field and drop it from the serializer; a field already gone is ``absent``."""
    result = await _call(
        zeeb_agents.remove_field,
        app,
        entity_name,
        field_name,
        project_root=project_root,
        status="removed",
        absent=True,
    )
    if result.success and result.changed:
        await _call(
            zeeb_agents.sync_serializer_field,
            app,
            entity_name,
            field_name,
            present=False,
            project_root=project_root,
            absent=True,
        )
    return result


async def remove_entity(app: str, entity_name: str, project_root: Path | None = None) -> OpResult:
    """Delete the entity's model and its FilterSet; an entity already gone is ``absent``.

    The FilterSet stays when the endpoint goes. Left behind here, its import of
    the model would stop every filtered endpoint of the app.
    """
    result = await _call(
        zeeb_agents.delete_model,
        app,
        entity_name,
        project_root=project_root,
        status="removed",
        absent=True,
    )
    if result.success:
        filters = await _call(
            zeeb_agents.set_filterset, app, entity_name, {}, project_root=project_root
        )
        if not filters.success:
            result.warnings.append(f"The filters of {app}.{entity_name} stay: {filters.message}")
        result.files.extend(name for name in filters.files if name not in result.files)
    return result


# ---------------------------------------------------------------------------
# core — resources
# ---------------------------------------------------------------------------


async def expose_resource(
    app: str, entity_name: str, resource: dict[str, Any], project_root: Path | None = None
) -> OpResult:
    """Serve an entity over HTTP.

    In zeebpy that is four or more artifacts — a serializer, an optional
    FilterSet, a viewset, a router registration, and one action per workflow
    transition or declared action. Each is created skip-idempotently and
    reported as a *part*, so a re-run converges and a half-finished exposure
    names the step that failed instead of leaving the caller to guess.
    """
    spec = ResourceSpec.model_validate(resource)
    parts: dict[str, OpResult] = {}
    owned = spec.ownership is not None

    field_names = list(spec.fields or [])
    parts["representation"] = await _call(
        zeeb_agents.create_serializer,
        app,
        entity_name,
        fields=(["id", *field_names] if field_names else None),
        read_only_fields=(list(spec.read_only_fields) if spec.read_only_fields else None),
        if_exists="skip",
        project_root=project_root,
    )

    filterset = None
    if spec.filters:
        filterset = _filterset_name(entity_name)
        parts["filters"] = await _call(
            zeeb_agents.create_filterset,
            app,
            entity_name,
            spec.filters,
            project_root=project_root,
            exists_ok=True,
        )

    viewset_kwargs: dict[str, Any] = {
        "operations": list(spec.operations),
        "read_only": spec.read_only,
        "if_exists": "skip",
    }
    permission = _resource_permission(spec, owned=owned)
    if permission is not None:
        viewset_kwargs["permission"] = permission
    if spec.ownership is not None:  # owned
        viewset_kwargs["owner_field"] = spec.ownership.field
        viewset_kwargs["owner_scoped_reads"] = _scope_reads(spec)
    if spec.search_fields:
        viewset_kwargs["search_fields"] = list(spec.search_fields)
    if spec.ordering_fields:
        viewset_kwargs["ordering_fields"] = list(spec.ordering_fields)
    if spec.query_fields is not None:
        viewset_kwargs["query_fields"] = list(spec.query_fields)
    if spec.pagination:
        viewset_kwargs["pagination"] = spec.pagination
    if filterset:
        viewset_kwargs["filterset"] = filterset
    parts["endpoint"] = await _call(
        zeeb_agents.create_viewset, app, entity_name, project_root=project_root, **viewset_kwargs
    )

    parts["route"] = await _call(
        zeeb_agents.register_route,
        app,
        entity_name,
        url_prefix=spec.prefix,
        if_exists="skip",
        project_root=project_root,
    )

    if spec.workflow:
        status_field = spec.workflow.field
        for transition in spec.workflow.transitions:
            parts[f"transition:{transition.name}"] = await _call(
                zeeb_agents.add_viewset_action,
                app,
                entity_name,
                transition.name,
                if_exists="skip",
                project_root=project_root,
                **_transition_payload(entity_name, status_field, transition),
            )

    for action in spec.actions:
        parts[f"action:{action.name}"] = await _action_result(
            app, entity_name, action, project_root
        )

    return _composite(f"Exposed {app}.{entity_name}", parts, present="created", missing="skipped")


async def _action_result(
    app: str, entity_name: str, action: FunctionSpec, project_root: Path | None
) -> OpResult:
    return await _call(
        zeeb_agents.add_viewset_action,
        app,
        action.entity or entity_name,
        action.name,
        detail=action.detail,
        methods=list(action.methods or ["post"]),
        body=action.body or "return {}",
        permission=_function_permission(action),
        request_schema=action.request_schema,
        response_schema=action.response_schema,
        imports=list(action.imports) or None,
        if_exists="skip",
        project_root=project_root,
    )


def _function_permission(function: FunctionSpec) -> str | None:
    if function.permission:
        return function.permission
    return {
        "anyone": "AllowAny",
        "authenticated": "IsAuthenticated",
        "owner": "IsOwner",
        "admin": "IsAdminUser",
    }.get(function.actor or "")


async def update_resource(
    app: str, entity_name: str, changes: dict[str, Any], project_root: Path | None = None
) -> OpResult:
    """Change an exposed resource without re-exposing it."""
    spec = ResourceChanges.model_validate(changes)
    parts: dict[str, OpResult] = {}
    warnings: list[str] = []

    viewset_kwargs: dict[str, Any] = {}
    current, owned = _current_access(
        Path(project_root) if project_root else Path.cwd(), app, entity_name
    )
    permission = _changed_permission(spec, current, owned=owned)
    if permission is not None:
        viewset_kwargs["permission"] = permission
    if spec.search_fields is not None:
        viewset_kwargs["search_fields"] = list(spec.search_fields)
    if spec.ordering_fields is not None:
        viewset_kwargs["ordering_fields"] = list(spec.ordering_fields)
    if spec.query_fields is not None:
        viewset_kwargs["query_fields"] = list(spec.query_fields)
    if spec.pagination is not None:
        viewset_kwargs["pagination"] = spec.pagination
    if viewset_kwargs:
        parts["endpoint"] = await _call(
            zeeb_agents.update_viewset,
            app,
            entity_name,
            project_root=project_root,
            status="updated",
            **viewset_kwargs,
        )
    if spec.ownership is not None:
        # zeebpy's update_viewset cannot restate ownership: the owner field is
        # woven into the generated queryset and perform_create, which only
        # create_viewset writes. Say so rather than reporting a change that did
        # not happen.
        warnings.append(
            f"Ownership on {app}.{entity_name} was not changed — "
            "zeebpy can only set it when the endpoint is generated. "
            "Unexpose and expose the resource again to apply it."
        )

    for field_name in spec.expose_fields:
        parts[f"expose:{field_name}"] = await _call(
            zeeb_agents.sync_serializer_field,
            app,
            entity_name,
            field_name,
            present=True,
            project_root=project_root,
            status="updated",
        )
    for field_name in spec.hide_fields:
        parts[f"hide:{field_name}"] = await _call(
            zeeb_agents.sync_serializer_field,
            app,
            entity_name,
            field_name,
            present=False,
            project_root=project_root,
            status="updated",
        )
    if spec.read_only_fields is not None:
        parts["representation"] = await _call(
            zeeb_agents.update_serializer,
            app,
            entity_name,
            read_only_fields=list(spec.read_only_fields),
            project_root=project_root,
            status="updated",
        )
    if spec.filters is not None:
        parts["filters"] = await set_filters(app, entity_name, spec.filters, project_root)
        warnings.append(
            f"FilterSet {_filterset_name(entity_name)} was written, "
            "but binding it to an endpoint that had none needs the endpoint regenerated."
        )

    transitions = list(spec.add_transitions)
    status_field = spec.workflow_field
    if spec.workflow:
        transitions = [*spec.workflow.transitions, *transitions]
        status_field = spec.workflow.field
    for transition in transitions:
        parts[f"transition:{transition.name}"] = await _call(
            zeeb_agents.add_viewset_action,
            app,
            entity_name,
            transition.name,
            if_exists="skip",
            project_root=project_root,
            **_transition_payload(entity_name, status_field or "status", transition),
        )

    if not parts:
        return OpResult(
            success=True, message="Nothing to change", status="skipped", warnings=warnings
        )
    result = _composite(f"Updated {app}.{entity_name}", parts, present="updated", missing="skipped")
    result.warnings.extend(warnings)
    return result


async def unexpose_resource(
    app: str, entity_name: str, project_root: Path | None = None
) -> OpResult:
    """Take the resource off the API, leaving the entity and its table alone.

    Order matters and is not cosmetic: the route refers to the viewset and the
    viewset to the serializer, so removing them the other way round leaves the
    app importing something that is gone — which breaks every endpoint in it,
    not just this one.
    """
    parts = {
        "route": await _call(
            zeeb_agents.unregister_route,
            app,
            entity_name,
            project_root=project_root,
            status="removed",
            absent=True,
        ),
        "endpoint": await _call(
            zeeb_agents.delete_viewset,
            app,
            entity_name,
            project_root=project_root,
            status="removed",
            absent=True,
        ),
        "representation": await _call(
            zeeb_agents.delete_serializer,
            app,
            entity_name,
            project_root=project_root,
            status="removed",
            absent=True,
        ),
    }
    return _composite(f"Unexposed {app}.{entity_name}", parts, present="removed", missing="absent")


# ---------------------------------------------------------------------------
# filters
# ---------------------------------------------------------------------------


async def set_filters(
    app: str,
    entity_name: str,
    filters: dict[str, list[str]],
    project_root: Path | None = None,
) -> OpResult:
    """Make the entity's FilterSet filter by exactly *filters*; none at all removes it.

    ``created``, ``updated``, ``removed``, ``skipped`` when it is so already and
    ``absent`` when there is none to remove. ``data.previous`` is what it
    filtered by. What else is in the class stays, and the endpoint is not
    touched: one that has the FilterSet goes on with the new filters. One that
    code still uses is not removed: ``skipped``, and a warning names the code.
    """
    result = await _call(
        zeeb_agents.set_filterset, app, entity_name, dict(filters), project_root=project_root
    )
    if result.error_code == "filterset_in_use":
        return OpResult(
            success=True,
            message=result.message,
            status="skipped",
            warnings=[f"{result.message}. It stays."],
            data=result.data,
        )
    if result.success:
        action = str((result.data or {}).get("action"))
        result.status = "updated" if action == "replaced" else action
        if action == "skipped" and not filters:
            result.status = "absent"
    return result


# ---------------------------------------------------------------------------
# core — migrations, inspection
# ---------------------------------------------------------------------------


async def make_migrations(name: str | None = None, project_root: Path | None = None) -> OpResult:
    """Autodetect a migration from the models on disk.

    zeebpy drops the project modules an earlier call imported before detecting,
    so a second call in one process sees the models as they are now. A field
    removed and one shaped like it added comes back under ``possible_renames``:
    the migration drops the old column, and ``zeeb_migrate`` holds it back.
    """
    result = await _call(zeeb_agents.make_migrations, name=name, project_root=project_root)
    if result.success:
        data = result.data or {}
        created = data.get("migration") or data.get("name") or data.get("created")
        result.data = {**data, "created": created, "warning": data.get("warning")}
        if not created:
            result.status = "skipped"
    return result


# ---------------------------------------------------------------------------
# renames
# ---------------------------------------------------------------------------


async def rename_field(
    app: str, entity_name: str, old_name: str, new_name: str, project_root: Path | None = None
) -> OpResult:
    """Rename the field in models.py and the serializer, viewset and filterset naming it."""
    return await _call(
        zeeb_agents.rename_field,
        app,
        entity_name,
        old_name,
        new_name,
        project_root=project_root,
        status="updated",
    )


async def make_migrations_with_renames(
    name: str | None = None, project_root: Path | None = None
) -> OpResult:
    """Autodetect a migration that renames the columns :func:`make_migrations` would drop."""
    result = await _call(
        zeeb_agents.make_migrations, name=name, project_root=project_root, accept_renames=True
    )
    if result.success:
        data = result.data or {}
        created = data.get("migration") or data.get("name") or data.get("created")
        result.data = {
            **data,
            "created": created,
            "warning": data.get("warning"),
            "renamed": data.get("renamed") or [],
        }
        if not created:
            result.status = "skipped"
    return result


async def run_migrations(target: str | None = None, project_root: Path | None = None) -> OpResult:
    """Apply the pending migrations, up to *target* if given; nothing pending is ``skipped``."""
    result = await _call(
        zeeb_agents.run_migrations, target=target, project_root=project_root, status="updated"
    )
    if result.success:
        data = result.data or {}
        applied = data.get("applied") or data.get("migrations") or []
        result.data = {**data, "applied": list(applied)}
        if not applied:
            result.status = "skipped"
    return result


async def check_code(paths: list[str] | None = None, project_root: Path | None = None) -> OpResult:
    """Syntax-check and import the code (or *paths*); ``data["errors"]`` lists what failed."""
    result = await _call(zeeb_agents.check_code, paths, project_root=project_root, status="skipped")
    if result.success:
        data = result.data or {}
        result.data = {**data, "errors": list(data.get("errors") or [])}
    return result


async def type_check_profile(project_root: Path | None = None) -> dict[str, Any]:
    """What a host needs to run a type checker over the project; an optional hook.

    Not a port operation: it returns a plain dict and changes nothing. ``exclude`` lists
    directories, relative to the project, whose code is generated and not worth
    checking. ``packages`` are the import names that have to resolve for a result to
    mean anything. ``runtime_attributes`` are the attributes zeebpy adds to the project's
    models while it builds them, which no annotation can declare: an "unknown attribute"
    error on one of them is not a mistake.

    The names come from the models themselves, so the project is imported, as its files
    are now. One that cannot be imported raises.
    """
    root = require_project_root(project_root)
    async with project_scope(root):
        names = await asyncio.to_thread(_runtime_attributes, root)
    return {
        "exclude": ["migrations"],
        "packages": ["zeeb_orm", "zeeb_api"],
        "runtime_attributes": names,
    }


def _runtime_attributes(root: Path) -> list[str]:
    """The names building the project's models put on them, sorted.

    ``<foreign key>_id``, the reverse accessor of every relation from or to one of the
    project's models (the framework's own point at its user model), and the check and
    filter methods generated from permission rules.
    """
    from zeeb_orm.exceptions import ModelRegistrationError
    from zeeb_orm.migrations.cli import _register_models
    from zeeb_orm.models.base import _model_registry
    from zeeb_orm.models.relations import related_accessor_name

    forget_loaded_project_code(root)
    try:
        _register_models(root)
    except SystemExit as exc:
        # Raised by the project's code; it must not end the host's process.
        raise ModelRegistrationError(
            f"The project's code called exit({exc.code!r}) while it was imported"
        ) from exc

    def is_the_projects(model: Any) -> bool:
        module = model.__module__
        return _is_project_module(module, sys.modules.get(module), root)

    names: set[str | None] = set()
    for model in list(_model_registry.values()):
        own = is_the_projects(model)
        if own:
            names.update(f"{field.name}_id" for field in model._fk_fields)
            for rule in model._permission_rules:
                kind = rule.removesuffix("_permission")
                names.update({f"check_{kind}_permission", f"get_{kind}_filter"})
        relations: list[Any] = [*model._fk_fields, *model._m2m_fields]
        for relation in relations:
            try:
                reaches_project = own or is_the_projects(relation.get_target_model())
            except Exception:
                continue  # an unresolved target gets no accessor either
            if reaches_project:
                names.add(related_accessor_name(relation, model))
    return sorted(name for name in names if name)


# ---------------------------------------------------------------------------
# core — the one read
# ---------------------------------------------------------------------------

#: ``fields.CharField(..., choices=...)`` — a zeebpy enum, which the native type
#: alone cannot distinguish from a plain string column.
_ENUM_FIELD_RE = re.compile(r"^\s*(\w+)\s*=\s*fields\.\w+\((?=[^)]*choices\s*=)", re.MULTILINE)
#: ``title = fields.CharField(`` — where a field's declaration begins; its
#: arguments run to the matching parenthesis, which may be lines away.
_FIELD_DECLARATION_RE = re.compile(r"^\s*(\w+)\s*=\s*fields\.(\w+)\(", re.MULTILINE)
#: An argument that makes a ``create()`` complete without the field. The same
#: rule zeebpy's test generator applies to a spec, so that tests regenerated
#: from the snapshot put the same fields in a payload as the build's did.
_OPTIONAL_ARGUMENT_RE = re.compile(
    r"\b(?:null|blank|auto_now|auto_now_add)\s*=\s*True\b|\bdefault\s*="
)
_CLASS_RE = re.compile(r"^class\s+(\w+)\b.*$", re.MULTILINE)


def _class_source(source: str, class_name: str) -> str:
    """The body of ``class <class_name>`` in *source*: to the next class, or the end."""
    starts = [match for match in _CLASS_RE.finditer(source) if match.group(1) == class_name]
    if not starts:
        return ""
    begin = starts[0].end()
    following = _CLASS_RE.search(source, begin)
    return source[begin : following.start() if following else len(source)]


def _field_requiredness(class_source: str) -> dict[str, bool]:
    """``{field: a create must supply it}`` for every field one model declares.

    Read off each declaration's arguments: a nullable, blankable, defaulted or
    auto-stamped field, and a many-to-many, are complete without a value. The
    native type map alone cannot say this, and a snapshot that did not carry
    it was read as "nothing is required" — so a change's regenerated tests
    created every entity with no fields at all.
    """
    required: dict[str, bool] = {}
    for match in _FIELD_DECLARATION_RE.finditer(class_source):
        name, native = match.group(1), match.group(2)
        depth, end = 1, match.end()
        while end < len(class_source) and depth:
            depth += {"(": 1, ")": -1}.get(class_source[end], 0)
            end += 1
        arguments = class_source[match.end() : end - 1]
        required[name] = native != "ManyToManyField" and not _OPTIONAL_ARGUMENT_RE.search(arguments)
    return required


#: ``author = fields.ForeignKey("blog.User", ...)`` — the relation's target.
_RELATION_TARGET_RE = re.compile(
    r"^\s*(\w+)\s*=\s*fields\.(?:ForeignKey|OneToOneField|ManyToManyField)\(\s*[\"']([\w.]+)[\"']",
    re.MULTILINE,
)
#: The name of every ``@action``-decorated method, with the class it sits in.
_VIEWSET_CLASS_RE = re.compile(r"^class\s+(\w+)ViewSet\b", re.MULTILINE)
_VIEWSET_NAME_RE = re.compile(r"(\w+)ViewSet$")
_ACTION_RE = re.compile(r"@action\([^)]*\)\s*(?:async\s+)?def\s+(\w+)", re.DOTALL)
_PERMISSION_RE = re.compile(r"permission_classes\s*=\s*\[([^\]]*)\]")


class _Sources:
    """The project's ``apps/<app>/<file>`` sources, each read once per snapshot.

    A file that cannot be read is empty.
    """

    def __init__(self, root: Path) -> None:
        self._root = root
        self._texts: dict[tuple[str, str], str] = {}
        self._viewsets: dict[str, dict[str, str]] = {}

    def text(self, app: str, filename: str) -> str:
        key = (app, filename)
        if key not in self._texts:
            try:
                self._texts[key] = (self._root / "apps" / app / filename).read_text(
                    encoding="utf-8"
                )
            except OSError:
                self._texts[key] = ""
        return self._texts[key]

    def viewset(self, app: str, entity: str) -> str:
        """The source of *entity*'s ViewSet class in *app*'s ``views.py``."""
        if app not in self._viewsets:
            self._viewsets[app] = _viewset_bodies(self.text(app, "views.py"))
        return self._viewsets[app].get(entity, "")


def _viewset_bodies(text: str) -> dict[str, str]:
    """``entity -> the source of its ViewSet class``, as the module defines it.

    A class written out in a string or a comment is none, and what a comment or
    a docstring inside the class says is blanked: only code tells what the
    resource permits. A file that does not parse is split on what looks like a
    class.
    """
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return _viewset_bodies_by_pattern(text)
    code = _without_remarks(text, tree)
    return {
        match.group(1): "".join(code[node.lineno - 1 : node.end_lineno])
        for node in tree.body
        if isinstance(node, ast.ClassDef) and (match := _VIEWSET_NAME_RE.match(node.name))
    }


def _without_remarks(text: str, tree: ast.Module) -> list[str]:
    """The lines of *text*, its comments and its strings that stand alone (docstrings) blanked."""
    # Split as the tokenizer counts lines: a form feed or U+2028 in a string ends none.
    lines = io.StringIO(text).readlines()
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type == tokenize.COMMENT:
            row, column = token.start
            lines[row - 1] = lines[row - 1][:column] + "\n"
    alone = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    ]
    # The last first: what is blanked moves only what stands behind it.
    for node in sorted(alone, key=lambda node: (node.lineno, node.col_offset), reverse=True):
        if isinstance(node.value, str) and node.end_lineno and node.end_col_offset:
            # What stands beside it on its first and last line stays; the offsets count bytes.
            before = lines[node.lineno - 1].encode()[: node.col_offset].decode()
            after = lines[node.end_lineno - 1].encode()[node.end_col_offset :].decode()
            for row in range(node.lineno, node.end_lineno):
                lines[row - 1] = "\n"
            lines[node.end_lineno - 1] = f"{before}''{after}"
    return lines


def _viewset_bodies_by_pattern(text: str) -> dict[str, str]:
    bodies: dict[str, str] = {}
    matches = list(_VIEWSET_CLASS_RE.finditer(text))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        bodies[match.group(1)] = text[match.start() : end]
    return bodies


def _settings(root: Path) -> tuple[dict[str, Any], Problem | None]:
    """The project's settings, and the problem that kept them from loading (``({}, problem)``).

    Without them the snapshot knows no API prefix, no user model and no
    resource's full path; saying so is the difference between a broken
    settings module and a project that has none of those.
    """
    try:
        settings = load_project_settings(root)
        error = getattr(settings, "load_error", None)
    except Exception as exc:
        settings, error = None, f"{type(exc).__name__}: {exc}"
    if not error:
        return dict(settings or {}), None
    # Not the loader's defaults either: they would read as the project's own.
    return {}, Problem(
        code="settings_unreadable",
        message=f"The project's settings did not load ({error}); "
        "the API prefix, the user model and the resources' paths are unknown until they do.",
    )


def _problems_from_warnings(warnings: list[str]) -> list[Problem]:
    """zeebpy states its wiring gaps in prose; the port states them as data.

    The prose is what an agent used to have to parse (diagnose literally
    regex-matched ``create_app('x')`` back out of it). Each one becomes a coded
    problem with a ``change_feature`` operation the caller can send back
    unmodified.
    """
    problems: list[Problem] = []
    for message in warnings:
        app_match = re.search(r"[Aa]pp '([\w.]+)'", message)
        app = app_match.group(1) if app_match else None
        if "not in INSTALLED_APPS" in message:
            code = "app_not_installed"
        elif "router is not included" in message or "it 404s" in message:
            code = "endpoint_not_served"
        elif "is registered" in message and "times" in message:
            code = "duplicate_prefix"
        elif "JWTAuthMiddleware" in message:
            code = "auth_middleware_missing"
        elif "CORSMiddleware" in message and "not in" in message:
            code = "cors_middleware_missing"
        elif "CORS_ALLOW_ORIGINS is empty" in message:
            code = "cors_origins_empty"
        elif "pending migration" in message:
            code = "migrations_pending"
        else:
            code = "wiring_gap"
        fix: dict[str, Any] | None = None
        if code in ("app_not_installed", "endpoint_not_served") and app:
            fix = {"operation": "ensure_app", "app": app}
        elif code == "migrations_pending":
            fix = {"operation": "run_migrations"}
        elif code == "auth_middleware_missing":
            fix = {"operation": "configure_auth"}
        problems.append(Problem(code=code, message=message, app=app, fix=fix))
    return problems


def _entity_snapshots(sources: _Sources, data: dict[str, Any]) -> list[EntitySnapshot]:
    exposed_entities = {
        (ep["app"], str(ep.get("viewset", "")).removesuffix("ViewSet"))
        for ep in data.get("endpoints") or []
    }
    entities: list[EntitySnapshot] = []
    for model in data.get("models") or []:
        app, name = model["app"], model["model"]
        source = sources.text(app, "models.py")
        enums = set(_ENUM_FIELD_RE.findall(source))
        targets = dict(_RELATION_TARGET_RE.findall(source))
        required = _field_requiredness(_class_source(source, name))
        fields = []
        for field_name, native in (model.get("field_types") or {}).items():
            neutral = _NEUTRAL_BY_NATIVE.get(native)
            if neutral == "string" and field_name in enums:
                neutral = "enum"
            fields.append(
                FieldSnapshot(
                    name=field_name,
                    type=neutral,
                    native_type=native,
                    required=required.get(field_name),
                    target=targets.get(field_name) if neutral == "relation" else None,
                )
            )
        entities.append(
            EntitySnapshot(
                app=app, name=name, fields=fields, exposed=(app, name) in exposed_entities
            )
        )
    return entities


def _resource_snapshots(
    sources: _Sources, data: dict[str, Any], api_prefix: str
) -> list[ResourceSnapshot]:
    resources: list[ResourceSnapshot] = []
    for endpoint in data.get("endpoints") or []:
        app = endpoint["app"]
        entity = str(endpoint.get("viewset", "")).removesuffix("ViewSet")
        prefix = str(endpoint.get("prefix") or "").strip("/")
        body = sources.viewset(app, entity)
        permission_match = _PERMISSION_RE.search(body)
        permissions = (
            [
                part.strip().split(".")[-1]
                for part in permission_match.group(1).split(",")
                if part.strip()
            ]
            if permission_match
            else []
        )
        resources.append(
            ResourceSnapshot(
                app=app,
                entity=entity,
                prefix=prefix,
                path=f"{api_prefix.rstrip('/')}/{prefix}",
                served=bool(endpoint.get("served", True)),
                authentication=_authentication_of(permissions),
                permissions=permissions,
                actions=_ACTION_RE.findall(body),
            )
        )
    return resources


async def _function_snapshots(
    apps: list[AppSnapshot], resources: list[ResourceSnapshot], project_root: Path | None
) -> list[FunctionSnapshot]:
    functions: list[FunctionSnapshot] = []
    for app in apps:
        for kind, operation, key in (
            ("hook", zeeb_agents.list_signal_receivers, "receivers"),
            ("task", zeeb_agents.list_tasks, "tasks"),
            ("rule", zeeb_agents.list_permission_classes, "permission_classes"),
        ):
            listed = await _call(operation, app.name, project_root=project_root)
            for item in (listed.data or {}).get(key) or []:
                name = (
                    item.get("name") or item.get("function") or item.get("class_name")
                    if isinstance(item, dict)
                    else item
                )
                if name:
                    functions.append(
                        FunctionSnapshot(
                            app=app.name,
                            name=str(name),
                            kind=kind,
                            entity=(item or {}).get("model") if isinstance(item, dict) else None,
                        )
                    )
    for resource in resources:
        functions.extend(
            FunctionSnapshot(app=resource.app, name=action, kind="action", entity=resource.entity)
            for action in resource.actions
        )
    return functions


def _migration_state(data: dict[str, Any]) -> MigrationState:
    migration_data = data.get("migrations") or {}
    return MigrationState(
        available=bool(migration_data.get("available", True)),
        migrations=[
            *(
                MigrationEntry(name=name, applied=True)
                for name in migration_data.get("applied") or []
            ),
            *(
                MigrationEntry(name=name, applied=False)
                for name in migration_data.get("pending") or []
            ),
        ],
    )


async def describe_project(project_root: Path | None = None) -> OpResult:
    """One computed snapshot of the project, in the port's own vocabulary."""
    root = Path(project_root) if project_root else Path.cwd()
    base = await _call(zeeb_agents.describe_project, project_root=project_root)
    if not base.success:
        return base
    data = base.data or {}
    settings, settings_problem = _settings(root)
    api_prefix = str(settings.get("API_PREFIX") or "")
    # Read on the event loop: a snapshot reads a handful of small source files once each.
    sources = _Sources(root)

    apps = [
        AppSnapshot(
            name=app["name"],
            installed=bool(app.get("installed")),
            served=bool(app.get("urls_included")),
        )
        for app in data.get("apps") or []
    ]
    entities = _entity_snapshots(sources, data)
    resources = _resource_snapshots(sources, data, api_prefix)
    functions = await _function_snapshots(apps, resources, project_root)
    middleware = data.get("middleware") or {}
    auth = AuthState(
        configured=bool(middleware.get("auth")),
        user_model=settings.get("AUTH_USER_MODEL"),
        providers=sorted(settings.get("OAUTH_PROVIDERS") or {}),
    )
    problems = _problems_from_warnings(list(data.get("warnings") or []))
    if settings_problem is not None:
        problems.append(settings_problem)

    snapshot = ProjectSnapshot(
        apps=apps,
        entities=entities,
        resources=resources,
        functions=functions,
        auth=auth,
        migrations=_migration_state(data),
        problems=problems,
        vocabulary=Vocabulary(
            field_types=list(NEUTRAL_FIELD_TYPES),
            permission_classes=sorted(VIEWSET_PERMISSIONS),
            endpoint_permission_classes=sorted(VIEWSET_PERMISSIONS - ROUTE_PERMISSIONS_REFUSED),
            pagination_styles=sorted(set(PAGINATION_ALIASES)),
            oauth_providers=sorted(KNOWN_OAUTH_PROVIDERS),
            rule_logic=sorted(set(_LOGIC_PRESETS) | set(RULE_LOGIC_PRESETS)),
        ),
        api_prefix=api_prefix,
    )
    return OpResult(
        success=True,
        message=f"{len(apps)} app(s), {len(entities)} entity(ies), {len(resources)} resource(s)",
        status="skipped",
        data=snapshot.model_dump(),
    )


# ---------------------------------------------------------------------------
# functions
# ---------------------------------------------------------------------------


async def define_function(
    app: str, function: dict[str, Any], project_root: Path | None = None
) -> OpResult:
    """Create the declared function, or replace the body of one that exists.

    The port's ``define_function`` is an upsert; zeebpy splits that into a
    create that refuses a duplicate and an edit that refuses a stranger, so the
    upsert is spelled here: create skip-idempotently, and when the create found
    one already there, rewrite its body if the caller supplied one.
    """
    spec = FunctionSpec.model_validate(function)
    if spec.kind == "action":
        result = await _action_result(app, spec.entity or "", spec, project_root)
    elif spec.kind == "endpoint":
        result = await _call(
            zeeb_agents.create_route,
            app,
            spec.path,
            spec.method or "get",
            spec.name,
            body=spec.body,
            imports=list(spec.imports) or None,
            permission=_function_permission(spec),
            if_exists="skip",
            project_root=project_root,
        )
        if result.success and (result.data or {}).get("guard_changed"):
            result.status = "updated"
    elif spec.kind == "hook":
        result = await _call(
            zeeb_agents.create_signal_receiver,
            app,
            spec.trigger,
            spec.entity,
            spec.name,
            project_root=project_root,
        )
    elif spec.kind == "task":
        result = await _call(
            zeeb_agents.create_task,
            app,
            spec.name,
            schedule=spec.schedule,
            project_root=project_root,
        )
    else:
        result = await _call(
            zeeb_agents.create_permission_class,
            app,
            spec.name,
            logic=spec.logic or "deny_all",
            project_root=project_root,
        )

    if not result.success or not spec.body:
        return result
    if result.status in ("skipped", "updated") or spec.kind == "hook":
        # A hook's create only scaffolds a pass-body, so a declared body is
        # always an edit; for the rest, only a pre-existing one needs rewriting.
        edited = (
            await _call(
                zeeb_agents.edit_signal_receiver,
                app,
                spec.name,
                spec.body,
                project_root=project_root,
                status="updated",
            )
            if spec.kind == "hook"
            else await _call(
                zeeb_agents.edit_function,
                app,
                spec.name,
                spec.body,
                kind=spec.kind,
                entity=spec.entity,
                imports=list(spec.imports) or None,
                project_root=project_root,
                status="updated",
            )
        )
        if edited.success:
            return edited
        result.warnings.append(f"Body not applied to {spec.kind} '{spec.name}': {edited.message}")
    return result


async def remove_function(
    app: str,
    name: str,
    kind: str,
    entity: str | None = None,
    project_root: Path | None = None,
) -> OpResult:
    """Remove a function of any kind (hook, task, action, …); one already gone is ``absent``."""
    if kind == "hook":
        return await _call(
            zeeb_agents.delete_signal_receiver,
            app,
            name,
            project_root=project_root,
            status="removed",
            absent=True,
        )
    if kind == "task":
        return await _call(
            zeeb_agents.delete_task,
            app,
            name,
            project_root=project_root,
            status="removed",
            absent=True,
        )
    result = await _call(
        zeeb_agents.delete_function,
        app,
        name,
        kind=kind,
        entity=entity,
        project_root=project_root,
        status="removed",
        absent=True,
    )
    # zeebpy reports "it was already gone" as a success carrying
    # ``removed: False`` rather than an error code, so the port's ``absent``
    # has to be read off the payload as well as off the failure path.
    if result.success and (result.data or {}).get("removed") is False:
        result.status = "absent"
    return result


# ---------------------------------------------------------------------------
# tests
# ---------------------------------------------------------------------------


async def generate_tests(
    app: str,
    resources: list[dict[str, Any]],
    filename: str | None = None,
    overwrite: bool = False,
    project_root: Path | None = None,
) -> OpResult:
    """Write tests for ``[{"entity": EntitySpec, "resource": ResourceSpec|None}]``.

    zeebpy's generator wants a descriptor per entity carrying the *compiled*
    fields and the resolved permission classes, because the tests it writes
    assert the real status codes an anonymous request gets. Building that from
    the neutral pair is this adapter's job.
    """
    existing = await _existing_models(project_root)
    descriptors: list[dict[str, Any]] = []
    for item in resources:
        entity = EntitySpec.model_validate(item["entity"])
        raw_resource = item.get("resource")
        resource = ResourceSpec.model_validate(raw_resource) if raw_resource else None
        native, problems, _ = _compile_fields(entity.fields, app, [entity.name], existing)
        if problems:
            return _field_problem_result(problems)
        owned = bool(resource and resource.ownership)
        permission = _resource_permission(resource, owned=owned) if resource else None
        descriptor: dict[str, Any] = {
            "name": entity.name,
            "exposed": resource is not None,
            "authentication": resource.authentication if resource else None,
            "permission": [permission] if isinstance(permission, str) else list(permission or []),
            "operations": list(resource.operations) if resource else [],
            "prefix": (resource.prefix or pluralize(entity.name.lower())) if resource else None,
            "fields": _with_timestamps(entity, native),
            "unique_together": [list(group) for group in entity.unique_together],
        }
        if resource and resource.workflow:
            descriptor["workflow"] = {
                "field": resource.workflow.field,
                "initial": resource.workflow.initial,
                "transitions": [
                    {
                        "name": transition.name,
                        "from_states": list(transition.from_states),
                        "to": transition.to,
                        "permission": transition.permission,
                    }
                    for transition in resource.workflow.transitions
                ],
            }
        descriptors.append(descriptor)
    # zeebpy rewrites the target whenever ``overwrite`` is set, identical or
    # not, so what it was is kept to tell a real rewrite from a no-op one.
    target = (Path(project_root) if project_root else Path.cwd()) / (
        filename or f"tests/test_{app}_generated.py"
    )
    before = _read_text_or_none(target) if overwrite else None
    result = await _call(
        zeeb_agents.generate_tests,
        app,
        descriptors,
        filename=filename,
        overwrite=overwrite,
        project_root=project_root,
    )
    if result.success:
        data = result.data or {}
        created = [
            path
            for path in (data.get("created") or data.get("files") or [])
            if isinstance(path, str)
        ]
        unchanged = before is not None and _read_text_or_none(target) == before
        rewritten = (
            []
            if unchanged
            else [path for path in data.get("overwritten") or [] if isinstance(path, str)]
        )
        written = list(dict.fromkeys([*created, *rewritten]))
        result.files = written
        if not written:
            result.status = "skipped"
        elif not created:
            result.status = "updated"
    return result


def _read_text_or_none(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


async def run_tests(path: str | None = None, project_root: Path | None = None) -> OpResult:
    """Run the project's tests, or those under *path*."""
    return await _call(zeeb_agents.run_tests, path, project_root=project_root, status="skipped")


# ---------------------------------------------------------------------------
# auth
# ---------------------------------------------------------------------------


async def configure_auth(auth: dict[str, Any], project_root: Path | None = None) -> OpResult:
    """Bring the project's authentication to the declared state, idempotently."""
    spec = AuthSpec.model_validate(auth)
    unknown = [p.provider for p in spec.providers if p.provider not in KNOWN_OAUTH_PROVIDERS]
    if unknown:
        from difflib import get_close_matches

        return _fail(
            f"unknown OAuth provider(s) {unknown}; this framework supports "
            f"{', '.join(sorted(KNOWN_OAUTH_PROVIDERS))}",
            "invalid_input",
            get_close_matches(unknown[0], list(KNOWN_OAUTH_PROVIDERS), n=3, cutoff=0.4),
        )

    parts: dict[str, OpResult] = {}
    warnings: list[str] = []
    next_env: list[str] = []

    if spec.user_model:
        model = spec.user_model
        root = Path(project_root) if project_root else Path.cwd()
        configured = _settings(root)[0].get("AUTH_USER_MODEL")
        if configured:
            warnings.append(
                f"AUTH_USER_MODEL is already {configured!r}; "
                "the declared user model was not created."
            )
        else:
            status = await _call(zeeb_agents.get_migration_status, project_root=project_root)
            if any(
                "user" in str(name).lower() for name in (status.data or {}).get("applied") or []
            ):
                warnings.append(
                    "Migrations for the built-in user model are already applied — "
                    "swapping the user model now would need a manual data migration, "
                    "so it was not created."
                )
            else:
                parts["app"] = await create_app(model.app, project_root=project_root)
                existing = await _existing_models(project_root)
                native, problems, _ = _compile_fields(
                    model.extra_fields, model.app, [model.model_name], existing
                )
                if problems:
                    return _field_problem_result(problems)
                parts["user_model"] = await _call(
                    zeeb_agents.create_user_model,
                    model.app,
                    model_name=model.model_name,
                    extra_fields=native or None,
                    project_root=project_root,
                )

    if spec.password:
        parts["password"] = await _call(
            zeeb_agents.setup_auth,
            enable_registration=spec.registration,
            url_prefix=spec.url_prefix,
            access_token_minutes=spec.access_token_minutes,
            refresh_token_days=spec.refresh_token_days,
            project_root=project_root,
        )

    for provider in spec.providers:
        result = await _call(
            zeeb_agents.setup_oauth,
            provider.provider,
            client_id_env=provider.client_id_env,
            client_secret_env=provider.client_secret_env,
            scopes=list(provider.scopes) if provider.scopes else None,
            redirect_uri=provider.redirect_uri,
            project_root=project_root,
        )
        parts[f"oauth:{provider.provider}"] = result
        next_env.extend(
            (result.data or {}).get("env_vars") or (result.data or {}).get("required_env") or []
        )

    for user in spec.users:
        parts[f"user:{user.email}"] = await _create_user(user, project_root)

    if not parts:
        return OpResult(
            success=True, message="Nothing to configure", status="skipped", warnings=warnings
        )
    result = _composite("Configured authentication", parts, present="updated", missing="skipped")
    result.warnings.extend(warnings)
    result.data = {**(result.data or {}), "next_env": sorted(dict.fromkeys(next_env))}
    return result


# ---------------------------------------------------------------------------
# users
# ---------------------------------------------------------------------------


async def _create_user(user: UserSpec, project_root: Path | None) -> OpResult:
    result = await _call(
        zeeb_agents.create_user,
        user.email,
        user.password,
        is_staff=user.staff or user.superuser,
        is_superuser=user.superuser,
        project_root=project_root,
    )
    if not result.success and result.error_code in ("already_exists", "duplicate"):
        return OpResult(success=True, message=f"User {user.email} already exists", status="skipped")
    return result


async def create_user(user: dict[str, Any], project_root: Path | None = None) -> OpResult:
    """Create a user from a neutral :class:`UserSpec`."""
    return await _create_user(UserSpec.model_validate(user), project_root)


#: Page size for resolving a user id to the email zeebpy looks users up by.
_USER_PAGE = 500


async def _user_key(reference: str, project_root: Path | None) -> str | int:
    """The port's user reference, as something zeebpy can look a user up by.

    zeebpy picks email or primary key by the *type* of the argument: a ``str`` is
    matched against ``email``, anything else against ``id``. The port always
    passes a string, and a zeebpy user's key is a UUID by default — so the id
    ``zeeb_list_users`` returns was looked up as an email, matched nobody, and
    every update or delete by id reported ``absent``. An id is resolved to the
    user's email here; an unknown one stays a string and is reported absent.
    """
    text = str(reference).strip()
    if "@" in text:
        return text
    wanted = text.replace("-", "").lower()
    offset = 0
    while True:
        page = await _call(
            zeeb_agents.list_users, _USER_PAGE, offset, project_root=project_root, status="skipped"
        )
        users = list((page.data or {}).get("users") or []) if page.success else []
        for user in users:
            if str(user.get("id", "")).replace("-", "").lower() == wanted:
                return str(user["email"]) if user.get("email") else _integer_key(text)
        if len(users) < _USER_PAGE:
            return text
        offset += _USER_PAGE


def _integer_key(text: str) -> str | int:
    return int(text) if text.isdigit() else text


async def list_users(
    id: str | None = None,
    limit: int = 50,
    offset: int = 0,
    project_root: Path | None = None,
) -> OpResult:
    """List users a page at a time, or the one user *id* names (``absent`` if none)."""
    if id:
        result = await _call(
            zeeb_agents.get_user,
            await _user_key(id, project_root),
            project_root=project_root,
            status="skipped",
            absent=True,
        )
        if result.success and result.status != "absent":
            result.data = {"users": [result.data], "count": 1}
        return result
    return await _call(
        zeeb_agents.list_users, limit, offset, project_root=project_root, status="skipped"
    )


async def update_user(
    id: str, changes: dict[str, Any], project_root: Path | None = None
) -> OpResult:
    """Change a user's fields and password; a user who is not there is ``absent``."""
    rest = {key: value for key, value in changes.items() if key != "password"}
    password = changes.get("password")
    result = OpResult(success=True, message="Nothing to change", status="skipped")
    if not password and not rest:
        return result
    user = await _user_key(id, project_root)
    # zeebpy's update_user raises a TypeError for a user that is not there, so
    # absence is established first and reported the way delete reports it.
    found = await _call(
        zeeb_agents.get_user, user, project_root=project_root, status="skipped", absent=True
    )
    if not found.success or found.status == "absent":
        return found
    if password:
        result = await _call(
            zeeb_agents.set_user_password,
            user,
            password,
            project_root=project_root,
            status="updated",
            absent=True,
        )
        if not result.success:
            return result
    if rest:
        result = await _call(
            zeeb_agents.update_user,
            user,
            rest,
            project_root=project_root,
            status="updated",
            absent=True,
        )
    return result


async def delete_user(id: str, project_root: Path | None = None) -> OpResult:
    """Delete the user *id* names; one already gone is ``absent``."""
    return await _call(
        zeeb_agents.delete_user,
        await _user_key(id, project_root),
        project_root=project_root,
        status="removed",
        absent=True,
    )


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------


async def get_settings(keys: list[str] | None = None, project_root: Path | None = None) -> OpResult:
    """Read the project's settings, or only *keys*."""
    result = await _call(zeeb_agents.get_settings, project_root=project_root, status="skipped")
    if result.success and keys:
        settings = (result.data or {}).get("settings") or result.data or {}
        result.data = {"settings": {key: settings.get(key) for key in keys}}
    return result


def _settings_file(root: Path) -> Path | None:
    """``<package>/settings.py``, the module a zeebpy project reads its settings from."""
    for item in sorted(root.iterdir()):
        if item.is_dir() and (item / "settings.py").is_file():
            return item / "settings.py"
    return None


def _assignment_of(tree: ast.Module, key: str) -> ast.Assign | ast.AnnAssign | None:
    """The module-level statement that last assigns *key* — the one that wins at import."""
    found: ast.Assign | ast.AnnAssign | None = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == key for target in node.targets
        ):
            found = node
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == key
        ):
            found = node
    return found


async def set_setting(key: str, value: Any, project_root: Path | None = None) -> OpResult:
    """Assign one top-level name in ``settings.py``: replace it, or add it.

    zeebpy's own ``manage_settings`` cannot be the implementation. It writes only
    scalars, only keys that already exist, treats ``value=None`` as a *read*, and
    rewrites the first line of the assignment, so a key whose value spans several
    lines is left half-replaced. The statement is located with :mod:`ast`
    instead and replaced whole, and the value is written as a Python literal.
    """
    if not key.isidentifier() or key in {"True", "False", "None"}:
        return _fail(f"'{key}' is not a setting name", "invalid_input")
    rendered = repr(value)
    try:
        if repr(ast.literal_eval(rendered)) != rendered:
            raise ValueError(rendered)
    except (ValueError, TypeError, SyntaxError):
        return _fail(
            "A setting value must be a string, number, boolean, null, list or object; got "
            f"{type(value).__name__}",
            "invalid_input",
        )
    root = Path(project_root) if project_root else Path.cwd()
    path = _settings_file(root)
    if path is None:
        return _fail("settings.py not found in the project package", "file_not_found")
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return _fail(
            f"settings.py does not parse ({exc.msg}, line {exc.lineno}); fix it first",
            "syntax_error",
        )

    statement = f"{key} = {rendered}"
    node = _assignment_of(tree, key)
    if node is None:
        updated, status = source.rstrip("\n") + f"\n{statement}\n", "created"
    else:
        try:
            # repr, not ==: True == 1, and a setting that is True is not set to 1.
            if node.value is not None and repr(ast.literal_eval(node.value)) == rendered:
                return OpResult(
                    success=True, message=f"{key} is already {rendered}", status="skipped"
                )
        except (ValueError, TypeError, SyntaxError):
            pass  # computed, not a literal — replacing it is the point
        # ast offsets are UTF-8 byte columns, so the splice happens on bytes.
        raw = source.encode("utf-8")
        starts = [0]
        for line in raw.splitlines(keepends=True):
            starts.append(starts[-1] + len(line))
        # ast.parse sets the end positions; typeshed declares them optional.
        assert node.end_lineno is not None and node.end_col_offset is not None
        begin = starts[node.lineno - 1] + node.col_offset
        end = starts[node.end_lineno - 1] + node.end_col_offset
        updated = (raw[:begin] + statement.encode("utf-8") + raw[end:]).decode("utf-8")
        status = "updated"
    try:
        ast.parse(updated)
    except SyntaxError as exc:
        return _fail(
            f"Setting {key} would leave settings.py unparsable ({exc.msg})", "syntax_error"
        )
    path.write_text(updated, encoding="utf-8")
    return OpResult(
        success=True,
        message=f"{'Added' if status == 'created' else 'Set'} {key} in settings.py",
        status=status,
        files=[str(path.relative_to(root))],
        data={"key": key, "value": value},
    )


async def configure_cors(
    origins: list[str],
    methods: list[str] | None = None,
    headers: list[str] | None = None,
    credentials: bool = True,
    project_root: Path | None = None,
) -> OpResult:
    """Set the origins, methods and headers cross-origin requests may use."""
    return await _call(
        zeeb_agents.configure_cors,
        list(origins),
        methods=list(methods) if methods else None,
        allow_credentials=credentials,
        allow_headers=list(headers) if headers else None,
        project_root=project_root,
        status="updated",
    )


async def configure_api(
    throttling: dict[str, Any] | None = None,
    versioning: dict[str, Any] | None = None,
    project_root: Path | None = None,
) -> OpResult:
    """Configure throttling and versioning; the parts not given stay as they are."""
    parts: dict[str, OpResult] = {}
    if throttling is not None:
        parts["throttling"] = await _call(
            zeeb_agents.configure_throttling,
            default_classes=throttling.get("default_classes"),
            rates=throttling.get("rates"),
            project_root=project_root,
            status="updated",
        )
    if versioning is not None:
        parts["versioning"] = await _call(
            zeeb_agents.configure_versioning,
            scheme=versioning.get("scheme", "url"),
            default_version=versioning.get("default_version"),
            allowed_versions=versioning.get("allowed_versions"),
            project_root=project_root,
            status="updated",
        )
    if not parts:
        return OpResult(success=True, message="Nothing to configure", status="skipped")
    return _composite("Configured the API", parts, present="updated", missing="skipped")


# ---------------------------------------------------------------------------
# logs, deploy, data, migrations
# ---------------------------------------------------------------------------


#: The level spellings zeebpy's ``min_level`` accepts, as the port documents them.
_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARN", "WARNING", "ERROR", "CRITICAL", "FATAL"})


async def read_logs(
    lines: int = 200,
    level: str | None = None,
    project_root: Path | None = None,
) -> OpResult:
    """Tail the application log; ``level`` is a minimum severity.

    zeebpy's ``min_level`` keeps each record at that severity or above together
    with its continuation lines (a traceback belongs to its error), which is
    what the port promises. ``level`` on the zeebpy side is an exact-token
    match and is not used here.
    """
    if level:
        normalized = level.strip().upper()
        if normalized not in _LOG_LEVELS:
            return _fail(
                f"Unknown log level '{level}'",
                "invalid_input",
                suggestions=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
            )
        result = await _call(
            zeeb_agents.read_logs,
            lines,
            None,
            project_root=project_root,
            status="skipped",
            min_level=normalized,
        )
        if result.success:
            count = len((result.data or {}).get("lines") or [])
            result.message = f"Read {count} line(s) at {normalized} or above"
        return result
    return await _call(
        zeeb_agents.read_logs, lines, None, project_root=project_root, status="skipped"
    )


async def generate_dockerfile(project_root: Path | None = None) -> OpResult:
    """Write the Dockerfile, or leave one that exists alone (``skipped``).

    An existing Dockerfile is the converged state under ensure semantics, and it
    may be a file the tenant has since edited, so zeebpy is asked to skip it.
    """
    result = await _call(
        zeeb_agents.generate_dockerfile, project_root=project_root, if_exists="skip"
    )
    if result.success and result.status == "skipped":
        result.message = (
            "Dockerfile already exists and was left as is; delete it first to regenerate it."
        )
        result.data = {**(result.data or {}), "path": "Dockerfile"}
    return result


async def generate_requirements(project_root: Path | None = None) -> OpResult:
    """Write the project's ``requirements.txt`` from the installed packages (``pip freeze``)."""
    return await _call(
        zeeb_agents.generate_requirements, project_root=project_root, status="updated"
    )


async def check_production_readiness(project_root: Path | None = None) -> OpResult:
    """Audit for production, with the findings in the port's ``data["checks"]``.

    zeebpy reports ``issues`` and ``passed`` as two lists of sentences; the port
    promises one list of ``{"check", "ok"}`` entries, which is what
    ``zeeb_verify_project``'s security check reads. Without it that check saw no
    findings and passed on every project.
    """
    result = await _call(
        zeeb_agents.check_production_readiness, project_root=project_root, status="skipped"
    )
    if result.success:
        data = result.data or {}
        checks = [{"check": str(issue), "ok": False} for issue in data.get("issues") or []]
        checks += [{"check": str(passed), "ok": True} for passed in data.get("passed") or []]
        result.data = {**data, "checks": checks}
    return result


async def generate_seed_script(
    app: str,
    entities: list[str] | None = None,
    count: int = 5,
    project_root: Path | None = None,
) -> OpResult:
    """Write ``apps/<app>/seed.py`` and say how to run it (``data["run_argv"]``)."""
    output = f"apps/{app}/seed.py"
    result = await _call(
        zeeb_agents.generate_seed_script,
        app,
        models=list(entities) if entities else None,
        count=count,
        output_path=output,
        project_root=project_root,
    )
    if result.success:
        # The host runs the script; how to run it is framework knowledge, so
        # the adapter says. Module-style, because the generated script imports
        # the project package and a plain path run would anchor sys.path wrong.
        result.data = {
            **(result.data or {}),
            "path": output,
            "run_argv": ["python", "-m", f"apps.{app}.seed"],
        }
    return result


async def squash_migrations(
    app: str,
    start: str | None = None,
    end: str | None = None,
    project_root: Path | None = None,
) -> OpResult:
    """Collapse a migration range into one.

    zeebpy keeps a single project-wide migration directory, so *app* cannot
    narrow the range; when the caller does not name one, squash everything
    applied so far, which is the only unambiguous reading.
    """
    if not start or not end:
        status = await _call(zeeb_agents.get_migration_status, project_root=project_root)
        if not status.success:
            return status
        applied = list((status.data or {}).get("applied") or [])
        if len(applied) < 2:
            return OpResult(
                success=True,
                message="Fewer than two migrations to squash",
                status="skipped",
                data={"applied": applied},
            )
        start, end = start or applied[0], end or applied[-1]
    return await _call(
        zeeb_agents.squash_migrations, start, end, project_root=project_root, status="updated"
    )


# ---------------------------------------------------------------------------
# rollback
# ---------------------------------------------------------------------------
#
# zeebpy keeps one project-wide, linear migration history in ``migrations/``,
# and its executor walks it backward to a target. What the port adds on top is
# the preview: the same target resolution run without unapplying anything, and
# what each migration's operations drop when they are reversed — read off the
# migration files themselves, which is the only place that is recorded.


def _load_migrations(root: Path) -> dict[str, tuple[Path, Any]]:
    """``name -> (file, Migration | None)`` for every migration file, in file order.

    ``None`` stands for a file that does not import: its operations cannot be
    read, which the preview reports instead of guessing at.
    """
    from zeeb_orm.migrations.executor import list_migration_files, load_migration

    directory = root / "migrations"
    loaded: dict[str, tuple[Path, Any]] = {}
    for name, path in list_migration_files(directory) if directory.is_dir() else []:
        try:
            loaded[name] = (path, load_migration(path))
        except Exception:
            loaded[name] = (path, None)
    return loaded


def _resolve_migration(target: str, order: list[str]) -> str | None:
    """A migration by name, file name, or unique prefix (``0003``, ``0003_add``).

    ``None`` when unknown.

    The same rule as zeeb_orm's ``MigrationGraph.target``, which is what
    migrates: a target this resolves differently is one the backward-migration
    guard previews wrongly while the runner still walks the schema to it.
    """
    wanted = target.removesuffix(".py")
    if wanted in order:
        return wanted
    by_prefix = [name for name in order if name.startswith(wanted)]
    return by_prefix[0] if len(by_prefix) == 1 else None


def _operation_subject(operation: Any) -> tuple[str | None, str | None]:
    """``(entity, table)`` an operation is about, as far as it says."""
    kind = type(operation).__name__
    entity = getattr(operation, "name", None) if kind in ("CreateModel", "DeleteModel") else None
    entity = (
        entity or getattr(operation, "model_name", None) or getattr(operation, "new_name", None)
    )
    table = getattr(operation, "table", None) or getattr(operation, "new_table", None)
    return (str(entity) if entity else None), (str(table) if table else None)


def _owning_app(
    entity: str | None, table: str | None, models: list[dict[str, Any]], apps: list[str]
) -> str | None:
    """The app an entity belongs to.

    The models on disk first, then the table's ``<app>_`` prefix.
    """
    owners = sorted({str(model["app"]) for model in models if model.get("model") == entity})
    if len(owners) == 1:
        return owners[0]
    candidates = [app for app in (owners or apps) if table and table.startswith(f"{app}_")]
    return max(candidates, key=len) if candidates else None


def _undo_line(operation: Any, entity: str | None, table: str | None) -> str:
    """What reversing one operation does, in a line a person can confirm against."""
    kind = type(operation).__name__
    field = getattr(operation, "name", None)
    if kind == "CreateModel":
        return f"drop table {table} ({entity}) and every row in it"
    if kind == "AddField":
        return f"drop column {table}.{field} and its values"
    if kind == "DeleteModel":
        return f"recreate table {table} ({entity}) empty — the rows it held do not come back"
    if kind == "RemoveField":
        return f"re-add column {table}.{field} empty — its old values do not come back"
    describe = operation.describe() if callable(getattr(operation, "describe", None)) else kind
    if not getattr(operation, "reversible", True):
        return f"cannot be reversed: {describe}"
    if kind in ("RunSQL", "RunPython"):
        return f"run the reverse of: {describe} (its effect cannot be read in advance)"
    return f"undo: {describe}"


async def _rollback_scope(
    app: str | None, target: str | None, project_root: Path | None
) -> dict[str, Any] | OpResult:
    """Resolve ``(app, target)`` exactly as zeebpy's executor will walk it, or the failure.

    ``unapply`` mirrors the executor's backward plan: every applied migration
    after the target, newest first, minus the originals a present squash
    replaces (the squash unapplies those). ``steps`` is what
    ``zeeb_agents.rollback_migration`` needs to land on the same target.
    """
    status = await _call(zeeb_agents.get_migration_status, project_root=project_root)
    if not status.success:
        return status
    entries = list((status.data or {}).get("migrations") or [])
    order = [str(entry["name"]) for entry in entries]
    applied = [str(entry["name"]) for entry in entries if entry.get("applied")]
    root = Path(project_root) if project_root else Path.cwd()
    loaded = _load_migrations(root)
    replaced = {
        name for _path, migration in loaded.values() if migration for name in migration.replaces
    }
    models = await _existing_models(project_root)
    apps = (
        sorted(path.name for path in (root / "apps").iterdir() if path.is_dir())
        if (root / "apps").is_dir()
        else []
    )

    def touches(name: str) -> bool:
        migration = (loaded.get(name) or (None, None))[1]
        return migration is not None and any(
            _owning_app(*_operation_subject(op), models, apps) == app for op in migration.operations
        )

    effective = [name for name in applied if name not in replaced]
    note = ""
    if target == "zero":
        resolved = "zero"
    elif target:
        found = _resolve_migration(target, order)
        if found is None:
            return _fail(
                f"No migration named {target!r}.",
                "migration_not_found",
                difflib.get_close_matches(target, order, n=3, cutoff=0.5) or order[-3:],
                migrations=order,
            )
        resolved = found
    else:
        candidates = [name for name in effective if touches(name)] if app else effective
        if not candidates:
            note = f" (no applied migration touches app {app!r})" if app else ""
            resolved = applied[-1] if applied else "zero"
        else:
            newest = candidates[-1]
            position = applied.index(newest)
            resolved = applied[position - 1] if position > 0 else "zero"

    cutoff = -1 if resolved == "zero" else order.index(resolved)
    after = [name for name in applied if order.index(name) > cutoff]
    return {
        "target": resolved,
        "unapply": [name for name in reversed(after) if name not in replaced],
        "steps": len(after),
        "loaded": loaded,
        "models": models,
        "apps": apps,
        "root": root,
        "note": note,
    }


async def plan_rollback(
    app: str | None = None, target: str | None = None, project_root: Path | None = None
) -> OpResult:
    """What rolling back to *target* would unapply and drop. Unapplies nothing."""
    scope = await _rollback_scope(app, target, project_root)
    if isinstance(scope, OpResult):
        return scope
    steps: list[RollbackStep] = []
    drops: list[RollbackDrop] = []
    readable = True
    for name in scope["unapply"]:
        path, migration = scope["loaded"].get(name, (None, None))
        relative = path.relative_to(scope["root"]).as_posix() if path else None
        if migration is None:
            readable = False
            steps.append(
                RollbackStep(
                    name=name, file=relative, operations=["(the migration file could not be read)"]
                )
            )
            continue
        lines: list[str] = []
        for operation in migration.operations:
            entity, table = _operation_subject(operation)
            owner = _owning_app(entity, table, scope["models"], scope["apps"])
            lines.append(_undo_line(operation, entity, table))
            kind = type(operation).__name__
            if kind == "CreateModel" and entity:
                drops.append(RollbackDrop(entity=entity, app=owner, table=table))
            elif kind == "AddField" and entity:
                drops.append(
                    RollbackDrop(
                        entity=entity,
                        app=owner,
                        field=getattr(operation, "name", None),
                        table=table,
                    )
                )
        steps.append(
            RollbackStep(
                name=name,
                file=relative,
                operations=lines,
                reversible=all(getattr(op, "reversible", True) for op in migration.operations),
            )
        )
    # A column of a table the same rollback drops is not a loss of its own.
    whole = {(drop.app, drop.entity) for drop in drops if drop.field is None}
    drops = [drop for drop in drops if drop.field is None or (drop.app, drop.entity) not in whole]
    plan = RollbackPlan(target=scope["target"], migrations=steps, drops=drops if readable else None)
    message = (
        f"Rolling back to {plan.target} would unapply {len(steps)} migration(s): "
        f"{', '.join(scope['unapply'])}"
        if steps
        else f"Nothing to roll back: no migration after {plan.target} is applied{scope['note']}"
    )
    return OpResult(success=True, message=message, status="skipped", data=plan.model_dump())


async def rollback_migrations(
    app: str | None = None, target: str | None = None, project_root: Path | None = None
) -> OpResult:
    """Unapply every migration after *target*. Touches the database only, never the tree."""
    scope = await _rollback_scope(app, target, project_root)
    if isinstance(scope, OpResult):
        return scope
    resolved, unapply = scope["target"], scope["unapply"]
    if not unapply:
        return OpResult(
            success=True,
            message="Nothing to roll back: "
            f"no migration after {resolved} is applied{scope['note']}",
            status="absent",
            data=RollbackData(target=resolved, unapplied=[]).model_dump(),
        )
    blocked = [
        f"{name}: {operation.describe()}"
        for name in unapply
        for migration in [scope["loaded"].get(name, (None, None))[1]]
        if migration is not None
        for operation in migration.operations
        if not getattr(operation, "reversible", True)
    ]
    if blocked:
        # zeebpy refuses these too, before touching anything; saying so here
        # names the operation instead of an exception type.
        return _fail(
            f"Cannot roll back to {resolved}: {'; '.join(blocked)} cannot be reversed. "
            "Nothing was unapplied.",
            "migration_irreversible",
            [
                "Give the operation a reverse (reverse_sql / reverse_code, or a noop) "
                "by editing the migration file."
            ],
            target=resolved,
            irreversible=blocked,
        )

    result = await _call(
        zeeb_agents.rollback_migration, scope["steps"], project_root=project_root, status="removed"
    )
    if result.success:
        rolled_back = [str(name) for name in (result.data or {}).get("rolled_back") or []]
        result.data = {
            **(result.data or {}),
            **RollbackData(target=resolved, unapplied=rolled_back).model_dump(),
        }
        result.parts = dict.fromkeys(rolled_back, "removed")
        if not rolled_back:
            result.status = "absent"
        return result

    # The executor commits each migration as it unapplies it, so a failure can
    # land halfway. Read back how far it got: that is the state a re-run starts from.
    after = await _call(zeeb_agents.get_migration_status, project_root=project_root)
    still_applied = set((after.data or {}).get("applied") or []) if after.success else set(unapply)
    gone = [name for name in unapply if name not in still_applied]
    if not gone:
        return result
    failed = next(name for name in unapply if name in still_applied)
    return OpResult(
        success=False,
        message=f"Rolled back {len(gone)} of {len(unapply)} migration(s), then {failed} failed: "
        f"{result.message}",
        status="partial",
        parts={
            name: ("removed" if name in gone else "failed" if name == failed else "not_run")
            for name in unapply
        },
        error_code=result.error_code or "partial_failure",
        suggestions=result.suggestions,
        data={
            **RollbackData(target=resolved, unapplied=gone).model_dump(),
            "failed_parts": [failed],
        },
    )
