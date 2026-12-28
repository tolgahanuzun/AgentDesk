"""Local-only full workflow through a clean browser, real CLI and MCP stdio."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from playwright.sync_api import sync_playwright
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = os.environ.get("AGENTDESK_ORIGIN", "http://localhost:8100")
EXE = os.environ["AGENTDESK_BROWSER"]
OUT = Path(os.environ["AGENTDESK_QA_DIR"])
OWNER = os.environ["AGENTDESK_QA_USER"]
PASSWORD = os.environ["AGENTDESK_QA_PASSWORD"]
OUT.mkdir(parents=True, exist_ok=True)
ARTS = OUT / "temporary-artifacts"
ARTS.mkdir(exist_ok=True)
checks = []


def qa(name, success):
    if not success:
        raise AssertionError(name)
    checks.append(name)
    print("PASS", name, flush=True)


def cli(env, *args):
    p = subprocess.run([sys.executable, "-m", "agentdesk.cli", *args], text=True,
                       capture_output=True, check=True, env=env, timeout=40)
    return json.loads(p.stdout)


async def mcp_flow(env, task_id):
    params = StdioServerParameters(command=sys.executable, args=["-m", "agentdesk.cli", "mcp"], env=env)
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            tools = await session.list_tools()
            qa("MCP JSON-RPC discovers 8 tools",len(tools.tools)==8)
            async def call(tool, data=None):
                result = await session.call_tool(tool, data or {})
                assert not result.isError, tool
                return result.structuredContent or json.loads(result.content[0].text)
            me = await call("whoami")
            qa("MCP maps to independently authenticated profile",me["model"]=="gpt-6-luna")
            claimed=await call("claim_task", {"task_id":task_id})
            report=await call("block_task", {"task_id":task_id,"lease":claimed["lease"],"report":"No Android device available yet."})
            qa("MCP claims an actual API task and reports a blocker",report["state"]=="blocked")


with sync_playwright() as p:
    b=p.chromium.launch(executable_path=EXE,headless=True,args=["--no-sandbox","--disable-dev-shm-usage","--disable-gpu"])
    pg=b.new_page(viewport={"width":1440,"height":900})
    pg.set_default_timeout(7500)
    messages=[]
    pg.on("pageerror",lambda exc:messages.append(str(exc)))
    pg.goto(ROOT+"/projects/timber-factory/")
    qa("deep link redirects without a session","/login/" in pg.url)
    def switch_language(code):
        pg.locator(f'.language-switch [value="{code}"]').click()
        pg.locator(f'html[lang="{code}"] .language-switch [aria-pressed="true"][value="{code}"]').wait_for()

    qa("English by default", pg.locator("html").get_attribute("lang") == "en")
    switch_language("tr")
    pg.reload()
    qa("language persists", pg.locator("html").get_attribute("lang") == "tr")
    switch_language("en")
    pg.screenshot(path=str(OUT/"login-desktop.png"))
    pg.get_by_label("Username").fill(OWNER)
    pg.get_by_label("Password",exact=True).fill(PASSWORD)
    pg.get_by_role("button",name="Sign in").click()
    try:
        pg.get_by_role("heading",name="Task board").wait_for()
    except Exception:
        print("Panel diagnostic:",pg.url,pg.locator("body").inner_text(),messages,flush=True)
        raise
    switch_language("tr")
    pg.locator('[data-action="new-project"]').wait_for()
    qa("translated board", pg.locator("h1").inner_text() != "Task board")
    switch_language("en")
    pg.get_by_role("button",name="New project",exact=True).last.click()
    pg.get_by_label("Project name").fill("Timber Factory 3D")
    pg.get_by_label("Slug").fill("timber-factory")
    pg.get_by_label("Description").fill("Portrait gameplay, production balance and Playgama releases.")
    pg.get_by_role("button",name="Create project").click()
    pg.get_by_role("heading",name="Timber Factory 3D").wait_for()
    qa("real browser creates project and opens protected deep link","/projects/timber-factory/" in pg.url)
    pg.get_by_role("link",name="Agents").click()
    pg.get_by_role("button",name="New agent").click()
    pg.get_by_role("button",name="Codex · Luna Low",exact=True).click()
    pg.get_by_label("Agent ID").fill("codex-luna-low")
    pg.get_by_label("Machine").fill("MacBook Air")
    pg.get_by_label("Timber Factory 3D").check()
    pg.get_by_role("button",name="Save",exact=True).click()
    pg.get_by_role("heading",name="Codex · Luna Low").wait_for()
    pg.get_by_role("button",name="Keys · 0").click()
    pg.get_by_label("Key label").fill("MacBook")
    pg.get_by_role("button",name="Create key",exact=True).click()
    token=pg.get_by_label("Agent token").input_value()
    qa("browser creates scoped key once",token.startswith("ad_") and len(token)==46)
    pg.get_by_role("button",name="Back to agents").click()
    pg.get_by_role("button",name="Keys · 1").wait_for()
    pg.get_by_role("button",name="New agent").click()
    pg.get_by_role("button",name="Codex · Astra 6.3 Low",exact=True).click()
    pg.get_by_label("Agent ID").fill("codex-astra-low")
    pg.get_by_label("Machine").fill("Linux server")
    pg.get_by_label("Timber Factory 3D").check()
    pg.get_by_role("button",name="Save",exact=True).click()
    pg.get_by_role("heading",name="Codex · Astra 6.3 Low").wait_for()
    pg.screenshot(path=str(OUT/"agents-desktop.png"))
    pg.get_by_role("link",name="Timber Factory 3D").click()
    publish_env=os.environ | {"AGENTDESK_URL":ROOT,"AGENTDESK_TOKEN":token}
    qa("installed CLI authenticates and returns profile settings",cli(publish_env,"whoami")["effort"]=="low")
    def create(title, desc, target="", priority="2"):
        pg.get_by_role("button",name="New task",exact=True).click()
        pg.get_by_label("Title").fill(title)
        pg.get_by_label("Description").fill(desc)
        pg.get_by_label("Acceptance criteria").fill("Run the targeted test and report results and outstanding issues.")
        pg.get_by_label("Priority").select_option(priority)
        if target:
            pg.get_by_label("Target agent").select_option(target)
        pg.get_by_role("button",name="Add to queue").click()
        pg.get_by_role("heading",name=title,exact=True).wait_for()
    first_title="Test the first sale"
    create(first_title,"Check timing and equipment from the first tree to the market.", "codex-luna-low","1")
    first_id = cli(publish_env,"queue","--project","timber-factory")["queued"][0]["id"]
    running = cli(publish_env,"claim","--id",str(first_id))
    lease = running["lease"]
    qa("CLI starts the exact selected task",running["state"]=="running")
    updated=cli(publish_env,"heartbeat",str(first_id),"--lease",lease)
    qa("CLI extends lease",updated["lease_until"]>=running["lease_until"])
    evidence=ARTS/"qa-result-✓.txt"
    evidence.write_text("The first sale test passed.\n",encoding="utf8")
    artifact=cli(publish_env,"upload",str(first_id),"--lease",lease,str(evidence))
    qa("CLI streams an actual UTF-8 named attachment",artifact["name"]==evidence.name)
    result=cli(publish_env,"submit",str(first_id),"--lease",lease,"--report","First sale in 19.4 seconds. Six tests passed.")
    qa("CLI submits real work for review",result["state"]=="review")
    pg.get_by_role("button",name="Refresh").click()
    pg.get_by_role("heading",name=first_title,exact=True).click()
    pg.get_by_text("First sale in 19.4 seconds. Six tests passed.").wait_for()
    with pg.expect_download() as download:
        pg.get_by_role("link",name=evidence.name,exact=False).click()
    qa("authenticated browser downloads actual uploaded bytes",Path(download.value.path()).read_bytes()==evidence.read_bytes())
    pg.get_by_role("button",name="Approve",exact=True).click()
    pg.get_by_text("Task status updated.").wait_for()
    blocker="Android device test"
    create(blocker,"Measure cold start on a physical device.")
    second_id=cli(publish_env,"queue")["queued"][0]["id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run,mcp_flow(publish_env, second_id)).result(timeout=45)
    create("Prepare the Playgama package","Build a local package without publishing it.","codex-astra-low","3")
    create("Market touch target","Test the market entrance on a small screen.")
    active_job = cli(publish_env,"claim")
    qa("remaining agent picks an eligible untargeted task",active_job["title"]=="Market touch target")
    create("Test the new task workflow","Restore the saved game on the second shift.",priority="1")
    review_job = cli(publish_env,"claim")
    cli(publish_env,"submit",str(review_job["id"]),"--lease",review_job["lease"],"--report","Verified the save after restarting.")
    pg.get_by_role("button",name="Refresh").click()
    pg.get_by_text(blocker,exact=True).wait_for()
    pg.screenshot(path=str(OUT/"board-desktop.png"),full_page=True)
    for w,h,tag in [(390,844,"mobile"),(768,1024,"tablet"),(320,568,"narrow")]:
        pg.set_viewport_size({"width":w,"height":h})
        qa("browser no page overflow at "+tag,pg.evaluate("document.documentElement.scrollWidth===innerWidth"))
        if tag=="mobile":
            pg.get_by_role("button",name="Open menu").click()
            pg.get_by_role("link",name="Agents").wait_for()
            pg.get_by_role("button",name="Close menu").click()
            pg.screenshot(path=str(OUT/"board-mobile.png"),full_page=True)
    pg.get_by_role("button",name="List").click()
    pg.get_by_role("columnheader",name="Task",exact=True).wait_for()
    pg.get_by_role("searchbox",name="Search tasks").fill("Playgama")
    qa("list switch and local search work",pg.get_by_role("row").count()==2)
    pg.goto(ROOT+"/logs/")
    qa("English system logs", pg.locator("h1").inner_text()=="System logs")
    switch_language("tr")
    qa("Turkish system logs", pg.locator("h1").inner_text()=="Sistem Logları" and pg.get_by_text("Filtrele",exact=True).is_visible())
    switch_language("en")
    critical = pg.get_by_text("All log writes are paused", exact=False).is_visible()
    if critical:
        qa("critical disk warning and no new logs on disposable server", pg.locator("summary").count()==0)
    else:
        pg.locator("summary", has_text="upload").first.click()
        qa("log details visible", pg.locator("details[open] div").is_visible())
    for width in (320, 390, 1440):
        pg.set_viewport_size({"width": width, "height": 900})
        qa(f"log layout at {width}", pg.evaluate("document.documentElement.scrollWidth===innerWidth"))
    pg.locator('select[name="action"]').select_option("claim")
    pg.get_by_text("Filter", exact=True).click()
    if critical:
        qa("no claims logged on critical disk", pg.locator("summary").count()==0)
    else:
        qa("filtered CLI/MCP claims", pg.locator("summary").all_text_contents()==["claim"]*4)
    if os.environ.get("AGENTDESK_QA_WORKER") == "1":
        from worker_browser import remote_flow
        pg.goto(ROOT+"/")
        remote_flow(pg,create,ROOT,OUT,qa)
    qa("no browser runtime errors",not messages)
    b.close()
(OUT/"browser-results.json").write_text(json.dumps({"checks":checks,"count":len(checks)},ensure_ascii=False,indent=2)+"\n",encoding="utf8")
