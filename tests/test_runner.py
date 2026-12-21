"""Unit tests for `kemu_src/runner.py`."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from kemu_src.db_config import EnvSection
from kemu_src.runner import (
    RunError,
    RunTask,
    build_exec_command,
    run_script,
    strip_ansi,
    terminate_active_processes,
)


def _env(
    *,
    bsub: bool = False,
    queues: list[str] | None = None,
    bsub_opts: list[str] | None = None,
) -> EnvSection:
    return EnvSection(
        emu_root=Path("/emu"),
        bsub=bsub,
        queues=queues or [],
        bsub_opts=bsub_opts or [],
    )


class TestRunner(unittest.TestCase):
    """Test local tcsh -f execution, LSF bsub command generation, and `--gen-only`."""

    def test_build_exec_command_local_tcsh(self) -> None:
        script = Path("/tmp/work/build.csh")
        cmd = build_exec_command(script, _env(bsub=False), job_name="ignored", log_path=Path("/tmp/x.log"))
        self.assertEqual(cmd, ["tcsh", "-f", "/tmp/work/build.csh"])
        task = RunTask(name="build", script_path=script)
        self.assertEqual(task.name, "build")

    def test_build_exec_command_lsf_single_and_multi_queue_and_shlex_opts(self) -> None:
        script = Path("/tmp/work/ixcom_build.csh")
        log = Path("/tmp/work/ixcom.lsf.log")

        # 0 queues
        cmd0 = build_exec_command(script, _env(bsub=True), job_name="job0", log_path=log)
        self.assertEqual(
            cmd0,
            ["bsub", "-K", "-J", "job0", "-oo", str(log), "tcsh", "-f", str(script)],
        )

        # 1 queue
        cmd1 = build_exec_command(
            script,
            _env(bsub=True, queues=["verif_r8"], bsub_opts=['-R "rusage[mem=32000]"']),
            job_name="job1",
            log_path=log,
        )
        self.assertEqual(
            cmd1,
            [
                "bsub",
                "-K",
                "-q",
                "verif_r8",
                "-J",
                "job1",
                "-oo",
                str(log),
                "-R",
                "rusage[mem=32000]",
                "tcsh",
                "-f",
                str(script),
            ],
        )

        # Multi-queue LSF native syntax: `-q "verif_r8 design_r8"`
        cmd2 = build_exec_command(
            script,
            _env(bsub=True, queues=["verif_r8", "design_r8"]),
        )
        self.assertEqual(
            cmd2, ["bsub", "-K", "-q", "verif_r8 design_r8", "tcsh", "-f", str(script)]
        )

    def test_build_exec_command_lsf_interactive_and_invalid_opts(self) -> None:
        script = Path("/tmp/work/sim.csh")
        log = Path("/tmp/work/sim.lsf.log")

        # Interactive flag skips -K and -oo
        cmd = build_exec_command(
            script,
            _env(bsub=True, queues=["verif_r8"], bsub_opts=["-Is"]),
            job_name="sim_s1",
            log_path=log,
        )
        self.assertEqual(
            cmd, ["bsub", "-q", "verif_r8", "-J", "sim_s1", "-Is", "tcsh", "-f", str(script)]
        )
        self.assertNotIn("-K", cmd)
        self.assertNotIn("-oo", cmd)

        with self.assertRaisesRegex(RunError, "Cannot combine '-K' with interactive"):
            build_exec_command(script, _env(bsub=True, bsub_opts=["-K", "-Is"]))

        with self.assertRaisesRegex(RunError, "Do not specify '-q'"):
            build_exec_command(script, _env(bsub=True, queues=["q1"], bsub_opts=["-q q2"]))

        with self.assertRaisesRegex(RunError, "Invalid quoting"):
            build_exec_command(script, _env(bsub=True, bsub_opts=['-R "unclosed']))

        with self.assertRaisesRegex(RunError, "must be non-empty without whitespace"):
            build_exec_command(script, _env(bsub=True, queues=["bad queue"]))

        with self.assertRaisesRegex(RunError, "must not be empty"):
            build_exec_command(script, _env(bsub=True, bsub_opts=["   "]))

        for bad_opt in ("''", '""', '"   "', '-R ""'):
            with self.subTest(bad_opt=bad_opt):
                with self.assertRaisesRegex(RunError, "must not contain empty tokens"):
                    build_exec_command(script, _env(bsub=True, bsub_opts=[bad_opt]))

        with self.assertRaisesRegex(RunError, "Do not specify '-J'"):
            build_exec_command(script, _env(bsub=True, bsub_opts=["-J other"]), job_name="sim_s1")

        for flag_opt in ("-oo /tmp/u.log", "-o /tmp/u.log"):
            with self.subTest(flag_opt=flag_opt):
                with self.assertRaisesRegex(RunError, "Do not specify '-o' or '-oo'"):
                    build_exec_command(
                        script, _env(bsub=True, bsub_opts=[flag_opt]), log_path=log
                    )

    def test_gen_only_skips_execution_local_and_lsf(self) -> None:
        invoked: list[list[str]] = []

        def fake_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
            invoked.append(cmd)
            return 0

        missing_script = Path("/tmp/nonexistent/script.csh")
        res = run_script(missing_script, _env(bsub=False), gen_only=True, executor=fake_exec)
        self.assertTrue(res.skipped)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.command, ("tcsh", "-f", str(missing_script)))

        res_lsf = run_script(
            missing_script,
            _env(bsub=True, queues=["q1"]),
            job_name="gen_job",
            log_path=Path("/tmp/nonexistent/gen.log"),
            gen_only=True,
            executor=fake_exec,
        )
        self.assertEqual(invoked, [])
        self.assertTrue(res_lsf.skipped)
        self.assertEqual(res_lsf.returncode, 0)
        self.assertEqual(
            res_lsf.command,
            (
                "bsub",
                "-K",
                "-q",
                "q1",
                "-J",
                "gen_job",
                "-oo",
                "/tmp/nonexistent/gen.log",
                "tcsh",
                "-f",
                str(missing_script),
            ),
        )

    def test_run_script_real_tcsh_success_log_and_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Poison HOME/.cshrc with out-of-range argv to verify `tcsh -f` isolates user startup files
            (root / ".cshrc").write_text("echo $argv[99]\nexit 99\n", encoding="utf-8")
            ok_script = root / "ok.csh"
            ok_script.write_text("#!/usr/bin/env tcsh\necho hello_kemu\nexit 0\n", encoding="utf-8")
            log_path = root / "logs" / "ok.log"

            with mock.patch.dict(os.environ, {"HOME": str(root)}):
                res = run_script(ok_script, _env(bsub=False), cwd=root, log_path=log_path)
            self.assertFalse(res.skipped)
            self.assertEqual(res.returncode, 0)
            self.assertIn("hello_kemu", log_path.read_text(encoding="utf-8"))

            fail_script = root / "fail.csh"
            fail_script.write_text("#!/usr/bin/env tcsh\necho failing_now\nexit 7\n", encoding="utf-8")
            fail_log = root / "logs" / "fail.log"
            with self.assertRaises(RunError) as ctx:
                run_script(fail_script, _env(bsub=False), cwd=root, log_path=fail_log)
            self.assertIn("exited with status 7", str(ctx.exception))
            self.assertIn(f"(log: {fail_log})", str(ctx.exception))
            self.assertEqual(len(ctx.exception.failures), 1)
            self.assertEqual(ctx.exception.failures[0].returncode, 7)
            self.assertIn("failing_now", fail_log.read_text(encoding="utf-8"))

            # Relative script_path & log_path resolve against custom cwd in local, LSF, and gen_only modes
            rel_script = root / "sub" / "rel.csh"
            rel_script.parent.mkdir(parents=True)
            rel_script.write_text("#!/usr/bin/env tcsh\npwd\necho rel_ok\nexit 0\n", encoding="utf-8")
            rel_log = Path("rel_logs") / "out.log"
            rel_res = run_script(Path("sub/rel.csh"), _env(bsub=False), cwd=root, log_path=rel_log)
            self.assertEqual(rel_res.script_path, rel_script)
            self.assertEqual(rel_res.log_path, root / rel_log)
            self.assertEqual(rel_res.command, ("tcsh", "-f", str(rel_script)))
            self.assertIn("rel_ok", (root / rel_log).read_text(encoding="utf-8"))

            captured_lsf: list[tuple[list[str], Path | None, Path | None]] = []

            def spy_lsf(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                captured_lsf.append((cmd, cwd, capture_log))
                return 0

            lsf_res = run_script(
                Path("sub/rel.csh"),
                _env(bsub=True),
                cwd=root,
                log_path=Path("rel_logs/lsf.log"),
                executor=spy_lsf,
            )
            self.assertEqual(lsf_res.script_path, rel_script)
            self.assertEqual(lsf_res.log_path, root / "rel_logs" / "lsf.log")
            self.assertIn(str(root / "rel_logs" / "lsf.log"), captured_lsf[0][0])
            self.assertEqual(captured_lsf[0][1], root)
            self.assertIsNone(captured_lsf[0][2])

            gen_res = run_script(
                Path("sub/rel.csh"),
                _env(bsub=True),
                cwd=root,
                log_path=Path("rel_logs/gen.log"),
                gen_only=True,
            )
            self.assertTrue(gen_res.skipped)
            self.assertEqual(gen_res.script_path, rel_script)
            self.assertEqual(gen_res.log_path, root / "rel_logs" / "gen.log")
            self.assertEqual(gen_res.command[-1], str(rel_script))

    def test_run_script_missing_script_cwd_or_binary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "ok.csh"
            script.write_text("#!/usr/bin/env tcsh\nexit 0\n", encoding="utf-8")

            with self.assertRaisesRegex(RunError, "Script not found"):
                run_script(root / "missing.csh", _env())

            with self.assertRaisesRegex(RunError, "Working directory not found"):
                run_script(script, _env(), cwd=root / "no_such_dir")

            def raise_fnf(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                raise FileNotFoundError("bsub: No such file or directory")

            with self.assertRaisesRegex(RunError, "Failed to launch"):
                run_script(script, _env(bsub=True), executor=raise_fnf)

    def test_lsf_batch_log_avoids_python_capture_race(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "job.csh"
            script.write_text("#!/usr/bin/env tcsh\nexit 0\n", encoding="utf-8")

            recorded_captures: list[Path | None] = []

            def spy_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                recorded_captures.append(capture_log)
                return 0

            batch_log = root / "lsf_logs" / "batch.log"
            run_script(script, _env(bsub=True), log_path=batch_log, executor=spy_exec)
            self.assertTrue(batch_log.parent.is_dir())
            self.assertIsNone(recorded_captures[0])

            interactive_log = root / "lsf_logs" / "interactive.log"
            run_script(
                script,
                _env(bsub=True, bsub_opts=["-Is"]),
                log_path=interactive_log,
                executor=spy_exec,
            )
            self.assertEqual(recorded_captures[1], interactive_log)

            blocked_parent = root / "not_a_dir"
            blocked_parent.write_text("x", encoding="utf-8")
            with self.assertRaisesRegex(RunError, "Failed to prepare log directory"):
                run_script(
                    script,
                    _env(bsub=True),
                    log_path=blocked_parent / "batch.log",
                    executor=spy_exec,
                )

            with mock.patch.object(Path, "mkdir", side_effect=PermissionError("permission denied")):
                with self.assertRaisesRegex(RunError, "Failed to prepare log directory"):
                    run_script(
                        script,
                        _env(bsub=True),
                        log_path=root / "denied" / "batch.log",
                        executor=spy_exec,
                    )

    def test_run_script_strips_ansi_escape_codes_from_run_log(self) -> None:
        self.assertEqual(
            strip_ansi("\x1b[0m\x1b[0mLoading cadence/wxe/2508.s003"),
            "Loading cadence/wxe/2508.s003",
        )
        self.assertEqual(strip_ansi("\x1b[31;1mError!\x1b[0m"), "Error!")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "ansi.csh"
            script.write_text(
                "#!/usr/bin/env tcsh\n"
                "printf '\\033[0m\\033[0mLoading cadence/wxe/2508.s003\\n'\n"
                "printf '\\033[31;1m// Log started\\033[0m\\r\\n'\n"
                "exit 0\n",
                encoding="utf-8",
            )
            log_path = root / "ansi.run.log"
            res = run_script(script, _env(bsub=False), cwd=root, log_path=log_path)
            self.assertEqual(res.returncode, 0)
            content = log_path.read_text(encoding="utf-8")
            self.assertNotIn("\x1b", content)
            self.assertNotIn("\r", content)
            self.assertEqual(content, "Loading cadence/wxe/2508.s003\n// Log started\n")

    def test_terminate_active_processes_kills_process_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pid_file = root / "child.pid"
            script = root / "sleep_group.csh"
            script.write_text(
                "#!/usr/bin/env tcsh\n"
                f"/bin/sh -c 'sleep 30 & echo $! > \"{pid_file}\"; wait'\n",
                encoding="utf-8",
            )
            log_path = root / "sleep_group.run.log"
            results: list[object] = []

            def _worker() -> None:
                results.append(
                    run_script(script, _env(bsub=False), cwd=root, log_path=log_path, check=False)
                )

            thread = threading.Thread(target=_worker, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 3.0
                child_pid = 0
                while time.monotonic() < deadline:
                    if pid_file.is_file():
                        raw = pid_file.read_text(encoding="utf-8").strip()
                        if raw.isdigit():
                            child_pid = int(raw)
                            break
                    time.sleep(0.02)
                self.assertGreater(child_pid, 0, "Grandchild process did not write its PID")

                def _is_alive(pid: int) -> bool:
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        return False
                    stat_path = Path(f"/proc/{pid}/stat")
                    if stat_path.is_file():
                        try:
                            after_comm = (
                                stat_path.read_text(encoding="utf-8").rsplit(")", 1)[-1].split()
                            )
                            if after_comm and after_comm[0] in {"Z", "X"}:
                                return False
                        except OSError:
                            return False
                    return True

                self.assertTrue(_is_alive(child_pid), "Grandchild process should be running")

                terminate_active_processes(grace_seconds=0.5)
                thread.join(timeout=3.0)
                self.assertFalse(thread.is_alive(), "Runner thread did not exit after termination")

                dead = False
                reap_deadline = time.monotonic() + 1.0
                while time.monotonic() < reap_deadline:
                    if not _is_alive(child_pid):
                        dead = True
                        break
                    time.sleep(0.02)
                self.assertTrue(dead, f"Grandchild PID {child_pid} survived terminate_active_processes")
                self.assertEqual(len(results), 1)
                self.assertNotEqual(getattr(results[0], "returncode", 0), 0)
            finally:
                terminate_active_processes(grace_seconds=0.2)
                thread.join(timeout=1.0)

    def test_terminate_active_processes_kills_sigterm_ignoring_grandchild_after_leader_exits(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pid_file = root / "gp.pid"
            script = root / "ignore_term.csh"
            script.write_text(
                "#!/usr/bin/env tcsh\n"
                f"/bin/sh -c 'trap \"\" TERM; sleep 30 & echo $! > \"{pid_file}\"; wait'\n",
                encoding="utf-8",
            )
            log_path = root / "ignore_term.run.log"
            results: list[object] = []

            def _worker() -> None:
                results.append(
                    run_script(script, _env(bsub=False), cwd=root, log_path=log_path, check=False)
                )

            def _is_alive(pid: int) -> bool:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    return False
                stat_path = Path(f"/proc/{pid}/stat")
                if stat_path.is_file():
                    try:
                        after_comm = (
                            stat_path.read_text(encoding="utf-8").rsplit(")", 1)[-1].split()
                        )
                        if after_comm and after_comm[0] in {"Z", "X"}:
                            return False
                    except OSError:
                        return False
                return True

            thread = threading.Thread(target=_worker, daemon=True)
            thread.start()
            child_pid = 0
            try:
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    if pid_file.is_file():
                        raw = pid_file.read_text(encoding="utf-8").strip()
                        if raw.isdigit():
                            child_pid = int(raw)
                            break
                    time.sleep(0.02)
                self.assertGreater(child_pid, 0, "SIGTERM-ignoring grandchild did not write PID")
                self.assertTrue(_is_alive(child_pid), "Grandchild should be running")

                terminate_active_processes(grace_seconds=0.2)
                thread.join(timeout=3.0)
                self.assertFalse(
                    thread.is_alive(),
                    "Runner thread hung on stdout pipe after leader exited",
                )

                dead = False
                reap_deadline = time.monotonic() + 1.0
                while time.monotonic() < reap_deadline:
                    if not _is_alive(child_pid):
                        dead = True
                        break
                    time.sleep(0.02)
                self.assertTrue(
                    dead,
                    f"SIGTERM-ignoring grandchild PID {child_pid} survived SIGKILL",
                )
                self.assertEqual(len(results), 1)
            finally:
                terminate_active_processes(grace_seconds=0.1)
                thread.join(timeout=1.0)
                if child_pid > 0 and _is_alive(child_pid):
                    try:
                        os.kill(child_pid, 9)
                    except OSError:
                        pass

            # Verify interactive=True keeps direct terminal attachment (no stdin/process_group/PIPE)
            ok_script = root / "interactive_ok.csh"
            ok_script.write_text("#!/usr/bin/env tcsh\nexit 0\n", encoding="utf-8")
            fake_proc = mock.Mock()
            fake_proc.pid = 424242
            fake_proc.stdout = None
            fake_proc.wait.return_value = 0
            with mock.patch("kemu_src.runner.subprocess.Popen", return_value=fake_proc) as mock_popen:
                res_int = run_script(
                    ok_script,
                    _env(bsub=False),
                    cwd=root,
                    log_path=root / "unused.run.log",
                    interactive=True,
                )
            self.assertEqual(res_int.returncode, 0)
            self.assertIsNone(res_int.log_path)
            mock_popen.assert_called_once_with(["tcsh", "-f", str(ok_script)], cwd=root)


if __name__ == "__main__":
    unittest.main()
