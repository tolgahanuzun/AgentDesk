# Remote worker

A project member can explicitly start a targeted task on a machine approved by the profile owner. Treat everyone with write access to that project as a potential author of agent instructions. Use a dedicated unprivileged account, approved repositories and the CLI's permission controls. The local worker is a dispatcher, not a security boundary against an agent with unrestricted access to that OS account.

## Upgrade the hub

Back up the database and artifacts together, install the updated server package in the existing environment, run `agentdesk-server migrate`, then restart the server. Migration 0002 leaves existing profiles unbound. The old machine description remains display metadata. Existing CLI profiles, MCP registrations and agent keys continue to use their original paths and endpoints.

In **Agents → Add machine**, register a device. Copy the one-time machine key into a password manager. **Profiles → Attach** links one or more of your own agents. A profile can be bound to one machine at a time. Restrict each profile's project grants. Each local profile must match the panel account, tool, model and effort exactly.

## Windows first installation

Use a separate Python 3.11+ environment from the extracted source directory. Keep it installed at a stable location. Do not replace the environment used by an existing MCP registration.

```powershell
py -3.11 -m venv "$HOME\.agentdesk-worker-venv"
$python = "$HOME\.agentdesk-worker-venv\Scripts\python.exe"
& $python -m pip install .
$desk = "$HOME\.agentdesk-worker-venv\Scripts\agentdesk.exe"
Get-Command codex.exe, omp.exe, agy.exe -ErrorAction SilentlyContinue
codex --version
codex exec --help
omp --version
omp --help
agy --version
agy --help
```

Use native executables. A .cmd, .bat or PowerShell shim cannot be the executable. Log in to each provider interactively under the same user first. Save a private JSON configuration **outside the source tree**, for example in `$HOME\worker.json`. Replace the sample URL, absolute paths, model IDs, project slug and profile accounts. Remove unavailable profiles from both lists. Only list required output names that can be shared with the project. An empty array allows report-only tasks.

```json
{
  "url": "https://tasks.example.org",
  "interval": 60,
  "concurrency": 1,
  "profiles": {
    "example-agent": {"tool":"codex","executable":"C:\\Tools\\codex.exe","model":"example-model","effort":"low"},
    "example-omp": {"tool":"omp","executable":"C:\\Tools\\omp.exe","model":"example-provider/example-model","effort":"low"},
    "example-agy": {"tool":"antigravity","executable":"C:\\Tools\\agy.exe","model":"example-model","effort":"default"}
  },
  "workspaces": {
    "example-project": {
      "path": "C:\\Workspaces\\example-project",
      "profiles": ["example-agent","example-omp","example-agy"],
      "artifacts": ["proof.txt"]
    }
  }
}
```

```powershell
& $desk worker configure "$HOME\worker.json"
& $desk worker status
& $desk worker run
```

Enter the machine token at the hidden prompt. Stop the foreground worker with Ctrl+C before installing the scheduled task.

```powershell
& $desk worker install
& $desk worker status
& $desk worker stop
& $desk worker uninstall
```

Install requests a limited interactive Task Scheduler task at logon and starts it immediately. The computer must be awake and the user signed in. If policy denies registration, run in the foreground. No GUI coding app is needed. Windows stores the worker configuration including the token as a separate current-user DPAPI blob in `~/.agentdesk/worker/config.json`. Existing DPAPI data is untouched.

## Linux and macOS

Install from source into a dedicated virtual environment with `python -m pip install .`. Use absolute POSIX paths in the same JSON format. Run `agentdesk worker configure ~/worker.json`, `agentdesk worker status`, then `agentdesk worker install` as the service user. Linux uses a systemd user unit. macOS uses a LaunchAgent in the logged-in GUI session. Make sure the executable can locate its runtime without an interactive shell. Stop and uninstall with the same subcommands as on Windows.

POSIX configuration is a mode-0600 file under a private directory. Use an encrypted home, protect backups and limit access to the service account. Use Keychain or a Linux secret manager for the original key. The local config contains a plaintext copy on POSIX. Uninstall removes registration and leaves credentials in place. Revoke the machine key in the panel before decommissioning. To upgrade, stop and uninstall the service, reinstall the current source package in the same virtual environment and reinstall the service.

## Dispatch and verification

After the first successful poll, refresh Agents. Verify the platform, version, last contact and available profiles. Availability checks local CLI help, not paid provider access. Select the matching target on a project task, specify acceptance criteria and select **Start**. Unassigned and manual tasks keep the existing claim flow. A previously registered offline machine receives its pending request when it reconnects. Refresh the board to see status. Stop cancels queued requests or requests termination at the next heartbeat.

The server stores a workspace fingerprint. Only the local config supplies a working directory and executable. The worker passes a task and acceptance criteria over stdin for Codex and OMP. Antigravity reads a temporary task file through a fixed prompt. The launch patterns are:

- `codex exec --ephemeral --json --sandbox workspace-write -m MODEL -c 'model_reasoning_effort="low"' -`
- `omp --print --no-session --mode text --model PROVIDER/MODEL --thinking low --approval-mode always-ask`
- `agy -p "Read and execute the task in LOCAL_FILE" --model MODEL --output-format json` (default effort only, [headless reference](https://antigravity.google/docs/cli/headless/))

The worker never selects an alternate model. To change model, stop the worker and explicitly update both the local configuration and panel. Reconfigure using the machine key and restart. Do not enable unattended approval bypasses. A nonzero process exit fails the run. A missing or malformed final result blocks it. The final JSON must follow this shape:

```json
{"state":"finished","report":"Public summary of changes and checks","artifacts":["proof.txt"]}
```

Use `blocked` to report a blocker. A successful report must list the configured output files in order. Each must be a changed, nonempty regular file directly in the workspace, at most 20 MiB. The worker uploads those files and submits for human review. Reports and artifacts are visible to project members. Review content for secrets. The worker does not verify the semantic correctness of the work.

## Failure handling

The worker polls every 60 seconds by default with exponential backoff and jitter on errors. Set interval from 1 to 3600 seconds and concurrency from 1 to 3. The supervisor checks the lease every 15 seconds while executing. A rejected heartbeat or network failure stops the process. Stop, disable or revoke access in the panel when needed. A revoked machine cannot submit or renew. The worker never takes over a running lease after restart.

If an execution is interrupted, check the machine for surviving processes and inspect the workspace before recovery. After confirming all old processes have stopped, the owner or administrator can use **Release lock** after lease expiry. Requeue the blocked task manually. An abrupt crash can leave a local empty `busy-<workspace fingerprint>` directory under `~/.agentdesk/worker`. With the worker stopped, remove only the verified stale empty directory before restarting. Do not clear locks while an old process could still write.

## Evidence and limits

- [Django and worker tests](qa/worker-tests.txt) cover claims, lease loss, cleanup, profile checks, permissions, logging and existing APIs. Use the README file-backed test database instructions.
- [Browser checks](qa/worker-browser.txt) used Chrome, SQLite and Python 3.11 on macOS. Run the disposable browser workflow in VERIFICATION.md with `AGENTDESK_QA_WORKER=1` and the source package on PYTHONPATH. The optional executable fixture is POSIX-only. It checks actual HTTP dispatch, real subprocess invocation with a fake Codex executable, file download and human review.
- Codex and OMP passed local help probes. No paid provider invocation was made. Antigravity was unavailable. Windows, Linux, persistent service registration, PostgreSQL and production deployment remain unverified.
