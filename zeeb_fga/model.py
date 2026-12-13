"""Comparing authorization models the way the server stores them.

A model read back from OpenFGA is not byte-for-byte what was written: the
server fills in proto defaults (an empty ``condition`` on every related type,
an empty ``module``, ``relations: {}`` on a type without any) and keeps types
in the order they were written. :func:`canonical_model` removes both, so that
``manage.py fga migrate`` writes a model only when it really changed.

Two empty objects carry meaning and are kept: ``this: {}`` (a relation
assigned directly) and ``wildcard: {}`` (``user:*``).
"""

from __future__ import annotations

from typing import Any

__all__ = ["canonical_model", "model_differences"]

#: Keys whose empty object is a marker, not a default.
_MEANINGFUL_EMPTY = frozenset({"this", "wildcard"})


def _prune(value: Any) -> Any:
    if isinstance(value, dict):
        pruned = {}
        for key, item in value.items():
            item = _prune(item)
            if item is None or item == "":
                continue
            if item in ({}, []) and key not in _MEANINGFUL_EMPTY:
                continue
            pruned[key] = item
        return pruned
    if isinstance(value, list):
        return [_prune(item) for item in value]
    return value


def canonical_model(model: dict) -> dict:
    """*model* with proto defaults dropped and its types sorted by name.

    Keeps ``schema_version``, ``type_definitions`` (sorted by ``type``) and
    ``conditions``; the ``id`` a stored model carries is not part of it.
    """
    types = [_prune(t) for t in model.get("type_definitions") or ()]
    return {
        "schema_version": model.get("schema_version") or "",
        "type_definitions": sorted(types, key=lambda t: t.get("type", "")),
        "conditions": _prune(model.get("conditions") or {}),
    }


def model_differences(current: dict | None, wanted: dict) -> list[str]:
    """What differs between two models: type names, ``condition:<name>``, ``schema_version``.

    *current* ``None`` (a store without a model) differs in everything *wanted* has.
    An empty list means the models are the same.
    """
    have = canonical_model(current or {})
    want = canonical_model(wanted)
    differing: list[str] = []
    if have["schema_version"] != want["schema_version"]:
        differing.append("schema_version")
    have_types = {t.get("type"): t for t in have["type_definitions"]}
    want_types = {t.get("type"): t for t in want["type_definitions"]}
    for name in sorted(set(have_types) | set(want_types), key=str):
        if have_types.get(name) != want_types.get(name):
            differing.append(str(name))
    have_conditions, want_conditions = have["conditions"], want["conditions"]
    for name in sorted(set(have_conditions) | set(want_conditions)):
        if have_conditions.get(name) != want_conditions.get(name):
            differing.append(f"condition:{name}")
    return differing
