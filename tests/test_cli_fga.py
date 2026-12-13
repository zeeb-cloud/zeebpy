"""``manage.py fga migrate`` and ``manage.py fga check-model``.

``migrate`` writes the model file into the store (creating the store when no
store has the name) only when the store's newest model differs from it;
``check-model`` says whether they differ, and in which types, for a deploy to
verify. The comparison ignores what the server adds on its own (proto
defaults, type order), or every deploy would write a new model.

These run against ``RecordingFGA`` and an unreachable address; the round trip
through a real server is in ``test_fga_real_server.py``.
"""

from __future__ import annotations

import copy
import json

import pytest

from zeeb_api.conf import settings
from zeeb_fga.model import canonical_model, model_differences
from zeeb_fga.testing import RecordingFGA
from zeeb_orm.cli.commands import fga as fga_command
from zeeb_orm.cli.commands.fga import run_fga
from zeeb_orm.cli.main import build_parser

MODEL = {
    "schema_version": "1.1",
    "type_definitions": [
        {"type": "user"},
        {
            "type": "document",
            "relations": {"viewer": {"this": {}}},
            "metadata": {
                "relations": {
                    "viewer": {
                        "directly_related_user_types": [
                            {"type": "user"},
                            {"type": "user", "wildcard": {}},
                        ]
                    }
                }
            },
        },
    ],
}


@pytest.fixture
def model_file(tmp_path):
    path = tmp_path / "access_model.json"
    path.write_text(json.dumps(MODEL))
    return path


@pytest.fixture
def fga(monkeypatch):
    """Every run talks to one RecordingFGA; the store names asked for are kept."""
    recording = RecordingFGA(store_name="app")
    recording.asked_for = []

    def client(store=None):
        recording.asked_for.append(store)
        return recording

    monkeypatch.setattr(fga_command, "_client", client)
    return recording


def _envelope(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


def test_the_parser_takes_an_action_and_its_flags():
    args = build_parser().parse_args(
        ["fga", "check-model", "--model", "m.json", "--store", "s", "--json"]
    )
    assert (args.command, args.action, args.model, args.store, args.json_output) == (
        "fga",
        "check-model",
        "m.json",
        "s",
        True,
    )
    with pytest.raises(SystemExit):
        build_parser().parse_args(["fga", "drop"])


def test_migrate_writes_a_changed_model_once(fga, model_file, capsys):
    assert run_fga("migrate", str(model_file), None, json_output=True) == 0
    first = _envelope(capsys)["data"]
    assert run_fga("migrate", str(model_file), None, json_output=True) == 0
    second = _envelope(capsys)["data"]

    assert first["changed"] is True
    assert second == {**first, "changed": False}
    assert set(first) == {"store_id", "model_id", "changed"}
    assert [c[0] for c in fga.calls].count("write_model") == 1


def test_migrate_creates_the_store_by_name(fga, model_file, capsys):
    assert run_fga("migrate", str(model_file), "other", json_output=True) == 0

    assert fga.asked_for == ["other"]
    assert fga.calls[0] == ("ensure_store",)
    assert _envelope(capsys)["data"]["store_id"] == "recording-app"


def test_migrate_reads_the_model_file_setting(fga, model_file, capsys):
    settings.FGA_MODEL_FILE = str(model_file)

    assert run_fga("migrate", None, None, json_output=True) == 0
    assert _envelope(capsys)["data"]["changed"] is True


def test_check_model_fails_on_a_difference_and_names_the_type(fga, model_file, capsys):
    assert run_fga("migrate", str(model_file), None) == 0
    capsys.readouterr()
    changed = copy.deepcopy(MODEL)
    changed["type_definitions"][1]["relations"]["editor"] = {"this": {}}
    changed["type_definitions"].append({"type": "team"})
    changed_file = model_file.with_name("changed.json")
    changed_file.write_text(json.dumps(changed))

    assert run_fga("check-model", str(changed_file), None, json_output=True) == 1
    data = _envelope(capsys)["data"]
    assert data["error_code"] == "verification_failed"
    assert data["differing_types"] == ["document", "team"]
    assert data["next_command"] == "python manage.py fga migrate"

    assert run_fga("check-model", str(model_file), None, json_output=True) == 0
    assert _envelope(capsys)["success"] is True


def test_check_model_on_an_empty_store_names_every_type(fga, model_file, capsys):
    assert run_fga("check-model", str(model_file), None, json_output=True) == 1
    data = _envelope(capsys)["data"]
    assert data["differing_types"] == ["schema_version", "document", "user"]


def test_unreachable_server_is_an_error_envelope_with_next_command(model_file, capsys):
    settings.FGA_API_URL = "http://127.0.0.1:9"
    settings.FGA_STORE_NAME = "app"
    settings.FGA_TIMEOUT_SECONDS = 1.0

    assert run_fga("migrate", str(model_file), None, json_output=True) == 1
    payload = _envelope(capsys)
    assert payload["success"] is False
    assert payload["data"]["error_code"] == "server_not_reachable"
    assert payload["data"]["next_command"] == "curl -fsS http://127.0.0.1:9/healthz"
    assert payload["data"]["reason"] in {"unreachable", "timeout"}


def test_missing_settings_name_the_setting(model_file, capsys):
    settings.FGA_API_URL = ""

    assert run_fga("migrate", str(model_file), None, json_output=True) == 1
    data = _envelope(capsys)["data"]
    assert data["error_code"] == "setting_not_found"
    assert "FGA_API_URL" in data["next_command"]


def test_no_model_file_is_an_error(fga, tmp_path, capsys):
    settings.FGA_MODEL_FILE = ""
    assert run_fga("migrate", None, None, json_output=True) == 1
    assert _envelope(capsys)["data"]["error_code"] == "setting_not_found"

    assert run_fga("migrate", str(tmp_path / "nope.json"), None, json_output=True) == 1
    assert _envelope(capsys)["data"]["error_code"] == "file_not_found"

    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    assert run_fga("migrate", str(broken), None, json_output=True) == 1
    assert _envelope(capsys)["data"]["error_code"] == "invalid_input"
    assert fga.calls == []


def test_proto_defaults_and_type_order_are_not_differences():
    stored = {
        "id": "01HXYZ",
        "schema_version": "1.1",
        "type_definitions": [
            {
                "type": "document",
                "relations": {"viewer": {"this": {}}},
                "metadata": {
                    "relations": {
                        "viewer": {
                            "directly_related_user_types": [
                                {"type": "user", "condition": ""},
                                {"type": "user", "wildcard": {}, "condition": ""},
                            ],
                            "module": "",
                        }
                    },
                    "module": "",
                },
            },
            {"type": "user", "relations": {}, "metadata": None},
        ],
        "conditions": {},
    }

    assert model_differences(stored, MODEL) == []
    assert canonical_model(stored) == canonical_model(MODEL)


def test_a_dropped_wildcard_is_a_difference():
    without = copy.deepcopy(MODEL)
    related = without["type_definitions"][1]["metadata"]["relations"]["viewer"]
    related["directly_related_user_types"].pop()

    assert model_differences(without, MODEL) == ["document"]
