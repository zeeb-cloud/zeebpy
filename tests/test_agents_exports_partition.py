"""Every ``zeeb_agents`` export is either called by the adapter or listed as not."""

from __future__ import annotations

import ast
from pathlib import Path

import zeeb_adapter
import zeeb_adapter.adapter
import zeeb_agents


def _called_by_the_adapter() -> set[str]:
    tree = ast.parse(Path(zeeb_adapter.adapter.__file__).read_text(encoding="utf-8"))
    return {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "zeeb_agents"
    }


def test_every_agents_export_is_called_by_the_adapter_or_listed():
    unaccounted = (
        set(zeeb_agents.__all__)
        - _called_by_the_adapter()
        - zeeb_adapter.AGENT_FUNCTIONS_WITHOUT_PORT_OPERATION
    )
    assert not unaccounted, (
        f"zeeb_agents exports {sorted(unaccounted)}: call each from zeeb_adapter/adapter.py "
        "or list it in zeeb_adapter.AGENT_FUNCTIONS_WITHOUT_PORT_OPERATION"
    )


def test_the_listed_names_are_real_exports_the_adapter_does_not_call():
    listed = zeeb_adapter.AGENT_FUNCTIONS_WITHOUT_PORT_OPERATION
    assert not listed - set(zeeb_agents.__all__), "listed names that zeeb_agents does not export"
    assert not listed & _called_by_the_adapter(), "listed, but the adapter calls them"
