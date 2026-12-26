"""
FastAPI dependency for permissions on plain (non-ViewSet) routes.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Depends, Request

from zeeb_api.permissions.base import BasePermission


def require_permissions(
    *permission_classes: type[BasePermission],
) -> Callable[..., Coroutine[Any, Any, None]]:
    """
    Build a FastAPI dependency that admits a request only if every class does.

    The answers are those of a viewset: 401 for a caller who is not signed in,
    403 for one who may not. It runs before the body is validated. A route has
    no object, so only ``has_permission`` is asked; a class that decides by the
    object (``IsOwner``) lets every signed-in caller through here.

    Usage:
        @router.get("/stats", dependencies=[Depends(require_permissions(IsAdminUser))])
        async def stats(request: Request):
            ...

    Args:
        permission_classes: The classes, not instances. At least one.
    """
    if not permission_classes:
        raise ValueError("require_permissions() needs at least one permission class")
    for each in permission_classes:
        if not (isinstance(each, type) and issubclass(each, BasePermission)):
            raise TypeError(f"{each!r} is not a permission class")

    # Imported here: both modules import this package.
    from zeeb_api.middleware.auth import bearer_scheme
    from zeeb_api.viewsets.base import ViewSet

    async def permission_dependency(
        request: Request,
        # Declares the scheme in OpenAPI; auto_error is off, it rejects nothing.
        _credentials: Any = Depends(bearer_scheme),
    ) -> None:
        view = ViewSet(request=request)
        view.kwargs = dict(request.path_params)
        view._action_permission_classes = list(permission_classes)
        await view.check_permissions(request)

    return permission_dependency
