"""``startproject --here``: the project goes into the directory a host chose, not one below it.

A host runs the manifest's ``scaffold_command`` in the directory the project is
to live in and then works there: it installs the requirements, starts the app
and calls the adapter with that directory as the project root. Without
``--here`` the tree landed one level down, in ``<package>/``, where none of that
found it ("Not inside a Zeeb project").
"""

from __future__ import annotations

import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from zeeb_orm.cli.commands.startproject import run_startproject

_ROOT = Path(__file__).resolve().parents[1]


def _scaffold_command(package: str) -> list[str]:
    manifest = (_ROOT / "framework-port.toml").read_text(encoding="utf-8")
    runtime = tomllib.loads(manifest)["runtime"]
    return [token.replace("{package}", package) for token in runtime["scaffold_command"]]


def test_here_writes_the_project_into_the_directory_itself(tmp_path):
    assert run_startproject("shop", str(tmp_path), here=True) == 0

    assert (tmp_path / "manage.py").is_file()
    assert (tmp_path / "shop" / "settings.py").is_file()
    assert (tmp_path / "apps" / "accounts" / "models.py").is_file()
    assert (tmp_path / "requirements.txt").is_file()
    assert not (tmp_path / "shop" / "manage.py").exists()


def test_without_here_the_project_is_a_new_directory(tmp_path):
    assert run_startproject("shop", str(tmp_path)) == 0

    assert (tmp_path / "shop" / "manage.py").is_file()
    assert not (tmp_path / "manage.py").exists()


def test_here_creates_a_directory_that_does_not_exist_yet(tmp_path):
    target = tmp_path / "backend"
    assert run_startproject("shop", str(target), here=True) == 0
    assert (target / "manage.py").is_file()


def test_here_keeps_what_the_directory_already_holds(tmp_path):
    (tmp_path / "notes.txt").write_text("mine")
    (tmp_path / ".marker").mkdir()

    assert run_startproject("shop", str(tmp_path), here=True) == 0

    assert (tmp_path / "notes.txt").read_text() == "mine"
    assert (tmp_path / ".marker").is_dir()


@pytest.mark.parametrize(
    "taken", ["manage.py", "apps", "shop", ".env"], ids=["manage", "apps", "package", "env"]
)
def test_here_refuses_a_directory_holding_what_it_would_write(tmp_path, taken, capsys):
    if "." in taken.lstrip("."):
        (tmp_path / taken).write_text("existing")
    else:
        (tmp_path / taken).mkdir()
    before = sorted(path.name for path in tmp_path.iterdir())

    assert run_startproject("shop", str(tmp_path), here=True) == 1

    assert sorted(path.name for path in tmp_path.iterdir()) == before
    captured = capsys.readouterr()
    assert f"already holds {taken}" in captured.err + captured.out


def test_here_removes_only_what_it_wrote_when_it_fails(tmp_path, monkeypatch):
    (tmp_path / "notes.txt").write_text("mine")
    from zeeb_orm.cli.commands import startproject

    real = startproject._project_files

    def broken(name):
        files = real(name)
        files["tests/test_smoke.py"] = None  # write_text(None) raises mid-way
        return files

    monkeypatch.setattr(startproject, "_project_files", broken)

    assert run_startproject("shop", str(tmp_path), here=True) == 1

    assert sorted(path.name for path in tmp_path.iterdir()) == ["notes.txt"]


def test_the_manifests_scaffold_command_leaves_manage_py_where_it_ran(tmp_path):
    """What a host does: run the declared command where the project lives, then find it there."""
    command = _scaffold_command("validationproject")
    assert command[:2] == ["zeeb", "startproject"]
    cli = [sys.executable, "-m", "zeeb_orm.cli.main", *command[1:]]

    completed = subprocess.run(cli, cwd=tmp_path, capture_output=True, text=True, check=False)

    assert completed.returncode == 0, completed.stderr + completed.stdout
    assert (tmp_path / "manage.py").is_file(), shlex.join(command)
    assert (tmp_path / "validationproject" / "asgi.py").is_file()


def test_an_app_is_created_where_the_manifests_scaffold_ran(tmp_path):
    """Where a host's smoke run failed: ``create_app`` rooted where the scaffold ran."""
    import asyncio

    from zeeb_agents.project import create_app

    cli = [sys.executable, "-m", "zeeb_orm.cli.main", *_scaffold_command("validationproject")[1:]]
    subprocess.run(cli, cwd=tmp_path, capture_output=True, text=True, check=True)

    result = asyncio.run(create_app(name="smoke", project_root=tmp_path))

    assert result.success, result.message
    assert (tmp_path / "apps" / "smoke" / "models.py").is_file()


def test_here_refuses_a_dangling_symlink_where_it_would_write(tmp_path):
    outside = tmp_path / "outside"
    target = tmp_path / "project"
    target.mkdir()
    (target / "README.md").symlink_to(outside / "README.md")

    assert run_startproject("shop", str(target), here=True) != 0

    assert not outside.exists()
    assert (target / "README.md").is_symlink()
    assert not (target / "manage.py").exists()
