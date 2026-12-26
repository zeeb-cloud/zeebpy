"""An entity's FilterSet changes after it was written: ``set_filterset``, ``set_filters``."""

from __future__ import annotations

import importlib
import random
import sys
from pathlib import Path

import pytest

import zeeb_agents as agents
from zeeb_adapter import adapter
from zeeb_agents.filters_scaffold import FILTERSET_LOOKUPS

POST = {
    "name": "Post",
    "fields": [
        {"name": "title", "type": "string", "max_length": 80},
        {"name": "price", "type": "integer"},
    ],
}


@pytest.fixture
async def project(tmp_path: Path) -> Path:
    res = await agents.create_project("demo", directory=str(tmp_path))
    assert res.success, res.message
    root = tmp_path / "demo"
    sys.path.insert(0, str(root))  # restored by conftest's _isolate_global_state
    for app in ("blog", "news"):
        assert (await adapter.create_app(app, project_root=root)).success
        assert (await adapter.define_entity(app, POST, project_root=root)).success
    return root


def _filters(root: Path, app: str = "blog") -> str:
    return (root / "apps" / app / "filters.py").read_text(encoding="utf-8")


async def _set(root: Path, filters: dict, app: str = "blog"):
    return await adapter.set_filters(app, "Post", filters, project_root=root)


async def test_it_is_written_changed_and_taken_away_and_each_again_does_nothing(project):
    first, second = {"title": ["exact"]}, {"price": ["gte", "lte"]}
    seen = [
        (result.status, result.data["previous"])
        for filters in (first, first, second, second, {}, {})
        if (result := await _set(project, filters)).success
    ]
    assert seen == [
        ("created", None),
        ("skipped", first),
        ("updated", first),
        ("skipped", second),
        ("removed", second),
        ("absent", None),
    ]
    assert "PostFilter" not in _filters(project) and "import Post" not in _filters(project)


async def test_a_changed_one_reads_as_one_written_that_way(project):
    await _set(project, {"title": ["exact"]})
    await _set(project, {"title": ["exact", "in"], "price": ["gte"]})
    await _set(project, {"title": ["exact", "in"], "price": ["gte"]}, app="news")
    assert _filters(project).replace("blog", "news") == _filters(project, "news")


async def test_what_else_is_in_the_class_stays(project):
    await _set(project, {"title": ["exact"]})
    path = project / "apps" / "blog" / "filters.py"
    path.write_text(
        path.read_text().replace(
            "class PostFilter(FilterSet):\n",
            "class PostFilter(FilterSet):\n    # ours\n    def cheap(self):\n        return 1\n\n",
        )
        + "\n\nMINE = 1\n"
    )
    assert (await _set(project, {"price": ["lt"]})).success
    source = _filters(project)
    assert "# ours" in source and "def cheap" in source and "MINE = 1" in source
    assert '"price": ["lt"],' in source and "title" not in source


async def test_one_that_an_endpoint_uses_is_not_taken_away(project):
    """Its import would be left behind, and the app would not start."""
    resource = {"filters": {"title": ["exact"]}}
    assert (await adapter.expose_resource("blog", "Post", resource, project_root=project)).success
    before = _filters(project)
    kept = await _set(project, {})
    assert kept.success and kept.status == "skipped"
    assert "apps/blog/views.py" in kept.warnings[0] and _filters(project) == before
    refused = await agents.set_filterset("blog", "Post", {}, project_id=project)
    assert not refused.success and refused.data["error_code"] == "filterset_in_use"

    assert (await adapter.unexpose_resource("blog", "Post", project_root=project)).success
    assert (await _set(project, {})).status == "removed"
    assert "PostFilter" not in (project / "apps" / "blog" / "views.py").read_text()
    importlib.import_module("apps.blog.views")


async def test_another_app_s_own_of_the_same_name_is_no_use_of_it_and_an_import_is(project):
    await _set(project, {"title": ["exact"]})
    await _set(project, {"title": ["exact"]}, app="news")
    other = project / "apps" / "news" / "signals_of_ours.py"
    other.write_text("from apps.blog.filters import PostFilter as Theirs\n")
    kept = await _set(project, {})
    assert kept.status == "skipped" and "signals_of_ours.py" in kept.warnings[0]
    other.unlink()
    assert (await _set(project, {})).status == "removed"
    assert "class PostFilter" in _filters(project, "news")


@pytest.mark.parametrize("filters", [{"title": ["near"]}, {"title": []}, {"a b": ["exact"]}])
async def test_a_wrong_one_writes_nothing(project, filters):
    await _set(project, {"title": ["exact"]})
    before = _filters(project)
    refused = await _set(project, filters)
    assert not refused.success and _filters(project) == before


async def test_a_file_that_does_not_parse_is_left_alone(project):
    path = project / "apps" / "blog" / "filters.py"
    path.write_text("class PostFilter(FilterSet:\n")
    refused = await _set(project, {"title": ["exact"]})
    assert not refused.success and refused.error_code == "syntax_error"
    assert path.read_text() == "class PostFilter(FilterSet:\n"


async def test_fields_that_are_not_written_out_are_not_said_to_be_known(project):
    await _set(project, {"title": ["exact"]})
    path = project / "apps" / "blog" / "filters.py"
    source = path.read_text()
    start = source.index("        fields = {")
    path.write_text("SHARED = {}\n" + source[:start] + "        fields = SHARED\n")
    changed = await _set(project, {"price": ["gte"]})
    assert changed.status == "updated" and changed.data["previous"] is None


@pytest.mark.parametrize("seed", range(20))
async def test_any_order_of_changes_ends_as_the_last_one_says(project, seed):
    rng = random.Random(seed)
    module = "apps.blog.filters"
    for _ in range(6):
        names = rng.sample(["title", "price", "id"], rng.randint(0, 3))
        wanted = {name: rng.sample(sorted(FILTERSET_LOOKUPS), rng.randint(1, 4)) for name in names}
        result = await _set(project, wanted)
        assert result.success, result.message
        for loaded in [name for name in sys.modules if name.startswith("apps")]:
            sys.modules.pop(loaded)
        importlib.invalidate_caches()
        if (project / "apps" / "blog" / "filters.py").exists():
            namespace: dict = {}
            source = _filters(project).replace("from .models import Post", "Post = None")
            source = source.replace("from zeeb_api.filters import FilterSet", "FilterSet = object")
            exec(compile(source, module, "exec"), namespace)  # noqa: S102
            found = namespace.get("PostFilter")
            assert (found.Meta.fields if found else {}) == wanted


async def test_an_entity_that_goes_takes_its_filters_along(project):
    """Left behind, their import of the model stops every filtered endpoint of the app."""
    other = {**POST, "name": "Comment"}
    assert (await adapter.define_entity("blog", other, project_root=project)).success
    for name in ("Post", "Comment"):
        resource = {"filters": {"title": ["exact"]}}
        assert (await adapter.expose_resource("blog", name, resource, project_root=project)).success
    assert (await adapter.unexpose_resource("blog", "Post", project_root=project)).success
    assert (await adapter.remove_entity("blog", "Post", project_root=project)).success
    source = _filters(project)
    assert "Post" not in source and "class CommentFilter" in source
    assert "from .models import Comment" in source
