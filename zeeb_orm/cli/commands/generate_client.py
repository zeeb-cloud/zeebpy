"""generate-client — a typed TypeScript client for the project's API.

The schema comes from the live app, built in-process exactly as
``frontend-brief`` builds it, or from a JSON file (``--schema``), which needs no
project at all. The source is printed, or written to ``--out``; ``--check``
compares ``--out`` with what would be generated, for a CI drift gate.

The generator is :func:`zeeb_orm.cli.typescript_client.generate_typescript_client`;
this module only finds the schema, the route names and the file.
"""

from __future__ import annotations

import difflib
import json
import os
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from zeeb_orm.cli.output import fail, no_project, ok
from zeeb_orm.cli.typescript_client import generate_typescript_client
from zeeb_orm.scaffold.naming import find_project_root

#: How much of the diff a failed ``--check`` reports.
_DIFF_LINES = 60


def openapi_route_names(app: Any) -> dict[tuple[str, str], str]:
    """``{(path, method): route name}`` for every route in *app*'s OpenAPI schema.

    The client names its methods after these: a route's name is its endpoint
    function's name unless the route sets another, and zeebpy's router names
    its routes ``{basename}-{action}``. The keys use the path as the schema
    spells it (``path_format``) and the method in lower case.
    """
    from fastapi.routing import APIRoute

    from zeeb_api.routers import declared_route, served_routes

    names: dict[tuple[str, str], str] = {}
    for route in served_routes(app.routes):
        declared = declared_route(route)
        if not isinstance(declared, APIRoute) or not declared.include_in_schema:
            continue
        path = getattr(route, "path_format", None) or route.path
        for method in getattr(route, "methods", None) or ():
            names.setdefault((path, method.lower()), route.name)
    return names


def _regenerate_command(
    out: str | None,
    schema_path: str | None,
    include_prefixes: Sequence[str],
    exclude_prefixes: Sequence[str],
) -> str:
    args = ["python", "manage.py", "generate-client"]
    if out:
        args += ["--out", out]
    if schema_path:
        args += ["--schema", schema_path]
    for prefix in include_prefixes:
        args += ["--include-prefix", prefix]
    for prefix in exclude_prefixes:
        args += ["--exclude-prefix", prefix]
    return shlex.join(args)


def _schema_from_project(json_output: bool) -> tuple[Any, Any, int | None]:
    """``(schema, route names, None)`` from the live app, or ``(None, None, exit code)``."""
    from zeeb_orm.cli.commands.inspect import _prepare

    project_root = find_project_root()
    if project_root is None:
        return None, None, no_project("generate-client", json_output=json_output)

    origin = Path.cwd()
    try:
        settings_module = _prepare(project_root)
        if settings_module is None:
            return None, None, fail(
                "No settings.py found in any project subdirectory.",
                code="file_not_found",
                next_command="python manage.py check",
                json_output=json_output,
            )
        try:
            from zeeb_api import create_app

            app = create_app(settings_module)
            schema = app.openapi()
            names = openapi_route_names(app)
        except Exception as exc:
            return None, None, fail(
                f"The project could not be loaded: {type(exc).__name__}: {exc}",
                code="invalid_input",
                next_command="python manage.py check",
                json_output=json_output,
            )
    finally:
        os.chdir(origin)
    return schema, names, None


def _schema_from_file(path: Path, json_output: bool) -> tuple[Any, int | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except FileNotFoundError:
        return None, fail(
            f"Schema file not found: {path}",
            code="file_not_found",
            next_command="python manage.py generate-client --out <file>",
            json_output=json_output,
            searched_in=str(path),
        )
    except PermissionError as exc:
        return None, fail(
            f"Cannot read {path}: {exc}",
            code="permission_denied",
            next_command=f"ls -l {shlex.quote(str(path))}",
            json_output=json_output,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, fail(
            f"{path} is not a JSON document: {exc}",
            code="invalid_input",
            next_command=f"python -m json.tool {shlex.quote(str(path))}",
            json_output=json_output,
        )


def run_generate_client(
    out: str | None = None,
    schema_path: str | None = None,
    include_prefixes: Sequence[str] = (),
    exclude_prefixes: Sequence[str] = (),
    check: bool = False,
    json_output: bool = False,
) -> int:
    """Generate the TypeScript client; print it, write it, or check it is current."""
    include_prefixes = list(include_prefixes or ())
    exclude_prefixes = list(exclude_prefixes or ())
    regenerate = _regenerate_command(out, schema_path, include_prefixes, exclude_prefixes)

    if check and not out:
        return fail(
            "--check compares a file with the generated client: name it with --out.",
            code="invalid_input",
            next_command=_regenerate_command(
                "<file>", schema_path, include_prefixes, exclude_prefixes
            ) + " --check",
            json_output=json_output,
        )

    # Resolved before the project is loaded: loading changes the directory.
    out_path = Path(out).resolve() if out else None

    names: Any = None
    if schema_path:
        schema, failed = _schema_from_file(Path(schema_path).resolve(), json_output)
    else:
        schema, names, failed = _schema_from_project(json_output)
    if failed is not None:
        return failed

    try:
        client = generate_typescript_client(
            schema,
            route_names=names,
            include_prefixes=include_prefixes,
            exclude_prefixes=exclude_prefixes,
        )
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        return fail(
            f"The schema cannot be turned into a client: {type(exc).__name__}: {exc}",
            code="invalid_input",
            next_command="python manage.py check",
            json_output=json_output,
        )

    summary: dict[str, Any] = {
        "operations": [
            {"name": name, "method": method, "path": path}
            for name, method, path in client.operations
        ],
        "operation_count": len(client.operations),
        "schema_count": len(client.schemas),
    }
    counts = f"{len(client.operations)} operation(s), {len(client.schemas)} type(s)"

    if out_path is None:
        if json_output:
            return ok(f"Generated a client: {counts}.", json_output=True, source=client.source,
                      **summary)
        sys.stdout.write(client.source)
        return 0

    try:
        current = out_path.read_text(encoding="utf-8") if out_path.exists() else None
    except (OSError, UnicodeDecodeError) as exc:
        return fail(
            f"Cannot read {out_path}: {exc}",
            code="permission_denied",
            next_command=f"ls -l {shlex.quote(str(out_path))}",
            json_output=json_output,
        )

    if check:
        if current is None:
            return fail(
                f"{out} does not exist; generate it first.",
                code="file_not_found",
                next_command=regenerate,
                json_output=json_output,
                path=str(out_path),
            )
        if current != client.source:
            diff = list(
                difflib.unified_diff(
                    current.splitlines(), client.source.splitlines(),
                    fromfile=f"{out} (on disk)", tofile=f"{out} (generated)", lineterm="",
                )
            )
            if not json_output:
                for line in diff[:_DIFF_LINES]:
                    print(line, file=sys.stderr)
            return fail(
                f"{out} is out of date with the API schema.",
                code="invalid_input",
                next_command=regenerate,
                json_output=json_output,
                path=str(out_path),
                diff=diff[:_DIFF_LINES],
                diff_truncated=len(diff) > _DIFF_LINES,
            )
        return ok(f"{out} is up to date ({counts}).", json_output=json_output,
                  path=str(out_path), changed=False, **summary)

    changed = current != client.source
    if changed:
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(client.source.encode("utf-8"))
        except OSError as exc:
            return fail(
                f"Cannot write {out_path}: {exc}",
                code="permission_denied",
                next_command=f"ls -ld {shlex.quote(str(out_path.parent))}",
                json_output=json_output,
            )
    verb = "Wrote" if changed else "Unchanged:"
    return ok(f"{verb} {out} ({counts}).", json_output=json_output,
              path=str(out_path), changed=changed, **summary)
