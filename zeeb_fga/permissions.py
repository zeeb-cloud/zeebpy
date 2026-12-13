"""``FGAPermission``: a viewset permission that asks OpenFGA.

A viewset builds its permission classes with no arguments, so an
``FGAPermission`` is configured by subclassing::

    class CanEditDocument(FGAPermission):
        relation = "editor"
        object_type = "document"

    class DocumentViewSet(ModelViewSet):
        permission_classes = [IsAuthenticated, CanEditDocument]

The check is ``user:<request.state.user.id>`` *relation* ``<object_type>:<id>``,
where the id is the route's lookup value (``/documents/{id}``) or, for an
object, its ``pk``. Override :meth:`FGAPermission.subject`,
:meth:`FGAPermission.object_id` or :meth:`FGAPermission.client` to change
any part.

Outcomes:

- allowed — the request goes on;
- not allowed — ``False``: 403, or 401 when nobody is signed in (no check is
  sent then);
- no answer (:class:`~zeeb_fga.errors.FGAUnavailable`) — raises
  ``ServiceUnavailableException``: 503 ``SERVER_UNAVAILABLE``. Never a pass,
  and never a 403 either: the caller may well be allowed.

A route that names no object (a list, a create) is not checked here: what such
a route may show or do is for the action to decide, e.g. with
``FGAClient.batch_check`` over the ids it would return.

This module needs no SDK: the client it calls is whatever the application
put on ``app.state.fga`` (an ``FGAClient``, or a ``RecordingFGA`` in tests).
"""

from __future__ import annotations

from typing import Any, ClassVar

from zeeb_api.exceptions import ErrorCode, ServiceUnavailableException
from zeeb_api.permissions import BasePermission
from zeeb_fga.errors import FGAUnavailable

__all__ = ["FGAPermission"]

#: Where a request keeps the checks it already passed, so that the object
#: check after a detail route's own check is not sent twice.
_PASSED_ATTR = "zeeb_fga_passed"


class FGAPermission(BasePermission):
    """Allow a request when OpenFGA says the caller holds ``relation`` on the object.

    Attributes:
        relation: The relation to check, e.g. ``"viewer"``.
        object_type: The OpenFGA type of the route's object, e.g. ``"document"``.
    """

    relation: ClassVar[str]
    object_type: ClassVar[str]
    message = "You do not have access to this object."

    def __init__(self) -> None:
        for attribute in ("relation", "object_type"):
            if not getattr(type(self), attribute, None):
                raise TypeError(f"{type(self).__name__} must set {attribute}")

    def subject(self, request: Any) -> str | None:
        """The OpenFGA user to check: ``user:<id>`` of the signed-in user, else ``None``."""
        user = getattr(request.state, "user", None)
        if user is None or not getattr(user, "is_authenticated", True):
            return None
        user_id = getattr(user, "id", None)
        return f"user:{user_id}" if user_id is not None else None

    async def object_id(self, request: Any, view: Any, obj: Any = None) -> str | None:
        """The id of the object to check: *obj*'s ``pk``, else the route's lookup value."""
        if obj is not None:
            pk = getattr(obj, "pk", None)
            if pk is None:
                pk = getattr(obj, "id", None)
            if pk is not None:
                return str(pk)
        kwargs = getattr(view, "kwargs", None) or {}
        name = getattr(view, "lookup_url_kwarg", None) or getattr(view, "lookup_field", "id")
        value = kwargs.get(name, kwargs.get("pk"))
        return str(value) if value is not None else None

    def client(self, request: Any) -> Any:
        """The client to ask: ``request.app.state.fga``."""
        return request.app.state.fga

    async def _allowed(self, request: Any, object_id: str) -> bool:
        subject = self.subject(request)
        if subject is None:
            return False
        target = (subject, self.relation, f"{self.object_type}:{object_id}")
        passed = getattr(request.state, _PASSED_ATTR, None)
        if passed is not None and target in passed:
            return True
        try:
            allowed = await self.client(request).check(*target)
        except FGAUnavailable as exc:
            raise ServiceUnavailableException(
                code=ErrorCode.SERVER_UNAVAILABLE,
                message="Access cannot be checked right now. Try again shortly.",
            ) from exc
        if allowed:
            if passed is None:
                passed = set()
                setattr(request.state, _PASSED_ATTR, passed)
            passed.add(target)
        return bool(allowed)

    async def has_permission(self, request: Any, view: Any) -> bool:
        """Check the route's object, when the route names one; pass otherwise."""
        if self.subject(request) is None:
            return False
        object_id = await self.object_id(request, view)
        if object_id is None:
            return True
        return await self._allowed(request, object_id)

    async def has_object_permission(self, request: Any, view: Any, obj: Any) -> bool:
        """Check *obj* (once per request: a check the route already passed is not repeated)."""
        object_id = await self.object_id(request, view, obj)
        if object_id is None:
            return False
        return await self._allowed(request, object_id)
