"""Async client of an OpenFGA server, built on the official SDK.

The SDK is imported here and nowhere else in the package, so that
``import zeeb_fga`` works without the "fga" extra.
"""

from __future__ import annotations

try:
    import openfga_sdk  # noqa: F401
except ImportError as e:
    raise ModuleNotFoundError(
        "openfga-sdk is required for OpenFGA support. Install it with: pip install zeebpy[fga]",
        name="openfga_sdk",
    ) from e


class FGAClient:
    """An OpenFGA store, addressed by name."""

    def __init__(self, *, api_url: str, api_key: str, store_name: str) -> None:
        self.api_url = api_url
        self.api_key = api_key
        self.store_name = store_name


__all__ = ["FGAClient"]
