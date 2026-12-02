from urllib.parse import urlencode, urlsplit, urlunsplit, parse_qsl

from django.conf import settings
from django.utils.module_loading import import_string
from django.utils import timezone


class ExpiredSessionLoginMessageMiddleware:
    """Label login redirects caused by an expired persisted session."""

    def __init__(self, get_response):
        self.get_response = get_response
        self.session_store = import_string(f"{settings.SESSION_ENGINE}.SessionStore")

    def __call__(self, request):
        response = self.get_response(request)
        if (
            response.status_code in (301, 302, 303, 307, 308)
            and not request.user.is_authenticated
            and request.COOKIES.get(settings.SESSION_COOKIE_NAME)
        ):
            location = response.get("Location", "")
            parts = urlsplit(location)
            login_path = __import__("django.urls", fromlist=["reverse"]).reverse("login")
            if parts.path == login_path:
                key = request.COOKIES[settings.SESSION_COOKIE_NAME]
                stored_session = self.session_store(session_key=key)
                expiry = stored_session.get_expiry_date()
                if not stored_session.exists(key) or (expiry and expiry <= timezone.now()):
                    query = dict(parse_qsl(parts.query, keep_blank_values=True))
                    query["session_expired"] = "1"
                    response["Location"] = urlunsplit(parts._replace(query=urlencode(query)))
        return response
