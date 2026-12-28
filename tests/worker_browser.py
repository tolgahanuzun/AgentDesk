"""Opt-in, disposable local server only. No paid model calls."""
import json
from pathlib import Path
from unittest.mock import patch

from agentdesk import worker


def remote_flow(pg, create, root, directory, qa):
    pg.get_by_role("button", name="New project", exact=True).last.click()
    pg.get_by_label("Project name").fill("Test Project")
    pg.get_by_label("Slug").fill("test-project")
    pg.get_by_role("button", name="Create project").click()
    pg.get_by_role("heading", name="Test Project").wait_for()
    pg.get_by_role("link",name="Agents",exact=True).click()
    pg.get_by_role("button", name="New agent").click()
    pg.get_by_label("Display name").fill("Test Agent")
    pg.get_by_label("Agent ID").fill("test-agent")
    pg.get_by_label("Default model").fill("test-model")
    pg.get_by_label("Effort").select_option("low")
    pg.get_by_label("Test Project").check()
    pg.get_by_role("button", name="Save", exact=True).click()
    pg.get_by_role("heading", name="Test Agent").wait_for()
    pg.get_by_role("button",name="Add machine").click()
    pg.get_by_label("Machine name").fill("QA workstation")
    pg.get_by_role("button",name="Create machine").click()
    key = pg.get_by_label("Machine token").input_value()
    pg.get_by_role("button",name="Back to agents").click()
    pg.get_by_role("button",name="Profiles",exact=True).click()
    pg.locator('[data-action$=":test-agent"]').filter(has_text="Attach").click()
    pg.get_by_text("test-agent · Unavailable",exact=True).wait_for()
    work = directory / "workspace"
    work.mkdir()
    exe = directory / "fake-codex"
    exe.write_text('''#!/usr/bin/env python3
import json, sys
if "--help" in sys.argv:
    print("--ephemeral --json --sandbox")
    raise SystemExit()
assert sys.argv[1:] == ["exec","--ephemeral","--json","--sandbox","workspace-write","-m","test-model","-c",'model_reasoning_effort="low"',"-"]
prompt = sys.stdin.read()
assert "Remote QA" in prompt and "acceptance" in prompt
open("proof.txt","w").write("AgentDesk QA")
result = dict(state="finished",report="Verified output",artifacts=["proof.txt"])
print(json.dumps(dict(type="item.completed",item=dict(type="agent_message",text=json.dumps(result)))))
print(json.dumps(dict(type="turn.completed")))
''')
    exe.chmod(0o700)
    account = "test-agent"
    config = dict(profiles={account:dict(executable=str(exe),tool="codex",model="test-model",effort="low")},
                  workspaces={"test-project":dict(path=str(work),profiles=[account],artifacts=["proof.txt"])})
    agent = worker.Supervisor(config,worker.Transport(root,key))
    qa("empty worker poll", not agent.poll())
    pg.get_by_role("link",name="Test Project").click()
    create("Remote QA","Produce proof",account)
    qa("creation does not dispatch", not agent.poll())
    pg.get_by_role("button",name="Start",exact=True).click()
    pg.get_by_role("button",name="Stop",exact=True).wait_for()
    offer, = agent.poll()
    qa("explicit Start dispatches the bound profile",offer["account"]==account)
    with patch.object(worker,"HOME",directory):
        agent.run_one(offer)
    pg.reload()
    pg.get_by_text("Finished",exact=True).wait_for()
    pg.get_by_role("heading",name="Remote QA").click()
    pg.get_by_text("Verified output",exact=True).wait_for()
    with pg.expect_download() as download:
        pg.get_by_role("link",name="proof.txt",exact=False).click()
    qa("fake Codex CLI to review with verified artifact bytes",Path(download.value.path()).read_bytes()==b"AgentDesk QA")
    pg.get_by_role("button",name="Approve",exact=True).wait_for()
