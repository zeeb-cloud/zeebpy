"""Errors name what failed, not the values involved.

A value a request or a statement carried may be a credential whatever its name
is, so none of these repeats one:

* the log message for an unhandled exception (the exception itself travels in
  ``exc_info``, where the application's formatter decides about it);
* the text of a database error (``hide_parameters``);
* the answer to a request that failed validation.
"""

import ast
import logging
from pathlib import Path
from typing import Annotated, Literal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import AfterValidator, BaseModel, ByteSize, EmailStr, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from sqlalchemy.exc import OperationalError

from zeeb_api.conf import settings
from zeeb_api.conf.orm import apply_orm_settings, database_kwargs
from zeeb_api.exception_handlers import _parse_pydantic_errors, install_exception_handlers
from zeeb_orm import Database, Model, atomic, fields
from zeeb_orm.conf import DatabaseConfig
from zeeb_orm.conf.settings import Settings as OrmSettings
from zeeb_orm.exceptions import IntegrityError, ValidationError
from zeeb_orm.testing import temporary_database

SECRET = "sk_live_planted_51H"
ROOT = Path(__file__).resolve().parent.parent

#: Where a log record carries the exception, for its formatter to render.
_EXCEPTION_KEYS = {"exc_info", "exc_text"}


class EvAccount(Model):
    api_token = fields.CharField(max_length=100, unique=True)
    views = fields.IntegerField(default=0)
    at = fields.DateTimeField(null=True)
    plan = fields.CharField(max_length=30, default="free", choices=[("free", "Free")])

    class Meta:
        table_name = "ev_accounts"


def _client(monkeypatch, crash, *, debug=False) -> TestClient:
    monkeypatch.setattr(settings, "DEBUG", debug, raising=False)
    app = FastAPI()
    install_exception_handlers(app)
    app.get("/items/{item}")(crash)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
async def db():
    async with temporary_database(EvAccount) as database:
        yield database


class TestUnhandledExceptionLog:
    def test_the_message_names_the_request_and_the_exception_is_attached(
        self, monkeypatch, caplog
    ):
        async def crash(item: str):
            raise RuntimeError(f"cannot use {SECRET}")

        with caplog.at_level(logging.ERROR, logger="zeeb_api.exception_handlers"):
            answer = _client(monkeypatch, crash).get("/items/7")

        assert answer.status_code == 500
        assert SECRET not in answer.text
        (record,) = [r for r in caplog.records if r.name == "zeeb_api.exception_handlers"]
        assert record.getMessage() == "Unhandled exception: GET /items/7"
        assert record.exc_info[0] is RuntimeError
        # What a formatter that leaves exceptions out has to work with.
        rest = {key: value for key, value in vars(record).items() if key not in _EXCEPTION_KEYS}
        assert SECRET not in repr(rest)

    @pytest.mark.parametrize("debug", [False, True])
    def test_a_database_error_is_logged_with_its_statement_only(self, monkeypatch, caplog, debug):
        async def crash(item: str):
            database = Database("sqlite+aiosqlite:///:memory:")
            try:
                await database.execute(
                    text("INSERT INTO ev_missing (api_token) VALUES (:token)"), {"token": SECRET}
                )
            finally:
                await database.disconnect()

        with caplog.at_level(logging.INFO):
            answer = _client(monkeypatch, crash, debug=debug).get("/items/7")

        assert answer.status_code == 500
        assert SECRET not in answer.text
        assert ("INSERT INTO ev_missing" in answer.text) is debug
        logged = "\n".join(logging.Formatter().format(record) for record in caplog.records)
        assert SECRET not in logged
        assert "OperationalError" in logged
        assert "no such table: ev_missing" in logged
        assert "INSERT INTO ev_missing (api_token) VALUES (?)" in logged


class TestDatabaseErrors:
    async def test_a_violation_names_statement_and_constraint(self, db):
        await EvAccount.objects.create(api_token=SECRET)
        with pytest.raises((IntegrityError, SAIntegrityError)) as caught:
            await EvAccount.objects.create(api_token=SECRET)

        error = caught.value
        while not isinstance(error, SAIntegrityError):
            error = error.__cause__
        for each in (caught.value, error):
            assert SECRET not in str(each)
            assert "ev_accounts.api_token" in str(each)
        assert "INSERT INTO ev_accounts" in str(error)

    async def test_the_answer_to_a_violation_repeats_no_value(self, db, monkeypatch, caplog):
        async def crash(item: str):
            async with atomic():
                await EvAccount.objects.create(api_token=SECRET)
                await EvAccount.objects.create(api_token=SECRET)

        with caplog.at_level(logging.INFO):
            answer = _client(monkeypatch, crash, debug=True).get("/items/7")
        assert answer.status_code == 409
        assert SECRET not in answer.text + caplog.text

    async def test_echo_hides_the_parameters_too(self, caplog):
        database = Database("sqlite+aiosqlite:///:memory:", echo=True)
        with caplog.at_level(logging.INFO, logger="sqlalchemy.engine"):
            await database.execute(text("SELECT :token"), {"token": SECRET})
        await database.disconnect()
        assert "SELECT ?" in caplog.text
        assert SECRET not in caplog.text

    @pytest.mark.parametrize(
        ("options", "hidden"),
        [({}, True), ({"hide_parameters": True}, True), ({"hide_parameters": False}, False)],
        ids=["default", "on", "off"],
    )
    @pytest.mark.parametrize("url", ["sqlite+aiosqlite:///:memory:", "sqlite:///:memory:"])
    @pytest.mark.filterwarnings("ignore:Database URL:RuntimeWarning")
    async def test_the_setting_reaches_the_engine(self, url, options, hidden):
        by_settings = Database(config=DatabaseConfig(url=url, **database_kwargs(options)))
        for database in (Database(url, **options), by_settings):
            with pytest.raises(OperationalError) as caught:
                await database.execute(text("SELECT nope, :token"), {"token": SECRET})
            await database.disconnect()
            assert (SECRET not in str(caught.value)) is hidden

    def test_the_database_setting_reaches_the_default_connection(self, monkeypatch):
        monkeypatch.setattr(OrmSettings, "_instance", None)
        monkeypatch.setattr(settings, "DATABASE", {"url": "sqlite+aiosqlite:///:memory:"})
        apply_orm_settings(settings)
        assert Database().config.hide_parameters is True
        monkeypatch.setitem(settings.DATABASE, "hide_parameters", False)
        apply_orm_settings(settings)
        assert Database().config.hide_parameters is False

    def test_every_engine_decides_about_parameters(self):
        """Also the migrator's and those of the agent functions."""
        factories = {"create_engine", "create_async_engine"}
        undecided = []
        for package in ("zeeb_orm", "zeeb_api", "zeeb_agents", "zeeb_adapter", "zeeb_fga"):
            for path in sorted((ROOT / package).rglob("*.py")):
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                    if (
                        isinstance(node, ast.Call)
                        and getattr(node.func, "id", getattr(node.func, "attr", None)) in factories
                        and "hide_parameters" not in {keyword.arg for keyword in node.keywords}
                    ):
                        undecided.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        assert undecided == []

    @pytest.mark.parametrize(
        ("value", "hidden"), [(None, True), ("true", True), ("0", True), ("False", False)]
    )
    def test_the_environment_variable(self, monkeypatch, value, hidden):
        monkeypatch.delenv("DATABASE_HIDE_PARAMETERS", raising=False)
        if value is not None:
            monkeypatch.setenv("DATABASE_HIDE_PARAMETERS", value)
        assert DatabaseConfig.from_env().hide_parameters is hidden


class Card(BaseModel):
    kind: Literal["card"]


class Bank(BaseModel):
    kind: Literal["bank"]


def _parsed(value: str) -> str:
    int(value)
    return value


class Order(BaseModel):
    STRIPE_SK: int = 0
    note: Annotated[str, Field(max_length=5)] = ""
    size: ByteSize = ByteSize(0)
    payment: Annotated[Card | Bank, Field(discriminator="kind")] | None = None
    colour: Literal["red", "blue"] = "red"
    parsed: Annotated[str, AfterValidator(_parsed)] = "1"
    email: EmailStr = "a@example.com"
    prices: dict[int, int] = {}


class TestValidationAnswers:
    @pytest.mark.parametrize(
        ("body", "field", "code", "reason"),
        [
            ({"STRIPE_SK": SECRET}, "STRIPE_SK", "FIELD_INVALID_TYPE", "valid integer"),
            ({"note": SECRET}, "note", "FIELD_TOO_LONG", "at most 5 characters"),
            ({"colour": SECRET}, "colour", None, "'red' or 'blue'"),
            ({"size": f"5{SECRET}"}, "size", None, "byte unit"),
            ({"payment": {"kind": SECRET}}, "payment", None, "expected tags: 'card', 'bank'"),
            ({"parsed": SECRET}, "parsed", None, "Invalid value"),
            ({"email": SECRET}, "email", None, "must have an @-sign"),
            ({"email": f"a@[IPv6:{SECRET}]"}, "email", None, "not a valid email address"),
            ({"prices": {SECRET: 1}}, "prices.[key]", "FIELD_INVALID_TYPE", "valid integer"),
        ],
        ids=[
            "type",
            "length",
            "literal",
            "byte unit",
            "union tag",
            "quoted by a validator",
            "email",
            "email domain",
            "mapping key",
        ],
    )
    def test_it_names_the_field_and_the_reason(self, body, field, code, reason):
        app = FastAPI()
        install_exception_handlers(app)

        @app.post("/orders")
        async def create(order: Order):
            return {}

        answer = TestClient(app).post("/orders", json=body)
        assert answer.status_code == 422
        assert SECRET not in answer.text
        (detail,) = answer.json()["error"]["details"]
        assert detail["field"] == field
        assert reason in detail["message"]
        assert code is None or detail["code"] == code
        assert "input" not in (detail["meta"] or {})

    @pytest.mark.parametrize(
        ("error", "message"),
        [
            ({"type": "zoneinfo_str", "msg": f"invalid timezone: {SECRET}"}, "invalid timezone"),
            # Of a type nobody has listed yet.
            ({"type": "new", "msg": f"cannot parse {SECRET!r}"}, "Invalid value"),
            # Equal to the limit, or by chance a part of the text: not a quote.
            (
                {"type": "greater_than", "msg": "greater than 1000", "input": "1000",
                 "ctx": {"gt": 1000}},
                "greater than 1000",
            ),
            ({"type": "x", "msg": "a valid integer", "input": "a"}, "a valid integer"),
            ({"type": "x", "msg": "'purple'", "input": "purp"}, "'purple'"),
        ],
        ids=["timezone", "unknown type", "limit", "short", "part of a word"],
    )
    def test_only_a_message_that_quotes_the_value_is_replaced(self, error, message):
        (detail,) = _parse_pydantic_errors([{"loc": ("body", "f"), "input": SECRET, **error}])
        assert detail.message == message

    @pytest.mark.parametrize("lookup", ["views", "at__gte"])
    def test_a_refused_lookup_value(self, lookup):
        with pytest.raises(ValidationError) as caught:
            EvAccount.objects.filter(**{lookup: SECRET})._build_select()
        assert SECRET not in str(caught.value)
        assert caught.value.message_dict[lookup][0].startswith("Not a valid ")

    async def test_a_refused_choice(self):
        with pytest.raises(ValidationError) as caught:
            await EvAccount(api_token="t", plan=SECRET).full_clean()
        assert caught.value.message_dict == {"plan": ["Not a valid choice."]}

    def test_the_constraint_stays_in_meta(self):
        app = FastAPI()
        install_exception_handlers(app)

        @app.post("/orders")
        async def create(order: Order):
            return {}

        answer = TestClient(app).post("/orders", json={"note": "far too long"})
        assert answer.json()["error"]["details"][0]["meta"] == {"max_length": 5}
