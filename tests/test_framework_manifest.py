"""The framework manifest a host reads without importing zeebpy's code."""

from __future__ import annotations

import importlib
import inspect
import json
import tomllib
from importlib.metadata import entry_points
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_MANIFEST = _ROOT / "framework-port.toml"

#: The adapter-port's group names (names only: which operations a group holds is
#: the port's own table, and the contract snapshot already pins every operation).
_PORT_GROUPS = {
    "core", "http_resources", "functions", "tests", "auth", "users", "config",
    "logs", "deploy", "data", "migrations", "rollback", "renames", "filters",
}  # fmt: skip


def _manifest() -> dict:
    return tomllib.loads(_MANIFEST.read_text(encoding="utf-8"))


def test_manifest_parses_and_names_the_adapter_module():
    manifest = _manifest()
    framework = manifest["framework"]
    assert framework["key"] == "zeebpy"
    assert framework["client_template"] == "zeeb-api-envelope-v1"

    # entry_point is a module path, the same module the distribution advertises.
    module = importlib.import_module(framework["entry_point"])
    advertised = {
        ep.name: ep.value for ep in entry_points(group="framework_port.adapters")
    }
    assert advertised.get(framework["key"]) == framework["entry_point"]
    assert importlib.import_module(advertised["zeebpy"]) is module

    groups = framework["adapter_groups"]
    assert "core" in groups and len(set(groups)) == len(groups)
    assert set(groups) <= _PORT_GROUPS
    # The port's core is what every framework does; serving resources and migrating
    # are groups of their own, and zeebpy declares both.
    assert {"http_resources", "migrations"} <= set(groups)
    # every operation of the snapshot is on the module, and is a coroutine function
    snapshot = json.loads((_ROOT / "tests/contract/zeeb_adapter.json").read_text())
    operations = [name for name in snapshot if not name.startswith("shapes.")]
    assert operations
    for name in operations:
        assert inspect.iscoroutinefunction(getattr(module, name, None)), name


def test_manifest_declares_runtime_guards_and_supplements():
    manifest = _manifest()
    runtime = manifest["runtime"]
    assert runtime["healthcheck_path"] == "/health" and runtime["port"] == 8000
    assert "{package}" in " ".join(runtime["start_command"])
    # Behind a host's route prefix (--root-path) the API sits at /v1 (the scaffold reads the env).
    assert runtime["environment"] == {"API_PREFIX": "/v1"}
    guards = manifest["guards"]
    assert guards["skeleton_files"] and guards["generated_files"]["models.py"]
    assert "django" in guards["foreign_import_roots"]
    assert guards["mismatch_hint"].strip()
    assert guards["message_tool_names"]
    supplements = manifest["docs"]["supplements"]
    assert supplements and all(text.strip() for text in supplements.values())
    assert sum(len(t.encode()) for t in supplements.values()) <= 256 * 1024


def test_manifest_declares_the_extras_its_database_drivers_come_in():
    """A host installs the adapter with ``package_extras``; the base package carries no
    driver, so those extras must provide both drivers the manifest names, and the
    migrator must use the one declared for it."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    from zeeb_orm.db.urls import sync_database_url

    runtime = _manifest()["runtime"]
    optional = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "optional-dependencies"
    ]
    extras = runtime["package_extras"]
    assert extras and set(extras) <= set(optional)
    provided = {
        canonicalize_name(Requirement(requirement).name)
        for extra in extras
        for requirement in optional[extra]
    }
    # A driver's name is the module it imports as; psycopg2 ships as psycopg2-binary.
    distributions = {"psycopg2": {"psycopg2", "psycopg2-binary"}}
    for driver in (runtime["database_driver"], runtime["migration_database_driver"]):
        assert distributions.get(driver, {driver}) & provided, driver
    url = f"postgresql+{runtime['database_driver']}://u:p@h:5432/d"
    assert sync_database_url(url).startswith(
        f"postgresql+{runtime['migration_database_driver']}://"
    )


def test_the_extras_provide_every_driver_the_scaffolds_tests_connect_with():
    """A host installs the adapter with ``package_extras`` and nothing else of zeebpy's
    optional dependencies. A scaffolded project's own test suite runs on the database its
    conftest names (``<dialect>+<driver>://``), so each driver named there must come with
    those extras, or a fresh project's tests cannot import it where the app runs."""
    import re

    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    from zeeb_orm.scaffold import harness

    templates = [value for value in vars(harness).values() if isinstance(value, str)]
    drivers = {
        match.group(1)
        for template in templates
        for match in re.finditer(r"\b[a-z][a-z0-9]*\+([a-z][a-z0-9_]*)://", template)
    }
    assert drivers, "the scaffold's test configuration names a database URL"
    optional = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "optional-dependencies"
    ]
    provided = {
        canonicalize_name(Requirement(requirement).name)
        for extra in _manifest()["runtime"]["package_extras"]
        for requirement in optional[extra]
    }
    # A driver's name is the module it imports as; psycopg2 ships as psycopg2-binary.
    distributions = {"psycopg2": {"psycopg2", "psycopg2-binary"}}
    missing = sorted(d for d in drivers if not distributions.get(d, {d}) & provided)
    assert not missing, f"package_extras provides no distribution of {missing}"


def test_manifest_ships_in_the_wheel():
    config = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    hatch = config["tool"]["hatch"]["build"]["targets"]
    # the default sdist carries every tracked file, the manifest included
    assert "sdist" not in hatch
    included = hatch["wheel"]["force-include"]
    assert included["framework-port.toml"] == "zeeb_adapter/framework-port.toml"
