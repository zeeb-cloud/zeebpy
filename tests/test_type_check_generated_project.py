"""Correct code of a generated project passes a type checker, and a real mistake does not.

Users run pyright over their project. An annotation of ours that is wrong shows up
there as an error in *their* correct code, which nobody can tell from a mistake. So a
scaffolded project with a feature, plus the hand-written code the docs teach, is
checked here in pyright's basic mode and has to come out without one error; a copy
with a misspelled attribute has to report exactly that line, or the clean result
would only mean that everything had become ``Any``.

What a model gains only at run time (``<foreign key>_id`` and reverse accessors) is
``zeeb_adapter.adapter.type_check_profile``'s to name:
``tests/test_adapter_type_check_profile.py``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import nodejs_wheel
import pyright
import pytest

import zeeb_agents

_NODE = Path(nodejs_wheel.__file__).parent / (
    "node.exe" if sys.platform == "win32" else "bin/node"
)
_PYRIGHT = Path(pyright.__file__).parent / "dist" / "index.js"

SPEC = {
    "name": "shop",
    "entities": [
        {
            "name": "Customer",
            "fields": [
                {"name": "name", "type": "string"},
                {"name": "email", "type": "email", "unique": True},
            ],
        },
        {
            "name": "Order",
            "workflow": {
                "states": ["open", "closed"],
                "transitions": [{"name": "close", "from": "open", "to": "closed"}],
            },
            "fields": [
                {"name": "number", "type": "string", "max_length": 40},
                {"name": "total", "type": "decimal"},
                {"name": "paid", "type": "bool", "default": False},
                {
                    "name": "customer",
                    "type": "relation",
                    "target": "Customer",
                    "related_name": "orders",
                },
                {
                    "name": "watchers",
                    "type": "relation",
                    "target": "Customer",
                    "cardinality": "many-to-many",
                    "related_name": "watched",
                },
            ],
            "functions": [{"name": "on_saved", "kind": "hook", "trigger": "post_save"}],
        },
    ],
    "functions": [
        {"name": "revenue", "kind": "endpoint", "path": "/orders/revenue", "body": "return {}"},
        {"name": "nightly", "kind": "task", "schedule": "0 2 * * *"},
        {"name": "IsShopStaff", "kind": "rule", "logic": "staff_only"},
    ],
    "api": {
        "operations": ["list", "retrieve", "create", "update", "delete"],
        "authentication": "required",
    },
}

#: Written by hand, and correct.
SERVICES = '''"""Order services."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from zeeb_api.exceptions import PermissionException, ResourceNotFoundException
from zeeb_api.viewsets import ModelViewSet, action
from zeeb_orm import Q
from zeeb_orm.db import atomic

from .models import Customer, Order
from .serializers import OrderSerializer


def label(order: Order) -> str:
    return f"{order.number} ({order.total})"


async def pay(order_id: UUID, percent: int = 0) -> Order:
    order = await Order.objects.filter(id=order_id).first()
    if order is None:
        raise ResourceNotFoundException("No such order")
    async with atomic():
        order.total = order.total * Decimal(100 - percent) / 100
        order.paid = True
        await order.save()
    return order


async def open_orders() -> dict[str, str]:
    rows = await Order.objects.filter(Q(paid=False)).order_by("-created_at")
    return {str(row.id): label(row) for row in rows}


async def rename(customer_id: UUID, name: str) -> tuple[str, str]:
    customer = await Customer.objects.get(id=customer_id)
    customer.name = name
    await customer.save()
    return str(customer.pk), customer.name


class DiscountViewSet(ModelViewSet):
    queryset = Order.objects
    serializer_class = OrderSerializer

    @action(detail=True, methods=["post"])
    async def discount(self, request, pk=None):
        data = self.get_action_request_body()
        order = await self.get_object()
        order.total = order.total * (100 - data["percent"]) / 100
        await order.save()
        return OrderSerializer(order).data

    async def perform_create(self, serializer):
        if self.request.state.user is None:
            raise PermissionException("Sign in first")
        await serializer.save()
'''

#: The custom managers of docs/orm/models.md and the fields of docs/orm/fields.md, in use.
NOTES = '''"""A model with managers of its own, a JSON column and nullable ones."""

from __future__ import annotations

import datetime

from zeeb_orm import Manager, Model, QuerySet, fields
from zeeb_orm.models.base import metadata


class NoteQuerySet(QuerySet):
    def recent(self):
        return self.order_by("-id")


class PinnedManager(Manager):
    def get_queryset(self):
        return super().get_queryset().filter(pinned=True)

    def titled(self, title: str):
        return self.filter(title=title)


def next_position() -> int:
    return 1


class Note(Model):
    title = fields.CharField(max_length=80)
    position = fields.IntegerField(default=next_position)
    pinned = fields.BooleanField(default=False)
    settings = fields.JSONField(default=dict)
    written_on = fields.DateField(default=datetime.date.today)
    archived_at = fields.DateTimeField(null=True)

    objects = Manager.from_queryset(NoteQuerySet)()
    pinned_notes = PinnedManager()


async def titles() -> list[str]:
    found = [note.title for note in await Note.objects.recent()]
    first = await Note.pinned_notes.titled("a").first()
    if first is not None:
        found.append(first.title)
    return found


async def restore(note: Note) -> None:
    note.settings["color"] = "red"
    note.archived_at = None
    await note.save()


def tables() -> list[str]:
    return [table.name for table in metadata.sorted_tables]
'''


def type_check(project: Path, config_dir: Path) -> dict:
    """pyright's report on *project*; the configuration stays outside the project."""
    config_dir.mkdir(exist_ok=True)
    relative = Path(os.path.relpath(project.resolve(), config_dir.resolve())).as_posix()
    config = {
        "include": [relative],
        "exclude": [f"{relative}/**/.*", f"{relative}/migrations", f"{relative}/**/__pycache__"],
        "extraPaths": [relative],
        "pythonVersion": "3.12",
        "pythonPlatform": "Linux",
        "typeCheckingMode": "basic",
        "reportUnusedCoroutine": "error",
    }
    (config_dir / "pyrightconfig.json").write_text(json.dumps(config), encoding="utf-8")
    done = subprocess.run(
        [
            str(_NODE), str(_PYRIGHT), "--project", str(config_dir / "pyrightconfig.json"),
            "--pythonpath", sys.executable, "--outputjson",
        ],
        capture_output=True, text=True, timeout=300,
    )  # fmt: skip
    # 1 means "errors were found"; anything above, that pyright did not check.
    assert done.returncode in (0, 1), done.stderr or done.stdout
    report = json.loads(done.stdout)
    assert report["summary"]["filesAnalyzed"] > 0
    return report


def errors(report: dict, project: Path) -> list[tuple[str, int, str]]:
    """``(file, 1-based line, first line of the message)`` of every error."""
    return [
        (
            Path(found["file"]).resolve().relative_to(project.resolve()).as_posix(),
            found["range"]["start"]["line"] + 1,
            found["message"].splitlines()[0],
        )
        for found in report["generalDiagnostics"]
        if found["severity"] == "error"
    ]


@pytest.fixture
async def project(tmp_path: Path) -> Path:
    created = await zeeb_agents.create_project("demo", directory=str(tmp_path))
    assert created.success, created.message
    root = tmp_path / "demo"
    built = await zeeb_agents.build_feature(SPEC, migrate=False, verify=False, project_id=root)
    assert built.success, built.message
    assert (root / "tests" / "test_shop.py").exists(), "the feature's tests are checked too"
    return root


async def test_generated_and_correct_code_has_no_type_errors(project: Path, tmp_path: Path):
    shop = project / "apps" / "shop"
    (shop / "services.py").write_text(SERVICES, encoding="utf-8")
    (shop / "notes.py").write_text(NOTES, encoding="utf-8")

    assert errors(type_check(project, tmp_path / "clean"), project) == []

    # The same code with one misspelled attribute: the model's type has to survive
    # ``objects.get()`` for this to be seen.
    copy = tmp_path / "misspelled"
    shutil.copytree(project, copy)
    services = copy / "apps" / "shop" / "services.py"
    services.write_text(
        SERVICES.replace("customer.name = name", "customer.nmae = name"), encoding="utf-8"
    )
    line = services.read_text(encoding="utf-8").splitlines().index("    customer.nmae = name") + 1

    assert errors(type_check(copy, tmp_path / "planted"), copy) == [
        (
            "apps/shop/services.py",
            line,
            'Cannot assign to attribute "nmae" for class "Customer"',
        )
    ]
