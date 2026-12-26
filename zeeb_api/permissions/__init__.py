"""
Permissions - DRF-like permission classes.
"""

from zeeb_api.permissions.base import (
    AllowAny,
    BasePermission,
    IsAdminUser,
    IsAuthenticated,
    IsAuthenticatedOrReadOnly,
    IsOwner,
    IsOwnerOrReadOnly,
    ModelPermissions,
)
from zeeb_api.permissions.dependency import require_permissions

__all__ = [
    "BasePermission",
    "AllowAny",
    "IsAuthenticated",
    "IsAdminUser",
    "IsAuthenticatedOrReadOnly",
    "IsOwner",
    "IsOwnerOrReadOnly",
    "ModelPermissions",
    "require_permissions",
]
