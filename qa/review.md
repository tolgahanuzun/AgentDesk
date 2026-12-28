# Project access and review verification

Final checks used macOS, Python 3.11, file-backed SQLite, Chrome and disposable local accounts. No paid model or production service was used.

| Check | Result | Exit code |
| --- | --- | --- |
| Django test suite including manual agent, remote worker, access, review and journal tests | 51 passed | 0 |
| Chrome review and HTTP acceptance checks | [54 passed](review-browser-results.json) | 0 |
| Existing Chrome, CLI, MCP and fake worker workflow | 32 passed | 0 |
| Migration consistency check | No pending changes | 0 |
| Upgrade of a read-only SQLite source backup in a temporary directory | Passed | 0 |

The source backup was on 0001 and had no memberships. The check upgraded the copy to 0002, inserted a synthetic legacy member, then applied 0003. It compared user flags, task states and attempts, memberships, agent grants and artifact metadata and verified the migrated Operator and separate credential permission. PostgreSQL was not tested.

The review script uses the disposable server setup in [VERIFICATION.md](../VERIFICATION.md). Run `python tests/review_browser.py` with the same temporary data directory and server environment as the local application. Run the existing smoke workflow on a separate clean instance with `AGENTDESK_QA_WORKER=1`. The review fixture creates sample submissions and ZIP files locally. Chrome creates the reviewer, grants access, signs in separately, verifies downloaded bytes and SHA-256, requests changes and approves a second attempt. Concurrent reviews returned one success and one conflict. Revocation denied an existing session and its old download link.

During development, the first suite run returned 1 because a former operator attempted to manage a machine after losing access. The test now checks denial and explicitly restores the role before testing key revocation. The first browser run returned 1 due to Django synchronous ORM use in the Playwright loop. Fixture operations now run in a separate thread.

[390 px](review-390.png) · [768 px](review-768.png) · [1440 px](review-1440.png)
