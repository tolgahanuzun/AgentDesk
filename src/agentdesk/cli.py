"""Command line interface; JSON results can be consumed by any coding agent."""
import argparse
import json
import os
import sys
from pathlib import Path

from .client import Client, ClientError, get_profiles, save_profile


def add_lease(p):
    p.add_argument("id", type=int)
    p.add_argument("--lease", default=os.environ.get("AGENTDESK_LEASE"), help="lease returned by claim (or AGENTDESK_LEASE)")


def run(args):
    if args.command == "worker":
        from .worker import cli
        return cli(args)
    if args.command == "profile":
        return get_profiles() if args.profile_command == "list" else save_profile(args.name, args.url, args.token_env)
    if args.command == "mcp":
        try:
            from .mcp_server import launch
        except ImportError:
            raise ClientError("Install MCP support first with pip install 'agentdesk-hub[mcp]'") from None
        launch(args.profile)
        return None
    c = Client(profile=args.profile)
    if args.command == "whoami":
        return c.me()
    if args.command == "queue":
        return c.queue(args.project)
    if args.command == "show":
        return c.task(args.id)
    if args.command == "claim":
        return c.claim(args.id, args.project)
    if not args.lease:
        raise ClientError("Claim the task first. Provide --lease or AGENTDESK_LEASE.")
    if args.command == "heartbeat":
        return c.heartbeat(args.id, args.lease)
    if args.command == "upload":
        return c.upload(args.id, args.lease, args.file)
    report = args.report
    if args.report_file is not None:
        path = Path(args.report_file)
        try:
            if path.stat().st_size > 48_000:
                raise ClientError("Report file too large (maximum 12,000 characters).")
            report = path.read_text(encoding="utf8")
        except (OSError, UnicodeError):
            raise ClientError("Could not read the UTF-8 report file.") from None
    return c.finish(args.id, args.lease, report, args.evidence, args.local_path, blocked=args.command == "block")


def main(argv=None):
    p = argparse.ArgumentParser(prog="agentdesk", description="AgentDesk task queue")
    p.add_argument("--profile", help="saved connection profile (or AGENTDESK_PROFILE)")
    p.add_argument("--version", action="version", version="0.1.0")
    sub = p.add_subparsers(dest="command", required=True)
    worker = sub.add_parser("worker").add_subparsers(dest="operation", required=True)
    worker.add_parser("configure").add_argument("file")
    for operation in ("run", "status", "install", "stop", "uninstall"):
        worker.add_parser(operation)
    sub.add_parser("whoami", help="show agent identity and default model and effort")
    q = sub.add_parser("queue", help="list eligible tasks and active leases")
    q.add_argument("--project")
    sub.add_parser("show", help="show task details").add_argument("id", type=int)
    c = sub.add_parser("claim", help="claim a task atomically")
    c.add_argument("--id", type=int)
    c.add_argument("--project")
    add_lease(sub.add_parser("heartbeat", help="extend the task lease"))
    u = sub.add_parser("upload", help="attach a file to the task")
    add_lease(u)
    u.add_argument("file")
    for name in ("submit", "block"):
        f = sub.add_parser(name, help="submit for review" if name == "submit" else "report a blocker")
        add_lease(f)
        rg = f.add_mutually_exclusive_group(required=True)
        rg.add_argument("--report")
        rg.add_argument("--report-file")
        f.add_argument("--evidence", default="")
        f.add_argument("--local-path", default="")
    sub.add_parser("mcp", help="start the MCP stdio server")
    settings = sub.add_parser("profile", help="manage local connection profiles without storing keys").add_subparsers(dest="profile_command", required=True)
    settings.add_parser("list")
    put = settings.add_parser("set")
    put.add_argument("name")
    put.add_argument("--url", required=True)
    put.add_argument("--token-env", default="AGENTDESK_TOKEN")
    try:
        result = run(p.parse_args(argv))
    except ClientError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if result is not None:
        # JSON remains ASCII-safe on Windows consoles with legacy locale encodings.
        print(json.dumps(result, indent=2, ensure_ascii=True))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
