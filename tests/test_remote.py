import json
import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.db import close_old_connections
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone

from agentdesk import worker, adapters
from agentdesk.models import Machine, Membership, Run, Task
from .test_hub import Fixture, call


class Remote(Fixture):
    def setup_remote(self):
        self.client.force_login(self.alice)
        self.task.target = self.agent
        self.task.save()
        self.route = f"tasks/{self.task.pk}/run/"
        result = call(self.client, "machines/", {"action":"create","name":"Desktop"}).json()
        self.key = result["token"]
        self.machine = Machine.objects.get(pk=result["id"])
        self.assertNotIn(self.key, self.machine.token_hash)
        call(self.client,"machines/",{"action":"bind","id":result["id"],"account":self.agent.pk})
        self.info = {"profiles":[dict(account=self.agent.pk, project=self.a.pk, workspace="a"*64)]}
        self.post("poll", self.info)

    def post(self, path, data=None, lease="", token=None):
        return Client().post("/api/v1/worker/"+path+"/", json.dumps(data or {}), "application/json",
                             HTTP_AUTHORIZATION="Bearer "+(token or self.key), HTTP_X_AGENTDESK_LEASE=lease)

    def start(self):
        return call(self.client,self.route,{"action":"start"}).json()["id"]


class RunTests(Remote, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.seed()

    def setUp(self):
        self.setup_remote()

    def test_progress(self):
        key = self.start()
        lease = self.post(key+"/claim").json()["lease"]
        path = key+"/heartbeat"
        self.assertEqual(self.post(path, {"activity":"private prompt", "age":0}, lease).status_code, 400)
        line = b'{"type":"item.started","item":{"type":"file_change","text":"secret"}}'
        self.assertEqual(adapters.stage("omp", line), "output")
        update = {"activity":adapters.stage("codex", line), "age":15}
        self.assertEqual(self.post(path, update, lease).status_code, 200)
        run = Run.objects.get()
        self.assertEqual(run.activity, "file_change")
        self.assertIsNotNone(run.activity_at)
        self.assertEqual(self.post(path, {}, lease).status_code, 200)
        self.assertEqual(Run.objects.get().activity_at, run.activity_at)

    def test_offline_snapshot_scope_cancel_and_manual_exclusion(self):
        Machine.objects.update(seen=timezone.now()-timedelta(hours=2))
        self.assertFalse(call(self.client,"machines/").json()["machines"][0]["online"])
        other = Client()
        other.force_login(self.bob)
        self.assertEqual(call(other,self.route,{"action":"start"}).status_code,403)
        run = self.start()
        self.assertEqual(run, self.start())
        self.assertEqual(call(Client(),"agent/claim/",{"id":self.task.pk},self.token).status_code,409)
        key = call(other,"machines/",{"action":"create","name":"Other"}).json()["token"]
        self.assertEqual(self.post("poll",self.info,token=key).json()["offers"],[])
        self.assertEqual(self.post(run+"/claim",token=key).status_code,409)
        self.assertEqual(self.post("poll",token=self.token).status_code,401)
        self.agent.model = "changed"
        self.agent.save(update_fields=["model"])
        self.assertNotEqual(self.post("poll",self.info).json()["offers"][0]["model"],self.agent.model)
        job = self.post(run+"/claim").json()
        self.assertEqual(self.post(run+"/claim").status_code,409)
        self.assertEqual(self.post(run+"/heartbeat",lease=job["lease"]).status_code,200)
        call(self.client,self.route,{"action":"stop","run":run})
        self.assertEqual(self.post(run+"/heartbeat",lease=job["lease"]).status_code,409)
        self.post(run+"/finish",{"state":"finished","report":"late"},job["lease"])
        self.assertEqual(Run.objects.get().state,"cancelled")

    def test_revoke_disable_and_access_loss(self):
        run = self.start()
        lease = self.post(run+"/claim").json()["lease"]
        def status():
            return self.post(run+"/heartbeat",lease=lease).status_code
        Machine.objects.update(enabled=False)
        self.assertEqual(status(),401)
        Machine.objects.update(enabled=True)
        Membership.objects.filter(project=self.a,user=self.alice).delete()
        self.assertEqual(status(),403)
        self.assertEqual(call(self.client,"machines/",{"id":self.machine.pk,"action":"revoke"}).status_code,403)
        Membership.objects.create(project=self.a,user=self.alice,role="operator")
        self.assertEqual(call(self.client,"machines/",{"id":self.machine.pk,"action":"revoke"}).status_code,200)
        self.assertEqual(status(),401)

    def test_expiry_requires_explicit_release(self):
        run = self.start()
        job = self.post(run+"/claim").json()
        Task.objects.filter(pk=self.task.pk).update(lease_until=timezone.now()-timedelta(minutes=1))
        self.assertEqual(self.post(run+"/heartbeat",lease=job["lease"]).status_code,409)
        self.assertFalse(self.post("poll",self.info).json()["offers"])
        self.assertEqual(call(self.client, self.route.replace("run/","review/"),{"action":"recover"}).status_code,409)
        self.assertEqual(call(self.client,self.route,{"action":"release","run":run}).status_code,200)
        self.assertEqual(Run.objects.get().state,"failed")

    def test_limits_and_workspace(self):
        self.assertEqual(self.post("poll",dict(self.info,concurrency=4)).status_code,409)
        self.post("poll",dict(self.info,concurrency=3))
        first = self.start()
        second = Task.objects.create(project=self.a, author=self.alice, target=self.agent, title="second")
        run = call(self.client,f"tasks/{second.pk}/run/",{"action":"start"}).json()["id"]
        self.assertEqual(self.post(first+"/claim").status_code,200)
        self.assertEqual(self.post(run+"/claim").status_code,409)

    def test_worker_policy(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            cfg = dict(profiles={},workspaces={})
            self.assertEqual(worker.Supervisor(cfg,None).interval,60)
            self.assertGreater(worker.delay(60,1),60)
            with self.assertRaises(ValueError):
                worker.Supervisor(dict(cfg,concurrency=4),None)
            with self.assertRaises(adapters.Blocked):
                adapters.command(dict(tool="codex",model="-bad",effort="low",executable=os.sys.executable))
            for provider in ("provider-a", "provider-b"):
                model = provider+"/example-model"
                self.assertIn(model,adapters.command(dict(tool="omp",model=model,effort="low",executable=os.sys.executable)))
            with self.assertRaises(adapters.Blocked):
                adapters.parse_result("omp","{}",[])
            with patch.object(worker,"HOME",path):
                root = path/"project"
                root.mkdir()
                (path/("busy-"+worker.fingerprint(root))).mkdir()
                supervisor = worker.Supervisor(cfg,None)
                supervisor.roots[self.a.pk]=root
                supervisor.run_one(dict(id=self.start(),project=self.a.pk))
                self.assertEqual(Run.objects.get().state,"requested")


    def test_only_meaningful_run_events(self):
        with patch("agentdesk.remote.record") as record, self.captureOnCommitCallbacks(execute=True):
            key = self.start()
            lease = self.post(key+"/claim").json()["lease"]
            for _ in range(5):
                self.post("poll", self.info)
                self.post(key+"/heartbeat",lease=lease)
            data = {"state":"blocked","report":"sensitive prompt or private reasoning"}
            self.assertEqual(self.post(key+"/finish",data,lease).status_code,200)
            self.assertEqual(self.post(key+"/finish",data,lease).status_code,200)
        self.assertEqual([c.args[0] for c in record.call_args_list],["run_started","run_blocked"])
        self.assertNotIn("sensitive",str(record.call_args_list))

    def test_cancel_before_pickup_and_manual_claim(self):
        key = self.start()
        self.assertEqual(call(self.client,self.route,{"action":"stop","run":key}).status_code,200)
        self.assertEqual(self.post(key+"/claim").status_code,409)
        self.assertEqual(call(Client(),"agent/claim/",{"id":self.task.pk},self.token).status_code,200)
        self.assertEqual(call(self.client,self.route,{"action":"start"}).status_code,409)

    def test_model_mismatch_never_spawns(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg = {"profiles":{"a":{"executable":os.sys.executable,"model":"approved","tool":"codex","effort":"low"}},
                   "workspaces":{"p":{"path":directory,"profiles":["a"]}}}
            api = Mock()
            snapshot = dict(account="a", project="p",workspace=worker.fingerprint(root),
                            model="other",tool="codex",effort="low")
            api.call.return_value = dict(snapshot=snapshot,lease="test")
            with patch.object(adapters,"probe",return_value=True), patch.object(adapters,"execute") as launch:
                worker.Supervisor(cfg,api).process("run/",snapshot,root)
                launch.assert_not_called()
                self.assertEqual(api.call.call_args.args[1]["state"],"blocked")

    def test_unconfirmed_stop_keeps_local_lock(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(worker, "HOME", Path(directory)):
            root = Path(directory) / "root"
            root.mkdir()
            agent = worker.Supervisor({"profiles":{}, "workspaces":{}}, None)
            agent.roots[self.a.pk] = root
            offer = dict(id=self.start(), project=self.a.pk)
            with patch.object(agent, "process", side_effect=RuntimeError) as process:
                with self.assertRaises(RuntimeError):
                    agent.run_one(offer)
                agent.run_one(offer)
                process.assert_called_once()

    def test_fake_process_lease_loss_and_crash(self):
        from agentdesk.client import ClientError
        from unittest.mock import Mock
        import sys
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = (root, {"tool":"omp"}, b"prompt", [], {})
            with self.assertRaises(OSError):
                adapters.supervise([sys.executable,"-c","raise SystemExit(3)"],*args,Mock(),threading.Event())
            with self.assertRaises(adapters.Blocked):
                adapters.supervise([sys.executable,"-c","print('{}')"],*args,Mock(),threading.Event())
            beat = Mock(side_effect=ClientError("lease lost"))
            with patch.object(adapters,"HEARTBEAT_SECONDS",0), self.assertRaises(ClientError):
                adapters.supervise([sys.executable,"-c","import time; time.sleep(10)"],*args,beat,threading.Event())
            beat.assert_called_once()
            with self.assertRaises(adapters.Blocked):
                adapters.outputs(root,["../private"])


class RunRace(Remote, TransactionTestCase):
    def test_single_claim(self):
        self.seed()
        self.setup_remote()
        key = self.start()
        barrier = threading.Barrier(2)
        def claim(_):
            close_old_connections()
            try:
                barrier.wait()
                return self.post(key+"/claim").status_code
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(claim,range(2))),[200,409])

    def test_manual_claim_races_start(self):
        self.seed()
        self.setup_remote()
        barrier = threading.Barrier(2)

        def compete(manual):
            close_old_connections()
            try:
                barrier.wait()
                if manual:
                    return call(Client(),"agent/claim/",{"id":self.task.pk},self.token).status_code
                return call(self.client,self.route,{"action":"start"}).status_code
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(compete,[True,False])),[200,409])
        self.task.refresh_from_db()
        self.assertNotEqual(bool(self.task.remote),bool(self.task.lease))
