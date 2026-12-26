"""Agent functions for scaffolding zeeb_api FilterSet classes."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path

from zeeb_agents._utils import AgentResult, agent_function
from zeeb_agents._utils.code_gen import (
    append_block,
    check_parses,
    class_exists,
    ensure_import,
    referenced_names,
    remove_class_block,
    remove_import_name,
    set_class_attribute_in_block,
    skip_result,
    validate_if_exists,
    write_source,
)
from zeeb_agents._utils.errors import AgentError, close_matches
from zeeb_agents._utils.project import require_project_root
from zeeb_agents._utils.validation import ensure_app_exists, ensure_identifier

# Lookups supported by zeeb_api.filters.FilterSet (its LOOKUP_MAP keys).
FILTERSET_LOOKUPS = frozenset(
    {
        "exact",
        "iexact",
        "contains",
        "icontains",
        "in",
        "gt",
        "gte",
        "lt",
        "lte",
        "startswith",
        "istartswith",
        "endswith",
        "iendswith",
        "isnull",
    }
)

_FILTERS_HEADER = '''"""FilterSet classes for the {app} app."""

from zeeb_api.filters import FilterSet

'''


def _check_filters(filter_fields: dict[str, list[str]]) -> None:
    """Refuse a field name or a lookup a ``FilterSet`` does not take."""
    for field, lookups in filter_fields.items():
        ensure_identifier(field, "filter field name")
        if not isinstance(lookups, list) or not lookups:
            raise AgentError(
                f"filter_fields['{field}'] must be a non-empty list of lookups",
                code="invalid_input",
            )
        for lookup in lookups:
            if lookup not in FILTERSET_LOOKUPS:
                suggestions = close_matches(str(lookup), sorted(FILTERSET_LOOKUPS))
                hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
                raise AgentError(
                    f"Invalid lookup '{lookup}' for field '{field}'.{hint} "
                    f"Valid lookups: {sorted(FILTERSET_LOOKUPS)}",
                    code="invalid_input",
                    suggestions=suggestions,
                )


def _uses(source: str, class_name: str, *, app: str, own: bool) -> bool:
    """Whether *source* names the ``FilterSet`` *class_name* of *app*; *own*: a file of that app.

    Another app may have one of the same name: there only an import of this app's counts.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return class_name in source
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(each.name == class_name for each in node.names):
            if own or (node.module or "").endswith(f"{app}.filters"):
                return True
        elif own and (
            (isinstance(node, ast.Name) and node.id == class_name)
            or (isinstance(node, ast.Attribute) and node.attr == class_name)
        ):
            return True
    return False


def _let_go(app_path: Path, class_name: str) -> None:
    """Take an import of *class_name* nothing uses out of the app's ``views.py``.

    Refused while code still uses the class: without it the app would not start.
    """
    views = app_path / "views.py"
    unimported = None
    if views.exists():
        source = views.read_text(encoding="utf-8")
        if class_name in source and class_name not in referenced_names(source):
            unimported = remove_import_name(source, class_name)
    for path in sorted(app_path.parent.rglob("*.py")):
        own = app_path in path.parents
        if own and path == app_path / "filters.py":
            continue
        source = (
            unimported
            if path == views and unimported is not None
            else path.read_text(encoding="utf-8")
        )
        if _uses(source, class_name, app=app_path.name, own=own):
            raise AgentError(
                f"'{class_name}' is not removed: "
                f"{path.relative_to(app_path.parent.parent)} still uses it",
                code="filterset_in_use",
                filterset=class_name,
            )
    if unimported is not None:
        write_source(views, unimported)


def _filter_lines(filter_fields: dict[str, list[str]]) -> list[str]:
    """``Meta.fields`` as the generated class writes it, one line per field, without its indent."""
    lines = ["{"]
    for field, lookups in filter_fields.items():
        named = ", ".join(f'"{lookup}"' for lookup in lookups)
        lines.append(f'    "{field}": [{named}],')
    return [*lines, "}"]


def _filters_of(content: str, class_name: str) -> dict[str, list[str]] | None:
    """What the class' ``Meta.fields`` says; None where it is no mapping that is written out."""
    for node in ast.parse(content).body:
        if not (isinstance(node, ast.ClassDef) and node.name == class_name):
            continue
        for meta in node.body:
            if not (isinstance(meta, ast.ClassDef) and meta.name == "Meta"):
                continue
            for statement in meta.body:
                if isinstance(statement, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id == "fields"
                    for target in statement.targets
                ):
                    try:
                        found = ast.literal_eval(statement.value)
                    except ValueError:
                        return None
                    if isinstance(found, dict) and all(
                        isinstance(lookups, (list, tuple)) for lookups in found.values()
                    ):
                        return {str(name): list(lookups) for name, lookups in found.items()}
                    return None
    return None


@agent_function
async def create_filterset(
    app: str,
    model_name: str,
    filter_fields: dict[str, list[str]],
    project_root: Path | None = None,
    if_exists: str = "error",
) -> AgentResult:
    """Create a ``FilterSet`` class in ``apps/<app>/filters.py``.

    The generated ``<ModelName>Filter`` enables declarative query-parameter
    filtering — e.g. ``{"price": ["gte", "lte"]}`` accepts
    ``?price__gte=10&price__lte=50``.  Attach it to a viewset with
    :func:`~zeeb_agents.viewsets.create_viewset` /
    :func:`~zeeb_agents.viewsets.update_viewset` via
    ``filterset="<ModelName>Filter"``.

    Args:
        app: App directory name.
        model_name: The model to filter (must exist in the app's
            ``models.py``).
        filter_fields: Mapping of field name → list of lookups, e.g.
            ``{"status": ["exact", "in"], "price": ["gte", "lte"]}``.
            Valid lookups: exact, iexact, contains, icontains, in, gt, gte,
            lt, lte, startswith, istartswith, endswith, iendswith, isnull.
        project_id: The host-assigned project id (required).
        if_exists: ``"error"`` (default) or ``"skip"`` (succeed and change
            nothing if it already exists — makes retries idempotent; the
            result then carries ``skipped=True``).

    Returns data (on success):
        app (str): the app name
        model (str): the model name
        filterset (str): the generated class name (``"<ModelName>Filter"``)
        fields (list[str]): the filterable field names
        skipped (bool): present and ``True`` when the FilterSet existed and
            ``if_exists="skip"`` (the existing class is left as it is)

    Notes:
        - ``filters.py`` is created if missing.
        - To change what an existing one filters by, use :func:`set_filterset`.
        - An invalid lookup fails with ``error_code="invalid_input"``,
          naming the field and offering close-match ``suggestions``.
        - Failures carry ``error_code`` in ``data`` (``app_not_found``,
          ``already_exists``, …).
    """
    ensure_identifier(model_name, "model name")
    validate_if_exists(if_exists)
    if not isinstance(filter_fields, dict) or not filter_fields:
        return AgentResult(
            success=False,
            message=(
                "filter_fields must be a non-empty dict of field name → lookups, "
                'e.g. {"price": ["gte", "lte"]}'
            ),
            data={"error_code": "invalid_input"},
        )
    _check_filters(filter_fields)

    root = project_root
    app_path = ensure_app_exists(app, root)
    filters_path = app_path / "filters.py"
    class_name = f"{model_name}Filter"

    def _write() -> None:
        if not filters_path.exists():
            write_source(filters_path, _FILTERS_HEADER.format(app=app))
        content = filters_path.read_text(encoding="utf-8")
        if class_exists(content, class_name):
            raise AgentError(
                f"'{class_name}' already exists in {filters_path}",
                code="already_exists",
                filterset=class_name,
            )
        first, *rest = _filter_lines(filter_fields)
        class_code = "\n".join(
            [
                f"class {class_name}(FilterSet):",
                "    class Meta:",
                f"        model = {model_name}",
                f"        fields = {first}",
                *(f"        {line}" for line in rest),
            ]
        )
        ensure_import(filters_path, "from zeeb_api.filters import FilterSet")
        ensure_import(filters_path, f"from .models import {model_name}")
        append_block(filters_path, class_code)

    try:
        await asyncio.to_thread(_write)
    except AgentError as exc:
        if if_exists == "skip" and (exc.result.data or {}).get("error_code") == "already_exists":
            return skip_result(
                f"'{class_name}' already exists in apps/{app}/filters.py; skipped",
                app=app,
                model=model_name,
                filterset=class_name,
                fields=list(filter_fields),
            )
        raise
    return AgentResult(
        success=True,
        message=f"'{class_name}' created in apps/{app}/filters.py",
        data={
            "app": app,
            "model": model_name,
            "filterset": class_name,
            "fields": list(filter_fields),
        },
    )


@agent_function
async def set_filterset(
    app: str,
    model_name: str,
    filter_fields: dict[str, list[str]],
    project_root: Path | None = None,
) -> AgentResult:
    """Make ``<ModelName>Filter`` filter by exactly *filter_fields*: written, changed, or removed.

    The counterpart of :func:`create_filterset` for a ``FilterSet`` that is
    there already. Only the class' ``Meta.fields`` is written; a filter
    declared beside it, a method and a remark in the class stay.

    Args:
        app: App directory name.
        model_name: The model whose ``FilterSet`` to set.
        filter_fields: Mapping of field name → list of lookups, as
            :func:`create_filterset` takes it. An empty mapping removes the
            class; take it off the viewset first.
        project_id: The host-assigned project id (required).

    Returns data (on success):
        app (str): the app name
        model (str): the model name
        filterset (str): the class name (``"<ModelName>Filter"``)
        fields (list[str]): the field names it filters by now
        action (str): ``"created"``, ``"replaced"``, ``"removed"`` or
            ``"skipped"`` (it is so already)
        skipped (bool): whether nothing had to be done
        previous (dict | None): the filters it had; ``None`` when there was no
            class, or when its ``Meta.fields`` is not written out as a mapping

    Notes:
        - Removing one that code still uses fails with
          ``error_code="filterset_in_use"``: the app would not start.
        - A ``filters.py`` that does not parse is not touched
          (``invalid_input``).
    """
    ensure_identifier(model_name, "model name")
    if not isinstance(filter_fields, dict):
        raise AgentError(
            "filter_fields must be a dict of field name → lookups", code="invalid_input"
        )
    _check_filters(filter_fields)
    app_path = ensure_app_exists(app, require_project_root(project_root))
    path = app_path / "filters.py"
    class_name = f"{model_name}Filter"

    def _set() -> tuple[str, dict[str, list[str]] | None]:
        content = path.read_text(encoding="utf-8") if path.exists() else ""
        check_parses(content, what=f"apps/{app}/filters.py")
        if not class_exists(content, class_name):
            return ("missing" if filter_fields else "skipped"), None
        previous = _filters_of(content, class_name)
        if previous == filter_fields and filter_fields:
            return "skipped", previous
        if filter_fields:
            fields = "\n".join(_filter_lines(filter_fields))
            changed = set_class_attribute_in_block(
                content, class_name, "fields", fields, nested="Meta"
            )
            if changed is None:  # pragma: no cover - the class was just found
                raise AgentError(f"'{class_name}' not found", code="model_not_found")
            write_source(path, changed[0])
            return "replaced", previous
        _let_go(app_path, class_name)
        without = remove_class_block(content, class_name) or content
        if model_name not in referenced_names(without):
            without = remove_import_name(without, model_name)
        write_source(path, without)
        return "removed", previous

    action, previous = await asyncio.to_thread(_set)
    if action == "missing":
        created = await create_filterset(app, model_name, filter_fields, project_root=project_root)
        if not created.success:
            return created
        action = "created"
    said = {
        "created": "created in",
        "replaced": "changed in",
        "removed": "removed from",
        "skipped": "is so already in",
    }[action]
    return AgentResult(
        success=True,
        message=f"'{class_name}' {said} apps/{app}/filters.py",
        data={
            "app": app,
            "model": model_name,
            "filterset": class_name,
            "fields": list(filter_fields),
            "action": action,
            "previous": previous,
            "skipped": action == "skipped",
        },
    )
