"""Real Chrome review acceptance test. Run against a disposable local Django server.

Uses the smoke_browser environment plus AGENTDESK_DATA_DIR pointing at the
same disposable SQLite directory as the server. No browser trace is recorded.
"""
import hashlib
import io
import json
import os
import secrets
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from playwright.sync_api import sync_playwright


def check(label, condition):
    if not condition:
        raise CheckFailed(label)
    checks.append(label)
    print("PASS", label, flush=True)


class CheckFailed(Exception):
    pass


def archive(content):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("result.txt", content)
    return buffer.getvalue()


def main():
    origin = os.environ.get("AGENTDESK_ORIGIN", "http://localhost:8100").rstrip("/")
    url = urlsplit(origin)
    if (os.environ.get("AGENTDESK_DEV") != "1" or not os.environ.get("AGENTDESK_DATA_DIR")
            or os.environ.get("AGENTDESK_PGHOST") or url.scheme != "http"
            or url.hostname not in ("localhost", "127.0.0.1", "::1")):
        raise RuntimeError("Disposable local SQLite configuration required")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "agentdesk.settings")
    import django
    django.setup()
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from agentdesk.models import Agent, AgentToken, Artifact, Membership, Project, Task
    from agentdesk.security import digest
    from django.utils import timezone
    from datetime import timedelta

    owner = get_user_model().objects.get(username=os.environ["AGENTDESK_QA_USER"], is_superuser=True)
    suffix = secrets.token_hex(3)
    project = Project.objects.create(slug="demo-a-" + suffix, name="Demo Project", description="Review workspace")
    private = Project.objects.create(slug="demo-b-" + suffix, name="Private Demo")
    agent = Agent.objects.create(account="demo-" + suffix, owner=owner, name="Demo agent",
                                 tool="other", model="Demo model", effort="low")
    agent.projects.add(project, private)

    def task(proj, title):
        return Task.objects.create(project=proj, title=title, description="Verify the sample output.",
                                   acceptance="The sample result passes validation.", branch="demo-review",
                                   author=owner, agent=agent, state="review", attempt=1, attempt_model=agent.model, attempt_effort=agent.effort,
                                   report="Sample validation completed.")

    first = task(project, "Sample review")
    second = task(project, "Second review")
    hidden = task(private, "Private review")

    def attach(t, name, content):
        item = Artifact.objects.create(task=t, agent=agent, attempt=t.attempt, name=name, size=len(content))
        (settings.BLOB_DIR / str(item.pk)).write_bytes(content)
        return item

    zip1 = archive("First sample result")
    artifact = attach(first, "sample-result.zip", zip1)
    hidden_artifact = attach(hidden, "private-result.zip", archive("Private sample"))
    reviewer_name = "reviewer-" + suffix
    reviewer_password = secrets.token_urlsafe(24)
    out = Path(os.environ["AGENTDESK_QA_DIR"])
    out.mkdir(parents=True, exist_ok=True)

    with ThreadPoolExecutor(1) as db_pool, sync_playwright() as playwright:
        def db(func, *args, **kwargs):
            return db_pool.submit(func, *args, **kwargs).result()

        browser = playwright.chromium.launch(executable_path=os.environ["AGENTDESK_BROWSER"], headless=True,
                                              args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"])
        admin_context = browser.new_context()
        admin = admin_context.new_page()
        admin.set_default_timeout(10000)

        def login(page, username, password):
            page.goto(origin + "/login/")
            page.get_by_label("Username").fill(username)
            page.get_by_label("Password", exact=True).fill(password)
            page.get_by_role("button", name="Sign in").click()
            page.wait_for_url(origin + "/")

        login(admin, owner.username, os.environ["AGENTDESK_QA_PASSWORD"])
        admin.goto(origin + f"/projects/{project.pk}/settings/")
        admin.locator("#settings-overview-form [name=description]").fill("Example settings")
        admin.locator("#settings-overview-form button").click()
        admin.get_by_text("Project settings saved.").wait_for()
        admin.locator('[data-tab="members"]').click()
        admin.locator("#settings-member-form").wait_for()
        admin.locator('[data-tab="agents"]').click()
        admin.get_by_text("Demo agent", exact=True).wait_for()
        check("Project settings overview, members and agents", not admin.locator('[name=slug]').count())
        admin.goto(origin + "/members/")
        admin.get_by_role("button", name="New user").click()
        admin.locator("#member-form [name=username]").fill(reviewer_name)
        admin.locator("#member-form [name=password]").fill(reviewer_password)
        admin.get_by_role("button", name="Create account").click()
        card = admin.locator("article").filter(has_text=reviewer_name)
        card.get_by_role("button", name="Project permissions").click()
        admin.locator("#access-form [name=project]").select_option(project.pk)
        admin.locator("#access-form [name=role]").select_option("reviewer")
        admin.get_by_role("button", name="Apply").click()
        admin.get_by_text("Project permissions updated.").wait_for()
        check("Superuser created and granted reviewer", db(lambda: Membership.objects.filter(
            project=project, user__username=reviewer_name, role="reviewer").exists()))

        context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
        page = context.new_page()
        page.set_default_timeout(10000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(True))
        login(page, reviewer_name, reviewer_password)

        def http(path, method="GET", data=None, headers=None, session=None):
            cookies = {c["name"]: c["value"] for c in (review_cookies if session=="concurrent" else (session or context).cookies())}
            hdr = {"Cookie": "; ".join(k + "=" + v for k, v in cookies.items()),
                   "Origin": origin, "X-CSRFToken": cookies.get("agentdesk_csrf", ""),
                   "Content-Type": "application/json"}
            hdr.update(headers or {})
            req = Request(origin + path, data=None if data is None else json.dumps(data).encode(),
                          headers=hdr, method=method)
            try:
                with urlopen(req, timeout=15) as response:
                    return response.status, response.read()
            except HTTPError as exc:
                return exc.code, exc.read()

        def status(path, method="GET", data=None, expected=(403, 404)):
            code, _ = http(path, method, data)
            check("Denied " + path.split("/")[3 if path.startswith("/api/") else 1] if path.startswith("/api/v1/") else "Denied protected page",
                  code in expected)

        page.goto(origin + "/review/")
        page.get_by_text("Sample review", exact=False).first.wait_for()
        check("Review queue excludes private task", not page.get_by_text("Private review").is_visible())
        page.goto(origin + f"/review/{first.pk}/")
        page.get_by_text("Sample validation completed.", exact=False).first.wait_for()
        check("Direct review shows acceptance", page.get_by_text("The sample result passes validation.", exact=False).first.is_visible())
        for width, height in ((390, 844), (768, 1024), (1440, 900)):
            page.set_viewport_size({"width": width, "height": height})
            check(f"Review layout {width}", page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            page.screenshot(path=str(out / f"review-{width}.png"), full_page=True)
        page.locator('.language-switch [value="tr"]').click()
        page.locator('html[lang="tr"]').wait_for()
        page.reload()
        page.locator("#review-form").wait_for()
        check("Turkish persists", page.locator("html").get_attribute("lang") == "tr" and page.locator("#review-form [name=approve]").inner_text() != "Approve")
        page.locator('.language-switch [value="en"]').click()
        page.locator('html[lang="en"]').wait_for()
        with page.expect_download() as download:
            page.locator(".artifact-row").filter(has_text="sample-result.zip").get_by_role("link", name="Download").click()
        received = Path(download.value.path()).read_bytes()
        check("ZIP bytes and SHA-256 match", received == zip1 and
              hashlib.sha256(received).digest() == hashlib.sha256(zip1).digest())
        status(f"/projects/{private.pk}/")
        status(f"/api/v1/tasks/?project={private.pk}")
        status(f"/api/v1/tasks/{hidden.pk}/")
        status(f"/files/{hidden_artifact.pk}/")
        status("/api/v1/tasks/", "POST", {"project": project.pk, "title": "Forbidden"})
        status(f"/api/v1/tasks/{first.pk}/run/", "POST", {"action": "start"})
        status("/api/v1/agents/", "POST", {"account": "forbidden"})
        status("/api/v1/machines/")
        status("/logs/")
        status("/api/v1/members/")
        status(f"/api/v1/projects/{project.pk}/members/", "POST",
               {"user": owner.pk, "action": "grant", "role": "admin"})
        status("/api/v1/agent/me/", expected=(401,))
        code, _ = http(f"/api/v1/tasks/{first.pk}/review/", "POST",
                       {"action": "approve", "attempt": 1}, {"X-CSRFToken": ""})
        check("Review requires CSRF", code == 403)
        code, _ = http(f"/api/v1/tasks/{first.pk}/review/", "POST",
                       {"action": "approve", "attempt": 0})
        check("Stale attempt rejected", code == 409)
        page.locator("#review-form [name=changes]").click()
        check("Changes require a reason", page.locator("#review-form").is_visible())
        page.locator("#review-form [name=note]").fill("Please validate the second sample.")
        page.locator("#review-form [name=changes]").click()
        page.get_by_text("Task status updated.").wait_for()
        db(first.refresh_from_db)
        check("Changes return task to queue", first.state == "queued")

        # Simulate a newly submitted attempt without invoking a model or worker.
        first.state = "review"
        first.attempt = 2
        first.report = "Second sample validation completed."
        first.agent = agent
        db(first.save)
        db(attach, first, "second-result.zip", archive("Second sample result"))
        page.goto(origin + f"/review/{first.pk}/")
        page.get_by_text("Second sample validation completed.", exact=False).first.wait_for()
        page.locator("details.artifact-group summary").click()
        check("New and previous attachments visible", page.get_by_text("second-result.zip", exact=True).is_visible()
              and page.get_by_text("sample-result.zip", exact=True).is_visible())
        code, _ = http(f"/api/v1/tasks/{first.pk}/review/", "POST", {"action": "approve", "attempt": 1})
        check("Previous tab cannot approve new delivery", code == 409)
        page.locator("#review-form [name=approve]").click()
        page.get_by_text("Task status updated.").wait_for()
        db(first.refresh_from_db)
        check("Approval completes task", first.state == "done")
        page.goto(origin + f"/projects/{project.pk}/")
        page.get_by_text("Sample review", exact=False).first.wait_for()
        check("Board displays approved task", page.locator(".tone-done").get_by_text("Sample review", exact=False).first.is_visible())

        review_cookies = context.cookies()
        def approve_once(_):
            return http(f"/api/v1/tasks/{second.pk}/review/", "POST", {"action": "approve", "attempt": 1}, session="concurrent")[0]

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = sorted(pool.map(approve_once, range(2)))
        check("Concurrent approvals have one winner", results == [200, 409])
        check("No browser runtime errors", not errors)

        # Other role boundaries use separate authenticated sessions.
        for role in ("viewer", "operator", "admin"):
            password = secrets.token_urlsafe(24)
            user = db(get_user_model().objects.create_user, username=role + "-" + suffix, password=password)
            db(Membership.objects.create, project=project, user=user, role=role)
            role_context = browser.new_context()
            role_page = role_context.new_page()
            login(role_page, user.username, password)

            def role_status(path, method="GET", data=None, expected=(403, 404)):
                code, _ = http(path, method, data, session=role_context)
                resource = path.strip("/").split("/")[2] if path.startswith("/api/v1/") else "protected page"
                check(role + " permission " + method + " " + resource, code in expected)

            role_status(f"/files/{artifact.pk}/", expected=(200,))
            role_status(f"/api/v1/tasks/{hidden.pk}/")
            role_status("/logs/")
            if role == "viewer":
                role_status(f"/api/v1/tasks/{second.pk}/review/", "POST",
                            {"action": "approve", "attempt": 1})
                role_status("/api/v1/tasks/", "POST", {"project": project.pk, "title": "Forbidden"})
            elif role == "operator":
                role_status("/api/v1/tasks/", "POST", {"project": project.pk, "title": "Operator sample"},
                            expected=(200, 201))
                role_status(f"/api/v1/projects/{project.pk}/members/", "POST",
                            {"user": user.pk, "username": user.username, "action": "grant", "role": "admin"})
                role_status("/api/v1/agents/", "POST", {"account": "forbidden"})
            else:
                role_status(f"/api/v1/projects/{project.pk}/settings/", expected=(200,))
                role_status(f"/api/v1/projects/{private.pk}/settings/")
                role_status("/api/v1/members/")
                role_status(f"/api/v1/projects/{project.pk}/members/", "POST",
                            {"user": user.pk, "username": user.username, "action": "revoke", "role": "admin"},
                            expected=(400, 403, 409))
            role_context.close()

        token = "ad_" + secrets.token_urlsafe(32)
        db(AgentToken.objects.create, agent=agent, digest=digest(token), label="Demo key",
                                  expires=timezone.now() + timedelta(hours=1))
        def bearer_status(path):
            request = Request(origin + path, headers={"Authorization": "Bearer " + token})
            try:
                with urlopen(request, timeout=15) as response:
                    return response.status
            except HTTPError as exc:
                return exc.code
        check("Agent token cannot access human API", bearer_status("/api/v1/tasks/") == 401)
        check("Agent token can access agent API", bearer_status("/api/v1/agent/me/") == 200)

        # Keep the browser session open while removing access through the UI.
        admin.goto(origin + "/members/")
        admin.locator("article").filter(has_text=reviewer_name).get_by_role(
            "button", name="Project permissions").click()
        admin.locator("#access-form [name=project]").select_option(project.pk)
        admin.locator("#access-form [name=action]").select_option("revoke")
        admin.get_by_role("button", name="Apply").click()
        admin.get_by_text("Project permissions updated.").wait_for()
        status(f"/api/v1/tasks/{first.pk}/")
        status(f"/files/{artifact.pk}/")
        response = page.goto(origin + f"/review/{first.pk}/")
        check("Old review bookmark denied after revoke", response.status in (403, 404))
        browser.close()
    (out / "review-browser-results.json").write_text(json.dumps({"checks": checks, "count": len(checks)}, indent=2) + "\n")


checks = []
if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Playwright errors can contain form values. Never print their arguments.
        label = str(exc) if isinstance(exc, CheckFailed) else type(exc).__name__
        import traceback
        print("FAIL", label, [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__], flush=True)
        sys.exit(1)
