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

AUDIT = ("login", "login_failed", "token_create", "token_revoke", "cleanup")
ACTIONS = AUDIT + ("claim", "lease", "lease_denied", "lease_expired", "heartbeat",
                   "submit", "block", "upload", "server_error")
NAME = re.compile(r"([aco])-(\d{19})\.jsonl", re.ASCII)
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
    return value if re.fullmatch(r"[\w.-]{0,48}", value, re.ASCII) and "ad_" not in value else "***"


def maintain(action="cleanup", *, user=None, agent=None, project=None, task=None, dry=False):
    if action not in ACTIONS:
        raise ValueError("Unknown event")
    kind = "a" if action in AUDIT else "o"
    # Keep cleanup results independently readable inside the audit quota.
    prefix = "c" if action == "cleanup" else kind
    with directory(not dry) as fd:
        now = time.time_ns()
        disk = os.fstatvfs(fd) if fd is not None else os.statvfs(settings.DATA_DIR)
        total = disk.f_blocks * disk.f_frsize
        free = disk.f_bavail * disk.f_frsize
        budget = settings.LOG_BUDGET_BYTES or min(total // 50, 1 << 30)
        limits = {"a": budget // 4, "o": budget - budget // 4}
        if free < total * .11:
            limits["o"] = min(limits["o"], 1 << 20)
        days = {"a": settings.LOG_AUDIT_DAYS, "o": settings.LOG_OPERATION_DAYS}
        files = inventory(fd)
        used = sum(size for _, size, _ in files)
        remove = {}
        for group in ("o", "a"):
            segments = [(n, s, m) for n, s, m in files if n.startswith(("a", "c") if group == "a" else "o")]
            remaining = sum(s for _, s, _ in segments)
            # Reserve one maximum record for this append.
            cap = limits[group] - (512 if kind == group else 0)
            for name, size, modified in segments:
                if (modified <= now / 1e9 - days[group] * 86400 or remaining > cap):
                    remove[name] = size
                    remaining -= size
        result = dict(used=used, budget=budget, free=free, removed=len(remove),
                      bytes=sum(remove.values()), low=free < total * .11)
        if dry:
            return result
        if limits[kind] < 512:
            raise OSError("Insufficient log budget")
        for name in remove:
            os.unlink(name, dir_fd=fd)
        if kind == "o" and free < total * .01:
            return result
        level = ("ERROR" if action == "server_error" else
                 "WARN" if action in ("login_failed", "lease_denied", "lease_expired", "block") else "INFO")
        row = dict(time=datetime.fromtimestamp(now / 1e9, timezone.utc).isoformat(timespec="microseconds"),
                   action=action, level=level, source="audit" if kind == "a" else "operation",
                   user=identifier(user), agent=identifier(agent), project=identifier(project),
                   task=task if type(task) is int and 0 < task < 2**63 else None)
        if action == "cleanup" or remove:
            row.update(removed=result["removed"], bytes=result["bytes"])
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
                if all(not v or (row["time"][:10] == v if k == "date" else row.get(k) == v)
                       for k, v in filters.items()):
                    yield row


def page(filters, number):
    with directory(False) as fd:
        files = inventory(fd)
    audit = [f for f in files if f[0][0] == "a"]
    ops = [f for f in files if f[0][0] == "o"]
    cleanups = [f for f in files if f[0][0] == "c"]
    last = next(rows(cleanups, {}), {})
    groups = {"audit": [audit, cleanups], "operation": [ops]}.get(
        filters.get("source"), [audit, cleanups, ops])
    merged = heapq.merge(*(rows(g, filters) for g in groups), key=lambda r: r["time"], reverse=True)
    return list(islice(merged, (number-1)*25, number*25+1)), last.get("time")
