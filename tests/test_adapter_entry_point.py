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
    # The snapshot lists the operations and, under "shapes.", the shapes.
    operations = [k for k in json.loads(SNAPSHOT.read_text()) if not k.startswith("shapes.")]
    assert operations
    for name in operations:
        assert inspect.iscoroutinefunction(getattr(module, name)), name
