import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from agentdesk import adapters, worker_service


class WindowsWorkerPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.exe_posix = self.root / "codex"
        self.exe_posix.write_text("#!/bin/sh\n", encoding="utf8")
        self.exe_posix.chmod(0o755)
        self.exe_win = self.root / "codex.exe"
        self.exe_win.write_bytes(b"MZ")
        self.exe_win.chmod(0o755)
        self.omp_win = self.root / "omp.exe"
        self.omp_win.write_bytes(b"MZ")
        self.omp_win.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def test_codex_command_posix_and_windows(self):
        posix_cmd = adapters.command(
            {"tool": "codex", "executable": str(self.exe_posix), "model": "gpt-5.4", "effort": "high"},
            windows=False,
        )
        self.assertEqual(posix_cmd[1:4], ["--ask-for-approval", "never", "exec"])
        self.assertIn("--sandbox", posix_cmd)
        self.assertIn("workspace-write", posix_cmd)
        self.assertNotIn('windows.sandbox="unelevated"', posix_cmd)

        win_cmd = adapters.command(
            {"tool": "codex", "executable": str(self.exe_win), "model": "gpt-5.4", "effort": "high"},
            windows=True,
        )
        self.assertEqual(win_cmd[1:4], ["--ask-for-approval", "never", "exec"])
        self.assertIn("--sandbox", win_cmd)
        self.assertIn("workspace-write", win_cmd)
        self.assertIn('windows.sandbox="unelevated"', win_cmd)

        with self.assertRaises(adapters.Blocked):
            adapters.command(
                {"tool": "codex", "executable": str(self.exe_posix), "model": "gpt-5.4", "effort": "high"},
                windows=True,
            )

    def test_omp_command_temporary_yolo_only_on_windows(self):
        posix_cmd = adapters.command(
            {"tool": "omp", "executable": str(self.exe_posix), "model": "openai/gpt-5", "effort": "medium"},
            windows=False,
        )
        self.assertEqual(posix_cmd[-2:], ["--approval-mode", "always-ask"])

        win_cmd = adapters.command(
            {"tool": "omp", "executable": str(self.omp_win), "model": "openai/gpt-5", "effort": "medium"},
            windows=True,
        )
        self.assertEqual(win_cmd[-2:], ["--approval-mode", "yolo"])

    def test_codex_probe_checks_top_and_exec_help(self):
        calls = []

        def fake_check_output(argv, **kwargs):
            calls.append(argv)
            if argv[1:] == ["--help"]:
                return b"  -a, --ask-for-approval <POLICY>\n"
            if argv[1:] == ["exec", "--help"]:
                return b"  --ephemeral\n  --json\n  --sandbox <MODE>\n"
            return b""

        with mock.patch.object(adapters, "environment", return_value={}), \
                mock.patch.object(adapters.subprocess, "check_output", side_effect=fake_check_output):
            ok = adapters.probe(
                {"tool": "codex", "executable": str(self.exe_posix), "model": "gpt-5.4", "effort": "low"},
                windows=False,
            )
        self.assertTrue(ok)
        self.assertEqual(len(calls), 2)

    def test_console_options_platform_based(self):
        self.assertEqual(adapters.console_options(windows=False), {})

        class FakeStartup:
            dwFlags = 0
            wShowWindow = 0

        with mock.patch.object(adapters.subprocess, "STARTUPINFO", FakeStartup, create=True), \
                mock.patch.object(adapters.subprocess, "STARTF_USESHOWWINDOW", 1, create=True), \
                mock.patch.object(adapters.subprocess, "SW_HIDE", 0, create=True), \
                mock.patch.object(adapters.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
            opts = adapters.console_options(windows=True)
        self.assertEqual(opts["creationflags"], 0x08000000)
        self.assertEqual(opts["startupinfo"].dwFlags, 1)
        self.assertEqual(opts["startupinfo"].wShowWindow, 0)

    def test_terminate_windows_tolerates_already_exited_process(self):
        proc = mock.Mock()
        proc.pid = 4242
        proc.poll.side_effect = [None, 0]
        proc.wait.return_value = 0

        with mock.patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}), \
                mock.patch.object(adapters, "console_options", return_value={}), \
                mock.patch.object(adapters.subprocess, "run", return_value=mock.Mock(returncode=128, args=["taskkill"])) as run_mock:
            adapters.terminate(proc, windows=True)
        run_mock.assert_called_once()
        proc.wait.assert_called_once_with(timeout=10)

    def test_terminate_windows_raises_if_process_remains_alive(self):
        proc = mock.Mock()
        proc.pid = 4242
        proc.poll.return_value = None
        proc.wait.side_effect = subprocess.TimeoutExpired("taskkill", 2)

        with mock.patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}), \
                mock.patch.object(adapters, "console_options", return_value={}), \
                mock.patch.object(adapters.subprocess, "run", return_value=mock.Mock(returncode=1, args=["taskkill"])):
            with self.assertRaises(subprocess.CalledProcessError):
                adapters.terminate(proc, windows=True)

    def test_service_command_prefers_pythonw_on_windows(self):
        py = self.root / "python.exe"
        pyw = self.root / "pythonw.exe"
        py.write_bytes(b"")
        pyw.write_bytes(b"")

        win_cmd = worker_service.service_command(executable=str(py), platform_name="win32")
        self.assertEqual(win_cmd[0], str(pyw))
        self.assertEqual(win_cmd[1:], ["-I", "-m", "agentdesk.cli", "worker", "run"])

        posix_cmd = worker_service.service_command(executable=str(py), platform_name="darwin")
        self.assertEqual(posix_cmd[0], str(py))

    def test_verify_zip_file_accepts_valid_and_rejects_empty_or_corrupt(self):
        good = self.root / "delivery.zip"
        with zipfile.ZipFile(good, "w") as zf:
            zf.writestr("report.txt", "ok")
        adapters.verify_zip_file(good)

        empty = self.root / "empty.zip"
        with zipfile.ZipFile(empty, "w"):
            pass
        with self.assertRaises(adapters.Blocked):
            adapters.verify_zip_file(empty)

        corrupt = self.root / "corrupt.zip"
        corrupt.write_bytes(b"not a zip")
        with self.assertRaises(adapters.Blocked):
            adapters.verify_zip_file(corrupt)
