"""Plain value types the authorization client takes and returns.

They carry OpenFGA's string forms unchanged: a user is ``"user:42"`` or a
userset such as ``"team:7#member"``, an object is ``"<type>:<id>"``. A tuple
may carry a condition: the name of a condition of the model and the
parameters stored with the tuple, evaluated against the context of a query.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

__all__ = ["TupleCondition", "TupleKey", "CheckItem", "TupleChange", "ChangesPage"]


#: A scalar a condition's parameter may take, as JSON carries it.
Scalar = str | int | float | bool
#: A parameter's value: a scalar, or a list of them (``list<T>``), held as a tuple so it hashes.
ContextValue = Scalar | tuple[Scalar, ...]


@dataclass(frozen=True)
class TupleCondition:
    """A condition stored with a tuple: its *name* in the model and its parameters.

    *context* is a tuple of ``(name, value)`` pairs sorted by name, so two
    conditions with the same parameters are equal and hash alike; build one
    with :meth:`of`. A timestamp is an RFC 3339 string
    (``"2026-12-18T10:00:00Z"``), a duration a string such as ``"1h"``.
    """

    name: str
    context: tuple[tuple[str, ContextValue], ...] = ()

    def __post_init__(self) -> None:
        frozen = (
            (name, tuple(value) if isinstance(value, list) else value)
            for name, value in self.context
        )
        object.__setattr__(self, "context", tuple(sorted(frozen, key=lambda pair: pair[0])))

    @classmethod
    def of(cls, name: str, **context: ContextValue | list[Scalar]) -> TupleCondition:
        """``TupleCondition.of("not_expired", expires_at="2027-01-01T00:00:00Z")``."""
        return cls(
            name,
            tuple((key, tuple(v) if isinstance(v, list) else v) for key, v in context.items()),
        )

    def as_dict(self) -> dict[str, Scalar | list[Scalar]]:
        """The parameters as the JSON object OpenFGA stores (a list parameter as a list)."""
        return {
            name: list(value) if isinstance(value, tuple) else value for name, value in self.context
        }


@dataclass(frozen=True)
class TupleKey:
    """One relationship tuple: *user* has *relation* on *object*, under *condition* if any.

    The condition is part of the tuple's identity: two tuples with the same
    user, relation and object but another condition are not equal. OpenFGA
    holds at most one tuple per :attr:`key`, and deletes by it.
    """

    user: str
    relation: str
    object: str
    condition: TupleCondition | None = None

    @property
    def key(self) -> tuple[str, str, str]:
        """``(user, relation, object)``: what OpenFGA identifies a stored tuple by."""
        return (self.user, self.relation, self.object)

    def without_condition(self) -> TupleKey:
        """The same tuple with no condition."""
        return TupleKey(self.user, self.relation, self.object)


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
