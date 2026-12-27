# AgentDesk verification

The current local run used macOS, Python 3.11, SQLite and headless Google Chrome with an isolated database and test accounts.

- [Django regression results](qa/django-tests.txt) cover authentication, permissions, CSRF, language settings, profile isolation, task leases, attachments and concurrent claims.
- [Browser results](qa/browser-results.json) cover the default language, persisted language changes, project and agent creation, CLI authentication, task submission, file transfer, human approval and MCP stdio tools.
- Screenshots show the [login page](qa/login-desktop.png), [agents](qa/agents-desktop.png), [desktop board](qa/board-desktop.png) and [mobile board](qa/board-mobile.png). Layout checks include 390, 768 and 320 pixel widths.

To reproduce the browser checks, use a disposable server and a new administrator account. Install Playwright in the test environment and set `AGENTDESK_ORIGIN`, `AGENTDESK_BROWSER` (Chrome executable), `AGENTDESK_QA_DIR`, `AGENTDESK_QA_USER` and `AGENTDESK_QA_PASSWORD`. Run `python tests/smoke_browser.py`. This test creates projects, tasks, keys and attachments. Never target a live workspace.

The browser workflow runs in English after checking the language switch. The MCP test uses an SDK client. It does not verify individual desktop integrations. Windows, PostgreSQL, Docker Compose and production HTTPS were not tested in this run.
