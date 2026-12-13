"""The distribution advertises its adapter module to a host by entry point."""

import inspect
import json
from importlib.metadata import entry_points
from pathlib import Path

GROUP = "framework_port.adapters"
SNAPSHOT = Path(__file__).parent / "contract" / "zeeb_adapter.json"


def test_the_adapter_module_is_advertised():
    found = [ep for ep in entry_points(group=GROUP) if ep.name == "zeebpy"]
    assert len(found) == 1
    module = found[0].load()
    assert module.__name__ == "zeeb_adapter.adapter"
    # An operation's snapshot entry is {"data_keys": [...], "params": [...]};
    # the "shapes.*" entries describe shapes and have a different layout.
    snapshot = json.loads(SNAPSHOT.read_text())
    operations = [
        name
        for name, entry in snapshot.items()
        if isinstance(entry, dict) and set(entry) == {"data_keys", "params"}
    ]
    assert operations
    for name in operations:
        assert inspect.iscoroutinefunction(getattr(module, name)), name
