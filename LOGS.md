# AgentDesk system logs

Update the application package in the existing Linux or macOS server environment and restart the application. For a pip installation, run `python -m pip install --no-deps .` in the existing virtual environment. For Docker Compose, rebuild the app image while preserving the environment and volumes. No new dependency or database migration is required.

Sign in as an active superuser and select **System logs** or visit `/logs/`. Filters use exact matches, including the UTC date, numeric user ID, agent account and project slug. Expand an action to inspect its details. Preview shows how many segments the current policy would remove. Cleanup applies that policy without clearing the entire history.

## Storage

Use a local POSIX filesystem with flock support. The service account should own AGENTDESK_DATA_DIR. AgentDesk creates a private system-logs subdirectory there. Do not share it or replace it with a symlink. Configure reverse proxy and container stdout rotation separately.

| Environment variable | Default |
|---|---|
| AGENTDESK_LOG_OPERATION_DAYS | 14 |
| AGENTDESK_LOG_AUDIT_DAYS | 30 |
| AGENTDESK_LOG_BUDGET_BYTES | 0 selects 25% of the log filesystem capacity |

For Compose overrides, add the variables to app.environment. The budget counts JSONL file sizes and reserves 25% for audit events and cleanup results. Segments rotate daily in UTC or at 1 MiB, whichever comes first. Retention uses the last write, so the first event in a segment may remain for up to one extra day. Quotas can evict older segments sooner.

The same policy runs on writes, manual cleanup and the scheduled command. At the total limit or the 75% operational ceiling, the oldest operational segments are removed in a batch until total usage is at most half the budget. The separate audit pool rotates to half its own capacity when full. The calculation includes 512 bytes for the pending record. Whole segments may take usage below the target. Failed sign-ins are counted globally per UTC minute under the writer lock without storing credentials or network identifiers.

Below 20% available space, cleanup targets the space deficit using the oldest operational segments first. It retains the newest operational segment while space is at least 10%. After cleanup the server measures available space again. Below 10% it pauses every journal write, including audit events, failed sign-in counters and cleanup results. The log page warns when storage remains low. The command reports the measured free bytes and the low and critical flags. Dry runs report current space without simulating filesystem recovery. If cleanup is insufficient, free space outside AgentDesk manually. A failed log write emits a generic error without interrupting the task workflow.

Each write enforces rotation and records any eviction count and bytes in the event. The last cleanup indicator tracks successful manual or scheduled runs. Schedule cleanup during idle periods using one of the following options.

## Linux cron

Run `agentdesk-server cleanup_logs --dry-run` first. Adjust paths and use the same service account, environment and data directory as the server. Restrict the shell-compatible environment file to the service account.

```cron
15 * * * * (set -a && . /etc/agentdesk/server.env && /opt/agentdesk/.venv/bin/agentdesk-server cleanup_logs)
```

## Docker Compose

Preview with `docker compose exec -T app agentdesk-server cleanup_logs --dry-run` in the project directory. Example host crontab entry:

```cron
15 * * * * cd /opt/agentdesk && /usr/bin/docker compose exec -T app agentdesk-server cleanup_logs
```

The command prints JSON. Monitor nonzero exit codes. Dry runs leave files unchanged. Deletion across multiple files is not atomic. After an I/O error, check permissions and free space before previewing again.

## Verification

- [Django tests](qa/log-tests.txt) used the file-backed AGENTDESK_TEST_DB documented in the README. An additional in-memory SQLite run encountered a table lock during the concurrent claim test.
- [Chrome, CLI and MCP checks](qa/log-browser.txt) used a disposable local server, Python 3.11, SQLite, Playwright and the MCP SDK.
- PostgreSQL, Linux cron, Docker and production deployment were not tested.
