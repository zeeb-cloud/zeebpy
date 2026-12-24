"""Which loaded modules are a project's own code (dropped when another project is worked on)."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from zeeb_agents._utils.project import _is_project_module


def _own(name: str, file: Path | str | None, root: Path) -> bool:
    return _is_project_module(name, SimpleNamespace(__file__=file), root.resolve())


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    (root / "migrations" / "blog").mkdir(parents=True)
    (root / ".venv" / "lib" / "settings").mkdir(parents=True)
    (root / "settings").mkdir()
    return root


def test_a_projects_own_code_is_told_from_what_only_lies_inside_or_beside_it(project: Path):
    assert _own("settings", project / "settings.py", project)
    assert _own("settings.local", project / "settings" / "local.py", project)
    assert _own("m0001", project / "migrations" / "blog" / "m0001.py", project)
    assert not _own("settings", project / ".venv" / "lib" / "settings" / "__init__.py", project)
    assert not _own("helper", project / "other.py", project)
    # A directory whose name only starts like the project's is another project.
    assert not _own("settings", project.parent / "shop2" / "settings.py", project)
    assert not _own("settings", project.parent / "settings.py", project)


def test_a_module_without_a_file_or_of_the_framework_is_not_the_projects(project: Path):
    assert not _own("sys", None, project)
    assert not _own("zeeb_orm.models", project / "zeeb_orm" / "models.py", project)
    assert _own("apps.blog.models", None, project)


def test_a_project_reached_through_a_link_is_the_same_project(project: Path):
    link = project.parent / "current"
    link.symlink_to(project, target_is_directory=True)
    assert _own("settings", link / "settings.py", project)
    assert _own("settings", project / "settings.py", link)
    # A link inside the project to code outside it is not the project's.
    outside = project.parent / "library"
    outside.mkdir()
    (project / "plugin").symlink_to(outside, target_is_directory=True)
    assert not _own("plugin", project / "plugin" / "__init__.py", project)


def test_a_relative_path_is_read_from_the_working_directory(
    project: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(project)
    assert _own("settings", os.path.join("migrations", "..", "settings.py"), project)
