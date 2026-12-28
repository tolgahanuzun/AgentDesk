"""Small portable HTTP client. Hub model settings are metadata, not model calls."""
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

PROFILE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,100}$")
MAX_BYTES = 20 * 1024 * 1024


class ClientError(Exception):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward an agent secret to a redirect destination.
        return None


def checked_url(base):
    base = base.rstrip("/")
    try:
        url = urlsplit(base)
        if (not url.hostname or url.username or url.password or url.path or url.query or url.fragment
                or url.scheme not in {"http", "https"} or "\\" in base
                or any(c.isspace() or ord(c) < 32 for c in base)):
            raise ValueError
        _ = url.port
    except ValueError:
        raise ClientError("Invalid server URL. Example: https://tasks.example.com") from None
    if url.scheme != "https" and url.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ClientError("HTTPS is required outside loopback.")
    return base


def config_path():
    return Path(os.environ.get("AGENTDESK_CONFIG", Path.home() / ".agentdesk" / "profiles.json")).expanduser()


def get_profiles():
    try:
        raw = json.loads(config_path().read_text(encoding="utf8"))
        if not isinstance(raw, dict):
            raise ValueError
        return raw
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ClientError("Could not read profile settings.") from exc


def save_profile(name, url, token_env):
    if not PROFILE.fullmatch(name) or not ENV_NAME.fullmatch(token_env):
        raise ClientError("Invalid profile or environment variable name.")
    profiles = get_profiles()
    profiles[name] = {"url": checked_url(url), "token_env": token_env}
    path = config_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(profiles, indent=2) + "\n", encoding="utf8")
    if os.name == "posix":
        path.chmod(0o600)
    return profiles[name]


class Client:
    def __init__(self, url=None, token=None, profile=None):
        profile = profile or os.environ.get("AGENTDESK_PROFILE")
        settings = {}
        if profile:
            settings = get_profiles().get(profile)
            if not isinstance(settings, dict):
                raise ClientError(f"Profile not found: {profile}")
        # Keep a profile's token bound to its configured server.
        endpoint = url or (settings.get("url") if profile else os.environ.get("AGENTDESK_URL"))
        if not isinstance(endpoint, str) or not endpoint:
            raise ClientError("Missing or invalid server URL.")
        env = settings.get("token_env", "AGENTDESK_TOKEN")
        if not isinstance(env, str) or not ENV_NAME.fullmatch(env):
            raise ClientError("Invalid token environment variable name.")
        token = token or os.environ.get(env)
        if not token:
            raise ClientError(f"Set the server URL and the {env} environment variable.")
        if not re.fullmatch(r"ad_[A-Za-z0-9_-]{43}", token):
            raise ClientError("Invalid agent key format.")
        self.base = checked_url(endpoint)
        self.token = token
        self.opener = build_opener(_NoRedirect())

    route = "/api/v1/agent/"

    def _request(self, method, path, data=None, *, stream=None, headers=None):
        request_headers = {"Authorization": "Bearer " + self.token, "Accept": "application/json"}
        if data is not None:
            stream = json.dumps(data).encode()
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        req = Request(self.base + self.route + path, data=stream, headers=request_headers, method=method)
        try:
            with self.opener.open(req, timeout=45) as response:
                return json.load(response)
        except HTTPError as exc:
            try:
                message = json.loads(exc.read(65536))["error"]
            except (ValueError, KeyError, TypeError):
                message = "The server rejected the request."
            raise ClientError(f"HTTP {exc.code}: {message}") from None
        except (URLError, TimeoutError, OSError):
            raise ClientError("Could not reach the AgentDesk server.") from None
        except ValueError:
            raise ClientError("The server returned invalid JSON.") from None

    def me(self):
        return self._request("GET", "me/")

    def queue(self, project=None):
        return self._request("GET", "queue/" + ("?" + urlencode({"project": project}) if project else ""))

    def task(self, task_id: int):
        return self._request("GET", f"tasks/{int(task_id)}/")

    def claim(self, task_id=None, project=None):
        return self._request("POST", "claim/", ({"id": int(task_id)} if task_id is not None else {})
                             | ({"project": project} if project else {}))

    def heartbeat(self, task_id, lease):
        return self._request("POST", f"tasks/{int(task_id)}/heartbeat/", {"lease": lease})

    def finish(self, task_id, lease, report, evidence="", local_path="", blocked=False):
        action = "block" if blocked else "submit"
        return self._request("POST", f"tasks/{int(task_id)}/{action}/", {
            "lease": lease, "report": report, "evidence": evidence, "local_path": local_path,
        })

    def upload(self, task_id, lease, path):
        file = Path(path).expanduser().resolve()
        try:
            if not file.is_file():
                raise ClientError("Select a regular file.")
            size = file.stat().st_size
            if not 0 < size <= MAX_BYTES:
                raise ClientError("File size must be between 1 byte and 20 MiB.")
            with file.open("rb") as handle:
                return self._request("POST", f"tasks/{int(task_id)}/artifacts/", stream=handle, headers={
                    "Content-Type": "application/octet-stream", "Content-Length": str(size),
                    "X-AgentDesk-Lease": lease, "X-Artifact-Name": quote(file.name, safe=""),
                })
        except OSError:
            raise ClientError("Could not read the file.") from None
