"""Plain value types the authorization client takes and returns.

They carry OpenFGA's string forms unchanged: a user is ``"user:42"`` or a
userset such as ``"team:7#member"``, an object is ``"<type>:<id>"``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

__all__ = ["TupleKey", "CheckItem", "TupleChange", "ChangesPage"]


@dataclass(frozen=True)
class TupleKey:
    """One relationship tuple: *user* has *relation* on *object*."""

    user: str
    relation: str
    object: str


@dataclass(frozen=True)
class CheckItem:
    """One check of a batch; the answer comes back under *correlation_id*."""

    user: str
    relation: str
    object: str
    correlation_id: str


@dataclass(frozen=True)
class TupleChange:
    """One entry of the change log: a tuple written or deleted at *timestamp*."""

    tuple_key: TupleKey
    operation: str
    timestamp: datetime | None


@dataclass(frozen=True)
class ChangesPage:
    """A page of :meth:`FGAClient.read_changes`; pass *continuation_token* back for more."""

    changes: list[TupleChange]
    continuation_token: str | None
