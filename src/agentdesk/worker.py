"""One local supervisor per user. No Django or model SDK required."""
import getpass
import hashlib
import json
import os
import platform
import random
import stat
import re
import signal
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote
from urllib.request import build_opener

from . import adapters
from .client import Client, ClientError, _NoRedirect, checked_url

HOME = Path.home() / ".agentdesk" / "worker"
CONFIG = HOME / "config.json"


def read_artifact(file, heartbeat=None):
    handle = os.open(file, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(handle, "rb") as source:
        info = os.fstat(handle)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or not os.path.samestat(info, file.lstat()) or file.resolve().parent != file.parent):
            raise adapters.Blocked
        content = source.read(adapters.MAX_ARTIFACT_BYTES + 1)
        if not 0 < len(content) <= adapters.MAX_ARTIFACT_BYTES:
            raise adapters.Blocked
    if file.suffix.lower() == ".zip":
        adapters.verify_zip_bytes(content, heartbeat=heartbeat)
    return content


class Transport(Client):
    route = "/api/v1/worker/"

    def __init__(self, url, token):
        if not re.fullmatch(r"aw_[\w-]{43}", token, re.ASCII):
            raise ClientError("Invalid machine token.")
        self.base, self.token, self.opener = checked_url(url), token, build_opener(_NoRedirect())

    def call(self, path, data=None, lease=None, file=None, content=None):
        headers = {"X-AgentDesk-Lease": lease} if lease else {}
        if file:
            payload = content if content is not None else read_artifact(file)
            headers.update({"Content-Type": "application/octet-stream",
                            "X-Artifact-Name": quote(file.name, safe="")})
            return self._request("POST", path, stream=payload, headers=headers)
        return self._request("POST", path, data or {}, headers=headers)


def fingerprint(root):
    return hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()


def delay(interval, failures):
    if not failures:
        return interval
    return min(3600, interval * 2**min(failures, 10) * random.uniform(.8, 1.2))


class Supervisor:
    def __init__(self, config, api):
        self.api = api
        self.stop = threading.Event()
        self.interval = config.get("interval", 60)
        self.limit = config.get("concurrency", 1)
        if (type(self.interval) is not int or not 1 <= self.interval <= 3600
                or type(self.limit) is not int or not 1 <= self.limit <= 3):
            raise ValueError
        self.profiles = config["profiles"]
        for account in [*self.profiles, *config["workspaces"]]:
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", account):
                raise ValueError
        self.available = {k: adapters.probe(v) for k, v in self.profiles.items()}
        self.workspaces = config["workspaces"]
        self.roots = {}
        self.offers = []
        for project, item in config["workspaces"].items():
            path = Path(item["path"])
            if not path.is_absolute() or not path.is_dir():
                raise ValueError
            root = path.resolve(strict=True)
            if (root == root.parent or root in HOME.parents or HOME == root or HOME in root.parents
                    or any(Path(p["executable"]).resolve().is_relative_to(root) for p in self.profiles.values())):
                raise ValueError
            if any(root in r.parents or r in root.parents for r in self.roots.values()):
                raise ValueError
            names = item.get("artifacts", [])
            if not isinstance(names, list) or len(names) > 20 or len(set(names)) != len(names):
                raise ValueError
            adapters.outputs(root, names)
            self.roots[project] = root
            for account in item["profiles"]:
                if self.available[account]:
                    self.offers.append(dict(project=project, account=account, workspace=fingerprint(root)))

    def poll(self):
        return self.api.call("poll/", dict(profiles=self.offers, interval=self.interval,
                                           concurrency=self.limit, platform=platform.system(),
                                           version="0.1.0"))["offers"]

    def run_one(self, offer):
        prefix = str(uuid.UUID(offer["id"])) + "/"
        root = self.roots.get(offer["project"])
        lock = HOME / ("busy-" + fingerprint(root)) if root else None
        if lock:
            try:
                lock.mkdir()
            except FileExistsError:
                return
        try:
            self.process(prefix, offer, root)
        except ClientError:
            # Lost permission or connectivity. No autonomous retry of a claimed run.
            pass
        if lock:
            lock.rmdir()

    def process(self, prefix, offer, root):
        job = self.api.call(prefix+"claim/")
        lease = job["lease"]
        snapshot = job["snapshot"]
        profile = self.profiles.get(snapshot["account"])
        required = []
        state, report = "blocked", "Local configuration, permission or result validation failed."
        def heartbeat(update=None):
            self.api.call(prefix+"heartbeat/", data=update, lease=lease)
        try:
            if (not profile or not root or not self.available.get(snapshot["account"])
                    or root.resolve(strict=True) != root or fingerprint(root) != snapshot["workspace"]
                    or snapshot != {k: v for k, v in offer.items() if k != "id"}
                    or snapshot["account"] not in self.workspaces[snapshot["project"]]["profiles"]
                    or any(snapshot[k] != profile[k] for k in ("model", "tool", "effort"))):
                raise adapters.Blocked
            required = self.workspaces[snapshot["project"]].get("artifacts", [])
            state, report = adapters.execute(profile, root, job["task"], required, heartbeat, self.stop)
            if state == "finished":
                for name in required:
                    artifact_path = root / name
                    heartbeat()
                    content = read_artifact(artifact_path, heartbeat=heartbeat)
                    for attempt in range(3):
                        try:
                            self.api.call(prefix+"artifact/", lease=lease, file=artifact_path, content=content)
                            break
                        except ClientError:
                            if attempt == 2 or self.stop.wait(2**attempt):
                                raise
                            heartbeat()
        except adapters.TerminationUnconfirmed:
            state, report = "blocked", "Process termination unconfirmed; workspace locked."
            for attempt in range(3):
                try:
                    self.api.call(prefix+"finish/", dict(state=state, report=report), lease)
                    break
                except ClientError:
                    if attempt == 2 or self.stop.wait(2**attempt):
                        break
            raise
        except adapters.Blocked:
            state, report = "blocked", "Local policy, permission or output validation failed."
        except ClientError:
            state, report = "failed", "Worker lost contact or delivery failed."
        except (OSError, ValueError):
            state, report = "failed", "Local execution failed."
        for attempt in range(3):
            try:
                self.api.call(prefix+"finish/", dict(state=state, report=report), lease)
                break
            except ClientError:
                if attempt == 2 or self.stop.wait(2**attempt):
                    raise

    def run(self):
        active = {}
        failures = 0
        with ThreadPoolExecutor(max_workers=self.limit) as pool:
            while not self.stop.is_set():
                for key, future in list(active.items()):
                    if future.done():
                        if future.exception():
                            print("Worker stopped a run. Inspect workspace lock.", file=sys.stderr)
                        del active[key]
                try:
                    for offer in self.poll():
                        key = offer["workspace"]
                        if len(active) < self.limit and key not in active:
                            active[key] = pool.submit(self.run_one, offer)
                    failures = 0
                except (ClientError, KeyError, ValueError):
                    failures += 1
                self.stop.wait(delay(self.interval, failures))


def protect(data, decrypt=False):
    if os.name != "nt":
        return data
    import ctypes as c
    from ctypes import wintypes as w

    class Blob(c.Structure):
        _fields_ = [("size", w.DWORD), ("data", c.c_void_p)]

    buf = c.create_string_buffer(data)
    source, dest = Blob(len(data), c.addressof(buf)), Blob()
    api = c.windll.crypt32
    fn = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not fn(c.byref(source), None, None, None, None, 1, c.byref(dest)):
        raise OSError("DPAPI failure")
    try:
        return c.string_at(dest.data, dest.size)
    finally:
        c.windll.kernel32.LocalFree(c.c_void_p(dest.data))


def cli(args):
    from .worker_service import service, singleton
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        if args.operation in ("install", "stop", "uninstall"):
            return service(args.operation, HOME)
        if args.operation == "configure":
            config = json.loads(Path(args.file).read_text(encoding="utf8"))
            token = getpass.getpass("Machine token: ").strip()
            worker = Supervisor(config, Transport(config["url"], token))
            data = protect(json.dumps({"config": config, "token": token}).encode())
            import tempfile
            with tempfile.NamedTemporaryFile(dir=HOME, delete=False) as file:
                file.write(data)
            os.replace(file.name, CONFIG)
        else:
            saved = json.loads(protect(CONFIG.read_bytes(), True))
            config = saved["config"]
            worker = Supervisor(config, Transport(config["url"], saved["token"]))
        if args.operation != "run":
            return dict(profiles=worker.available, interval=worker.interval, concurrency=worker.limit,
                        locks=len(list(HOME.glob("busy-*"))), running=singleton(HOME, check=True))
        with singleton(HOME):
            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, lambda *_: worker.stop.set())
            marker = HOME / "stop"
            marker.unlink(missing_ok=True)
            def watch_stop():
                while not worker.stop.wait(1):
                    if marker.exists():
                        worker.stop.set()
            threading.Thread(target=watch_stop, daemon=True).start()
            worker.run()
    except (OSError, ValueError, TypeError, KeyError, AttributeError, adapters.Blocked):
        raise ClientError("Check worker configuration, credentials, service and workspace access.") from None
