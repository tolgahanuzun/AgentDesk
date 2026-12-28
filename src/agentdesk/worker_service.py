"""User-scoped service registration and a process-lifetime singleton lock."""
import contextlib
import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

from . import adapters
from .client import ClientError


def service_command(executable=None, platform_name=None):
    exe = Path(executable or sys.executable)
    plat = platform_name or sys.platform
    if plat == "win32" and exe.name.lower() == "python.exe":
        pythonw = exe.with_name("pythonw.exe")
        if pythonw.is_file():
            exe = pythonw
    return [str(exe), "-I", "-m", "agentdesk.cli", "worker", "run"]


@contextlib.contextmanager
def locked(file):
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with file:
        yield


def singleton(home, check=False):
    file = (home / "service.lock").open("a+b")
    if not check:
        return locked(file)
    try:
        with locked(file):
            return False
    except OSError:
        return True
    finally:
        file.close()


def service(action, home):
    def run(*argv, optional=False):
        try:
            subprocess.run(argv, check=not optional, shell=False, **adapters.console_options())
        except subprocess.CalledProcessError:
            raise ClientError("Service command failed. Check user session and installation.") from None

    install = action == "install"
    remove = action == "uninstall"
    if not install and singleton(home, check=True):
        (home / "stop").touch()
        for _ in range(100):
            if not singleton(home, check=True):
                break
            time.sleep(1)
        else:
            raise ClientError("Worker still stopping. Inspect child processes before retrying.")
        if not remove:
            return
    if install and not (home / "config.json").exists():
        raise ClientError("Configure the worker first.")
    command = service_command()
    if sys.platform == "win32":
        name = "AgentDesk Worker " + os.getlogin()
        if install:
            run("schtasks.exe", "/Create", "/TN", name, "/SC", "ONLOGON", "/IT",
                "/RL", "LIMITED", "/TR", subprocess.list2cmdline(command), "/F")
            run("schtasks.exe", "/Run", "/TN", name)
        else:
            run("schtasks.exe", "/End", "/TN", name, optional=remove)
            if remove:
                run("schtasks.exe", "/Delete", "/TN", name, "/F")
    elif sys.platform == "darwin":
        label = "com.agentdesk.worker"
        domain = f"gui/{os.getuid()}"
        file = Path.home() / "Library/LaunchAgents" / (label+".plist")
        if install:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(plistlib.dumps(dict(Label=label, ProgramArguments=command, RunAtLoad=True,
                                                  KeepAlive=dict(SuccessfulExit=False))))
            run("launchctl", "bootstrap", domain, str(file))
        else:
            run("launchctl", "bootout", domain+"/"+label, optional=remove)
            if remove:
                file.unlink(missing_ok=True)
    elif sys.platform == "linux":
        file = Path.home() / ".config/systemd/user/agentdesk-worker.service"
        if install:
            file.parent.mkdir(parents=True, exist_ok=True)
            exe = sys.executable.replace("%", "%%").replace('"', '\\"')
            file.write_text('[Unit]\nDescription=AgentDesk Worker\n[Service]\n'
                            f'ExecStart="{exe}" -I -m agentdesk.cli worker run\n'
                            'Restart=on-failure\n[Install]\nWantedBy=default.target\n')
            run("systemctl", "--user", "daemon-reload")
            run("systemctl", "--user", "enable", "--now", file.name)
        elif remove:
            run("systemctl", "--user", "disable", "--now", file.name)
            file.unlink(missing_ok=True)
            run("systemctl", "--user", "daemon-reload")
        else:
            run("systemctl", "--user", "stop", file.name)
    else:
        raise ClientError("Unsupported service manager.")
