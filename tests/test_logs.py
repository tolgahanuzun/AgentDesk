import io
import json
from concurrent.futures import ThreadPoolExecutor
import os
import tempfile
import time
from pathlib import Path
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
        self.space = self.enterContext(patch.object(journal, "disk_space", return_value=(100000000, 50000000)))
        self.admin_client = Client()
        self.admin_client.force_login(self.admin)

    def test_local_day(self):
        self.logs.mkdir()
        (self.logs / "o-1735768800000000000.jsonl").write_text(
            '{"time":"2025-01-01T22:00:00+00:00","action":"run_started"}\n')
        url = "/logs/?date=2025-01-02&tz="
        self.assertContains(self.admin_client.get(url+"Europe/Istanbul"), "run_started</summary>")
        self.assertNotContains(self.admin_client.get(url+"UTC"), "run_started</summary>")
        self.assertEqual(self.admin_client.get(url+"Invalid").status_code, 400)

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
        with self.settings(LOG_BUDGET_BYTES=8000000):
            call_command("cleanup_logs", "--dry-run", stdout=io.StringIO())
            self.assertTrue(all(p.exists() for p in old+ops))
            journal.maintain()
            self.assertTrue(all(not p.exists() for p in old))
            self.assertEqual([p for p in ops if p.exists()], ops[-2:])
            self.assertLessEqual(sum(p.stat().st_size for p in self.logs.iterdir()), 4000000)
            self.space.return_value = (100000000, 15000000)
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

    def test_default_budget_and_automatic_batch(self):
        self.assertEqual(journal.maintain(dry=True)["budget"], 25000000)
        self.logs.mkdir()
        with self.settings(LOG_BUDGET_BYTES=100000):
            for i in range(10):
                prefix = "a" if i < 2 else "o"
                (self.logs / f"{prefix}-{i:019}.jsonl").write_bytes(b"x" * 10000)
            result = journal.maintain("heartbeat", task=42)
            self.assertEqual(result["removed"], 6)
            self.assertTrue((self.logs / f"o-{9:019}.jsonl").exists())
            self.assertEqual(len(list(self.logs.glob("a-*"))), 2)
            self.assertLessEqual(journal.maintain(dry=True)["used"], 50000)
            self.assertEqual(journal.maintain("heartbeat")["removed"], 0)

    def test_critical_stops_every_write_and_rechecks_after_cleanup(self):
        journal.maintain("login")
        journal.maintain("submit")
        audit = next(self.logs.glob("a-*"))
        original = audit.read_bytes()
        self.space.return_value = (1000000, 90000)
        for action in ("login_failed", "login", "upload", "cleanup", "server_error"):
            self.assertTrue(journal.maintain(action)["critical"])
        self.assertEqual(list(self.logs.iterdir()), [audit])
        self.assertEqual(audit.read_bytes(), original)
        self.assertContains(self.admin_client.get("/logs/"), "All log writes are paused")
        (self.logs / f"o-{1:019}.jsonl").write_bytes(b"x"*200000)
        self.space.side_effect = [(1000000, 90000), (1000000, 210000)]
        result = journal.maintain()
        self.assertEqual(result["free"], 210000)
        self.assertFalse(result["low"])
        self.assertTrue(list(self.logs.glob("c-*")))

    def test_pressure_below_threshold_and_dry_run(self):
        self.logs.mkdir()
        for n in range(5):
            (self.logs / f"o-{n:019}.jsonl").write_bytes(b"x"*10000)
        self.space.return_value = (1000000, 200000)
        self.assertEqual(journal.maintain(dry=True)["removed"], 0)
        self.space.return_value = (1000000, 180000)
        self.assertEqual(journal.maintain(dry=True)["removed"], 2)
        self.assertEqual(len(list(self.logs.iterdir())), 5)
        self.space.side_effect = [(1000000, 180000), (1000000, 95000)]
        result = journal.maintain("token_create")
        self.assertTrue(result["critical"])
        self.assertEqual(len(list(self.logs.iterdir())), 3)
        self.assertFalse(list(self.logs.glob("a-*")))

    def test_auth_flood_across_workers(self):
        now = time.time_ns()
        with patch.object(journal.time, "time_ns", return_value=now):
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(journal.maintain, ["login_failed"] * 200))
        with patch.object(journal.time, "time_ns", return_value=now+60_000_000_000):
            journal.maintain("login_failed")
        rows, _ = journal.page({"source":"audit"}, 1)
        self.assertEqual([row["attempts"] for row in rows], [1, 200])

    def test_concurrent_writes_and_cleanup(self):
        with self.settings(LOG_BUDGET_BYTES=16384), ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(journal.maintain, ["cleanup", "heartbeat", "claim"] * 80))
            self.assertTrue(any(r["removed"] for r in results))
            self.assertLessEqual(journal.maintain(dry=True)["used"], 16384)
            for path in self.logs.iterdir():
                for line in path.read_bytes().splitlines():
                    self.assertIn(json.loads(line)["action"], journal.ACTIONS)

    def test_claim_and_heartbeat_log_only_claim_and_denials(self):
        lease = call(self.client, "agent/claim/", {"id": self.task.pk}, self.token).json()["lease"]
        path = f"agent/tasks/{self.task.pk}/heartbeat/"
        for _ in range(3):
            self.assertEqual(call(self.client, path, {"lease": lease}, self.token).status_code, 200)
        rows, _ = journal.page({}, 1)
        self.assertEqual([row["action"] for row in rows], ["claim"])
        self.assertEqual(call(self.client, path, {"lease": lease}, self.other_token).status_code, 409)
        self.assertEqual(call(self.client, path, {"lease": "invalid"}, self.token).status_code, 400)
        rows, _ = journal.page({}, 1)
        self.assertEqual([row["action"] for row in rows], ["lease_denied", "lease_denied", "claim"])
