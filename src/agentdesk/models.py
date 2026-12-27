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


class Membership(models.Model):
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
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="authored_tasks")
    agent = models.ForeignKey(Agent, on_delete=models.PROTECT, null=True, blank=True, related_name="claims")
    lease = models.UUIDField(null=True, blank=True, editable=False)
    lease_until = models.DateTimeField(null=True, blank=True)
    attempt = models.PositiveIntegerField(default=0)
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
