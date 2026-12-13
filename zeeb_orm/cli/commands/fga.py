"""fga command - write or verify the OpenFGA authorization model.

``python manage.py fga migrate`` makes the store hold the model file: it
creates the store when no store has the name, compares the store's newest
model with the file, and writes the file only when they differ, so running it
on every deploy is cheap and idempotent. ``python manage.py fga check-model``
makes no change: it fails, naming the differing types, when the store's model
is not the file's.

The model file is the JSON the OpenFGA write API takes (what ``fga model
transform`` prints). Comparison ignores what the server adds on its own
(:mod:`zeeb_fga.model`). Needs the "fga" extra.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from zeeb_orm.cli.output import fail, ok

#: The settings the client is built from.
_CLIENT_SETTINGS = (
    "FGA_API_URL",
    "FGA_API_KEY",
    "FGA_STORE_NAME",
    "FGA_CA_FILE",
    "FGA_TIMEOUT_SECONDS",
    "FGA_MAX_RETRIES",
)


def _settings() -> Any:
    from zeeb_api.conf import settings

    return settings


def _client(store: str | None = None) -> Any:
    """An FGAClient from the project's ``FGA_*`` settings, for *store* if given."""
    from zeeb_fga.client import client_from_settings

    settings = _settings()
    values = {name: getattr(settings, name, "") for name in _CLIENT_SETTINGS}
    if store:
        values["FGA_STORE_NAME"] = store
    return client_from_settings(SimpleNamespace(**values))


async def _migrate(client: Any, model: dict) -> dict:
    from zeeb_fga.model import model_differences

    store_id = await client.ensure_store()
    latest = await client.latest_model()
    if latest is not None and not model_differences(latest, model):
        return {"store_id": store_id, "model_id": latest.get("id"), "changed": False}
    model_id = await client.write_model(model)
    return {"store_id": store_id, "model_id": model_id, "changed": True}


async def _check(client: Any, model: dict) -> dict:
    from zeeb_fga.model import model_differences

    store_id = await client.store_id()
    latest = await client.latest_model()
    return {
        "store_id": store_id,
        "model_id": (latest or {}).get("id"),
        "differing_types": model_differences(latest, model),
    }


async def _run(action: str, client: Any, model: dict) -> dict:
    try:
        if action == "migrate":
            return await _migrate(client, model)
        return await _check(client, model)
    finally:
        await client.aclose()


def run_fga(
    action: str, model: str | None, store: str | None, json_output: bool = False
) -> int:
    """Run ``fga migrate`` or ``fga check-model``; return the exit code.

    Args:
        action: ``"migrate"`` or ``"check-model"``.
        model: The model JSON file; default ``settings.FGA_MODEL_FILE``.
        store: The store's name; default ``settings.FGA_STORE_NAME``.
        json_output: Print the result envelope instead of prose.
    """
    command = f"python manage.py fga {action}"
    try:
        import zeeb_fga.client  # noqa: F401  (raises without the extra)
    except ImportError:  # pragma: no cover - the extra is installed wherever this is tested
        return fail(
            "manage.py fga needs the fga extra.",
            code="dependency_missing",
            next_command='pip install "zeebpy[fga]"',
            json_output=json_output,
        )

    from zeeb_api.exceptions import ImproperlyConfigured
    from zeeb_fga.errors import FGAUnavailable

    settings = _settings()
    model_path = model or getattr(settings, "FGA_MODEL_FILE", "")
    if not model_path:
        return fail(
            "No model file: set FGA_MODEL_FILE in settings.py or pass --model.",
            code="setting_not_found",
            next_command=f"{command} --model <path to the model JSON>",
            json_output=json_output,
        )
    path = Path(model_path)
    if not path.is_file():
        return fail(
            f"Model file not found: {path}",
            code="file_not_found",
            next_command="fga model transform --file <model>.fga > " + str(path),
            json_output=json_output,
            searched_in=str(path.resolve()),
        )
    try:
        wanted = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return fail(
            f"The model file is not JSON: {exc}",
            code="invalid_input",
            next_command=f"python -m json.tool {path}",
            json_output=json_output,
        )
    if not isinstance(wanted, dict) or "type_definitions" not in wanted:
        return fail(
            "The model file is not an authorization model (no type_definitions).",
            code="invalid_input",
            next_command="fga model transform --file <model>.fga > " + str(path),
            json_output=json_output,
        )

    try:
        client = _client(store)
    except ImproperlyConfigured as exc:
        return fail(
            str(exc),
            code="setting_not_found",
            next_command="set FGA_API_URL and FGA_STORE_NAME in settings.py, then: " + command,
            json_output=json_output,
        )

    try:
        result = asyncio.run(_run(action, client, wanted))
    except FGAUnavailable as exc:
        if exc.reason == "invalid":
            return fail(
                f"OpenFGA refused the request: {exc}",
                code="invalid_input",
                next_command=(
                    "python manage.py fga migrate" if action == "check-model" else command
                ),
                json_output=json_output,
                reason=exc.reason,
            )
        return fail(
            f"OpenFGA at {client.api_url} gave no answer: {exc}",
            code="server_not_reachable",
            next_command=f"curl -fsS {client.api_url}/healthz",
            json_output=json_output,
            reason=exc.reason,
        )

    if action == "migrate":
        verb = "Wrote" if result["changed"] else "Unchanged:"
        return ok(
            f"{verb} model {result['model_id']} in store {result['store_id']}.",
            json_output=json_output,
            **result,
        )
    differing = result["differing_types"]
    if differing:
        return fail(
            f"The store's model differs from {path} in: {', '.join(differing)}.",
            code="verification_failed",
            next_command="python manage.py fga migrate",
            json_output=json_output,
            **result,
        )
    return ok(
        f"The store's model {result['model_id']} matches {path}.",
        json_output=json_output,
        **{k: v for k, v in result.items() if k != "differing_types"},
    )
