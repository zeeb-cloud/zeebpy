"""
Exception handlers for FastAPI integration.

Converts all exceptions to standardized ErrorResponse format.
"""

from __future__ import annotations

import difflib
import logging
import re
import traceback
import uuid
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError as PydanticValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from zeeb_api.exceptions import (
    ERROR_DOC_DEFAULTS,
    STATUS_CODE_TO_ERROR_CODE,
    ErrorBody,
    ErrorCode,
    ErrorDetail,
    ErrorMeta,
    ErrorResponse,
    ZeebException,
    details_from_field_errors,
    error_example,
    error_responses,
)

logger = logging.getLogger(__name__)


# A client-supplied request id is echoed into every error body (and from
# there into logs and support tickets), so only a plain token is accepted:
# at most 128 characters of letters, digits and ``-_.:/+=``. Anything else -
# markup, whitespace, control characters, a megabyte of padding - is replaced
# by a generated id.
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._:/+=-]{1,128}")


def _get_request_id(request: Request) -> str:
    """The client's request id when it is a safe token, otherwise a fresh uuid4."""
    # Check common headers for request ID
    for header in ("X-Request-ID", "X-Correlation-ID", "Request-ID"):
        request_id = request.headers.get(header)
        if request_id and _REQUEST_ID_RE.fullmatch(request_id):
            return request_id
    return str(uuid.uuid4())


def _create_error_response(
    code: str,
    message: str,
    status_code: int,
    request: Request,
    details: list[ErrorDetail] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Create standardized error JSONResponse."""
    error_response = ErrorResponse(
        success=False,
        error=ErrorBody(
            code=code,
            message=message,
            details=details or [],
            meta=ErrorMeta(
                request_id=_get_request_id(request),
                path=str(request.url.path),
                method=request.method,
            ),
        ),
    )

    return JSONResponse(
        status_code=status_code,
        content=error_response.model_dump(),
        headers=headers,
    )


# Pydantic error type to ErrorCode mapping
PYDANTIC_ERROR_CODE_MAP: dict[str, str] = {
    # Missing/required
    "missing": ErrorCode.FIELD_REQUIRED.value,
    "value_error.missing": ErrorCode.FIELD_REQUIRED.value,

    # Type errors
    "type_error": ErrorCode.FIELD_INVALID_TYPE.value,
    "type_error.integer": ErrorCode.FIELD_INVALID_TYPE.value,
    "type_error.float": ErrorCode.FIELD_INVALID_TYPE.value,
    "type_error.string": ErrorCode.FIELD_INVALID_TYPE.value,
    "type_error.bool": ErrorCode.FIELD_INVALID_TYPE.value,
    "type_error.list": ErrorCode.FIELD_INVALID_TYPE.value,
    "type_error.dict": ErrorCode.FIELD_INVALID_TYPE.value,
    "int_parsing": ErrorCode.FIELD_INVALID_TYPE.value,
    "float_parsing": ErrorCode.FIELD_INVALID_TYPE.value,
    "bool_parsing": ErrorCode.FIELD_INVALID_TYPE.value,
    "string_type": ErrorCode.FIELD_INVALID_TYPE.value,
    "int_type": ErrorCode.FIELD_INVALID_TYPE.value,
    "float_type": ErrorCode.FIELD_INVALID_TYPE.value,
    "bool_type": ErrorCode.FIELD_INVALID_TYPE.value,
    "list_type": ErrorCode.FIELD_INVALID_TYPE.value,
    "dict_type": ErrorCode.FIELD_INVALID_TYPE.value,

    # String constraints
    "string_too_short": ErrorCode.FIELD_TOO_SHORT.value,
    "string_too_long": ErrorCode.FIELD_TOO_LONG.value,
    "value_error.any_str.min_length": ErrorCode.FIELD_MIN_LENGTH.value,
    "value_error.any_str.max_length": ErrorCode.FIELD_MAX_LENGTH.value,
    "string_pattern_mismatch": ErrorCode.FIELD_REGEX_MISMATCH.value,

    # Numeric constraints
    "greater_than": ErrorCode.FIELD_MIN_VALUE.value,
    "greater_than_equal": ErrorCode.FIELD_MIN_VALUE.value,
    "less_than": ErrorCode.FIELD_MAX_VALUE.value,
    "less_than_equal": ErrorCode.FIELD_MAX_VALUE.value,
    "value_error.number.not_gt": ErrorCode.FIELD_MIN_VALUE.value,
    "value_error.number.not_ge": ErrorCode.FIELD_MIN_VALUE.value,
    "value_error.number.not_lt": ErrorCode.FIELD_MAX_VALUE.value,
    "value_error.number.not_le": ErrorCode.FIELD_MAX_VALUE.value,

    # Format errors
    "value_error.email": ErrorCode.FIELD_INVALID_EMAIL.value,
    "value_error.url": ErrorCode.FIELD_INVALID_URL.value,
    "value_error.uuid": ErrorCode.FIELD_INVALID_UUID.value,
    "uuid_parsing": ErrorCode.FIELD_INVALID_UUID.value,
    "url_parsing": ErrorCode.FIELD_INVALID_URL.value,
    "date_parsing": ErrorCode.FIELD_INVALID_DATE.value,
    "datetime_parsing": ErrorCode.FIELD_INVALID_DATETIME.value,
    "time_parsing": ErrorCode.FIELD_INVALID_FORMAT.value,
    "json_invalid": ErrorCode.FIELD_INVALID_JSON.value,

    # Enum/choices
    "enum": ErrorCode.FIELD_INVALID_CHOICE.value,
    "literal_error": ErrorCode.FIELD_INVALID_CHOICE.value,

    # General value errors
    "value_error": ErrorCode.FIELD_INVALID_VALUE.value,
}


def _pydantic_error_to_code(error_type: str) -> str:
    """Map Pydantic error type to ErrorCode."""
    # Direct match
    if error_type in PYDANTIC_ERROR_CODE_MAP:
        return PYDANTIC_ERROR_CODE_MAP[error_type]

    # Prefix match
    for prefix, code in PYDANTIC_ERROR_CODE_MAP.items():
        if error_type.startswith(prefix):
            return code

    # Default
    return ErrorCode.FIELD_INVALID_VALUE.value


def _field_required_hint(field: str | None, body: Any) -> str | None:
    """Suggest the likely-intended key for a missing required field.

    Foreign keys are written as ``<name>_id`` (the bare ``<name>`` is also
    accepted); a body carrying the bare name is the most common cause of a
    spurious FIELD_REQUIRED, so surface that mapping explicitly. Otherwise fall
    back to a fuzzy near-miss against the submitted top-level keys (typos).
    """
    if not field or not isinstance(body, dict):
        return None
    # Only reason about top-level fields (skip nested "items.0.x" paths).
    if "." in field:
        return None
    if field.endswith("_id") and field[:-3] in body:
        return (
            f"sent as '{field[:-3]}'; this API names foreign keys '{field}' "
            f"(both are accepted)"
        )
    match = difflib.get_close_matches(field, [k for k in body if k != field], n=1)
    if match:
        return f"did you mean '{field}'? received '{match[0]}'"
    return None


def _message_without_value(error: dict[str, Any], constraints: dict[str, Any]) -> str:
    """The error's message, unless it quotes the rejected value.

    Pydantic's own messages state the rule, with a few exceptions; a message a
    validator wrote, or passed on from ``int(value)``, can hold anything.
    """
    message = error.get("msg", "Invalid value")
    ctx = error.get("ctx") or {}
    match error.get("type"):
        case "union_tag_invalid":
            return (
                f"Input tag found using {ctx.get('discriminator')} does not match any of the "
                f"expected tags: {ctx.get('expected_tags')}"
            )
        case "byte_size_unit":
            return "could not interpret byte unit"
        case "zoneinfo_str":
            return "invalid timezone"
        case "value_error" if "'" in str(ctx.get("reason", "")):
            # EmailStr: the reason quotes the part of the address it is about.
            return "value is not a valid email address"

    value = error.get("input")
    if (
        isinstance(value, str)
        and len(value) >= _QUOTED_VALUE_LENGTH
        and value not in {str(limit) for limit in constraints.values()}
        and re.search(rf"(?<!\w){re.escape(value)}(?!\w)", message)
    ):
        return "Invalid value"
    return message


#: A shorter value turns up in a message by chance ("a" in "a valid integer").
_QUOTED_VALUE_LENGTH = 4


def _parse_pydantic_errors(
    errors: list[dict[str, Any]], body: Any = None
) -> list[ErrorDetail]:
    """Convert Pydantic validation errors to ErrorDetails.

    A detail names the field, the reason and the constraint, never the value
    that was rejected: it may be a credential whatever its field is called (for
    a missing field it is the whole enclosing object), and an answer ends up in
    logs and proxies. The caller knows what it sent.
    """
    details = []

    for error in errors:
        # Get field path (e.g., ["body", "email"] -> "email")
        loc = error.get("loc", [])

        # Skip "body" prefix from FastAPI
        if loc and loc[0] in ("body", "query", "path", "header", "cookie"):
            loc = loc[1:]

        # An invalid key of a mapping is itself the rejected value.
        if len(loc) > 1 and loc[-1] == "[key]":
            loc = (*loc[:-2], loc[-1])

        field = ".".join(str(x) for x in loc) if loc else None

        # Map error type to code
        error_type = error.get("type", "value_error")
        code = _pydantic_error_to_code(error_type)

        # Build meta with context
        meta: dict[str, Any] = {}
        ctx = error.get("ctx", {})
        if ctx:
            # Include relevant context (limits, expected values, etc.)
            for key in ("min_length", "max_length", "gt", "ge", "lt", "le",
                       "expected", "pattern", "limit_value"):
                if key in ctx:
                    meta[key] = ctx[key]

        # Guide callers past the most common create/update mistake: a missing
        # required field whose value was sent under a near-miss/foreign-key name.
        if code == ErrorCode.FIELD_REQUIRED.value:
            hint = _field_required_hint(field, body)
            if hint:
                meta["hint"] = hint

        details.append(ErrorDetail(
            code=code,
            field=field,
            message=_message_without_value(error, meta),
            meta=meta if meta else None,
        ))

    return details


async def zeeb_exception_handler(
    request: Request,
    exc: ZeebException,
) -> JSONResponse:
    """Handle ZeebException and subclasses."""
    response = exc.to_response(
        request_id=_get_request_id(request),
        path=str(request.url.path),
        method=request.method,
    )

    return JSONResponse(
        status_code=exc.status_code,
        content=response.model_dump(),
        headers=exc.headers,
    )


async def pydantic_validation_exception_handler(
    request: Request,
    exc: PydanticValidationError,
) -> JSONResponse:
    """Handle Pydantic ValidationError."""
    details = _parse_pydantic_errors(exc.errors())

    return _create_error_response(
        code=ErrorCode.VALIDATION_ERROR.value,
        message="Validation failed",
        status_code=422,
        request=request,
        details=details,
    )


async def request_validation_exception_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    """Handle FastAPI RequestValidationError (path, query, body validation)."""
    details = _parse_pydantic_errors(exc.errors(), body=getattr(exc, "body", None))

    return _create_error_response(
        code=ErrorCode.VALIDATION_ERROR.value,
        message="Request validation failed",
        status_code=422,
        request=request,
        details=details,
    )


async def http_exception_handler(
    request: Request,
    exc: StarletteHTTPException,
) -> JSONResponse:
    """Handle Starlette/FastAPI HTTPException."""
    code = STATUS_CODE_TO_ERROR_CODE.get(exc.status_code, ErrorCode.SERVER_ERROR.value)
    message = exc.detail if isinstance(exc.detail, str) else "An error occurred"

    # Parse detail if it's a dict with field errors
    details = details_from_field_errors(exc.detail)
    if isinstance(exc.detail, dict):
        message = "Validation failed"

    headers = getattr(exc, "headers", None)

    return _create_error_response(
        code=code,
        message=message,
        status_code=exc.status_code,
        request=request,
        details=details,
        headers=headers,
    )


def _debug_enabled(request: Request) -> bool:
    """Whether a 500 may carry exception details (the app or settings DEBUG)."""
    app = request.scope.get("app")
    if getattr(app, "debug", False):
        return True
    try:
        from zeeb_api.conf import settings

        return bool(getattr(settings, "DEBUG", False))
    except Exception:
        return False


async def generic_exception_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Handle all unhandled exceptions.

    Always answers with the error envelope. Under DEBUG the envelope carries
    the exception type, message and traceback as one ``SERVER_ERROR`` detail;
    otherwise nothing about the exception leaves the server.
    """
    # Never the exception's text in the message: it can quote whatever was being
    # handled. exc_info leaves it to the formatter the application configured.
    logger.error(
        "Unhandled exception: %s %s",
        request.method,
        request.url.path,
        exc_info=(type(exc), exc, exc.__traceback__),
    )

    details = None
    if _debug_enabled(request):
        formatted = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        details = [
            ErrorDetail(
                code=ErrorCode.SERVER_ERROR.value,
                field=None,
                message=f"{type(exc).__name__}: {exc}",
                meta={"exception": type(exc).__name__, "traceback": formatted},
            )
        ]

    return _create_error_response(
        code=ErrorCode.SERVER_ERROR.value,
        message="Internal server error",
        status_code=500,
        request=request,
        details=details,
    )


# ORM Exception handlers

def create_orm_exception_handlers() -> dict[type[Exception], Callable]:
    """
    Create handlers for ORM exceptions if zeeb_orm is available.

    Returns dict mapping exception types to handler functions.
    """
    handlers = {}

    try:
        from zeeb_orm import DoesNotExist, MultipleObjectsReturned

        async def does_not_exist_handler(
            request: Request,
            exc: DoesNotExist,
        ) -> JSONResponse:
            """Handle ORM DoesNotExist exception."""
            return _create_error_response(
                code=ErrorCode.RESOURCE_NOT_FOUND.value,
                message=str(exc) or "Resource not found",
                status_code=404,
                request=request,
            )

        async def multiple_objects_handler(
            request: Request,
            exc: MultipleObjectsReturned,
        ) -> JSONResponse:
            """Handle ORM MultipleObjectsReturned exception."""
            return _create_error_response(
                code=ErrorCode.RESOURCE_CONFLICT.value,
                message=str(exc) or "Multiple objects returned",
                status_code=409,
                request=request,
            )

        handlers[DoesNotExist] = does_not_exist_handler
        handlers[MultipleObjectsReturned] = multiple_objects_handler

    except ImportError:
        pass

    try:
        from zeeb_orm.exceptions import ValidationError as ORMValidationError

        async def orm_validation_handler(
            request: Request,
            exc: ORMValidationError,
        ) -> JSONResponse:
            """Handle ORM model validation errors (full_clean) as 400s.

            Without this handler an ORM ValidationError raised inside
            create/update falls through to the generic 500 handler even
            though it is an ordinary client error.
            """
            details = [
                ErrorDetail(
                    code=ErrorCode.FIELD_INVALID_VALUE.value,
                    field=None if field == "__all__" else field,
                    message=message,
                )
                for field, messages in exc.message_dict.items()
                for message in messages
            ]
            return _create_error_response(
                code=ErrorCode.VALIDATION_ERROR.value,
                message="Validation failed",
                status_code=400,
                request=request,
                details=details,
            )

        handlers[ORMValidationError] = orm_validation_handler

    except ImportError:
        pass

    async def integrity_error_handler(request: Request, exc: Exception) -> JSONResponse:
        """Handle database constraint violations as 409s, not 500s.

        Writing a row that breaks a foreign key or a unique constraint is an
        ordinary client error — the referenced object does not exist, or the value
        is already taken. Without this handler it reaches the generic 500 handler
        and the client gets an opaque server error (with a raw driver traceback in
        debug) instead of something it can branch on.
        """
        text = str(getattr(exc, "orig", None) or exc)
        lowered = text.lower()
        if "foreign key" in lowered:
            message = "Referenced object does not exist."
        elif "unique" in lowered or "duplicate" in lowered:
            message = "A record with these values already exists."
        else:
            message = "The request violates a database constraint."
        return _create_error_response(
            code=ErrorCode.RESOURCE_CONFLICT.value,
            message=message,
            status_code=409,
            request=request,
        )

    # Both layers can surface: the ORM wraps driver errors where it manages the
    # transaction, but a violation raised while flushing inside a request escapes
    # as the SQLAlchemy error itself.
    try:
        from zeeb_orm.exceptions import IntegrityError as ORMIntegrityError

        handlers[ORMIntegrityError] = integrity_error_handler
    except ImportError:
        pass

    try:
        from sqlalchemy.exc import IntegrityError as SAIntegrityError

        handlers[SAIntegrityError] = integrity_error_handler
    except ImportError:
        pass

    return handlers


def install_exception_handlers(app: FastAPI) -> None:
    """
    Install all exception handlers on a FastAPI app.

    Usage:
        from fastapi import FastAPI
        from zeeb_api.exception_handlers import install_exception_handlers

        app = FastAPI()
        install_exception_handlers(app)
    """
    # Zeeb exceptions
    app.add_exception_handler(ZeebException, zeeb_exception_handler)

    # Pydantic/FastAPI validation
    app.add_exception_handler(PydanticValidationError, pydantic_validation_exception_handler)
    app.add_exception_handler(RequestValidationError, request_validation_exception_handler)

    # HTTP exceptions
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)

    # ORM exceptions
    for exc_type, handler in create_orm_exception_handlers().items():
        app.add_exception_handler(exc_type, handler)

    # Catch-all (must be last)
    app.add_exception_handler(Exception, generic_exception_handler)
    _envelope_errors_in_debug(app)


def _envelope_errors_in_debug(app: FastAPI) -> None:
    """Make the catch-all handler answer even when the app runs with ``debug=True``.

    Starlette hands an unhandled exception to ``ServerErrorMiddleware``, which
    calls the ``Exception`` handler only when *not* in debug mode; in debug it
    renders its own traceback page, so a ``create_app()`` app under ``DEBUG``
    returned HTML tracebacks instead of the error envelope clients branch on.
    The outermost middleware is rebuilt with ``debug`` off, so the handler
    always runs — and puts the details into the envelope when DEBUG is on (see
    :func:`generic_exception_handler`). The exception is still re-raised to the
    server afterwards, as before.
    """
    from starlette.middleware.errors import ServerErrorMiddleware

    if getattr(app, "_zeeb_error_envelope_installed", False):
        return
    original_build = app.build_middleware_stack

    def build_middleware_stack() -> Any:
        stack = original_build()
        if isinstance(stack, ServerErrorMiddleware):
            stack.debug = False
        return stack

    app.build_middleware_stack = build_middleware_stack  # type: ignore[method-assign]
    app._zeeb_error_envelope_installed = True  # type: ignore[attr-defined]
    app.middleware_stack = None


# FastAPI's own description for the 422 it adds to every route with a body
# or a path parameter. Replaced by ours: the body is the envelope, not
# FastAPI's ``{"detail": [...]}``.
_FASTAPI_422_DESCRIPTION = "Validation Error"


def _is_error_status(status_code: Any) -> bool:
    """A numeric 4xx/5xx status (``"404"``), not ``"default"`` or ``"4XX"``."""
    text = str(status_code)
    return text.isdigit() and 400 <= int(text) < 600


def install_error_response_schema(app: FastAPI) -> None:
    """
    Override ``app.openapi`` so error responses document the ErrorResponse envelope.

    The runtime handlers installed by :func:`install_exception_handlers` answer
    every 4xx/5xx with the standardized ``ErrorResponse`` body, but FastAPI
    still documents its own ``HTTPValidationError`` for 422, and a response
    declared without a model documents no body at all. This makes the
    published ``openapi.json`` advertise shapes the server never returns.

    This function patches the OpenAPI generation to:
    - inject ``ErrorResponse`` (and its nested models) into ``components.schemas``;
    - point every 4xx/5xx response at ``#/components/schemas/ErrorResponse``,
      including responses declared with a description only;
    - give each of them an example with that status's own error code
      (:func:`~zeeb_api.exceptions.error_example`) unless it already has one,
      so a 401 no longer shows the validation error a 422 does;
    - describe FastAPI's automatic 422 as what it is ("Request validation failed");
    - drop the now-unreferenced ``HTTPValidationError`` / ``ValidationError`` schemas.

    Idempotent and lazy: the schema is built (and cached on ``app.openapi_schema``)
    the first time ``openapi.json`` is requested, after all routes are registered.

    Usage:
        install_exception_handlers(app)
        install_error_response_schema(app)
    """
    from fastapi.openapi.utils import get_openapi

    def custom_openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema

        schema = get_openapi(
            title=app.title,
            version=app.version,
            openapi_version=app.openapi_version,
            description=app.description,
            routes=app.routes,
            tags=app.openapi_tags,
            servers=app.servers,
        )

        # Inject ErrorResponse and its nested models into components.schemas.
        error_schema = ErrorResponse.model_json_schema(
            ref_template="#/components/schemas/{model}"
        )
        nested_defs = error_schema.pop("$defs", {})
        components = schema.setdefault("components", {}).setdefault("schemas", {})
        components["ErrorResponse"] = error_schema
        for name, definition in nested_defs.items():
            components.setdefault(name, definition)

        # Point every error response at ErrorResponse, with its own example.
        for path_item in schema.get("paths", {}).values():
            for operation in path_item.values():
                if not isinstance(operation, dict):
                    continue
                for status_code, response in operation.get("responses", {}).items():
                    if not _is_error_status(status_code) or not isinstance(response, dict):
                        continue
                    _document_error_response(int(status_code), response)

        # Drop the default validation schemas now that nothing references them.
        components.pop("HTTPValidationError", None)
        components.pop("ValidationError", None)

        app.openapi_schema = schema
        return schema

    app.openapi = custom_openapi


def _document_error_response(status_code: int, response: dict[str, Any]) -> None:
    """Make one OpenAPI error response describe the envelope the server sends."""
    default_description = ERROR_DOC_DEFAULTS.get(status_code, ("Error", ""))[0]
    description = response.get("description")
    if not description or (status_code == 422 and description == _FASTAPI_422_DESCRIPTION):
        response["description"] = default_description
    content = response.setdefault("content", {})
    media_type = content.setdefault("application/json", {})
    media_type["schema"] = {"$ref": "#/components/schemas/ErrorResponse"}
    if "example" not in media_type and "examples" not in media_type:
        media_type["example"] = error_example(status_code)


def get_error_responses() -> dict[int | str, dict[str, Any]]:
    """
    Get OpenAPI response schemas for common error codes.

    Each entry documents the ErrorResponse envelope with an example carrying
    that status's own error code.

    Usage in router:
        @app.get("/items/{id}", responses=get_error_responses())
        async def get_item(id: int): ...
    """
    return error_responses(400, 401, 403, 404, 422, 429, 500)
