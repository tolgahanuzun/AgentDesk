"""Human requests and machine-only dispatch share the existing Task lease."""
import re
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F, OuterRef, Subquery
from django.http import JsonResponse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from . import policy, views as v
from .journal import record
from .models import Agent, Machine, Run, Task
from .security import digest, error, human, permitted_projects


def conflict():
    return error(_("Run unavailable. Check the machine, profile and project permissions."), 409)


def enabled(machine):
    return machine.enabled and machine.token_hash and machine.owner.is_active


def decorate(tasks, user=None):
    targets = Agent.objects.filter(pk__in={t["target"] for t in tasks}, enabled=True,
                                   worker__enabled=True, worker__token_hash__isnull=False)
    agents = {a.pk: a for a in targets.select_related("worker")}
    latest = Run.objects.filter(task_id=OuterRef("task_id")).order_by("-created").values("pk")[:1]
    runs = {r.task_id: r for r in Run.objects.select_related("machine").filter(task_id__in=[t["id"] for t in tasks],
                                                     pk=Subquery(latest))}
    for t in tasks:
        agent = agents.get(t["target"])
        r = runs.get(t["id"])
        if r:
            t["run"] = {"id": str(r.pk), "activity": r.activity, "activity_at": r.activity_at, "state": r.state, "stopping": r.stopping,
                        "can_release": bool(user and (user.is_superuser or user.pk == r.machine.owner_id))}
        t["startable"] = bool(agent and t["state"] == "queued" and not t["blocked_on"]
                              and agent.worker.capabilities.get(agent.pk, {}).get(t["project"]))


@human
@require_http_methods(["GET", "POST"])
@v.json_api
def machines(request):
    if not policy.credentials(request.user):
        return error(_("Access denied."), 403)
    owned = Machine.objects.filter(owner=request.user)
    if request.method == "GET":
        now = timezone.now()
        return JsonResponse({"machines": [
            dict(id=m.pk, name=m.name, platform=m.platform, version=m.version, seen=m.seen,
                 enabled=m.enabled, keyed=bool(m.token_hash),
                 online=bool(enabled(m) and m.seen and now-m.seen < timedelta(seconds=2*m.interval+30)),
                 profiles=[dict(account=a.pk, available=bool(a.enabled and m.capabilities.get(a.pk)))
                           for a in m.agent_set.all()])
            for m in owned.select_related("owner").prefetch_related("agent_set")]})
    d = v.payload(request)
    mode = v.choose(d, "action", {"create", "bind", "rotate", "disable", "enable", "revoke"})
    with transaction.atomic():
        if mode == "create":
            m = Machine.objects.create(owner=request.user, name=v.field(d, "name", 80, True))
        else:
            if type(d.get("id")) is not int:
                return conflict()
            m = owned.select_for_update().filter(pk=d["id"]).first()
            if not m:
                return error(_("Access denied."), 403)
        if mode == "bind":
            account = v.slug(d, "account")
            agent = Agent.objects.select_for_update().filter(pk=account, owner=request.user).first()
            if not agent or Run.objects.filter(agent=agent, state__in=["requested", "running"]).exists():
                return conflict()
            agent.worker = m if agent.worker_id != m.pk else None
            agent.save(update_fields=["worker"])
            return JsonResponse({"ok": True})
        token = None
        if mode in ("create", "rotate", "revoke"):
            token = "aw_" + secrets.token_urlsafe(32) if mode != "revoke" else None
            m.token_hash = digest(token) if token else None
            m.seen = None
            m.capabilities = {}
        else:
            m.enabled = mode == "enable"
            m.seen = None
        m.save()
        return JsonResponse({"id": m.pk, "token": token})


def event(run, action):
    transaction.on_commit(lambda: record("run_"+action, agent=run.agent_id,
                                        project=run.task.project_id, task=run.task_id))


def terminate(run, state, report):
    task = run.task
    task.state = Task.State.REVIEW if state == "finished" else Task.State.BLOCKED
    if run.state == "requested":
        task.state = Task.State.QUEUED
    else:
        task.report = report
        task.evidence = task.local_path = ""
    task.remote = task.lease = task.lease_until = None
    task.save()
    run.state, run.ended, run.stopping = state, timezone.now(), False
    run.save(update_fields=["state", "ended", "stopping"])
    event(run, state)


@human
@require_POST
@v.json_api
@transaction.atomic
def control(request, pk):
    d = v.payload(request)
    mode = v.choose(d, "action", {"start", "stop", "release"})
    # SQLite uses a deferred read transaction until the first write.
    if not Task.objects.filter(pk=pk, project__in=policy.projects(request.user, policy.Role.OPERATOR)).update(modified=F("modified")):
        return error(_("Access denied."), 403)
    task = Task.objects.get(pk=pk)
    if mode != "start":
        if not task.remote or str(task.remote) != d.get("run"):
            return conflict()
        run = Run.objects.get(pk=task.remote)
        if mode == "release":
            if (not task.lease_until or task.lease_until > timezone.now()
                    or not (request.user.is_superuser or run.machine.owner_id == request.user.pk)):
                return conflict()
            terminate(run, "failed", "Expired lease released by operator")
        elif run.state == "requested":
            terminate(run, "cancelled", "")
        else:
            run.stopping = True
            run.save(update_fields=["stopping"])
        return JsonResponse({"ok": True})
    if task.remote:
        return JsonResponse({"id": str(task.remote)})
    a = task.target
    if not a or not a.enabled or not a.worker_id or not enabled(a.worker) or a.owner_id != a.worker.owner_id:
        return conflict()
    workspace = a.worker.capabilities.get(a.pk, {}).get(task.project_id)
    if not workspace or not v.eligible(a).filter(pk=pk).exists():
        return conflict()
    key = uuid.uuid4()
    if not Task.objects.filter(pk=pk, remote=None, state="queued").update(remote=key):
        return conflict()
    Run.objects.create(id=key, task=task, agent=a, machine=a.worker, requester=request.user,
                       snapshot=dict(account=a.pk, tool=a.tool, model=a.model, effort=a.effort,
                                     project=task.project_id, workspace=workspace))
    return JsonResponse({"id": str(key)})


def allowed(run):
    a = run.agent
    return (a.enabled and a.worker_id == run.machine_id and a.owner_id == run.machine.owner_id
            and run.requester.is_active and run.task.target_id == a.pk
            and permitted_projects(a).filter(pk=run.task.project_id).exists()
            and policy.can(run.requester, run.task.project_id, policy.Role.OPERATOR))


def poll(machine, data):
    limit = data.get("concurrency", 1)
    interval = data.get("interval", 60)
    if type(limit) is not int or not 1 <= limit <= 3 or type(interval) is not int or not 1 <= interval <= 3600:
        return conflict()
    capabilities = {}
    for item in v.seq(data, "profiles", 256):
        if not isinstance(item, dict):
            return conflict()
        account, project = v.slug(item, "account"), v.slug(item, "project")
        workspace = v.field(item, "workspace", 64, True)
        if not re.fullmatch("[a-f0-9]{64}", workspace):
            return conflict()
        capabilities.setdefault(account, {})[project] = workspace
    machine.capabilities = capabilities
    machine.platform = v.field(data, "platform", 24)
    machine.version = v.field(data, "version", 32)
    machine.interval, machine.concurrency = interval, limit
    machine.seen = timezone.now()
    machine.save(update_fields=["seen", "capabilities", "platform", "version", "interval", "concurrency"])
    offers = []
    active = machine.run_set.filter(state="running")
    busy = set(active.values_list("snapshot__workspace", flat=True))
    if active.count() < limit:
        pending = machine.run_set.filter(state="requested").select_related("agent", "task", "requester")
        for run in pending.order_by("created"):
            if allowed(run) and run.snapshot["workspace"] not in busy:
                offers.append({"id": str(run.pk), **run.snapshot})
                if len(offers) >= 20:
                    break
    return JsonResponse({"offers": offers})


@csrf_exempt
@require_POST
@v.json_api
def worker(request, action, key=None):
    auth = request.headers.get("Authorization", "")
    if not re.fullmatch(r"Bearer aw_[\w-]{43}", auth, re.ASCII):
        return error(_("Access denied."), 401)
    token_hash = digest(auth[7:])
    with transaction.atomic():
        # A conditional write also serializes claims on SQLite, which ignores FOR UPDATE.
        if not Machine.objects.filter(token_hash=token_hash, enabled=True, owner__is_active=True).update(seen=timezone.now()):
            return error(_("Access denied."), 401)
        m = Machine.objects.get(token_hash=token_hash)
        if action == "finish" and m.run_set.filter(pk=key, ended__isnull=False).exists():
            return JsonResponse({"ok": True})
        if action == "poll" and key is None:
            return poll(m, v.payload(request))
        task = Task.objects.select_for_update().filter(remote=key, runs__id=key, runs__machine=m).first()
        if not task:
            return conflict()
        run = m.run_set.select_related("agent", "requester").get(pk=key)
        run.task = task
        if not allowed(run):
            return error(_("Access denied."), 403)
        until = timezone.now() + timedelta(minutes=settings.LEASE_MINUTES)
        if action == "claim":
            active = m.run_set.filter(state="running")
            if (run.state != "requested" or task.state != "queued" or active.count() >= m.concurrency
                    or active.filter(snapshot__workspace=run.snapshot["workspace"]).exists()):
                return conflict()
            task.attempt_model, task.attempt_effort = run.snapshot["model"], run.snapshot["effort"]
            task.report = task.evidence = task.local_path = ""
            task.state, task.agent, task.lease = "running", run.agent, uuid.uuid4()
            task.lease_until, task.attempt = until, task.attempt + 1
            task.save()
            run.state = "running"
            run.save(update_fields=["state"])
            event(run, "started")
            return JsonResponse({"lease": str(task.lease), "snapshot": run.snapshot,
                                 "task": {k: getattr(task, k) for k in
                                          ("id", "title", "description", "acceptance", "branch", "review_note")}})
        if (run.state != "running" or task.lease_until <= timezone.now()
                or request.headers.get("X-AgentDesk-Lease") != str(task.lease)):
            return conflict()
        if action == "finish":
            d = v.payload(request)
            state = v.choose(d, "state", {"finished", "failed", "blocked", "cancelled"})
            report = v.field(d, "report", 12000, True)
            terminate(run, "cancelled" if run.stopping else state, report)
            return JsonResponse({"ok": True})
        if run.stopping:
            return error(_("Stop requested."), 409)
        if action == "heartbeat":
            data = v.payload(request) if request.body else {}
            if "activity" in data:
                stage = v.choose(data, "activity", {"output", "command_execution", "file_change", "agent_message"})
                age = data.get("age")
                if type(age) is not int or not 0 <= age <= 86400:
                    return conflict()
                observed = timezone.now() - timedelta(seconds=age)
                if not run.activity_at or observed > run.activity_at:
                    run.activity, run.activity_at = stage, observed
                    run.save(update_fields=["activity", "activity_at"])
            task.lease_until = until
            task.save(update_fields=["lease_until"])
            return JsonResponse({"ok": True})
        if action != "artifact":
            return conflict()
    # Do not hold a machine lock while streaming. Recheck before publishing.
    return v.store_upload(request, run.agent, task.pk, key)
