"""Real Windows worker smoke test (run on Windows host with pythonw/OMP/Codex).

Usage on Windows:
    python tests/windows_smoke.py
"""
import os
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from agentdesk import adapters, worker_service


def visible_windows_for_pid(pid):
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        win_pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
        if win_pid.value == pid:
            found.append(hwnd)
        return True

    user32.EnumWindows(callback, 0)
    return found


def main():
    if os.name != "nt":
        print("SKIP: windows_smoke.py must be run on Windows (os.name == 'nt').")
        return 0

    cmd = worker_service.service_command()
    assert Path(cmd[0]).name.lower() in ("pythonw.exe", "python.exe"), cmd
    print("OK: service_command =", cmd)

    opts = adapters.console_options()
    assert opts.get("creationflags") == subprocess.CREATE_NO_WINDOW, opts
    print("OK: console_options =", opts)

    # Verify invisible child process + safe process tree stop
    proc = subprocess.Popen(
        ["cmd.exe", "/c", "ping -n 10 127.0.0.1 >nul"],
        shell=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **opts,
    )
    time.sleep(0.5)
    windows = visible_windows_for_pid(proc.pid)
    adapters.terminate(proc)
    assert not windows, f"Visible window detected for hidden child process: {windows}"
    assert proc.poll() is not None, "Child process still alive after terminate()"
    print("OK: hidden child process had no visible window and terminated cleanly")

    # Verify ZIP validation
    with tempfile.TemporaryDirectory() as tmp:
        good = Path(tmp) / "delivery.zip"
        with zipfile.ZipFile(good, "w") as zf:
            zf.writestr("report.txt", "smoke ok")
        adapters.verify_zip_file(good)
    print("OK: verify_zip_file passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
