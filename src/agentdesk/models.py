import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class Project(models.Model):
    slug = models.SlugField(primary_key=True, max_length=48)
    name = models.CharField(max_length=80)
    description = models.TextField(blank=True, max_length=1500)
    repo = models.CharField(blank=True, max_length=500)
    created = models.DateTimeField(auto_now_add=True)


class CredentialAccess(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)


class Membership(models.Model):
    class Role(models.TextChoices):
        VIEWER = "viewer", _("Viewer")
        REVIEWER = "reviewer", _("Reviewer")
        OPERATOR = "operator", _("Operator")
        ADMIN = "admin", _("Project Admin")

    role = models.CharField(max_length=12, choices=Role, default=Role.VIEWER)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "user"], name="unique_project_user")]


class Agent(models.Model):
    class Tool(models.TextChoices):
        CODEX = "codex", "Codex"
        ANTIGRAVITY = "antigravity", "Antigravity"
        OMP = "omp", "OMP"
        OTHER = "other", _("Other")

    account = models.SlugField(primary_key=True, max_length=48)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="agent_profiles")
    name = models.CharField(max_length=80)
    worker = models.ForeignKey("Machine", null=True, blank=True, on_delete=models.SET_NULL)
    machine = models.CharField(blank=True, max_length=100)
    tool = models.CharField(max_length=20, choices=Tool)
    model = models.CharField(blank=True, max_length=120)
    effort = models.CharField(max_length=12, default="default")
    enabled = models.BooleanField(default=True)
    projects = models.ManyToManyField(Project, blank=True, related_name="agents")
    created = models.DateTimeField(auto_now_add=True)


class AgentToken(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    digest = models.CharField(unique=True, max_length=64, editable=False)
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="tokens")
    label = models.CharField(max_length=80)
    expires = models.DateTimeField()
    created = models.DateTimeField(auto_now_add=True)
    revoked = models.DateTimeField(null=True, blank=True)
    used = models.DateTimeField(null=True, blank=True)


class Task(models.Model):
    class State(models.TextChoices):
        QUEUED = "queued", _("Queued")
        RUNNING = "running", _("In progress")
        REVIEW = "review", _("In review")
        DONE = "done", _("Done")
        BLOCKED = "blocked", _("Blocked")

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="tasks")
    title = models.CharField(max_length=130)
    description = models.TextField(max_length=10000, blank=True)
    acceptance = models.TextField(max_length=6000, blank=True)
    branch = models.CharField(max_length=200, blank=True)
    priority = models.PositiveSmallIntegerField(default=2)
    target = models.ForeignKey(Agent, on_delete=models.PROTECT, null=True, blank=True, related_name="targeted_tasks")
    prerequisites = models.ManyToManyField("self", symmetrical=False, blank=True, related_name="dependents")
    state = models.CharField(max_length=12, choices=State, default=State.QUEUED)
    archived_at = models.DateTimeField(null=True, blank=True)
    keep_active = models.BooleanField(default=False)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="authored_tasks")
    agent = models.ForeignKey(Agent, on_delete=models.PROTECT, null=True, blank=True, related_name="claims")
    remote = models.UUIDField(null=True, editable=False)
    lease = models.UUIDField(null=True, blank=True, editable=False)
    lease_until = models.DateTimeField(null=True, blank=True)
    attempt = models.PositiveIntegerField(default=0)
    attempt_model = models.CharField(max_length=120, blank=True)
    attempt_effort = models.CharField(max_length=12, blank=True)
    report = models.TextField(max_length=12000, blank=True)
    evidence = models.CharField(max_length=600, blank=True)
    local_path = models.CharField(max_length=500, blank=True)
    review_note = models.TextField(max_length=5000, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["project", "state", "priority", "id"])]


class Artifact(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="artifacts")
    agent = models.ForeignKey(Agent, on_delete=models.PROTECT)
    attempt = models.PositiveIntegerField()
    name = models.CharField(max_length=150)
    size = models.PositiveIntegerField()
    created = models.DateTimeField(auto_now_add=True)


class LoginLimit(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    window_start = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)


class Machine(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=80)
    enabled = models.BooleanField(default=True)
    token_hash = models.CharField(max_length=64, null=True, unique=True, editable=False)
    platform = models.CharField(max_length=24, blank=True)
    version = models.CharField(max_length=32, blank=True)
    seen = models.DateTimeField(null=True)
    interval = models.PositiveIntegerField(default=60)
    concurrency = models.PositiveSmallIntegerField(default=1)
    capabilities = models.JSONField(default=dict)


class Run(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey(Task, on_delete=models.PROTECT, related_name="runs")
    machine = models.ForeignKey(Machine, on_delete=models.PROTECT)
    requester = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    agent = models.ForeignKey(Agent, on_delete=models.PROTECT)
    snapshot = models.JSONField()
    state = models.CharField(max_length=12, default="requested")
    activity = models.CharField(max_length=16, blank=True)
    activity_at = models.DateTimeField(null=True, blank=True)
    stopping = models.BooleanField(default=False)
    created = models.DateTimeField(auto_now_add=True)
    ended = models.DateTimeField(null=True)

    class Meta:
        indexes = [models.Index(fields=["machine", "state", "created"])]
        constraints = [models.UniqueConstraint(fields=["task"], condition=models.Q(state__in=["requested","running"]),
                                               name="one_active_run")]

class ReviewDecision(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="decisions")
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    attempt = models.PositiveIntegerField()
    action = models.CharField(max_length=12)
    note = models.TextField(max_length=5000, blank=True)
    report = models.TextField(max_length=12000, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["task", "attempt"], name="decision_per_attempt")]
