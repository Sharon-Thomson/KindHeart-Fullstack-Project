from functools import wraps

from django.core.exceptions import PermissionDenied

from .models import UserProfile


def is_donor_account(user):
    """Return whether an authenticated non-admin account has donor access."""
    if not user.is_authenticated or user.is_staff or user.is_superuser:
        return False

    profile = getattr(user, "profile", None)
    if profile is not None:
        return profile.role == UserProfile.Role.DONOR

    return user.groups.filter(name="Donor").exists() or user.donations.exists()


def donor_required(view_func):
    @wraps(view_func)
    def wrapped_view(request, *args, **kwargs):
        if not is_donor_account(request.user):
            raise PermissionDenied
        return view_func(request, *args, **kwargs)

    return wrapped_view
