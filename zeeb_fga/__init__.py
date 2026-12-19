"""
Relationship-based authorization against OpenFGA (requires the "fga" extra).

Quick start:
    from zeeb_fga import FGAClient

    fga = FGAClient(api_url="https://fga.internal:8080", api_key="...", store_name="app")
    if await fga.check("user:42", "viewer", "document:7"):
        ...

Install with ``pip install zeebpy[fga]``. The extra is separate from ``all``:
it adds the OpenFGA SDK and its HTTP stack, which a project that does not
authorize through OpenFGA has no use for.

All public names are exported lazily (PEP 562): ``import zeeb_fga`` needs no
SDK, and the client names the extra the moment it is used without it.
"""

from __future__ import annotations

from typing import Any

# name -> submodule (all exports resolved lazily via __getattr__)
_EXPORTS = {
    # errors and value types (no SDK needed)
    "FGAUnavailable": "errors",
    "TupleKey": "types",
    "TupleCondition": "types",
    "CheckItem": "types",
    "TupleChange": "types",
    "ChangesPage": "types",
    # client (needs the SDK)
    "FGAClient": "client",
    "client_from_settings": "client",
    # model comparison (no SDK needed)
    "canonical_model": "model",
    "model_differences": "model",
    # viewset permission (needs zeeb_api, not the SDK)
    "FGAPermission": "permissions",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    module = importlib.import_module(f"{__name__}.{module_name}")
    value = getattr(module, name)
    globals()[name] = value  # cache for subsequent lookups
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
