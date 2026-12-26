"""Structured failure helpers for agent functions.

Two entry points, one shape:

- :func:`fail` builds an ``AgentResult`` failure for early returns.
- :class:`AgentError` raises the same failure from deep inside a function
  body (including code running in ``asyncio.to_thread``); the
  ``@agent_function`` decorator converts it back into the prebuilt result.

Failure ``data`` carries ``error_code`` (from the closed :data:`ERROR_CODES`
vocabulary) and, when available, ``suggestions`` (close-match candidates for
the invalid input) so MCP clients can react programmatically.
"""

from __future__ import annotations

from difflib import get_close_matches
from typing import Any

from zeeb_agents._utils import AgentResult

# Closed vocabulary of machine-readable failure codes.  Documented in
# agent_docs/principles.md; a drift-guard test keeps the two in sync.
ERROR_CODES = frozenset(
    {
        "app_not_found",
        "model_not_found",
        "table_not_found",
        "user_not_found",
        "log_file_not_found",
        "field_not_found",
        "field_in_use",
        "feature_not_found",
        "feature_archived",
        "feature_active",
        "feature_in_use",
        "filterset_in_use",
        "model_referenced",
        "delete_pending",
        "delete_incomplete",
        "delete_migration_missing",
        "verification_failed",
        "manifest_version_unsupported",
        "archive_missing",
        "file_not_found",
        "function_not_found",
        "setting_not_found",
        "settings_error",
        "env_key_not_found",
        "already_exists",
        "prefix_conflict",
        "invalid_identifier",
        "invalid_field_type",
        "invalid_field_spec",
        "invalid_meta",
        "invalid_permission",
        "invalid_authentication",
        "invalid_input",
        "invalid_sql",
        "invalid_regex",
        "outside_project_root",
        "no_user_table",
        "server_not_reachable",
        "dependency_missing",
        "permission_denied",
        "no_project_id",
        "project_not_found",
        "runtime_not_configured",
        "partial_failure",
        "query_timeout",
        "syntax_error",
    }
)


# Codes an agent cannot fix from inside the session: they signal a missing or
# broken project/host context, not a correctable input. Everything else is
# recoverable — a corrected argument or a preparatory call can succeed.
_NON_RECOVERABLE_CODES = frozenset(
    {
        "no_project_id",
        "project_not_found",
        "runtime_not_configured",
        "permission_denied",
        # Another tool manages this project's features; retrying cannot help.
        "manifest_version_unsupported",
    }
)


def fail(
    message: str,
    *,
    code: str,
    suggestions: list[str] | None = None,
    recoverable: bool | None = None,
    **data: Any,
) -> AgentResult:
    """Build a failure ``AgentResult`` with a machine-readable ``error_code``.

    ``recoverable`` defaults from the code (see :data:`_NON_RECOVERABLE_CODES`);
    pass it explicitly only when a nominally recoverable code is terminal in
    context.
    """
    if code not in ERROR_CODES:
        raise ValueError(f"Unknown error code '{code}'")
    payload: dict[str, Any] = {k: v for k, v in data.items() if v is not None}
    payload["error_code"] = code
    payload["recoverable"] = (
        recoverable if recoverable is not None else code not in _NON_RECOVERABLE_CODES
    )
    # Every code in the vocabulary is a lookup/validation failure raised before
    # anything is written — except partial_failure, which reports its own
    # progress. Stating it explicitly means a caller never has to infer "did
    # this leave the project half-changed?" from the absence of a key.
    if code != "partial_failure":
        payload.setdefault("state_changed", False)
    if suggestions:
        payload["suggestions"] = suggestions
    return AgentResult(success=False, message=message, data=payload)


class AgentError(Exception):
    """Expected, targeted failure raised anywhere inside an agent function.

    Carries a prebuilt :class:`AgentResult`; the ``@agent_function`` decorator
    returns it as-is (logged at info level, no traceback).
    """

    def __init__(
        self,
        message: str,
        *,
        code: str,
        suggestions: list[str] | None = None,
        recoverable: bool | None = None,
        **data: Any,
    ) -> None:
        super().__init__(message)
        self.result = fail(
            message, code=code, suggestions=suggestions, recoverable=recoverable, **data
        )


def close_matches(value: str, candidates: list[str], n: int = 3) -> list[str]:
    """Return up to *n* close matches for *value* among *candidates*."""
    return get_close_matches(value, candidates, n=n, cutoff=0.6)


def did_you_mean(value: str, candidates: list[str]) -> str:
    """Return a ``" Did you mean: a, b?"`` suffix, or ``""`` if no close match."""
    matches = close_matches(value, candidates)
    if not matches:
        return ""
    return f" Did you mean: {', '.join(matches)}?"
