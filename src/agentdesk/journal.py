"""POSIX, local filesystem only. No request bodies or free-form messages."""
import fcntl
import heapq
import json
import logging
import os
import re
import stat
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from itertools import islice

from django.conf import settings

AUDIT = ("archive", "restore", "member_viewer", "member_reviewer", "member_operator", "member_admin", "member_removed",
         "review_approve", "review_changes", "review_recover", "credentials_grant", "credentials_revoke",
         "user_enabled", "user_disabled", "login", "login_failed", "token_create", "token_revoke", "cleanup")
ACTIONS = AUDIT + ("run_started", "run_finished", "run_blocked", "run_failed", "run_cancelled",
                   "claim", "lease", "lease_denied", "lease_expired", "heartbeat",
                   "submit", "block", "upload", "server_error")
NAME = re.compile(r"([acof])-(\d{19})\.jsonl", re.ASCII)
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
logger = logging.getLogger(__name__)


@contextmanager
def directory(create, lock=True):
    base = os.open(settings.DATA_DIR, DIRECTORY)
    try:
        if create:
            try:
                os.mkdir("system-logs", 0o700, dir_fd=base)
            except FileExistsError:
                pass
        try:
            fd = os.open("system-logs", DIRECTORY, dir_fd=base)
        except FileNotFoundError:
            if create:
                raise
            yield None
            return
        try:
            if lock:
                fcntl.flock(fd, fcntl.LOCK_EX if create else fcntl.LOCK_SH)
            yield fd
        finally:
            os.close(fd)
    finally:
        os.close(base)


def inventory(fd):
    if fd is None:
        return []
    files = []
    for name in os.listdir(fd):
        match = NAME.fullmatch(name)
        if match:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                files.append((name, info.st_size, info.st_mtime))
    return sorted(files, key=lambda item: item[0][2:21])


def stream(fd, name, write=False):
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND if write else os.O_RDONLY
    handle = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=fd)
    file = os.fdopen(handle, "ab" if write else "rb")
    info = os.fstat(handle)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        file.close()
        raise OSError("Unsafe log segment")
    return file


def identifier(value):
    value = str(value or "")
    return value if re.fullmatch(r"[\w.-]{0,48}", value, re.ASCII) and "ad_" not in value and "aw_" not in value else "***"


def disk_space(fd):
    disk = os.fstatvfs(fd) if fd is not None else os.statvfs(settings.DATA_DIR)
    return disk.f_blocks * disk.f_frsize, disk.f_bavail * disk.f_frsize


def cleanup_plan(files, now, limits, kind, free, total):
    """Plan complete segments in creation order, keeping the audit pool separate."""
    budget = sum(limits.values())
    days = {"a": settings.LOG_AUDIT_DAYS, "o": settings.LOG_OPERATION_DAYS}
    pools = {"a": [], "o": []}
    remove = {}
    for name, size, modified in files:
        group = "o" if name.startswith("o") else "a"
        if modified <= now / 1e9 - days[group] * 86400:
            remove[name] = size
        else:
            pools[group].append((name, size))

    # Include room for the pending record, including a manual cleanup result.
    usage = {key: sum(size for _, size in pool) + (512 if key == kind else 0)
             for key, pool in pools.items()}
    full = sum(usage.values()) + sum(remove.values()) >= budget or usage["o"] >= limits["o"]
    if usage["a"] >= limits["a"]:
        for name, size in pools["a"]:
            if usage["a"] <= limits["a"] // 2:
                break
            remove[name] = size
            usage["a"] -= size

    # Under pressure reclaim the estimated deficit, then verify actual free
    # space after unlinking. Never count audit reserve as emergency capacity.
    deficit = max(0, (total + 4) // 5 - free - sum(remove.values()))
    for index, (name, size) in enumerate(pools["o"]):
        over_target = full and sum(usage.values()) > budget // 2
        # Avoid repeatedly deleting the active segment while writes are allowed.
        keep_latest = index == len(pools["o"]) - 1 and free * 10 >= total
        if not over_target and (deficit <= 0 or keep_latest):
            break
        remove[name] = size
        usage["o"] -= size
        deficit -= size
    return remove


def increment_failures(fd, target, now):
    """Update the last minute bucket under the directory's exclusive lock."""
    handle = os.open(target, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("Unsafe log segment")
        tail = os.pread(handle, 512, max(0, info.st_size - 512))
        match = re.search(rb'"minute":(\d+),"attempts":"(\d{12})"}\n\Z', tail)
        if not match or int(match[1]) != now // 60_000_000_000:
            return False
        value = min(int(match[2]) + 1, 999_999_999_999)
        offset = info.st_size - len(tail) + match.start(2)
        if os.pwrite(handle, f"{value:012}".encode(), offset) != 12:
            raise OSError("Incomplete log counter update")
        return True
    finally:
        os.close(handle)


def maintain(action="cleanup", *, user=None, agent=None, project=None, task=None, subject=None, dry=False):
    if action not in ACTIONS:
        raise ValueError("Unknown event")
    kind = "a" if action in AUDIT else "o"
    prefix = {"cleanup": "c", "login_failed": "f"}.get(action, kind)
    with directory(not dry) as fd:
        now = time.time_ns()
        total, free = disk_space(fd)
        budget = settings.LOG_BUDGET_BYTES or total // 4
        limits = {"a": budget // 4, "o": budget - budget // 4}
        files = inventory(fd)
        used = sum(size for _, size, _ in files)
        remove = cleanup_plan(files, now, limits, kind, free, total)
        if not dry:
            for name in remove:
                os.unlink(name, dir_fd=fd)
            if remove or action == "cleanup":
                total, free = disk_space(fd)
        result = dict(used=used, budget=budget, free=free, removed=len(remove),
                      bytes=sum(remove.values()), low=free * 5 < total,
                      critical=free * 10 < total or total <= 0)
        if dry or result["critical"]:
            return result
        if limits[kind] < 512:
            raise OSError("Insufficient log budget")
        latest = next((name for name, _, _ in reversed(files)
                       if name.startswith(prefix) and name not in remove), None)
        if prefix == "f" and latest and not remove and increment_failures(fd, latest, now):
            return result
        level = ("ERROR" if action == "server_error" else
                 "WARN" if action in ("login_failed", "lease_denied", "lease_expired", "block", "run_failed", "run_blocked") else "INFO")
        row = dict(time=datetime.fromtimestamp(now / 1e9, timezone.utc).isoformat(timespec="microseconds"),
                   action=action, level=level, source="audit" if kind == "a" else "operation",
                   user=identifier(user), agent=identifier(agent), project=identifier(project),
                   task=task if type(task) is int and 0 < task < 2**63 else None)
        if type(subject) is int:
            row["subject"] = subject
        if action == "cleanup" or remove:
            row.update(removed=result["removed"], bytes=result["bytes"])
        if prefix == "f":
            row.update(minute=now // 60_000_000_000, attempts="000000000001")
        data = (json.dumps(row, separators=(",", ":")) + "\n").encode()
        if len(data) > 512:
            raise OSError("Record too long")
        target = f"{prefix}-{now:019}.jsonl"
        for name, size, modified in reversed(files):
            if name.startswith(prefix) and name not in remove:
                if (size + len(data) <= min(1 << 20, limits[kind] // 4)
                        and int(name[2:21]) // 86400000000000 == now // 86400000000000):
                    target = name
                break
        with stream(fd, target, True) as file:
            file.write(data)
        return result


def record(action, **fields):
    try:
        maintain(action, **fields)
    except (OSError, ValueError, OverflowError):
        logger.error("AgentDesk log write failed")


def rows(group, filters):
    # Snapshot names only. Never hold the writer lock during a filtered scan.
    filters = filters.copy()
    zone = filters.pop("tz", None)
    needles = [json.dumps(v).encode() for k, v in filters.items() if v and k != "date"]
    with directory(False, lock=False) as fd:
        for name, size, _ in reversed(group):
            if fd is None:
                return
            try:
                with stream(fd, name) as file:
                    data = file.read(min(size, 1 << 20))
                    if any(needle not in data for needle in needles):
                        continue
                    lines = data.splitlines()
            except FileNotFoundError:
                continue
            for line in reversed(lines):
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(row, dict) or not isinstance(row.get("time"), str):
                    continue
                day = row["time"][:10]
                if zone:
                    try:
                        day = datetime.fromisoformat(row["time"]).astimezone(zone).date().isoformat()
                    except (ValueError, OverflowError):
                        continue
                if all(not v or (day == v if k == "date" else row.get(k) == v)
                       for k, v in filters.items()):
                    if row.get("action") == "login_failed" and re.fullmatch(r"[0-9]{12}", str(row.get("attempts"))):
                        row["attempts"] = int(row["attempts"])
                    yield row


def page(filters, number):
    with directory(False) as fd:
        files = inventory(fd)
    audit = [f for f in files if f[0][0] == "a"]
    ops = [f for f in files if f[0][0] == "o"]
    cleanups = [f for f in files if f[0][0] == "c"]
    failures = [f for f in files if f[0][0] == "f"]
    last = next(rows(cleanups, {}), {})
    groups = {"audit": [audit, cleanups, failures], "operation": [ops]}.get(
        filters.get("source"), [audit, cleanups, failures, ops])
    merged = heapq.merge(*(rows(g, filters) for g in groups), key=lambda r: r["time"], reverse=True)
    return list(islice(merged, (number-1)*25, number*25+1)), last.get("time")
