from datetime import timedelta

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from agentdesk.models import Membership, Task
from .test_hub import Fixture, call


class Archives(Fixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.seed()

    def test_scope_and_restore(self):
        route = f"tasks/{self.task.pk}/archive/"
        self.client.force_login(self.alice)
        self.assertEqual(call(self.client, route, {"action":"archive"}).status_code, 409)
        Task.objects.filter(pk=self.task.pk).update(state="done", report="retained")
        self.client.force_login(self.bob)
        self.assertEqual(call(self.client, route, {"action":"archive"}).status_code, 404)
        self.client.force_login(self.alice)
        self.assertEqual(call(self.client, route, {"action":"archive"}).status_code, 200)
        self.assertFalse(call(self.client, "tasks/").json()["tasks"])
        self.assertEqual(call(self.client, "review/?archived=1").json()["tasks"][0]["id"], self.task.pk)
        Membership.objects.filter(user=self.alice).update(role="reviewer")
        self.assertEqual(call(self.client, route, {"action":"restore"}).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(call(self.client, route, {"action":"restore"}).status_code, 200)
        self.task.refresh_from_db()
        self.assertEqual(self.task.report, "retained")
        self.assertIsNone(self.task.archived_at)

    def test_age(self):
        Task.objects.update(state="done", modified=timezone.now()-timedelta(days=4))
        Task.objects.filter(pk=self.task.pk).update(keep_active=True)
        call_command("archive_tasks", days=3)
        self.assertEqual(Task.objects.get(archived_at__isnull=False), self.private_task)
