"""The public surfaces a host calls, zeeb_agents and zeeb_adapter, only ever grow.

Downstream projects install zeebpy from ``main``, so a push there is a release,
and a host calls these functions by name, by position and by the ``data`` keys
they document; it validates against the adapter's shapes by name. The drift
tests compare the code with its own docs — both of which one change can edit
together. This compares each surface with a golden file,
``tests/contract/<package>.json``, that only additive changes may move:

- every exported name stays exported;
- a function's parameters keep their names and order, a new one is appended
  after them and has a default, and a parameter with a default keeps it;
- every ``data`` key in a ``Returns data:`` block stays documented.

After an additive change, refresh the files::

    ZEEB_UPDATE_CONTRACT=1 pytest tests/test_agents_contract_snapshot.py

The refresh refuses to write while any rule above is broken.
"""

from __future__ import annotations

import inspect
import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest

import zeeb_agents
from zeeb_adapter import adapter, shapes
from zeeb_agents.capabilities import _returns

CONTRACT = Path(__file__).parent / "contract"


def _function_entry(obj: Callable) -> dict:
    params = inspect.signature(obj).parameters.values()
    return {
        "params": [[p.name, p.default is not inspect.Parameter.empty] for p in params],
        "data_keys": sorted({r["key"] for r in _returns(inspect.getdoc(obj))}),
    }


def _agents_surface() -> dict[str, dict]:
    surface: dict[str, dict] = {}
    for name in sorted(zeeb_agents.__all__):
        obj = getattr(zeeb_agents, name)
        is_function = inspect.isfunction(obj) or inspect.iscoroutinefunction(obj)
        surface[name] = _function_entry(obj) if is_function else {}
    return surface


def _adapter_surface() -> dict[str, dict]:
    """The adapter's operations (its public coroutines) and every name its shapes export."""
    surface = {
        name: _function_entry(obj)
        for name, obj in sorted(vars(adapter).items())
        if not name.startswith("_")
        and inspect.iscoroutinefunction(obj)
        and obj.__module__ == adapter.__name__
    }
    surface.update({f"shapes.{name}": {} for name in sorted(shapes.__all__)})
    return surface


SURFACES: dict[str, Callable[[], dict[str, dict]]] = {
    "zeeb_agents": _agents_surface,
    "zeeb_adapter": _adapter_surface,
}


def _violations(golden: dict[str, dict], current: dict[str, dict]) -> list[str]:
    problems: list[str] = []
    for name, before in golden.items():
        now = current.get(name)
        if now is None:
            problems.append(f"{name}: removed from the public surface")
            continue
        if "params" in before:
            if "params" not in now:
                problems.append(f"{name}: no longer a function")
                continue
            old, new = before["params"], now["params"]
            if [p for p, _ in new[: len(old)]] != [p for p, _ in old]:
                problems.append(
                    f"{name}: parameters {[p for p, _ in old]} became "
                    f"{[p for p, _ in new[: len(old)]]} — never rename, remove or reorder"
                )
            else:
                for (param, had_default), (_, has_default) in zip(old, new):
                    if had_default and not has_default:
                        problems.append(f"{name}: parameter '{param}' lost its default")
            for param, has_default in new[len(old):]:
                if not has_default:
                    problems.append(f"{name}: new parameter '{param}' must have a default")
            gone = sorted(set(before.get("data_keys", [])) - set(now.get("data_keys", [])))
            if gone:
                problems.append(f"{name}: documented data keys removed: {gone}")
    return problems


@pytest.mark.parametrize("package", sorted(SURFACES))
def test_the_public_surface_only_grows(package: str):
    golden_file = CONTRACT / f"{package}.json"
    golden = json.loads(golden_file.read_text(encoding="utf-8"))
    current = SURFACES[package]()
    problems = _violations(golden, current)
    assert not problems, f"{package} contract broken:\n  " + "\n  ".join(problems)

    if os.environ.get("ZEEB_UPDATE_CONTRACT"):
        golden_file.write_text(
            json.dumps(current, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
    else:
        added = sorted(set(current) - set(golden))
        assert not added, (
            f"new exports {added} are not in {golden_file.name}; refresh it with "
            "ZEEB_UPDATE_CONTRACT=1 pytest tests/test_agents_contract_snapshot.py"
        )


def test_the_rules_catch_what_they_promise():
    def fn(params, keys=("x", "y")):
        return {"f": {"params": params, "data_keys": list(keys)}}

    golden = fn([["a", False], ["b", True]])
    assert _violations(golden, fn([["a", False], ["b", True], ["c", True]], "xyz")) == []
    assert _violations(golden, {}) == ["f: removed from the public surface"]
    assert _violations(golden, fn([["b", True], ["a", False]]))  # reordered
    assert _violations(golden, fn([["a", False], ["b", False]]))  # default dropped
    assert _violations(golden, fn([["a", False], ["b", True], ["c", False]]))  # required added
    assert _violations(golden, fn([["a", False], ["b", True]], "x"))  # data key removed
