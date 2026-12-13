"""The one error the authorization client raises.

Every failure to get an answer — a timeout, a connection error, a refusal, a
request the server calls invalid — is :class:`FGAUnavailable`. A caller that
checks access treats it as "cannot decide" and fails closed: it never allows,
and it never reports the failure as a plain "denied" either.
"""

from __future__ import annotations

__all__ = ["FGAUnavailable", "REASONS"]

#: Why no answer came back.
#:
#: - ``timeout``: the call ran out of time, or there was too little left to send it.
#: - ``unreachable``: no connection (refused, reset, DNS, TLS).
#: - ``refused``: the server answered with an error (5xx, 429, 401, 403).
#: - ``invalid``: the server or the client rejected the request (400, 404,
#:   an unknown relation or type, a malformed object id, a missing store).
REASONS: frozenset[str] = frozenset({"timeout", "unreachable", "refused", "invalid"})


class FGAUnavailable(Exception):
    """The authorization server gave no usable answer.

    Attributes:
        reason: One of :data:`REASONS`.
        error: The underlying exception, when there is one.
    """

    def __init__(
        self, reason: str, message: str | None = None, *, error: BaseException | None = None
    ) -> None:
        if reason not in REASONS:
            raise ValueError(f"Unknown FGAUnavailable reason: {reason!r}")
        self.reason = reason
        self.error = error
        detail = message or (str(error) if error is not None else "")
        super().__init__(f"{reason}: {detail}" if detail else reason)
