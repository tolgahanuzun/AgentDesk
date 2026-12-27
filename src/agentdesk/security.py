import hashlib
import re
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.http import JsonResponse
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import AgentToken, Membership, Project

TOKEN = re.compile(r"^ad_[A-Za-z0-9_-]{43}$")


class ResponsePolicy:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if response.status_code >= 500:
            from .journal import record
            record("server_error")
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
            "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Cache-Control"] = "no-store"
        return response


def error(message, status=400):
    return JsonResponse({"error": message}, status=status)


def csrf_failure(request, reason=""):
    return error(_("Security check failed. Refresh the page."), 403)


def human(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            if request.path.startswith("/api/"):
                return error(_("Please sign in."), 401)
            return redirect_to_login(request.path)
        return view(request, *args, **kwargs)
    return wrapped


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def permitted_projects(viewer):
    if hasattr(viewer, "account"):  # service principal; a grant alone is never enough
        queryset = Project.objects.filter(agents=viewer)
        return queryset if viewer.owner.is_superuser else queryset.filter(memberships__user=viewer.owner)
    return Project.objects.all() if viewer.is_superuser else Project.objects.filter(memberships__user=viewer)


def authenticate_agent(request):
    authorization = request.headers.get("Authorization", "")
    if not authorization.startswith("Bearer "):
        return None
    raw = authorization[7:]
    if not TOKEN.fullmatch(raw):
        return None
    now = timezone.now()
    token = AgentToken.objects.select_related("agent__owner").filter(
        digest=digest(raw), agent__enabled=True, agent__owner__is_active=True,
        revoked__isnull=True, expires__gt=now,
    ).first()
    if token is not None:
        AgentToken.objects.filter(pk=token.pk).update(used=now)
        return token.agent
    return None


def agent_only(view):
    from django.views.decorators.csrf import csrf_exempt

    @csrf_exempt
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        # Cookie sessions are never valid on token endpoints.
        agent = authenticate_agent(request)
        if agent is None:
            return error(_("A valid agent key is required."), 401)
        return view(request, agent, *args, **kwargs)
    return wrapped
