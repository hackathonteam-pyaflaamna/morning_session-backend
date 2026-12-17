from rest_framework.permissions import BasePermission

from .models import User


class IsAdmin(BasePermission):
    """Allow requests only from an admin."""

    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role == User.Role.ADMIN
        )


class IsAdvisorOrAdmin(BasePermission):
    """Allow requests from advisors and admins."""

    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role in (User.Role.ADVISOR, User.Role.ADMIN)
        )