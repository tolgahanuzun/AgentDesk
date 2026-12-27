import io
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.test import Client, TestCase

from agentdesk import journal
from .test_hub import Fixture, ROOT, call


class LogTests(Fixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.seed()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.logs = self.root / "system-logs"
        self.blobs = self.root / "artifacts"
        self.blobs.mkdir()
        self.enterContext(self.settings(DATA_DIR=self.root, BLOB_DIR=self.blobs))
        self.admin_client = Client()
        self.admin_client.force_login(self.admin)

    def test_access_and_csrf(self):
        normal = Client()
        normal.force_login(self.alice)
        for client, headers in [(Client(), {}), (normal, {}),
                                (Client(), {"Authorization": "Bearer "+self.token})]:
            self.assertEqual(client.get("/logs/", headers=headers).status_code, 403)
            self.assertEqual(client.post("/logs/", {"mode":"clean"}, headers=headers).status_code, 403)
        self.assertNotContains(normal.get("/"), 'href="/logs/"')
        self.assertContains(self.admin_client.get("/"), 'href="/logs/"')
        secure = Client(enforce_csrf_checks=True)
        secure.force_login(self.admin)
        self.assertEqual(secure.post("/logs/", {"mode":"clean"}).status_code, 403)
        self.assertEqual(self.admin_client.post("/logs/", {"mode":"dry"}).status_code, 200)
        self.assertFalse(self.logs.exists())
        self.assertRedirects(self.admin_client.post("/logs/", {"mode":"clean"}), "/logs/")
        self.assertContains(self.admin_client.get("/logs/"), "<summary>cleanup")
        self.admin.is_active = False
        self.admin.save()
        self.assertEqual(self.admin_client.get("/logs/").status_code, 403)

    def test_sensitive_material_never_serialized(self):
        secret = "secret-canary-278"
        self.client.cookies["private"] = secret
        self.client.post("/login/", {"username":secret, "password":secret})
        route = "agents/"+self.agent.pk+"/keys/"
        issued = call(self.admin_client, route, {"label":secret}).json()
        call(self.admin_client, route+issued["key"]["id"]+"/revoke/", {})
        lease = call(self.client, "agent/claim/", {"id":self.task.pk}, self.token).json()["lease"]
        path = "agent/tasks/"+str(self.task.pk)+"/"
        response = self.client.post(ROOT+path+"artifacts/", secret.encode(), content_type="application/octet-stream",
            headers={"Authorization":"Bearer "+self.token, "X-AgentDesk-Lease":lease, "X-Artifact-Name":secret})
        self.assertEqual(response.status_code, 201)
        call(self.client, path+"block/", {"lease":lease, "report":secret*500}, self.token)
        journal.record("upload", agent=self.token, project="<script>"+secret*500)
        data = "".join(p.read_text() for p in self.logs.iterdir())
        for value in (secret, self.token, lease, issued["token"], "<script>", "Bearer"):
            self.assertNotIn(value, data)
        for event in ("token_create", "token_revoke", "login_failed", "upload", "block"):
            self.assertIn(event, data)
        self.assertLessEqual(max(map(len, data.splitlines())), 512)

    def test_quota_retention_and_pressure(self):
        self.logs.mkdir()
        artifact = self.blobs / "proof"
        artifact.write_bytes(b"safe")
        db = self.root / "agentdesk.sqlite3"
        db.write_bytes(b"safe")
        now = time.time()
        def segment(group, index, age):
            file = self.logs / f"{group}-{index:019}.jsonl"
            file.write_bytes(b"x" * 1000000)
            os.utime(file, (now-age*86400,)*2)
            return file
        audit = segment("a", 2, 15)
        old = [segment("a", 1, 31), segment("o", 1, 15)]
        ops = [segment("o", n, 1) for n in range(2, 22)]
        disk = SimpleNamespace(f_blocks=100000000, f_frsize=1, f_bavail=50000000)
        with self.settings(LOG_BUDGET_BYTES=8000000), patch.object(os,"fstatvfs",return_value=disk):
            call_command("cleanup_logs", "--dry-run", stdout=io.StringIO())
            self.assertTrue(all(p.exists() for p in old+ops))
            journal.maintain()
            self.assertTrue(all(not p.exists() for p in old))
            self.assertEqual(sum(p.exists() for p in ops), 6)
            self.assertLessEqual(sum(p.stat().st_size for p in self.logs.iterdir()), 8000000)
            disk.f_bavail = 9000000
            journal.maintain()
            self.assertEqual([p for p in ops if p.exists()], ops[-1:])
            self.assertTrue(audit.exists())
        self.assertEqual(artifact.read_bytes(), b"safe")
        self.assertEqual(db.read_bytes(), b"safe")
        self.task.refresh_from_db()

    def test_symlinks_fail_closed(self):
        name = "o-1000000000000000000.jsonl"
        target = self.blobs / name
        target.write_text("untouched")
        os.utime(target, (1,1))
        self.logs.symlink_to(self.blobs)
        with self.assertRaises(OSError):
            journal.maintain()
        self.logs.unlink()
        self.logs.mkdir()
        (self.logs/name).symlink_to(target)
        journal.maintain()
        self.assertTrue((self.logs/name).is_symlink())
        self.assertEqual(target.read_text(), "untouched")

    def test_filter_paging_escape_and_error(self):
        journal.record("server_error")
        for i in range(30):
            journal.record("heartbeat", agent="agent1", project="p", task=i+1)
        filters = {"action":"heartbeat", "project":"p", "agent":"agent1", "level":"INFO", "source":"operation"}
        self.assertContains(self.admin_client.get("/logs/", filters), "<summary>heartbeat", count=25)
        self.assertContains(self.admin_client.get("/logs/", filters | {"page":2}), "<summary>heartbeat", count=5)
        with next(self.logs.glob("o-*")).open("a") as f:
            f.write('{"time":"2025-01-01","action":"<script>alert(1)</script>"}\n')
        self.assertContains(self.admin_client.get("/logs/?date=2025-01-01"), "&lt;script&gt;")
