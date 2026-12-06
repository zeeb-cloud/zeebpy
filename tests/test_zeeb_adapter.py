"""zeebpy's adapter for a host's framework port (``zeeb_adapter``).

A host drives a project through a neutral port: it asks for an entity, a
resource, a migration, and reads back a neutral snapshot. This package is the
one place that translates between that vocabulary and zeebpy's own. It talks to
the host in plain data only and runs where only the framework is installed, so
it loads no ``zeeb*`` package but zeebpy's own; and its writes converge, so a
repeated call reports ``skipped``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import zeeb_agents

#: zeebpy's own packages: the only ``zeeb*`` imports the adapter may load.
ZEEBPY = {"zeeb_orm", "zeeb_api", "zeeb_agents", "zeeb_adapter", "zeebpy"}

ORDER = {
    "name": "Order",
    "fields": [{"name": "total", "type": "decimal", "max_digits": 10, "decimal_places": 2}],
}


def test_the_adapter_loads_no_zeeb_package_but_zeebpys_own():
    probe = "import json, sys, zeeb_adapter.adapter; print(json.dumps(sorted(sys.modules)))"
    loaded = json.loads(
        subprocess.run(
            [sys.executable, "-I", "-c", probe], capture_output=True, text=True, check=True
        ).stdout
    )
    roots = {name.split(".")[0] for name in loaded}
    foreign = sorted(root for root in roots if root.startswith("zeeb") and root not in ZEEBPY)
    assert not foreign, f"zeeb_adapter loads packages that are not zeebpy's: {foreign}"


@pytest.fixture
async def project(tmp_path: Path) -> Path:
    res = await zeeb_agents.create_project("demo", directory=str(tmp_path))
    assert res.success, res.message
    root = tmp_path / "demo"
    sys.path.insert(0, str(root))  # restored by conftest's _isolate_global_state
    return root


async def test_an_entity_exposed_and_migrated_on_a_fresh_project(project: Path):
    from zeeb_adapter import adapter

    results = [
        await adapter.create_app("shop", project_root=project),
        await adapter.define_entity("shop", ORDER, project_root=project),
        await adapter.expose_resource("shop", "Order", {}, project_root=project),
        await adapter.make_migrations(None, project_root=project),
    ]

    assert [(r.success, r.status) for r in results] == [(True, "created")] * 4, [
        r.message for r in results
    ]
    assert (project / "apps" / "shop" / "models.py").read_text().count("class Order(") == 1


async def test_defining_the_same_entity_twice_converges(project: Path):
    from zeeb_adapter import adapter

    await adapter.create_app("shop", project_root=project)
    await adapter.define_entity("shop", ORDER, project_root=project)
    models = (project / "apps" / "shop" / "models.py").read_text()

    again = await adapter.define_entity("shop", ORDER, project_root=project)

    assert (again.success, again.status) == (True, "skipped"), again.message
    assert (project / "apps" / "shop" / "models.py").read_text() == models
