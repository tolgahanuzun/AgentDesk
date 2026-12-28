import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from agentdesk.models import Artifact, Membership, ReviewDecision, Task
from .test_hub import Fixture, call
from .test_remote import Remote


class AccessTests(Fixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.seed()
        cls.person = get_user_model().objects.create_user("example-reviewer")
        cls.grant = Membership.objects.create(project=cls.a, user=cls.person, role="reviewer")
        cls.task.state = Task.State.REVIEW
        cls.task.report = "submitted"
        cls.task.attempt = 1
        cls.task.save()

    def setUp(self):
        self.client.force_login(self.person)
        self.root = Client()
        self.root.force_login(self.admin)
        self.prefix = f"tasks/{self.task.id}/"
        self.members = f"projects/{self.a.pk}/members/"
        self.settings_url = f"projects/{self.a.pk}/settings/"

    def assign(self, role):
        return call(self.root, self.members, {"action":"grant","user":self.person.id,"role":role})

    def test_viewer_and_old_session(self):
        self.assertEqual(self.assign("viewer").status_code,200)
        self.assertEqual(call(self.client,self.prefix).status_code,200)
        for path,data in [(self.prefix+"review/",{"attempt":1,"action":"approve"}),
                          (self.prefix+"edit/",{"title":"bad"}),("agents/",{}),
                          ("machines/",{}),(f"agents/{self.agent.pk}/keys/",{}),
                          (self.prefix+"run/",{"action":"release"}), (self.settings_url,{})]:
            self.assertEqual(call(self.client,path,data).status_code,403)
        self.assertEqual(call(self.root,"members/"+str(self.person.id)+"/",{"active":False}).status_code,200)
        self.assertEqual(call(self.client,self.prefix).status_code,401)

    def test_review_immutable_attempt_and_history(self):
        route = self.prefix+"review/"
        for data,code in [({"action":"approve"},409),({"action":"changes","attempt":1},400),
                          ({"action":"recover","attempt":1},403),({"action":"done","attempt":1},400)]:
            self.assertEqual(call(self.client,route,data).status_code,code)
        self.assertEqual(call(self.client,route,{"action":"changes","attempt":1,"note":"revise"}).status_code,200)
        self.assertEqual(call(self.client,route,{"action":"approve","attempt":1}).status_code,409)
        history = call(self.client,self.prefix).json()["history"]
        self.assertEqual((history[0]["report"],history[0]["user"]),("submitted",self.person.username))
        self.assertEqual(ReviewDecision.objects.count(),1)

    def test_project_administration(self):
        self.assign("admin")
        self.assertEqual(call(self.client,"members/").status_code,403)
        self.assertEqual(call(self.client,self.settings_url,{"name":"Example","repo":"","description":""}).status_code,200)
        self.assertEqual(call(self.client,self.settings_url,{"slug":"new"}).status_code,400)
        self.assertEqual(call(self.client,self.settings_url,{"agent":self.agent.pk,"allowed":False}).status_code,200)
        self.assertFalse(self.agent.projects.filter(pk=self.a.pk).exists())
        self.assertEqual(call(self.client,self.settings_url,{"agent":self.agent.pk,"allowed":True}).status_code,200)
        self.assertEqual(call(self.client,self.members,{"user":self.person.pk,"action":"revoke"}).status_code,403)
        self.assertEqual(self.assign("operator").status_code,409)
        self.assertEqual(call(self.root,f"members/{self.person.pk}/",{"active":False}).status_code,409)
        self.assertEqual(call(self.client,self.members,{"username":self.bob.username,"role":"admin","action":"grant"}).status_code,200)
        self.assertEqual(self.assign("operator").status_code,200)
        self.assertEqual(call(self.client,self.settings_url).status_code,403)

    def test_operator_without_credentials(self):
        self.assign("operator")
        self.assertEqual(call(self.client,"machines/").status_code,403)
        self.assertEqual(call(self.client,"agents/",{}).status_code,403)
        self.assertEqual(call(self.client,self.prefix+"edit/",{"title":"bad"}).status_code,409)
        Task.objects.filter(pk=self.task.id).update(state="queued")
        self.assertEqual(call(self.client,self.prefix+"edit/",{"target":self.agent.pk,"title":"Edited"}).status_code,200)
        self.assertEqual(call(self.client,self.prefix+"edit/",{"state":"done"}).status_code,400)
        self.assertEqual(call(self.root,f"members/{self.person.pk}/",{"credentials":True}).status_code,200)
        self.assertEqual(call(self.client,"machines/").status_code,200)
        self.assign("reviewer")
        self.assertEqual(call(self.client,"machines/").status_code,403)

    def test_unsafe_artifact_and_cross_project(self):
        item = Artifact.objects.create(task=self.task,agent=self.agent,attempt=1,name="<sample>.zip",size=3)
        with tempfile.TemporaryDirectory() as tmp, self.settings(BLOB_DIR=Path(tmp)):
            payload = Path(tmp)/"other"
            payload.write_bytes(b"abc")
            (Path(tmp)/str(item.pk)).symlink_to(payload)
            self.assertEqual(self.client.get(f"/files/{item.pk}/").status_code,404)
        self.assertEqual(self.client.get(f"/review/{self.private_task.id}/").status_code,404)
        self.assertEqual(self.client.get(f"/projects/{self.b.pk}/settings/").status_code,403)
        self.assertEqual(call(self.client,f"review/?project={self.b.pk}").status_code,404)


class WorkerAccessTests(Remote, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.seed()

    def test_downgrade_fences_live_worker(self):
        self.setup_remote()
        run = self.start()
        lease = self.post(run+"/claim").json()["lease"]
        root = Client()
        root.force_login(self.admin)
        response = call(root,f"projects/{self.a.pk}/members/",{"action":"grant","role":"viewer","user":self.alice.pk})
        self.assertEqual(response.status_code,200)
        self.assertEqual(self.post(run+"/heartbeat",lease=lease).status_code,403)
        self.assertEqual(call(self.client,self.route,{"action":"stop","run":run}).status_code,403)
        self.assertEqual(self.client.get("/api/v1/tasks/",HTTP_AUTHORIZATION="").status_code,200)
        self.assertEqual(Client().get("/api/v1/review/",HTTP_AUTHORIZATION="Bearer "+self.key).status_code,401)
        self.assertEqual(call(self.client,"worker/poll/",{}).status_code,401)
