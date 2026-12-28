"""Real Windows worker smoke test (run on Windows host with pythonw/OMP/Codex).

Usage on Windows:
    python tests/windows_smoke.py
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from agentdesk import adapters, worker, worker_service


def visible_windows_for_pid(pid):
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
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


def is_pid_alive(pid):
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        return bool(k32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == STILL_ACTIVE
    finally:
        k32.CloseHandle(handle)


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

    # Verify launch_contained + real child/grandchild PIDs: parent exits while grandchild stays alive,
    # then terminate(proc, job=job) stops both and neither PID remains alive.
    with tempfile.TemporaryDirectory() as tmp:
        pid_file = Path(tmp) / "pids.json"
        child_code = (
            "import json, os, subprocess, sys; "
            f"g = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(30)'], "
            "creationflags=subprocess.CREATE_NO_WINDOW); "
            f"open({str(pid_file)!r}, 'w').write(json.dumps({{'child': os.getpid(), 'grandchild': g.pid}})); "
            "os._exit(0)"
        )
        proc, job, preamble = adapters.launch_contained(
            [sys.executable, "-I", "-c", child_code], Path(tmp), os.environ.copy()
        )
        proc.stdin.write(preamble)
        proc.stdin.flush()
        proc.stdin.close()

        deadline = time.monotonic() + 5.0
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert pid_file.exists(), "Child did not record PIDs"
        pids = json.loads(pid_file.read_text(encoding="utf8"))
        child_pid, grandchild_pid = pids["child"], pids["grandchild"]
        windows = visible_windows_for_pid(child_pid) + visible_windows_for_pid(grandchild_pid)
        assert not windows, f"Visible window detected: {windows}"
        assert is_pid_alive(grandchild_pid), f"Grandchild {grandchild_pid} was not alive before stop"

        adapters.terminate(proc, job=job)
        assert not is_pid_alive(child_pid), f"Child {child_pid} still alive after terminate()"
        assert not is_pid_alive(grandchild_pid), f"Grandchild {grandchild_pid} still alive after terminate()"
        print(f"OK: child={child_pid} grandchild={grandchild_pid} hidden and verified dead")

        # Verify ZIP validation (valid + oversized)
        good = Path(tmp) / "delivery.zip"
        with zipfile.ZipFile(good, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("report.txt", "smoke ok")
        content = worker.read_artifact(good)
        assert content, "read_artifact returned empty bytes"

        big_buf = io.BytesIO()
        with zipfile.ZipFile(big_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("big.txt", "A" * 4096)
        try:
            adapters.verify_zip_bytes(big_buf.getvalue(), max_uncompressed=1024)
            raise AssertionError("Oversized ZIP was not rejected")
        except adapters.Blocked:
            pass
    print("OK: ZIP validation passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
