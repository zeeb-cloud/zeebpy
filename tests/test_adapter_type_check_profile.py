"""``adapter.type_check_profile``: what a host needs to type-check a zeebpy project.

Relations put attributes on models that only exist once the classes are built
(``order.customer_id``, ``customer.orders``), so a type checker reports each use in
correct code. The profile names them, and a host drops the errors on exactly those names.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from test_type_check_generated_project import type_check

import zeeb_agents
from zeeb_adapter import adapter

RELATED = '''"""Shop models."""

from zeeb_orm import Model, fields


class Customer(Model):
    name = fields.CharField(max_length=80)


class Tag(Model):
    label = fields.CharField(max_length=20)


class Order(Model):
    number = fields.CharField(max_length=40)
    customer = fields.ForeignKey(Customer, on_delete="CASCADE"{related_name})
    tags = fields.ManyToManyField(Tag, related_name="tagged_orders")
    parent = fields.ForeignKey("self", null=True, on_delete="SET_NULL", related_name="+")
'''

PLAIN = '''"""Shop models."""

from zeeb_orm import Model, fields


class Customer(Model):
    name = fields.CharField(max_length=80)
'''


@pytest.fixture
async def project(tmp_path: Path) -> Path:
    created = await zeeb_agents.create_project("demo", directory=str(tmp_path))
    assert created.success, created.message
    root = tmp_path / "demo"
    app = await adapter.create_app("shop", project_root=root)
    assert app.success, app.message
    return root


def _models(project: Path, source: str) -> None:
    (project / "apps" / "shop" / "models.py").write_text(source, encoding="utf-8")


async def _names(project: Path) -> set[str]:
    return set((await adapter.type_check_profile(project))["runtime_attributes"])


#: What the framework's own models (UserPermission, ExternalIdentity) add to the user
#: model every scaffolded project has, left out below: which of them are registered depends
#: on what else this test process imported.
USER_ACCESSORS = {"external_identities", "user_permissions"}


async def test_a_foreign_key_names_its_id_and_its_reverse_accessor(project: Path):
    _models(project, RELATED.format(related_name=', related_name="orders"'))
    before = {p: p.read_bytes() for p in project.rglob("*.py")}

    profile = await adapter.type_check_profile(project)

    names = profile.pop("runtime_attributes")
    assert profile == {"exclude": ["migrations"], "packages": ["zeeb_orm", "zeeb_api"]}
    assert names == sorted(set(names)), "sorted, each name once"
    assert set(names) - USER_ACCESSORS == {"customer_id", "orders", "parent_id", "tagged_orders"}
    assert "user_permissions" in names
    assert {p: p.read_bytes() for p in project.rglob("*.py")} == before


async def test_one_to_one_fields_and_relations_between_apps_are_named(project: Path):
    _models(project, RELATED.format(related_name=', related_name="orders"'))
    created = await adapter.create_app("billing", project_root=project)
    assert created.success, created.message
    (project / "apps" / "billing" / "models.py").write_text(
        '''"""Billing models."""

from zeeb_orm import Model, fields

from apps.shop.models import Customer, Order


class Account(Model):
    owner = fields.OneToOneField(Customer, on_delete="CASCADE", related_name="account")


class Receipt(Model):
    order = fields.OneToOneField(Order, on_delete="CASCADE")
    payer = fields.ForeignKey(Customer, on_delete="CASCADE", related_name="receipts")
''',
        encoding="utf-8",
    )

    billing = {"owner_id", "account", "order_id", "receipt_set", "payer_id", "receipts"}
    shop = {"customer_id", "orders", "parent_id", "tagged_orders"}
    assert await _names(project) - USER_ACCESSORS == billing | shop


async def test_without_a_related_name_the_accessor_is_the_default_one(project: Path):
    _models(project, RELATED.format(related_name=""))

    assert "order_set" in await _names(project)


async def test_the_names_follow_the_files_as_they_are_now(project: Path):
    _models(project, RELATED.format(related_name=', related_name="orders"'))
    assert "orders" in await _names(project)

    _models(project, PLAIN)

    assert await _names(project) <= USER_ACCESSORS


async def test_methods_generated_from_permission_rules_are_named(project: Path):
    _models(
        project,
        PLAIN.replace("fields\n", "fields\nfrom zeeb_orm.permissions import Rule\n", 1)
        + "    change_permission = Rule.authenticated()\n",
    )

    assert {"check_change_permission", "get_change_filter"} <= await _names(project)


async def test_a_project_without_models_has_no_names(tmp_path: Path):
    (tmp_path / "manage.py").write_text("", encoding="utf-8")

    assert await adapter.type_check_profile(tmp_path) == {
        "exclude": ["migrations"],
        "packages": ["zeeb_orm", "zeeb_api"],
        "runtime_attributes": [],
    }


@pytest.mark.parametrize(
    "broken", ["import no_such_module\n", "def broken(:\n", "raise SystemExit(3)\n"]
)
async def test_a_project_that_cannot_be_imported_raises(project: Path, broken: str):
    _models(project, broken)

    with pytest.raises(Exception, match="shop|exit"):
        await adapter.type_check_profile(project)


async def test_the_names_cover_what_a_type_checker_cannot_see(project: Path, tmp_path: Path):
    _models(project, RELATED.format(related_name=', related_name="orders"'))
    (project / "apps" / "shop" / "services.py").write_text(
        '''from .models import Customer, Order


async def move(order: Order, target: Customer) -> int:
    order.customer_id = target.id
    await order.save()
    return await target.orders.count()
''',
        encoding="utf-8",
    )

    report = type_check(project, tmp_path / "check")

    found = [d for d in report["generalDiagnostics"] if d["severity"] == "error"]
    assert {d["rule"] for d in found} == {"reportAttributeAccessIssue"}
    unseen = {re.search(r'attribute "(\w+)"', d["message"]).group(1) for d in found}
    assert unseen == {"customer_id", "orders"}
    assert unseen <= await _names(project)
