import json
import secrets
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.contrib.auth import get_user_model
from django.db import close_old_connections
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone

from agentdesk.models import CredentialAccess, Agent, AgentToken, Artifact, Membership, Project, Task
from agentdesk.security import digest

User = get_user_model()
ROOT = "/api/v1/"
PASSWORD = "yellow-fog-wins-93"


def call(client, route, data=None, token=None):
    headers = {"Authorization": "Bearer "+token} if token else {}
    if data is None:
        return client.get(ROOT+route, headers=headers)
    return client.post(ROOT+route, json.dumps(data), "application/json", headers=headers)


def key(agent, **kwargs):
    raw = "ad_"+secrets.token_urlsafe(32)
    t = AgentToken.objects.create(agent=agent, digest=digest(raw), label="Test",
                                  expires=kwargs.pop("expires", timezone.now()+timedelta(days=2)), **kwargs)
    return raw, t


class Fixture:
    @classmethod
    def seed(cls):
        cls.admin = User.objects.create_superuser(username="owner", password=PASSWORD)
        cls.alice = User.objects.create_user(username="alice", password=PASSWORD)
        cls.bob = User.objects.create_user(username="bob", password=PASSWORD)
        for user in (cls.alice, cls.bob):
            CredentialAccess.objects.create(user=user)
        cls.a = Project.objects.create(slug="timber", name="Timber Factory")
        cls.b = Project.objects.create(slug="hidden", name="Private")
        Membership.objects.create(role="operator", project=cls.a, user=cls.alice)
        Membership.objects.create(role="operator", project=cls.b, user=cls.bob)
        cls.agent = Agent.objects.create(account="codex-luna-low", owner=cls.alice, name="Codex Luna Low",
                                         tool="codex", model="gpt-6-luna", effort="low")
        cls.agent.projects.add(cls.a)
        cls.alternate = Agent.objects.create(account="codex-astra", owner=cls.alice, name="Codex Astra",
                                            tool="codex", model="gpt-6.3-astra", effort="low")
        cls.alternate.projects.add(cls.a)
        cls.token, cls.tokenrec = key(cls.agent)
        cls.other_token, cls.other_record = key(cls.alternate)
        cls.task = Task.objects.create(project=cls.a, title="Build artifact", author=cls.alice)
        cls.private_task = Task.objects.create(project=cls.b, title="Hidden data", author=cls.bob)


class HubTests(Fixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.seed()

    def setUp(self):
        self.session = Client()
        self.session.force_login(self.alice)
        self.admin_client = Client()
        self.admin_client.force_login(self.admin)
        self.machine = Client(enforce_csrf_checks=True)

    def agent_call(self, path, data=None, token=None):
        return call(self.machine, "agent/"+path, data, token or self.token)

    def claim(self):
        return self.agent_call("claim/",{"id":self.task.id}).json()["lease"]

    def test_queue_project_filter_applies_to_running_and_queued(self):
        Membership.objects.create(role="operator", project=self.b, user=self.alice)
        self.agent.projects.add(self.b)
        self.claim()
        result = self.agent_call("queue/?project=hidden").json()
        self.assertEqual(result["running"], [])
        self.assertEqual([task["id"] for task in result["queued"]], [self.private_task.id])
        self.assertEqual(self.agent_call("queue/").json()["running"][0]["id"], self.task.id)

    def test_board_counts_include_empty_states_and_respect_scope(self):
        counts = call(self.session, "tasks/").json()["counts"]
        self.assertEqual(counts, {state: int(state == Task.State.QUEUED) for state in Task.State.values})

    def test_member_projects_are_loaded_in_bulk(self):
        with self.assertNumQueries(4):  # session, user, active accounts, memberships
            members = call(self.admin_client, "members/").json()["members"]
        self.assertEqual(next(m["projects"] for m in members if m["name"] == "alice"), ["timber"])

    def test_anonymous_project_pages_and_artifacts_are_locked(self):
        c=Client()
        for url in ["/","/projects/timber/","/projects/hidden/","/agents/","/members/","/files/"+str(uuid.uuid4())+"/"]:
            self.assertRedirects(c.get(url), "/login/?next="+url)
        self.assertEqual(c.get("/api/v1/tasks/").status_code,401)
        self.assertEqual(c.get("/assets/ui.js").status_code,401)
        self.assertEqual(c.get("/assets/ui.css").status_code,200)
        self.assertEqual(c.get("/login/").headers["Cache-Control"],"no-store")

    def test_real_login_and_logout_require_csrf(self):
        c=Client(enforce_csrf_checks=True)
        data={"username":"alice","password":PASSWORD}
        self.assertEqual(c.post("/login/",data).status_code,403)
        self.assertEqual(c.get("/login/").status_code,200)
        data["csrfmiddlewaretoken"]=c.cookies["agentdesk_csrf"].value
        self.assertEqual(c.post("/login/",data).status_code,302)
        self.assertEqual(c.get("/").status_code,200)
        self.assertEqual(c.post("/logout/").status_code,403)
        self.assertEqual(c.post("/logout/",{"csrfmiddlewaretoken":c.cookies["agentdesk_csrf"].value}).status_code,302)
        self.assertEqual(c.get("/api/v1/state/").status_code,401)

    def test_scope_guards_for_each_object(self):
        self.assertEqual(self.session.get("/projects/hidden/").status_code,404)
        self.assertEqual(call(self.session,"tasks/"+str(self.private_task.id)+"/").status_code,404)
        self.assertEqual(call(self.session,"tasks/?project=hidden").status_code,404)
        self.assertEqual(call(self.session,"projects/",{"slug":"extra","name":"Extra"}).status_code,403)
        self.assertEqual(call(self.session,"members/").status_code,403)
        self.assertEqual(self.agent_call("tasks/"+str(self.private_task.id)+"/").status_code,404)
        self.assertEqual(self.agent_call("claim/",{"id":self.private_task.id}).status_code,409)

    def test_session_and_token_are_not_interchangeable(self):
        self.assertEqual(call(self.session,"agent/me/").status_code,401)
        self.assertEqual(call(self.machine,"state/",token=self.token).status_code,401)
        self.assertEqual(call(self.machine,"members/",token=self.token).status_code,401)

    def test_human_write_csrf(self):
        c=Client(enforce_csrf_checks=True)
        c.force_login(self.admin)
        self.assertEqual(call(c, "projects/",{"slug":"new","name":"New"}).status_code,403)

    def test_grant_must_intersect_owner_membership(self):
        # Even if a stray grant is introduced outside the API, it conveys no extra access.
        self.agent.projects.add(self.b)
        self.assertEqual([p["slug"] for p in self.agent_call("me/").json()["projects"]],["timber"])
        res=call(self.session,"agents/",{"account":"no","name":"No","tool":"omp","projects":[self.b.pk]})
        self.assertEqual(res.status_code,403)
        url="projects/timber/members/"
        self.assertEqual(call(self.admin_client,url,{"user":self.alice.pk,"action":"revoke"}).status_code,200)
        self.assertEqual(self.agent_call("me/").json()["projects"],[])
        self.assertEqual(call(self.admin_client,url,{"user":self.alice.pk,"action":"grant"}).status_code,200)
        self.assertEqual(self.agent_call("me/").json()["projects"],[])

    def test_profile_and_hashed_credential(self):
        result=call(self.session,"agents/",{"account":"neon","name":"Neon","tool":"antigravity","model":"neon","effort":"medium","projects":["timber"]})
        self.assertEqual(result.status_code,200)
        result=call(self.session,"agents/neon/keys/",{"label":"Laptop","days":8})
        self.assertEqual(result.status_code,201)
        raw=result.json()["token"]
        row=AgentToken.objects.get(pk=result.json()["key"]["id"])
        self.assertNotEqual(row.digest,raw)
        self.assertEqual(self.agent_call("me/",token=raw).json()["model"],"neon")
        self.assertNotIn(raw,call(self.session,"state/").content.decode())
        route="agents/neon/keys/"+str(row.pk)+"/revoke/"
        self.assertEqual(call(self.session,route,{}).status_code,200)
        self.assertEqual(self.agent_call("me/",token=raw).status_code,401)

    def test_profiles_cannot_be_managed_by_other_user(self):
        c=Client()
        c.force_login(self.bob)
        self.assertEqual(call(c,"agents/"+self.agent.pk+"/keys/",{"label":"Untrusted"}).status_code,404)
        self.assertEqual(call(c,"state/").json()["agents"],[])

    def test_disabled_or_expired_token(self):
        raw,_=key(self.agent,expires=timezone.now()-timedelta(seconds=1))
        self.assertEqual(self.agent_call("me/",token=raw).status_code,401)
        Agent.objects.filter(pk=self.agent.pk).update(enabled=False)
        self.assertEqual(self.agent_call("me/").status_code,401)

    def test_dependency_and_target_are_enforced(self):
        self.task.target=self.agent
        self.task.save()
        blocked=Task.objects.create(project=self.a,title="Depends on earlier",author=self.alice)
        blocked.prerequisites.add(self.task)
        self.assertEqual(self.agent_call("queue/",token=self.other_token).json()["queued"],[])
        self.assertEqual(self.agent_call("claim/",{"id":blocked.id}).status_code,409)
        self.assertEqual(self.agent_call("claim/",{"id":self.task.id},self.other_token).status_code,409)
        self.assertEqual(self.agent_call("claim/",{"id":self.task.id}).status_code,200)

    def test_workflow_lease_wrong_agent_and_human_review(self):
        lease=self.claim()
        prefix="tasks/"+str(self.task.id)+"/"
        self.assertEqual(self.agent_call("claim/",{"id":self.task.id}).status_code,409)
        self.assertEqual(self.agent_call(prefix+"heartbeat/",{"lease":lease},self.other_token).status_code,409)
        self.assertEqual(self.agent_call(prefix+"heartbeat/",{"lease":lease}).status_code,200)
        result=self.agent_call(prefix+"submit/",{"lease":lease,"report":"Tests 17/17","evidence":"https://example.org/pr/20","local_path":"D:/deliveries/demo.zip"})
        self.assertEqual(result.json()["state"],"review")
        self.assertEqual(self.agent_call(prefix+"heartbeat/",{"lease":lease}).status_code,409)
        reviewed=call(self.session,prefix+"review/",{"action":"changes","attempt":1,"note":"Regression missing"})
        self.assertEqual(reviewed.json()["state"],"queued")
        second=self.claim()
        self.assertNotEqual(lease,second)
        self.assertEqual(self.agent_call(prefix+"submit/",{"lease":lease,"report":"Stale worker"}).status_code,409)
        self.assertEqual(self.agent_call(prefix+"submit/",{"lease":second,"report":"Tests 18/18"}).status_code,200)
        self.assertEqual(call(self.session,prefix+"review/",{"action":"approve","attempt":2}).json()["state"],"done")

    def test_expiration_and_explicit_recovery(self):
        lease=self.claim()
        prefix="tasks/"+str(self.task.id)+"/"
        self.assertEqual(call(self.session,prefix+"review/",{"action":"recover","attempt":1}).status_code,409)
        Task.objects.filter(pk=self.task.pk).update(lease_until=timezone.now()-timedelta(seconds=1))
        self.assertEqual(self.agent_call(prefix+"heartbeat/",{"lease":lease}).status_code,409)
        self.assertEqual(call(self.session,prefix+"review/",{"action":"recover","attempt":1}).json()["state"],"queued")
        self.assertNotEqual(lease,self.claim())

    def test_artifact_upload_download_is_bounded_and_scoped(self):
        lease=self.claim()
        url=ROOT+"agent/tasks/"+str(self.task.id)+"/artifacts/"
        headers={"Authorization":"Bearer "+self.token,"X-AgentDesk-Lease":lease,"X-Artifact-Name":"notlar.txt"}
        result=self.machine.post(url,b"build OK",content_type="application/octet-stream",headers=headers)
        self.assertEqual(result.status_code,201)
        url="/files/"+result.json()["id"]+"/"
        c=Client()
        c.force_login(self.bob)
        self.assertEqual(c.get(url).status_code,404)
        file=self.session.get(url)
        self.assertEqual(file.status_code,200)
        self.assertIn("attachment",file.headers["Content-Disposition"])
        self.assertEqual(b"".join(file.streaming_content),b"build OK")

    def test_input_limits_and_safe_links(self):
        data={"project":"timber","title":"X","priority":False}
        self.assertEqual(call(self.session,"tasks/",data).status_code,400)
        self.assertEqual(call(self.admin_client,"projects/",{"name":"Bad","slug":"bad","repo":"mailto:dummy@example.org"}).status_code,400)
        self.assertEqual(call(self.session,"agents/",{"account":"bad","name":"Bad","tool":[]}).status_code,400)


class ClaimRace(Fixture, TransactionTestCase):
    def setUp(self):
        self.seed()

    def test_simultaneous_claim_has_exactly_one_winner(self):
        sync=Barrier(2)
        task_id=self.task.id
        def compete(token):
            close_old_connections()
            try:
                sync.wait(timeout=5)
                return call(Client(), "agent/claim/", {"id":task_id}, token=token).status_code
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(compete,[self.token,self.other_token]))
        self.assertEqual(sorted(results),[200,409])
        self.task.refresh_from_db()
        self.assertEqual(self.task.attempt,1)
