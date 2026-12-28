from .journal import record
import json
import os
import stat
import re
import secrets
import tempfile
import uuid
from datetime import timedelta
from functools import wraps
from pathlib import Path
from urllib.parse import unquote, urlsplit

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import RequestDataTooBig, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Prefetch, Q
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from . import policy
from .policy import Role
from .models import CredentialAccess, Machine, Run, ReviewDecision, AgentToken, Agent, Artifact, LoginLimit, Membership, Project, Task
from .security import agent_only, digest, error, human, permitted_projects

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
USERNAME = re.compile(r"^[A-Za-z0-9_.@+-]{1,80}$")
PSET = (
    ("Codex · Luna Low", "codex", "gpt-6-luna", "low"),
    ("Codex · Luna Medium", "codex", "gpt-6-luna", "medium"),
    ("Codex · Astra 6.3 Low", "codex", "gpt-6.3-astra", "low"),
    ("Codex · Sol 6.2 Ultra", "codex", "gpt-6.2-sol", "ultra"),
)
EFFORT = ("default", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")
USER = get_user_model()


def sign_limit(kind, identity, limit):
    now = timezone.now()
    # Fixed windows with atomic increments and bounded cleanup; no trust in forwarded IP.
    start = int(now.timestamp()) // 300
    key = digest(f"{kind}:{identity}:{start}")
    LoginLimit.objects.get_or_create(key=key, defaults={"window_start": now})
    acknowledged = LoginLimit.objects.filter(key=key, count__lt=limit).update(count=F("count") + 1)
    if secrets.randbelow(32) == 0:
        LoginLimit.objects.filter(window_start__lt=now - timedelta(minutes=15)).delete()
    return bool(acknowledged)


@require_http_methods(["GET", "POST"])
def sign_in(request):
    if request.user.is_authenticated:
        return redirect("/")
    if request.method == "GET":
        return render(request, "agentdesk/login.html")
    username = request.POST.get("username", "").strip()
    password = request.POST.get("password", "")
    if (not sign_limit("ip", request.META.get("REMOTE_ADDR", "")[:128], 40)
            or not sign_limit("username", username.lower()[:80], 8)):
        record("login_failed")
        return render(request, "agentdesk/login.html", {"error": _("Too many attempts. Try again in a few minutes.")}, status=429)
    user = authenticate(request, username=username, password=password) if USERNAME.fullmatch(username) and len(password) <= 1024 else None
    if user is None:
        record("login_failed")
        return render(request, "agentdesk/login.html", {"error": _("Invalid username or password.")}, status=401)
    # Session creation must succeed before recording a login.
    login(request, user)
    record("login", user=user.pk)
    return redirect("/")


@human
@require_POST
def sign_out(request):
    logout(request)
    return redirect("/login/")


@human
@require_safe
def panel(request, project=None, section="board", pk=None):
    if pk is not None and not task_query(request.user).filter(pk=pk).exists():
        return error(_("Task not found."), 404)
    if section == "settings" and not policy.can(request.user, project, Role.ADMIN):
        return error(_("Access denied."), 403)
    if section == "agents" and not policy.credentials(request.user):
        return error(_("Access denied."), 403)
    if project is not None and not permitted_projects(request.user).filter(pk=project).exists():
        return error(_("Project not found."), 404)
    if section == "members" and not request.user.is_superuser:
        return error(_("Access denied."), 403)
    return render(request, "agentdesk/panel.html", {"active_project": project or pk or "", "section": section})


@require_safe
def assets(request, name):
    paths = {"ui.css": "text/css; charset=utf-8", "ui.js": "text/javascript; charset=utf-8", "mark.svg": "image/svg+xml"}
    if name not in paths:
        return error(_("File not found."), 404)
    if name == "ui.js" and not request.user.is_authenticated:
        return error(_("Please sign in."), 401)
    return HttpResponse((settings.ROOT / "assets" / name).read_bytes(), content_type=paths[name])


class InputError(ValueError):
    pass


def json_api(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except (InputError, RequestDataTooBig) as exc:
            return error(str(exc), 400)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return error(_("Invalid JSON."), 400)
        except IntegrityError:
            return error(_("This record already exists or conflicts with another operation."), 409)
    return wrapped


def payload(request):
    if request.content_type != "application/json":
        raise InputError(_("Content-Type must be application/json."))
    if len(request.body) > settings.DATA_UPLOAD_MAX_MEMORY_SIZE:
        raise InputError(_("Request too large."))
    result = json.loads(request.body)
    if not isinstance(result, dict):
        raise InputError(_("Expected a JSON object."))
    return result


def field(data, key, limit, required=False, default=""):
    val = data.get(key, default)
    if not isinstance(val, str):
        raise InputError(_("{key} must be text.").format(key=key))
    val = val.strip()
    if (required and not val) or len(val) > limit or "\0" in val:
        raise InputError(_("{key} is required or exceeds the limit of {limit} characters.").format(key=key, limit=limit))
    return val


def choose(data, key, choices, default=None):
    value = data.get(key, default)
    if not isinstance(value, str) or value not in choices:
        raise InputError(_("Invalid value for {key}.").format(key=key))
    return value


def slug(data, key):
    val = field(data, key, 48, True)
    if not SLUG.fullmatch(val):
        raise InputError(_("{key} may contain only lowercase letters, numbers and hyphens.").format(key=key))
    return val


def link(data, key, limit):
    val = field(data, key, limit)
    try:
        u = urlsplit(val)
        if val and (u.scheme not in {"http", "https"} or not u.hostname or u.username or u.password
                    or "\\" in val or any(c.isspace() or ord(c) < 32 for c in val)):
            raise ValueError
    except ValueError:
        raise InputError(_("{key} must be a valid HTTP(S) URL.").format(key=key)) from None
    return val


def seq(data, key, limit=100):
    val = data.get(key, [])
    if not isinstance(val, list) or len(val) > limit:
        raise InputError(_("{key} must be a list with at most {limit} items.").format(key=key, limit=limit))
    return val


def out_project(p):
    return {"slug": p.slug, "name": p.name, "description": p.description, "repo": p.repo}


def project_info(p, role):
    return out_project(p) | policy.capabilities(role)


def out_token(t):
    return {"id": str(t.id), "label": t.label, "created": t.created, "expires": t.expires, "revoked": t.revoked, "used": t.used}


def out_agent(a, human_view=False, grants=None):
    d = {"account": a.account, "name": a.name, "tool": a.tool, "model": a.model, "effort": a.effort, "machine": a.machine}
    if human_view:
        if grants is None:
            projects = [p.pk for p in permitted_projects(a)]
            tokens = a.tokens.order_by("-created")[:50]
        else:
            projects = [p.pk for p in a.projects.all() if a.enabled and a.owner.is_active
                        and (a.owner.is_superuser or (a.owner_id, p.pk) in grants)]
            tokens = a.latest_tokens
        d.update(owner=a.owner.username, enabled=a.enabled, projects=projects,
                 tokens=[out_token(t) for t in tokens])
    return d


def out_task(t, *, detail=False, claim=False):
    result = {
        "id": t.id, "project": t.project_id, "title": t.title, "state": t.state,
        "priority": t.priority, "target": t.target_id, "agent": t.agent_id, "agent_name": t.agent.name if t.agent_id else None,
        "lease_until": t.lease_until, "lease_expired": bool(t.lease_until and t.lease_until <= timezone.now()),
        "modified": t.modified, "attempt": t.attempt,
        "branch": t.branch, "blocked_on": [p.id for p in t.prerequisites.all() if p.state != Task.State.DONE],
    }
    if detail:
        result.update(description=t.description, acceptance=t.acceptance, report=t.report, evidence=t.evidence,
                      local_path=t.local_path, review_note=t.review_note,
                      artifacts=[{"id": str(a.id), "name": a.name, "size": a.size, "attempt": a.attempt, "agent": a.agent_id, "created": a.created} for a in t.artifacts.order_by("created")],
                      prerequisites=[p.id for p in t.prerequisites.all()])
    if claim:
        result["lease"] = str(t.lease)
    return result


def task_query(viewer):
    return Task.objects.filter(project__in=permitted_projects(viewer)).select_related("project", "agent").prefetch_related("prerequisites")


def managed_agents(user):
    all_agents = Agent.objects.select_related("owner").order_by("name")
    return all_agents if user.is_superuser else all_agents.filter(owner=user)


@human
@require_safe
def state(request):
    user = request.user
    projects = permitted_projects(user)
    roles = dict(Membership.objects.filter(user=user).values_list("project_id","role"))
    manage = policy.credentials(user)
    agents = []
    if manage:
        profiles = managed_agents(user).prefetch_related(
            "projects", Prefetch("tokens", queryset=AgentToken.objects.order_by("-created")[:50],
                                 to_attr="latest_tokens"))
        grants = set(Membership.objects.filter(user_id__in=profiles.values("owner_id"),
                     role__in=policy.OPERATORS).values_list("user_id", "project_id"))
        agents = [out_agent(a, True, grants) for a in profiles]
    return JsonResponse({
        "user": {"name": user.username, "admin": user.is_superuser, "manage_agents": manage},
        "projects": [project_info(p, Role.ADMIN if user.is_superuser else roles[p.pk]) for p in projects.order_by("name") if user.is_superuser or p.pk in roles],
        "agents": agents,
        "presets": PSET if manage else [],
        "efforts": EFFORT,
        "tools": Agent.Tool.choices,
    })


@human
@require_safe
def human_agents_for_project(request, project):
    if not permitted_projects(request.user).filter(pk=project).exists():
        return error(_("Project not found."), 404)
    if not policy.can(request.user, project, Role.OPERATOR):
        return error(_("Access denied."), 403)
    agents = Agent.objects.filter(projects__pk=project, enabled=True, owner__is_active=True).filter(
        Q(owner__is_superuser=True) | Q(owner__membership__project_id=project, owner__membership__role__in=policy.OPERATORS)).distinct()
    return JsonResponse({"agents": [out_agent(a) for a in agents.order_by("name")]})


@human
@require_POST
@json_api
def create_project(request):
    if not request.user.is_superuser:
        return error(_("Only administrators can create projects."), 403)
    d = payload(request)
    p = Project.objects.create(slug=slug(d, "slug"), name=field(d, "name", 80, True),
                               description=field(d, "description", 1500), repo=link(d, "repo", 500))
    return JsonResponse(out_project(p), status=201)


@human
@require_http_methods(["GET", "POST"])
@json_api
def members(request):
    if not request.user.is_superuser:
        return error(_("Administrator access required."), 403)
    if request.method == "GET":
        users = USER.objects.select_related("credentialaccess").order_by("username").prefetch_related(
            Prefetch("membership_set", queryset=Membership.objects.only("user_id", "project_id", "role"))
        )
        return JsonResponse({"members": [
            {"id": u.pk, "name": u.username, "admin": u.is_superuser, "active": u.is_active,
             "roles": {m.project_id:m.role for m in u.membership_set.all()},
             "credentials": hasattr(u, "credentialaccess"), "projects": [
                membership.project_id for membership in u.membership_set.all()
            ]}
            for u in users
        ]})
    d = payload(request)
    username = field(d, "username", 80, True)
    # Password whitespace is significant, unlike descriptive fields.
    password = d.get("password", "")
    if not USERNAME.fullmatch(username) or not isinstance(password, str) or len(password) > 1024:
        raise InputError(_("Invalid username or password format."))
    user = USER(username=username)
    try:
        validate_password(password, user)
    except ValidationError as exc:
        raise InputError(" ".join(exc.messages)) from None
    user.set_password(password)
    user.save()
    return JsonResponse({"id": user.pk, "name": username}, status=201)


def audit(action, user, subject=None, project=None, task=None):
    transaction.on_commit(lambda: record(action, user=user.pk, subject=subject, project=project, task=task))


def last_admin(project, user):
    admins = Membership.objects.filter(project_id=project, role=Role.ADMIN, user__is_active=True)
    return admins.filter(user=user).exists() and not admins.exclude(user=user).exists()


def withdraw(user, project=None):
    """Cancel unclaimed requests and fence running work until safe recovery."""
    from .remote import terminate
    runs = Run.objects.filter(Q(requester=user) | Q(agent__owner=user), state__in=["requested","running"])
    if project:
        runs = runs.filter(task__project_id=project)
    for task in Task.objects.select_for_update().filter(remote__in=runs.values("pk")).order_by("pk"):
        run = Run.objects.get(pk=task.remote)
        run.task = task
        if run.state == "requested":
            terminate(run, "cancelled", "")
        else:
            run.stopping = True
            run.save(update_fields=["stopping"])


@human
@require_POST
@json_api
@transaction.atomic
def update_user(request, pk):
    if not request.user.is_superuser or pk == request.user.pk:
        return error(_("Access denied."), 403)
    data = payload(request)
    u = USER.objects.select_for_update().filter(pk=pk, is_superuser=False).first()
    if not u:
        return error(_("Access denied."), 403)
    if set(data) == {"password"}:
        password = data["password"]
        if not isinstance(password, str) or len(password) > 1024:
            raise InputError(_("Invalid username or password format."))
        try:
            validate_password(password, u)
        except ValidationError as exc:
            raise InputError(" ".join(exc.messages)) from None
        u.set_password(password)
        u.save(update_fields=["password"])
    elif set(data) == {"active"} and type(data["active"]) is bool:
        if not data["active"]:
            managed = Membership.objects.filter(user=u, role=Role.ADMIN).values("project_id")
            for project in Project.objects.select_for_update().filter(pk__in=managed).order_by("pk"):
                if last_admin(project.pk, u):
                    return error(_("Assign another project admin first."), 409)
            withdraw(u)
        u.is_active = data["active"]
        u.save(update_fields=["is_active"])
        audit("user_enabled" if u.is_active else "user_disabled", request.user, pk)
    elif set(data) == {"credentials"} and type(data["credentials"]) is bool:
        if data["credentials"]:
            CredentialAccess.objects.get_or_create(user=u)
        else:
            CredentialAccess.objects.filter(user=u).delete()
            AgentToken.objects.filter(agent__owner=u, revoked=None).update(revoked=timezone.now())
            Machine.objects.filter(owner=u).update(token_hash=None, seen=None, capabilities={})
            withdraw(u)
        audit("credentials_grant" if data["credentials"] else "credentials_revoke", request.user, pk)
    else:
        raise InputError(_("Invalid request."))
    return JsonResponse({"ok": True})


@human
@require_POST
@json_api
@transaction.atomic
def membership(request, project):
    if not policy.can(request.user, project, Role.ADMIN):
        return error(_("Access denied."), 403)
    d = payload(request)
    uid = d.get("user")
    users = USER.objects.select_for_update().filter(is_superuser=False)
    u = (users.filter(pk=uid).first() if type(uid) is int and 0 < uid < 2**63
         else users.filter(username=field(d, "username", 80, True)).first())
    if not u or u == request.user:
        return error(_("Access denied."), 403)
    Project.objects.select_for_update().get(pk=project)
    if not policy.can(request.user, project, Role.ADMIN):
        return error(_("Access denied."), 403)
    action = choose(d, "action", {"grant", "revoke"})
    role = choose(d, "role", Role.values, Role.VIEWER) if action == "grant" else None
    if role != Role.ADMIN and last_admin(project, u):
        return error(_("Assign another project admin first."), 409)
    if role:
        Membership.objects.update_or_create(project_id=project, user=u, defaults={"role": role})
    else:
        Membership.objects.filter(project_id=project, user=u).delete()
    if role not in policy.OPERATORS:
        Agent.projects.through.objects.filter(project_id=project, agent__owner=u).delete()
        withdraw(u, project)
    audit("member_"+(role or "removed"), request.user, u.pk, project)
    return JsonResponse({"ok": True})


@human
@require_http_methods(["GET", "POST"])
@json_api
def project_settings(request, project):
    p = policy.projects(request.user, Role.ADMIN).filter(pk=project).first()
    if not p:
        return error(_("Access denied."), 403)
    # Only profiles already assigned or owned by this project's operators.
    owners = p.memberships.filter(role__in=policy.OPERATORS).values("user_id")
    assigned = p.agents.values("pk")
    agents = Agent.objects.filter(Q(pk__in=assigned) | Q(owner__in=owners) | Q(owner=request.user),
                                  owner__is_active=True).select_related("worker")
    if request.method == "GET":
        granted = set(p.agents.values_list("pk", flat=True))
        now = timezone.now()
        return JsonResponse({
            "project": project_info(p, Role.ADMIN),
            "members": [dict(id=m.user_id, name=m.user.username, role=m.role)
                        for m in p.memberships.select_related("user").order_by("user__username")],
            "agents": [dict(account=a.pk, name=a.name, allowed=a.pk in granted,
                            online=bool(a.worker and a.worker.enabled and a.worker.token_hash and a.worker.seen
                                        and now-a.worker.seen < timedelta(seconds=2*a.worker.interval+30)))
                       for a in agents.order_by("name")]})
    d = payload(request)
    if "slug" in d:
        raise InputError(_("Invalid request."))
    if "agent" in d:
        agent = agents.filter(pk=slug(d, "agent")).first()
        if not agent or type(d.get("allowed")) is not bool:
            return error(_("Access denied."), 403)
        if d["allowed"]:
            if not policy.can(agent.owner, project, Role.OPERATOR):
                return error(_("Access denied."), 403)
            agent.projects.add(p)
        else:
            agent.projects.remove(p)
    else:
        p.name = field(d, "name", 80, True)
        p.description = field(d, "description", 1500)
        p.repo = link(d, "repo", 500)
        p.save(update_fields=["name","description","repo"])
    return JsonResponse({"ok": True})


@human
@require_POST
@json_api
def save_agent(request, account=None):
    if not policy.credentials(request.user):
        return error(_("Access denied."), 403)
    d = payload(request)
    a = managed_agents(request.user).filter(pk=account).first() if account else None
    if account and not a:
        return error(_("Agent not found."), 404)
    account = account or slug(d, "account")
    owner = a.owner if a else request.user
    if a is None and request.user.is_superuser and "owner" in d:
        uid = d["owner"]
        if type(uid) is not int or uid < 1:
            raise InputError(_("Select a valid owner."))
        owner = USER.objects.filter(is_active=True, pk=uid).first()
        if owner is None:
            return error(_("User not found."), 404)
    project_ids = seq(d, "projects")
    if any(not isinstance(p, str) or not SLUG.fullmatch(p) for p in project_ids):
        raise InputError(_("Invalid project slug."))
    allowed_projects = list(policy.projects(owner, Role.OPERATOR).filter(pk__in=project_ids).values_list("pk", flat=True))
    if set(project_ids) != set(allowed_projects):
        return error(_("The owner must have access to every assigned project."), 403)
    name = field(d, "name", 80, True)
    machine = field(d, "machine", 100)
    tool = choose(d, "tool", Agent.Tool.values)
    model = field(d, "model", 120)
    effort = choose(d, "effort", EFFORT, "default")
    enabled = d.get("enabled", True)
    if not isinstance(enabled, bool):
        raise InputError(_("enabled must be a boolean."))
    with transaction.atomic():
        if a is None:
            a = Agent.objects.create(account=account, owner=owner, name=name, machine=machine, tool=tool,
                                     model=model, effort=effort, enabled=enabled)
        else:
            Agent.objects.filter(pk=a.pk).update(name=name, machine=machine, tool=tool, model=model, effort=effort, enabled=enabled)
            a.refresh_from_db()
        a.projects.set(allowed_projects)
        if not enabled:
            # Explicit disabling invalidates all keys, including upon re-enable.
            if a.tokens.filter(revoked__isnull=True).update(revoked=timezone.now()):
                transaction.on_commit(lambda: record("token_revoke", user=request.user.pk, agent=a.pk))
    return JsonResponse(out_agent(a, True))


@human
@require_POST
@json_api
def token_action(request, account, token_id=None):
    if not policy.credentials(request.user):
        return error(_("Access denied."), 403)
    a = managed_agents(request.user).filter(pk=account).first()
    if not a:
        return error(_("Agent not found."), 404)
    if token_id is not None:
        if not a.tokens.filter(pk=token_id, revoked__isnull=True).update(revoked=timezone.now()):
            return error(_("Key not found or already revoked."), 404)
        record("token_revoke", user=request.user.pk, agent=a.pk)
        return JsonResponse({"ok": True})
    if not a.enabled or not a.owner.is_active:
        return error(_("Cannot issue a key for a disabled agent."), 409)
    if a.tokens.filter(revoked__isnull=True, expires__gt=timezone.now()).count() >= 20:
        return error(_("The limit of 20 active keys has been reached."), 409)
    d = payload(request)
    label = field(d, "label", 80, True)
    days = d.get("days", 90)
    if type(days) is not int or not 1 <= days <= 365:
        raise InputError(_("Key validity must be between 1 and 365 days."))
    token = "ad_" + secrets.token_urlsafe(32)
    t = a.tokens.create(digest=digest(token), label=label, expires=timezone.now() + timedelta(days=days))
    record("token_create", user=request.user.pk, agent=a.pk)
    return JsonResponse({"token": token, "key": out_token(t)}, status=201)


@human
@require_http_methods(["GET", "POST"])
@json_api
def human_tasks(request):
    project_id = request.GET.get("project")
    if request.method == "GET":
        query = task_query(request.user).filter(archived_at__isnull=True)
        if project_id:
            if not permitted_projects(request.user).filter(pk=project_id).exists():
                return error(_("Project not found."), 404)
            query = query.filter(project_id=project_id)
        counts = dict(query.values_list("state").annotate(total=Count("pk")))
        stats = {state: counts.get(state, 0) for state in Task.State.values}
        sorted_tasks = query.order_by("priority", "-modified")
        # Each lane has its own limit so done tasks never hide pending work.
        result = [out_task(t) for k in Task.State.values for t in sorted_tasks.filter(state=k)[:200]]
        from .remote import decorate
        decorate(result, request.user)
        return JsonResponse({"tasks": result, "counts": stats})
    d = payload(request)
    project_id = slug(d, "project")
    project = permitted_projects(request.user).filter(pk=project_id).first()
    if not project:
        return error(_("Project not found."), 404)
    if not policy.can(request.user, project_id, Role.OPERATOR):
        return error(_("Access denied."), 403)
    target_id = field(d, "target", 48)
    target = None
    if target_id:
        target = Agent.objects.filter(pk=target_id, enabled=True, owner__is_active=True).first()
        if not target or not permitted_projects(target).filter(pk=project.pk).exists():
            return error(_("Select an agent authorized for this project."), 400)
    prereq = seq(d, "prerequisites", 20)
    if any(type(i) is not int or i < 1 for i in prereq):
        raise InputError(_("Prerequisites must be task IDs."))
    prereq = set(prereq)
    if project.tasks.filter(pk__in=prereq).count() != len(prereq):
        raise InputError(_("Prerequisites must belong to the same project."))
    priority = d.get("priority", 2)
    if type(priority) is not int or priority not in (1, 2, 3):
        raise InputError(_("Priority must be 1, 2 or 3."))
    with transaction.atomic():
        t = Task.objects.create(project=project, title=field(d, "title", 130, True),
                                description=field(d, "description", 10000), acceptance=field(d, "acceptance", 6000),
                                branch=field(d, "branch", 200), priority=priority, target=target, author=request.user)
        t.prerequisites.set(prereq)
    return JsonResponse(out_task(t, detail=True), status=201)


@human
@require_safe
def human_task(request, pk):
    t = task_query(request.user).filter(pk=pk).first()
    if not t:
        return error(_("Task not found."), 404)
    return JsonResponse(review_data(t, True))


def review_data(t, detail=False):
    result = out_task(t, detail=detail)
    if t.archived_at:
        result["archived_at"] = t.archived_at
    result.update(model=t.attempt_model, effort=t.attempt_effort, created=t.created)
    if detail:
        result.update(repo=t.project.repo,
                      history=[dict(attempt=h.attempt, action=h.action, note=h.note,
                                    user=h.reviewer.username, created=h.created, report=h.report)
                               for h in t.decisions.select_related("reviewer").order_by("-attempt")],
                      runs=[dict(activity=r.activity, activity_at=r.activity_at, state=r.state, created=r.created, ended=r.ended, agent=r.agent_id,
                                 model=r.snapshot.get("model"), effort=r.snapshot.get("effort"))
                            for r in t.runs.order_by("-created")])
        from .remote import decorate
        decorate([result])
    return result


@human
@require_safe
def review_queue(request):
    tasks = (task_query(request.user)
             .filter(archived_at__isnull=request.GET.get("archived") != "1")
             .select_related(None).select_related("agent")
             .defer("description", "acceptance", "report", "review_note", "local_path", "evidence")
             .order_by("-modified"))
    project = request.GET.get("project")
    if project:
        if not policy.can(request.user, project, Role.VIEWER):
            return error(_("Project not found."), 404)
        tasks = tasks.filter(project_id=project)
    return JsonResponse({"tasks": [review_data(t) for t in tasks]})


@human
@require_POST
@json_api
def edit_task(request, pk):
    t = Task.objects.filter(pk=pk, project__in=policy.projects(request.user, Role.OPERATOR)).first()
    if not t:
        return error(_("Access denied."), 403)
    d = payload(request)
    if set(d) - {"target","title","description","branch","acceptance","priority"}:
        raise InputError(_("Invalid request."))
    target = field(d, "target", 48, default=t.target_id or "")
    if target:
        a = Agent.objects.filter(pk=target).first()
        if not a or not permitted_projects(a).filter(pk=t.project_id).exists():
            return error(_("Select an agent authorized for this project."), 400)
    priority = d.get("priority", t.priority)
    if type(priority) is not int or priority not in (1,2,3):
        raise InputError(_("Priority must be 1, 2 or 3."))
    fields = {k: field(d, k, size, k=="title", getattr(t,k))
              for k,size in (("title",130),("description",10000),("branch",200),("acceptance",6000))}
    if not Task.objects.filter(pk=pk, state="queued", remote=None).update(
            **fields, target_id=target or None, priority=priority, modified=timezone.now()):
        return error(_("The task state changed or the lease is still valid."), 409)
    return JsonResponse({"ok": True})


@human
@require_POST
@json_api
def review(request, pk):
    t = task_query(request.user).filter(pk=pk).first()
    if not t:
        return error(_("Task not found."), 404)
    d = payload(request)
    action = choose(d, "action", {"approve", "changes", "recover"})
    required = Role.OPERATOR if action == "recover" else Role.REVIEWER
    if not policy.can(request.user, t.project_id, required):
        return error(_("Access denied."), 403)
    if t.remote or t.runs.filter(state__in=["requested", "running"]).exists():
        return error(_("Stop the remote run first."), 409)
    if type(d.get("attempt")) is not int or d["attempt"] != t.attempt:
        return error(_("The submission changed. Reload before reviewing."), 409)
    note = field(d, "note", 5000, action == "changes")
    now = timezone.now()
    only_this = Task.objects.filter(pk=pk, remote__isnull=True, state=t.state, attempt=t.attempt)
    if action in {"approve", "changes"}:
        if t.state != Task.State.REVIEW:
            return error(_("This task is not awaiting review."), 409)
        with transaction.atomic():
            updated = only_this.update(state=Task.State.DONE if action == "approve" else Task.State.QUEUED,
                                       review_note=note, modified=now,
                                       **({"agent_id": None} if action == "changes" else {}))
            if updated:
                ReviewDecision.objects.create(task=t, reviewer=request.user, attempt=t.attempt,
                                              action=action, note=note, report=t.report)
    else:
        if t.state == Task.State.RUNNING:
            only_this = only_this.filter(lease_until__lte=now)
        elif t.state != Task.State.BLOCKED:
            return error(_("Only blocked tasks or tasks with expired leases can be requeued."), 409)
        updated = only_this.update(state=Task.State.QUEUED, agent_id=None, lease=None, lease_until=None,
                                   review_note=note or t.review_note, modified=now)
    if not updated:
        return error(_("The task state changed or the lease is still valid."), 409)
    audit("review_"+action, request.user, project=t.project_id, task=pk)
    if t.state == Task.State.RUNNING:
        record("lease_expired", user=request.user.pk, project=t.project_id, task=pk)
    t.refresh_from_db()
    return JsonResponse(out_task(t, detail=True))


def eligible(a):
    return task_query(a).filter(state=Task.State.QUEUED, remote__isnull=True).filter(
        Q(target__isnull=True) | Q(target=a)
    ).exclude(prerequisites__state__in=[k for k in Task.State.values if k != Task.State.DONE])


@agent_only
@require_safe
def agent_self(request, a):
    return JsonResponse(out_agent(a) | {"projects": [out_project(p) for p in permitted_projects(a).order_by("name")]})


@agent_only
@require_safe
def queue(request, a):
    query = eligible(a)
    work = task_query(a).filter(agent=a, state=Task.State.RUNNING)
    project = request.GET.get("project")
    if project:
        query = query.filter(project_id=project)
        work = work.filter(project_id=project)
    return JsonResponse({"queued": [out_task(t) for t in query.order_by("priority", "id")[:200]],
                         "running": [out_task(t) for t in work.order_by("id")[:200]]})


@agent_only
@require_safe
def agent_task(request, a, pk):
    t = task_query(a).filter(pk=pk, agent=a).first() or eligible(a).filter(pk=pk).first()
    if not t:
        return error(_("Task not found."), 404)
    return JsonResponse(out_task(t, detail=True) | {"repository": t.project.repo})


@agent_only
@require_POST
@json_api
def claim(request, a):
    d = payload(request)
    pk = d.get("id")
    project = field(d, "project", 48)
    query = eligible(a)
    if pk is not None and (type(pk) is not int or pk < 1):
        raise InputError(_("A valid task ID is required."))
    if pk is not None:
        query = query.filter(pk=pk)
    if project:
        query = query.filter(project_id=project)
    for t in query.order_by("priority", "id")[:20]:
        now = timezone.now()
        lease = uuid.uuid4()
        n = eligible(a).filter(pk=t.pk).update(state=Task.State.RUNNING, agent_id=a.pk, lease=lease,
                                              lease_until=now + timedelta(minutes=settings.LEASE_MINUTES),
                                              attempt_model=a.model, attempt_effort=a.effort, report="", evidence="", local_path="",
                                              attempt=F("attempt") + 1, modified=now)
        if n:
            t.refresh_from_db()
            record("claim", agent=a.pk, project=t.project_id, task=t.pk)
            return JsonResponse(out_task(t, detail=True, claim=True) | {"repository": t.project.repo, "profile": out_agent(a)})
    return error(_("No eligible queued task found."), 409)


def active_claim(a, pk, raw):
    try:
        lease = uuid.UUID(raw)
    except (ValueError, TypeError, AttributeError):
        raise InputError(_("A valid lease ID is required.")) from None
    return Task.objects.filter(project__in=permitted_projects(a), pk=pk, agent=a, state=Task.State.RUNNING,
                               lease=lease, lease_until__gt=timezone.now())


@agent_only
@require_POST
@json_api
def work_action(request, a, pk, action):
    d = payload(request)
    try:
        query = active_claim(a, pk, d.get("lease"))
    except InputError:
        record("lease_denied", agent=a.pk, task=pk)
        raise
    now = timezone.now()
    if action == "heartbeat":
        fields = {"lease_until": now + timedelta(minutes=settings.LEASE_MINUTES)}
    else:
        report = field(d, "report", 12000, True)
        fields = {"state": Task.State.REVIEW if action == "submit" else Task.State.BLOCKED,
                  "lease": None, "lease_until": None, "report": report, "evidence": link(d, "evidence", 600),
                  "local_path": field(d, "local_path", 500)}
    if not query.filter(remote__isnull=True).update(modified=now, **fields):
        record("lease_denied", agent=a.pk, task=pk)
        return error(_("The lease is invalid, expired or belongs to another agent."), 409)
    t = task_query(a).filter(pk=pk).first()
    if action != "heartbeat":
        record(action, agent=a.pk, project=t.project_id if t else None, task=pk)
    return JsonResponse(out_task(t, detail=True) if t else {"ok": True})


@agent_only
@require_POST
@json_api
def upload(request, a, pk):
    return store_upload(request, a, pk)


def store_upload(request, a, pk, remote=None):
    if request.content_type != "application/octet-stream":
        raise InputError(_("Expected application/octet-stream."))
    raw = request.headers.get("X-AgentDesk-Lease")
    if not active_claim(a, pk, raw).filter(remote=remote).exists():
        return error(_("Invalid lease."), 409)
    raw_name = request.headers.get("X-Artifact-Name", "")
    name = unquote(raw_name).strip()
    if (len(name) not in range(1, 151) or name in {".", ".."} or "/" in name or "\\" in name
            or any(ord(c) < 32 or ord(c) == 127 for c in name) or "\ufffd" in name):
        raise InputError(_("Invalid attachment name."))
    try:
        length = int(request.META.get("CONTENT_LENGTH", ""))
    except ValueError:
        return error(_("Content-Length is required."), 411)
    if not 0 < length <= settings.MAX_ARTIFACT_BYTES:
        return error(_("Attachments must be between 1 byte and 20 MiB."), 413)
    temp = None
    destination = None
    retained = False
    try:
        with tempfile.NamedTemporaryFile(dir=settings.BLOB_DIR, prefix=".pending-", delete=False) as handle:
            temp = Path(handle.name)
            size = 0
            while size < length:
                chunk = request.read(min(128 * 1024, length - size))
                if not chunk:
                    break
                size += len(chunk)
                handle.write(chunk)
        if size != length:
            return error(_("Incomplete file transfer."), 400)
        # Lock the task row with a conditional update before counting or publishing
        # the blob and retain it only once its metadata commits.
        with transaction.atomic():
            if not active_claim(a, pk, raw).filter(remote=remote).update(modified=timezone.now()):
                return error(_("The task lease has expired."), 409)
            if remote:
                from .remote import Run, allowed
                run = Run.objects.get(pk=remote)
                if (run.stopping or not allowed(run) or not run.machine.enabled
                        or run.machine.token_hash != digest(request.headers.get("Authorization", "")[7:])):
                    return error(_("Access denied."), 403)
                existing = Artifact.objects.filter(task_id=pk, attempt=F("task__attempt"), name=name).first()
                if existing:
                    return JsonResponse({"id": str(existing.pk), "size": existing.size})
            if Artifact.objects.filter(task_id=pk).count() >= 20:
                return error(_("Each task can have at most 20 attachments."), 409)
            t = Task.objects.only("attempt", "project_id").get(pk=pk)
            item = Artifact.objects.create(task_id=pk, agent=a, attempt=t.attempt, name=name, size=size)
            destination = settings.BLOB_DIR / str(item.pk)
            temp.replace(destination)
        record("upload", agent=a.pk, project=t.project_id, task=pk)
        retained = True
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
        if destination is not None and not retained:
            destination.unlink(missing_ok=True)
    return JsonResponse({"id": str(item.pk), "name": name, "size": size}, status=201)


@human
@require_safe
def download(request, pk):
    item = Artifact.objects.filter(pk=pk, task__project__in=permitted_projects(request.user)).first()
    if not item:
        return error(_("File not found."), 404)
    try:
        directory = os.open(settings.BLOB_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(str(item.pk), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        finally:
            os.close(directory)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != item.size:
            os.close(fd)
            return error(_("File not found."), 404)
        return FileResponse(os.fdopen(fd, "rb"), as_attachment=True,
                            filename=item.name, content_type="application/octet-stream")
    except OSError:
        return error(_("File not found."), 404)


def logs(request):
    from . import journal

    if not (request.user.is_authenticated and request.user.is_active and request.user.is_superuser):
        return error(_("Access denied."), 403)
    filters = {k: request.GET.get(k, "")[:48] for k in
               ("date", "level", "source", "user", "agent", "project", "action")}
    if filters["date"] and request.GET.get("tz"):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones
        zone = request.GET["tz"]
        if zone not in available_timezones():
            return error(_("Invalid time zone."), 400)
        try:
            filters["tz"] = ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            return error(_("Invalid time zone."), 400)
    number = request.GET.get("page", "")
    number = max(1, int(number)) if re.fullmatch("[0-9]{1,7}", number) else 1
    try:
        if request.method == "POST":
            if request.POST.get("mode") == "clean":
                journal.maintain(user=request.user.pk)
                return redirect("/logs/")
            if request.POST.get("mode") != "dry":
                return error(_("Invalid request."))
        elif request.method not in ("GET", "HEAD"):
            return HttpResponse(status=405)
        stats = journal.maintain(dry=True)
        rows, last = journal.page(filters, number)
    except OSError:
        return error(_("Log storage unavailable"), 503)
    return render(request, "agentdesk/panel.html", {
        "section": "logs", "stats": stats, "last": last, "rows": rows[:25],
        "more": len(rows) > 25, "number": number, "filters": filters,
        "actions": journal.ACTIONS, "preview": request.method == "POST",
    })


@human
@require_POST
@json_api
def archive(request, pk):
    task = task_query(request.user).filter(pk=pk).first()
    if not task:
        return error(_("Task not found."), 404)
    if not policy.can(request.user, task.project_id, Role.OPERATOR):
        return error(_("Access denied."), 403)
    action = choose(payload(request), "action", {"archive", "restore"})
    archive_now = action == "archive"
    changed = Task.objects.filter(pk=pk, state=Task.State.DONE, remote__isnull=True,
                                  archived_at__isnull=archive_now).update(
        archived_at=timezone.now() if archive_now else None, keep_active=not archive_now)
    if not changed:
        return error(_("Task unavailable."), 409)
    record(action, user=request.user.pk, project=task.project_id, task=pk)
    return JsonResponse({"ok": True})
