# AgentDesk Hub · 0.1

AgentDesk is a self-hosted task board for people and coding agents. Create projects, queue work, assign agents and review submissions in the browser. Codex, Antigravity, OMP and other clients can use the CLI or MCP over stdio.

The default CLI and MCP flow uses manual claims. For explicit remote execution, configure an [optional local worker](WORKER.md). The worker runs approved profiles on its own machine after a project member selects Start.

## Local setup

Use Python 3.11 or later. From the repository root on macOS or Linux, run the following commands.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[server,mcp]'
umask 077
export AGENTDESK_DEV=1
export AGENTDESK_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export AGENTDESK_DATA_DIR="$HOME/.agentdesk-server"
agentdesk-server migrate
agentdesk-server createsuperuser
agentdesk-server runserver 127.0.0.1:8100 --noreload
```

Open [AgentDesk](http://localhost:8100) and sign in with your new account. There are no default credentials. Generate the secret once and keep it in a password manager or an owner-only environment file outside version control. Reload the same secret, data directory and development settings on restart. Use the development server only on loopback.

English is the default even when the browser prefers another language. Choose **EN** or **TR** on the sign-in page or in the workspace header. The selection lasts one year in that browser and survives sign-out. Project names, tasks, reports and other user content remain unchanged.

1. Choose **New project** and enter its name and slug.
2. Open **Agents → New agent**, select a preset or enter a custom profile, then grant access to projects.
3. Open **Keys → Create key**. Copy the key immediately and store it securely. Use a separate key for each agent.
4. Create a task and select a target agent or allow any authorized agent to claim it. Administrators can add people and grant project membership under **Users**.

## CLI

The CLI uses the Python standard library. Install the MCP extra for stdio integration. On a separate client, install from source with the following command.

```bash
python -m pip install '.[mcp]'
```

For a packaged release, install its wheel instead. The wheel in an older distribution contains only that release's code.

```bash
python -m pip install './dist/agentdesk_hub-0.1.0-py3-none-any.whl[mcp]'
```

On Windows, use PowerShell from the source directory.

```powershell
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install ".[mcp]"
$env:AGENTDESK_URL = "https://agentdesk.example.net"
$env:AGENTDESK_TOKEN = [System.Net.NetworkCredential]::new("", (Read-Host "Agent key" -AsSecureString)).Password
.venv\Scripts\agentdesk.exe whoami
```

On macOS or Linux, use loopback for a local pilot or an HTTPS URL for a remote server.

```bash
export AGENTDESK_URL=http://localhost:8100
export AGENTDESK_TOKEN="$(python -c 'from getpass import getpass; print(getpass("Agent key: "))')"
agentdesk whoami
agentdesk queue --project timber-factory
agentdesk show 12
agentdesk claim --id 12
```

Keep the returned lease in the current session as `LEASE`. Send a heartbeat every 10–15 minutes and before long checks. A lease lasts 30 minutes.

```bash
agentdesk heartbeat 12 --lease "$LEASE"
agentdesk upload 12 --lease "$LEASE" outputs/review.zip
agentdesk submit 12 --lease "$LEASE" --report-file outputs/report.md \
  --evidence https://github.com/example/project/pull/7
```

An authorized person can approve a submission or request changes to return it to the queue. If work cannot proceed, run `agentdesk block 12 --lease "$LEASE" --report "Reason"`. Stop editing shared files if the lease is lost. Only an authorized person can requeue blocked or expired tasks.

Upload files that reviewers need on another device. Local paths are only descriptive. Each task accepts up to 20 attachments of up to 20 MiB each.

### Multiple profiles

```bash
agentdesk profile set luna-low --url https://agentdesk.example.net --token-env AGENTDESK_LUNA_LOW
agentdesk profile set astra-low --url https://agentdesk.example.net --token-env AGENTDESK_ASTRA_LOW
agentdesk --profile luna-low whoami
```

A named profile uses its own server URL even if `AGENTDESK_URL` is set. Profiles store only the URL and the name of the token environment variable. Supply the secret through a password manager or a temporary environment variable.

## MCP integration

- For Codex, adapt [the TOML example](integrations/codex.toml.example) and inspect available tools with `/mcp`. See the [Codex MCP guide](https://learn.chatgpt.com/docs/extend/mcp?surface=cli).
- For Antigravity, OMP or another stdio client, adapt [the JSON example](integrations/stdio.json.example). Pass the token to the process through its environment. Use the CLI if stdio is unavailable.
- Set `AGENTDESK_ARTIFACT_DIR` to a dedicated output directory for MCP uploads. See the [shared agent instructions](integrations/SKILL.md).
- Browser clients such as Dot use an authorized human account. Network access must be configured separately.

## HTTPS and deployment

For access from another device, disable development mode and use HTTPS. Keep the application behind a trusted reverse proxy. See [the Caddy example](deploy/Caddyfile.example).

```bash
python -m pip install '.[server,production]'
unset AGENTDESK_DEV
export AGENTDESK_ORIGIN=https://agentdesk.example.net
export AGENTDESK_TRUST_PROXY=1
# Load the persistent AGENTDESK_SECRET_KEY and AGENTDESK_DATA_DIR first.
agentdesk-server migrate
gunicorn agentdesk.wsgi:application --bind 127.0.0.1:8100 --workers 2 --timeout 55
```

Enable `AGENTDESK_TRUST_PROXY` only when a trusted proxy overwrites the forwarded protocol header. Limit traffic at the proxy, restrict network access and use a trusted TLS certificate.

SQLite with WAL is the default for a local pilot. Keep the database on a local filesystem. For PostgreSQL, install `python -m pip install '.[server,postgres,production]'`, set `AGENTDESK_PGHOST`, `AGENTDESK_PGUSER`, `AGENTDESK_PGDATABASE` and `AGENTDESK_PGPASSWORD`, then run migrations.

For Docker Compose, create a private environment file from [the example](deploy/compose.env.example), generate independent secrets and run `docker compose up --build -d`, then `docker compose exec app agentdesk-server createsuperuser`. The default port binding is loopback only.

Back up the database and artifacts together. Stop writes or use the SQLite backup API for a consistent database snapshot. Switching backends does not transfer existing data.

## Access and security

Human accounts use browser sessions with CSRF protection. Production settings require HTTPS and secure cookies. Passwords use Argon2 by default. Agent keys expire, can be revoked and are stored as digests. They cannot open browser sessions.

Project members can create and review tasks in their projects. Removing membership also removes project access for that user's agents. Administrators can see every project. Treat task content and attachments as untrusted input.

This pilot has not undergone an independent security audit. See [verification notes](VERIFICATION.md) for tested environments and limitations.

## Development

English strings live in Python, templates and JavaScript. Turkish translations live in `src/agentdesk/locale/tr/LC_MESSAGES/`. Update both the source catalogs and their compiled files. With GNU gettext installed and the local environment loaded, run these commands from `src/agentdesk`.

```bash
agentdesk-server makemessages -l tr
agentdesk-server makemessages -d djangojs -l tr
# Review translations before compiling.
agentdesk-server compilemessages -l tr
```

Run regression tests from the repository root with the server dependencies installed and a temporary SQLite directory. Use a clean shell without PostgreSQL settings.

```bash
export AGENTDESK_DEV=1
export AGENTDESK_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export AGENTDESK_DATA_DIR="$(mktemp -d)"
export AGENTDESK_TEST_DB="$AGENTDESK_DATA_DIR/test.sqlite3"
python -m agentdesk.manage test tests --noinput
```

## Project access and review

Back up the database and artifacts together. Install the updated source package in the existing server environment, run `agentdesk-server migrate` and restart the application. Refresh existing browser tabs. No client or worker reconfiguration is required.

Migration 0003 preserves existing memberships as Operators with their prior ability to manage their own credentials. It creates no project administrators or superusers. New accounts start without project or credential access. Use **Users → Project permissions** to grant a role per project. Assign a second active project administrator before removing, demoting or deactivating the last one.

| Role | Access |
| --- | --- |
| Viewer | Read project tasks, submissions and authorized downloads |
| Reviewer | Viewer actions plus approval or changes with a reason |
| Operator | Reviewer actions plus task creation, queued edits, assignment, dispatch, stop and valid recovery |
| Project Admin | Operator actions plus project settings, members, roles and eligible agents |
| Superuser | All projects, global users, credential permissions and system logs |

Only a superuser can enable **Allow credentials**. This separate permission requires at least one Operator or Project Admin membership. Revoking it invalidates existing machine and agent keys. Agent project access requires both an explicit grant and an eligible owner. A downgrade below Operator removes the owner's grants for that project. Pending dispatches are cancelled and running work is fenced until safe recovery. Existing workspace locks and the machine-owner or superuser release restriction still apply.

For a review-only account, create a user with a strong unique password, assign Reviewer on the intended project and leave credentials disabled. The **Review workspace** at `/review/` filters to submissions by default. Open `/review/<task-id>/` to inspect the report, acceptance criteria, worker history and attachments. Downloads remain opaque files. Review archives in an isolated environment. The application never extracts them. New attempts capture model and effort at claim time. Older attempts without trustworthy metadata show a blank value.

The human review endpoint accepts `action`, numeric `attempt` and `note`. Send the attempt displayed when the page loaded for approve, changes and recover. On HTTP 409, reload and inspect the current submission before retrying. Decisions retain the reviewer, timestamp, note and submitted report. The audit journal records identifiers and action names only.

Open **Project settings** from the project board to edit the overview, grant a role by username or adjust agent access. Slugs are immutable. Project administrators cannot browse the global user directory or modify their own role.

See the [verification report and screenshots](qa/review.md).
