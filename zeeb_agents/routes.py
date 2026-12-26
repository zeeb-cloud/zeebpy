"""Agent functions for creating standalone FastAPI route handlers."""

from __future__ import annotations

import ast
import asyncio
import re
import textwrap
from pathlib import Path

from zeeb_agents._utils import AgentResult, agent_function
from zeeb_agents._utils.code_gen import (
    check_parses,
    ensure_import,
    escape_docstring,
    render_py_literal,
    resolve_permissions,
    skip_result,
    validate_if_exists,
    write_source,
)
from zeeb_agents._utils.errors import AgentError, fail
from zeeb_agents._utils.project import get_app_path, require_project_root
from zeeb_agents._utils.validation import (
    ensure_dotted_name,
    ensure_identifier,
    ensure_route_path,
)
from zeeb_agents._utils.wiring import ensure_app_urls_included, ensure_installed_app

_VALID_METHODS = frozenset({"get", "post", "put", "patch", "delete"})

# Standalone function routes live on a FastAPI ``APIRouter`` in ``views.py``.
# ``zeeb_api`` does NOT export a ``Router`` — the router type is FastAPI's own.
_ROUTER_IMPORT = "from fastapi import APIRouter, Request"
_ROUTER_INIT = "router = APIRouter()\n"

_ROUTE_TEMPLATE = """\

@router.{method}({path}{response_model_part}{guard})
async def {function_name}({params}):
    \"\"\"{summary}\"\"\"
{body}
"""


#: Built-in classes that decide by the object or the model of a viewset. A route
#: has neither: they would admit every signed-in caller, or nobody.
ROUTE_PERMISSIONS_REFUSED = frozenset({"IsOwner", "IsOwnerOrReadOnly", "ModelPermissions"})
_REQUIRE = "require_permissions"


def _resolve_guard(
    permission: str | list[str] | None, app_dir: Path
) -> tuple[list[str], str | None]:
    """``(import lines, the dependency)`` that let only those *permission* names in."""
    if not permission:
        return [], None
    names = [permission] if isinstance(permission, str) else list(permission)
    if unfit := [name for name in names if name in ROUTE_PERMISSIONS_REFUSED]:
        raise AgentError(
            f"'{unfit[0]}' decides by the object or model of a viewset, and a route has "
            "neither. Use IsAuthenticated and check the object in the body, or add an "
            "action to the viewset (add_viewset_action).",
            code="invalid_permission",
            suggestions=["IsAuthenticated", "IsAdminUser"],
        )
    imports, refs = resolve_permissions(names, app_dir)
    refs = [ref for ref in refs if ref != "permissions.AllowAny"]
    if not refs:
        return [], None
    lines = ["from fastapi import Depends", f"from zeeb_api.permissions import {_REQUIRE}"]
    if any(ref.startswith("permissions.") for ref in refs):
        lines.append("from zeeb_api import permissions")
    return [*lines, *imports], f"Depends({_REQUIRE}({', '.join(refs)}))"


def _guarded(content: str, function_name: str, guard: str | None) -> str | None:
    """*content* with *guard* as the handler's one, or None where it is that already.

    Its other dependencies (a throttle) stay.
    """
    handler = next(
        (
            node
            for node in ast.parse(content).body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == function_name
        ),
        None,
    )
    route = next(
        (
            each
            for each in (handler.decorator_list if handler else [])
            if isinstance(each, ast.Call)
            and isinstance(each.func, ast.Attribute)
            and each.func.attr in _VALID_METHODS
        ),
        None,
    )
    if route is None:
        raise AgentError(
            f"'{function_name}' exists and is not a route of the app's router, "
            "so it cannot be guarded",
            code="already_exists",
            function=function_name,
        )
    keyword = next((each for each in route.keywords if each.arg == "dependencies"), None)
    written = keyword.value if keyword is not None else ast.List(elts=[])
    if not isinstance(written, (ast.List, ast.Tuple)):
        raise AgentError(
            f"The dependencies of '{function_name}' are not written as a list, so its guard "
            "cannot be changed; edit them in views.py",
            code="invalid_input",
            function=function_name,
        )
    present = list(written.elts)
    guards = [each for each in present if _REQUIRE in ast.unparse(each)]
    if [ast.unparse(each) for each in guards] == ([guard] if guard else []):
        return None
    kept = [ast.unparse(each) for each in present if each not in guards]
    wanted = [*([guard] if guard else []), *kept]
    route.keywords = [each for each in route.keywords if each is not keyword]
    if wanted:
        value = ast.parse(f"[{', '.join(wanted)}]", mode="eval").body
        route.keywords.append(ast.keyword(arg="dependencies", value=value))
    lines = content.splitlines(keepends=True)
    first, last = route.lineno - 1, route.end_lineno or route.lineno
    return "".join([*lines[:first], f"@{ast.unparse(route)}\n", *lines[last:]])


def _views_file(app: str, root: Path) -> Path:
    return get_app_path(app, root) / "views.py"


def _urls_file(app: str, root: Path) -> Path:
    return get_app_path(app, root) / "urls.py"


def _indent_body(body: str | None, function_name: str) -> str:
    """Return a 4-space-indented function body, with a sensible default."""
    if body is None or not body.strip():
        return f'    return {{"message": "{function_name}"}}  # TODO: implement'
    # Normalize the caller's snippet to a clean, 4-space-indented block so the
    # generated function is always valid regardless of how the body was passed.
    dedented = textwrap.dedent(body).strip("\n")
    return textwrap.indent(dedented, "    ")


@agent_function
async def create_route(
    app: str,
    path: str,
    method: str,
    function_name: str,
    response_model: str | None = None,
    body: str | None = None,
    imports: list[str] | None = None,
    if_exists: str = "error",
    project_root: Path | None = None,
    permission: str | list[str] | None = None,
) -> AgentResult:
    """Append a standalone FastAPI route handler to ``apps/{app}/views.py`` **and wire it up**.

    Use this instead of hand-writing ``@router.get(...)`` wrappers with
    ``write_file`` — it generates a valid, importable, *mounted* handler in one
    call. Unlike :func:`~zeeb_agents.viewsets.create_viewset`, this creates a
    plain ``@router.<method>(path)`` function rather than a class-based ViewSet,
    for non-CRUD endpoints (webhooks, computed/aggregate endpoints, custom auth
    flows, …).

    Args:
        app: App directory name.
        path: URL path string (e.g. ``"/hello"`` or ``"/items/{item_id}"``).
        method: HTTP method — one of ``get``, ``post``, ``put``, ``patch``, ``delete``.
        function_name: Snake-case name for the handler function.
        response_model: Optional Pydantic model name for the response
            (e.g. ``"ItemResponse"``).  Adds ``response_model=<name>`` to the decorator.
        body: The handler implementation, as Python source. Pass the real logic
            here so you **never need ``write_file`` for the endpoint body**. The
            snippet is dedented and indented to 4 spaces automatically, so you
            may pass it flush-left or pre-indented. May span multiple lines and
            should ``return`` a JSON-serializable value (dict / list / Pydantic
            model). When omitted, a ``return {"message": "<function_name>"}``
            placeholder is generated. The handler always receives a typed
            ``request: Request`` parameter you can use.
        imports: Optional list of import lines the body needs (e.g.
            ``["from .models import Post", "from .serializers import PostSerializer"]``).
            Each is added to ``views.py`` only if not already present — so the
            route is self-contained and you don't have to edit imports by hand.
        permission: Permission class(es) a caller must pass — a single name or a
            list; every listed class must allow the request. Each is a built-in
            ``zeeb_api.permissions`` name (``IsAuthenticated``, ``IsAdminUser``,
            ``IsAuthenticatedOrReadOnly``), a custom class from this app's
            ``permissions.py``, or a dotted ``apps.<app>.permissions.<Class>``.
            A route has no object, so ``IsOwner``, ``IsOwnerOrReadOnly`` and
            ``ModelPermissions`` are refused. Without it, or with ``AllowAny``,
            **anyone can call the route**.
        if_exists: ``"error"`` (default) or ``"skip"`` (succeed and change
            nothing if the handler already exists — makes retries idempotent;
            one that is guarded by other than *permission* gets that guard).
        project_id: The host-assigned project id (required).

    Returns data (on success):
        app (str): the app directory name.
        path (str): the URL path.
        method (str): the HTTP method.
        function_name (str): the handler function name.
        response_model (str | None): the response model name, if any.
        permission (list[str]): the classes a caller must pass; ``[]``: none.
        guard_changed (bool): with ``if_exists="skip"``, whether the handler
            that was there got another guard.
        wired (bool): always ``True`` on success — the handler's router is
            included into ``apps/{app}/urls.py``, the app is registered in
            ``INSTALLED_APPS``, and the app router is included by the project
            ``urls.py``. When any of those wiring steps fails, the whole call
            fails instead of returning a handler that would 404.

    Notes:
        - The handler is created on a module-level ``router = APIRouter()`` in
          ``views.py`` (FastAPI's ``APIRouter`` — ``zeeb_api`` does not export a
          ``Router``). The import and instance are added if not already present.
        - **Auto-wiring:** ``apps/{app}/urls.py`` is updated to
          ``from .views import router as {app}_api_router`` and
          ``router.include({app}_api_router)``, and the full serve chain
          (``INSTALLED_APPS`` + project ``urls.py`` include) is ensured — so the
          route is actually served, not just written. This is idempotent.
        - ``{name}`` segments in *path* (e.g. ``"/items/{item_id}"``) are
          auto-extracted and added to the handler as ``str`` parameters
          (``async def handler(request: Request, item_id: str): ...``).
        - Fails if *method* is invalid, ``views.py`` or ``apps/{app}/urls.py``
          is missing (the handler write is kept; the failure message says so),
          or a function named *function_name* already exists.
        - *path* must be ``/``-rooted, made of letters, digits, ``-_.~:@+,=``
          and ``{name}`` parameters; *response_model* must be a (dotted) class
          name. Anything else fails with ``invalid_input`` before a file is
          touched — both end up in generated code.
        - *body* and *imports* are written **verbatim**: they are the code you
          asked for, not values to escape. Every other argument is validated
          or rendered as a literal.

    Example::

        # A computed endpoint with real logic — no write_file needed:
        await create_route(
            "blog", "/posts/featured", "get", "get_featured_posts",
            response_model=None,
            imports=["from .models import Post"],
            body='''
                posts = await Post.objects.filter(featured=True).all()
                return [{"id": str(p.id), "title": p.title} for p in posts]
            ''',
        )
    """
    ensure_identifier(function_name, "function name")
    ensure_route_path(path)
    if response_model:
        ensure_dotted_name(response_model, "response_model")
    validate_if_exists(if_exists)
    method = method.lower()
    if method not in _VALID_METHODS:
        allowed = ", ".join(sorted(_VALID_METHODS))
        return fail(
            f"Invalid method '{method}'. Must be one of: {allowed}",
            code="invalid_input",
        )
    views = _views_file(app, project_root)
    if not views.exists():
        return fail(f"views.py not found at {views}", code="file_not_found", missing="views.py")

    guard_imports, guard = _resolve_guard(permission, views.parent)
    names = [permission] if isinstance(permission, str) else list(permission or [])
    asked = [name for name in names if name != "AllowAny"]

    def _change_guard() -> bool:
        """Give the handler that is there the guard asked for; whether it had another."""
        content = views.read_text(encoding="utf-8")
        changed = _guarded(content, function_name, guard) if permission else None
        if changed is None:
            return False
        write_source(views, changed)
        for line in guard_imports:
            ensure_import(views, line)
        return True

    def _write() -> bool:
        content = views.read_text(encoding="utf-8")

        # Check for duplicate function
        if re.search(rf"\basync def {re.escape(function_name)}\b", content):
            raise AgentError(
                f"Function '{function_name}' already exists in {views.name}",
                code="already_exists",
                function=function_name,
            )

        # Build route params (path params extracted from path string)
        path_params = re.findall(r"\{(\w+)\}", path)
        params = ["request: Request"] + [f"{p}: str" for p in path_params]
        params_str = ", ".join(params)

        response_model_part = (
            f", response_model={response_model}" if response_model else ""
        )

        summary = escape_docstring(f"{method.upper()} {path}")
        block = _ROUTE_TEMPLATE.format(
            method=method,
            path=render_py_literal(path),
            response_model_part=response_model_part,
            guard=f", dependencies=[{guard}]" if guard else "",
            function_name=function_name,
            params=params_str,
            summary=summary,
            body=_indent_body(body, function_name),
        )

        # Everything this call will write is checked before the first write, so
        # a body or import that does not parse leaves views.py untouched rather
        # than half-edited (router import added, handler refused).
        check_parses(block, what="the generated handler (check body=)")
        for imp in imports or []:
            check_parses(imp, what=f"import line {imp!r}")

        # Ensure the FastAPI router type is importable, plus any body imports.
        ensure_import(views, _ROUTER_IMPORT)
        for imp in [*guard_imports, *(imports or [])]:
            ensure_import(views, imp)

        # Ensure a router instance exists in the file
        content = views.read_text(encoding="utf-8")
        if "router = APIRouter()" not in content and "router=APIRouter()" not in content:
            # Insert after imports (after the last import line)
            lines = content.splitlines(keepends=True)
            insert_at = 0
            for idx, line in enumerate(lines):
                if line.startswith(("import ", "from ")):
                    insert_at = idx + 1
            lines.insert(insert_at, "\n" + _ROUTER_INIT)
            content = "".join(lines)
            write_source(views, content)

        content = views.read_text(encoding="utf-8")
        write_source(views, content.rstrip("\n") + "\n" + block)

        # Auto-wire the views router into the app's urls.py so it is served.
        return _wire_urls()

    def _wire_urls() -> bool:
        root = require_project_root(project_root)
        urls = _urls_file(app, root)
        if not urls.exists():
            raise AgentError(
                f"apps/{app}/urls.py not found — the handler '{function_name}' was "
                f"written to views.py but cannot be served without it. Restore the "
                f"app's urls.py (or recreate the app with create_app), then re-run "
                f"this call (idempotent).",
                code="file_not_found",
                missing="urls.py",
                function=function_name,
            )
        alias = f"{app}_api_router"
        include_line = f"router.include({alias})"
        content = urls.read_text(encoding="utf-8")
        if include_line not in content:
            ensure_import(urls, f"from .views import router as {alias}")
            content = urls.read_text(encoding="utf-8")
            content = content.rstrip("\n") + f"\n{include_line}\n"
            write_source(urls, content)
        # App-layer inclusion alone is not enough: the app must be installed
        # and its router included by the project urls.py, or the route 404s.
        ensure_installed_app(root, app)
        ensure_app_urls_included(root, app)
        return True

    try:
        wired = await asyncio.to_thread(_write)
    except AgentError as exc:
        if if_exists == "skip" and (exc.result.data or {}).get("error_code") == "already_exists":
            # Still ensure the serve chain so a re-run repairs missing wiring.
            guard_changed = await asyncio.to_thread(_change_guard)
            await asyncio.to_thread(_wire_urls)
            if guard_changed:
                return AgentResult(
                    success=True,
                    message=(
                        f"Route handler '{function_name}' in apps/{app}/views.py "
                        "has another guard now"
                    ),
                    data={
                        "app": app,
                        "path": path,
                        "method": method,
                        "function_name": function_name,
                        "permission": asked,
                        "guard_changed": True,
                        "wired": True,
                    },
                )
            return skip_result(
                f"Route handler '{function_name}' already exists in apps/{app}/views.py; skipped",
                app=app,
                path=path,
                method=method,
                function_name=function_name,
                wired=True,
            )
        raise
    return AgentResult(
        success=True,
        message=(
            f"Route '{method.upper()} {path}' created as '{function_name}' "
            f"in apps/{app}/views.py"
        ),
        data={
            "app": app,
            "path": path,
            "method": method,
            "function_name": function_name,
            "response_model": response_model,
            "permission": asked,
            "guard_changed": False,
            "wired": wired,
        },
    )
