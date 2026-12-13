"""The ``fga`` extra is optional: nothing imports the OpenFGA SDK without it.

``zeeb_api`` and ``zeeb_orm`` are installed in places that never talk to an
authorization server (a tenant's runtime image, say), so importing them must
not pull in ``openfga_sdk`` or its HTTP stack. ``zeeb_fga`` itself imports
without the SDK; its client names the extra the moment it is used.

Both run in a subprocess: the rest of the suite imports the SDK, and a
``sys.modules`` that already holds it proves nothing.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _run(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_importing_zeeb_api_does_not_import_the_sdk():
    result = _run(
        "import sys\n"
        "import zeeb_api, zeeb_orm\n"
        "import zeeb_api.permissions, zeeb_api.viewsets\n"
        "loaded = sorted(m for m in ('openfga_sdk', 'aiohttp') if m in sys.modules)\n"
        "print(','.join(loaded))\n"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


def test_zeeb_fga_imports_without_the_sdk():
    result = _run(
        "import sys\n"
        "sys.modules['openfga_sdk'] = None\n"
        "import zeeb_fga\n"
        "from zeeb_fga import FGAUnavailable, TupleKey, CheckItem\n"
        "print('ok')\n"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_zeeb_fga_without_the_sdk_says_which_extra():
    result = _run(
        "import sys\n"
        "sys.modules['openfga_sdk'] = None\n"
        "import zeeb_fga\n"
        "try:\n"
        "    zeeb_fga.FGAClient\n"
        "except ImportError as exc:\n"
        "    print(type(exc).__name__, exc)\n"
        "else:\n"
        "    print('imported')\n"
    )
    assert result.returncode == 0, result.stderr
    assert "zeebpy[fga]" in result.stdout
    assert "imported" not in result.stdout


def test_an_unknown_name_is_an_attribute_error():
    import zeeb_fga

    with pytest.raises(AttributeError, match="NoSuchThing"):
        getattr(zeeb_fga, "NoSuchThing")
