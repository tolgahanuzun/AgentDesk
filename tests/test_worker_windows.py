import io
import os
import subprocess
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest import mock

from agentdesk import adapters, worker, worker_service


class WindowsWorkerPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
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

    def test_terminate_windows_nonzero_taskkill_never_succeeds_on_parent_exit(self):
        # Parent already exited (poll() == 0), but child/grandchild may still be alive.
        proc = mock.Mock()
        proc.pid = 4242
        proc.poll.return_value = 0

        with mock.patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}), \
                mock.patch.object(adapters, "console_options", return_value={}), \
                mock.patch.object(adapters.subprocess, "run", return_value=mock.Mock(returncode=128, args=["taskkill"])):
            with self.assertRaises(adapters.TerminationUnconfirmed):
                adapters.terminate(proc, windows=True, job=None)

    def test_terminate_windows_job_runs_even_after_parent_exits(self):
        proc = mock.Mock()
        proc.pid = 4242
        proc.poll.return_value = 0
        proc.wait.return_value = 0
        job = mock.Mock()

        adapters.terminate(proc, windows=True, job=job)
        job.terminate_and_verify.assert_called_once()
        proc.wait.assert_called_once_with(timeout=10)

    def test_terminate_windows_job_raises_when_child_remains_alive(self):
        proc = mock.Mock()
        proc.pid = 4242
        proc.poll.return_value = 0
        job = mock.Mock()
        job.terminate_and_verify.side_effect = adapters.TerminationUnconfirmed("child alive")

        with self.assertRaises(adapters.TerminationUnconfirmed):
            adapters.terminate(proc, windows=True, job=job)

    def test_unconfirmed_termination_reports_blocked_keeps_lock_and_blocks_next_job(self):
        ws = self.root / "ws"
        ws.mkdir()
        home = self.root / "home"
        home.mkdir()

        calls = []

        class FakeAPI:
            def call(self, path, data=None, lease=None, file=None, content=None):
                calls.append((path, data))
                if path.endswith("claim/"):
                    return {
                        "lease": "lease-1",
                        "snapshot": {
                            "project": "demo",
                            "account": "bot",
                            "workspace": worker.fingerprint(ws.resolve()),
                            "model": "gpt-5.4",
                            "tool": "codex",
                            "effort": "high",
                        },
                        "task": {"id": 1, "title": "t"},
                    }
                return {"ok": True}

        config = {
            "url": "https://example.invalid",
            "interval": 60,
            "concurrency": 1,
            "profiles": {"bot": {"tool": "codex", "executable": str(self.exe_posix), "model": "gpt-5.4", "effort": "high"}},
            "workspaces": {"demo": {"path": str(ws), "profiles": ["bot"], "artifacts": []}},
        }
        offer = {
            "id": str(uuid.uuid4()),
            "project": "demo",
            "account": "bot",
            "workspace": worker.fingerprint(ws.resolve()),
            "model": "gpt-5.4",
            "tool": "codex",
            "effort": "high",
        }
        with mock.patch.object(worker, "HOME", home), \
                mock.patch.object(adapters, "probe", return_value=True), \
                mock.patch.object(adapters, "execute", side_effect=adapters.TerminationUnconfirmed("child alive")):
            sup = worker.Supervisor(config, FakeAPI())
            with self.assertRaises(adapters.TerminationUnconfirmed):
                sup.run_one(offer)

            # Workspace lock must remain in place
            lock = home / ("busy-" + worker.fingerprint(ws.resolve()))
            self.assertTrue(lock.exists())

            # Server must have received blocked finish
            finishes = [data for path, data in calls if path.endswith("finish/")]
            self.assertEqual(len(finishes), 1)
            self.assertEqual(finishes[0]["state"], "blocked")

            # A second job for the same workspace must not start while lock is held
            before_count = len(calls)
            sup.run_one(dict(offer, id=str(uuid.uuid4())))
            self.assertEqual(len(calls), before_count)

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

    def test_verify_zip_rejects_encrypted_unsupported_oversized_too_many_and_timeout(self):
        # Valid ZIP
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("report.txt", "ok")
        good_bytes = buf.getvalue()
        adapters.verify_zip_bytes(good_bytes)

        # Empty ZIP
        ebuf = io.BytesIO()
        with zipfile.ZipFile(ebuf, "w"):
            pass
        with self.assertRaises(adapters.Blocked):
            adapters.verify_zip_bytes(ebuf.getvalue())

        # Corrupt ZIP
        with self.assertRaises(adapters.Blocked):
            adapters.verify_zip_bytes(b"not a zip")

        # Encrypted entry (flag_bits & 0x1)
        enc_buf = io.BytesIO()
        with zipfile.ZipFile(enc_buf, "w") as zf:
            zf.writestr("secret.txt", "hello")
        raw = bytearray(enc_buf.getvalue())
        # Flip general purpose bit 0 in local header (offset 6) and central directory
        raw[6] |= 0x01
        cd_pos = raw.find(b"PK\x01\x02")
        raw[cd_pos + 8] |= 0x01
        with self.assertRaises(adapters.Blocked):
            adapters.verify_zip_bytes(bytes(raw))

        # Unsupported compression (BZIP2)
        bz_buf = io.BytesIO()
        with zipfile.ZipFile(bz_buf, "w", compression=zipfile.ZIP_BZIP2) as zf:
            zf.writestr("a.txt", "hello")
        with self.assertRaises(adapters.Blocked):
            adapters.verify_zip_bytes(bz_buf.getvalue())

        # Too many entries
        many_buf = io.BytesIO()
        with zipfile.ZipFile(many_buf, "w") as zf:
            for i in range(6):
                zf.writestr(f"f{i}.txt", "x")
        with self.assertRaises(adapters.Blocked):
            adapters.verify_zip_bytes(many_buf.getvalue(), max_entries=5)

        # Uncompressed size limit exceeded
        big_buf = io.BytesIO()
        with zipfile.ZipFile(big_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("big.txt", "A" * 4096)
        with self.assertRaises(adapters.Blocked):
            adapters.verify_zip_bytes(big_buf.getvalue(), max_uncompressed=1024)

        # Validation time budget exceeded
        with self.assertRaises(adapters.Blocked):
            adapters.verify_zip_bytes(good_bytes, timeout=-1.0)

    def test_single_pass_read_artifact_uploads_exact_verified_bytes(self):
        art = self.root / "delivery.zip"
        with zipfile.ZipFile(art, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("report.txt", "verified-payload")
        verified = worker.read_artifact(art)

        # Mutate file on disk after verification; Transport.call with content= must upload verified bytes
        art.write_bytes(b"corrupted-after-check")
        transport = worker.Transport("https://example.invalid", "aw_" + "a" * 43)
        sent = {}

        def fake_request(method, path, data=None, stream=None, headers=None):
            sent["stream"] = stream
            sent["headers"] = headers
            return {"ok": True}

        with mock.patch.object(transport, "_request", side_effect=fake_request):
            transport.call("run/artifact/", lease="lease-1", file=art, content=verified)
        self.assertEqual(sent["stream"], verified)

    def test_launch_contained_windows_assigns_job_before_agent_argv_released(self):
        events = []

        class FakeJob:
            def assign(self, proc):
                events.append(("assign", proc))

            def close(self):
                events.append(("close",))

        fake_proc = mock.Mock()
        with mock.patch.object(adapters, "console_options", return_value={}), \
                mock.patch.object(adapters.subprocess, "Popen", side_effect=lambda argv, **kw: (events.append(("popen", argv)), fake_proc)[1]):
            proc, job, preamble = adapters.launch_contained(
                ["C:\\bin\\codex.exe", "--version"], self.root, {}, windows=True, job_factory=FakeJob
            )
        self.assertIs(proc, fake_proc)
        self.assertIsInstance(job, FakeJob)
        # Launcher Popen must NOT contain agent argv; agent argv is only in preamble after job.assign()
        self.assertEqual(events[0][0], "popen")
        self.assertNotIn("C:\\bin\\codex.exe", events[0][1])
        self.assertEqual(events[1], ("assign", fake_proc))
        self.assertEqual(preamble.decode("utf8").strip(), '["C:\\\\bin\\\\codex.exe", "--version"]')

    def test_launch_contained_windows_cleans_up_and_raises_on_assign_failure(self):
        closed = []

        class FailingJob:
            def assign(self, proc):
                raise OSError("assign failed")

            def close(self):
                closed.append(True)

        fake_proc = mock.Mock()
        with mock.patch.object(adapters, "console_options", return_value={}), \
                mock.patch.object(adapters.subprocess, "Popen", return_value=fake_proc), \
                mock.patch.object(adapters, "terminate") as term_mock:
            with self.assertRaises(adapters.TerminationUnconfirmed):
                adapters.launch_contained(["C:\\bin\\codex.exe"], self.root, {}, windows=True, job_factory=FailingJob)
        term_mock.assert_called_once_with(fake_proc, windows=True)
        self.assertEqual(closed, [True])
