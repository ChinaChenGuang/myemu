"""Unit tests for `kemu_src/runner.py`."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from kemu_src.db_config import EnvSection
from kemu_src.runner import RunError, RunTask, build_exec_command, run_parallel, run_script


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
    """Test local tcsh execution, LSF bsub command generation, concurrency, and `--gen-only`."""

    def test_build_exec_command_local_tcsh(self) -> None:
        script = Path("/tmp/work/build.csh")
        cmd = build_exec_command(script, _env(bsub=False), job_name="ignored", log_path=Path("/tmp/x.log"))
        self.assertEqual(cmd, ["tcsh", "/tmp/work/build.csh"])

    def test_build_exec_command_lsf_single_and_multi_queue_and_shlex_opts(self) -> None:
        script = Path("/tmp/work/ixcom_build.csh")
        log = Path("/tmp/work/ixcom.lsf.log")

        # 0 queues
        cmd0 = build_exec_command(script, _env(bsub=True), job_name="job0", log_path=log)
        self.assertEqual(
            cmd0,
            ["bsub", "-K", "-J", "job0", "-oo", str(log), "tcsh", str(script)],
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
                str(script),
            ],
        )

        # Multi-queue LSF native syntax: `-q "verif_r8 design_r8"`
        cmd2 = build_exec_command(
            script,
            _env(bsub=True, queues=["verif_r8", "design_r8"]),
        )
        self.assertEqual(cmd2, ["bsub", "-K", "-q", "verif_r8 design_r8", "tcsh", str(script)])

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
        self.assertEqual(cmd, ["bsub", "-q", "verif_r8", "-J", "sim_s1", "-Is", "tcsh", str(script)])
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

    def test_gen_only_skips_execution_single_and_parallel(self) -> None:
        invoked: list[list[str]] = []

        def fake_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
            invoked.append(cmd)
            return 0

        missing_script = Path("/tmp/nonexistent/script.csh")
        res = run_script(missing_script, _env(bsub=False), gen_only=True, executor=fake_exec)
        self.assertTrue(res.skipped)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.command, ("tcsh", str(missing_script)))

        tasks = [
            RunTask(name="a", script_path=Path("/tmp/a.csh")),
            RunTask(name="b", script_path=Path("/tmp/b.csh")),
        ]
        results = run_parallel(
            tasks,
            _env(bsub=True, queues=["q1"]),
            max_workers=2,
            gen_only=True,
            executor=fake_exec,
        )
        self.assertEqual(invoked, [])
        self.assertEqual([r.name for r in results], ["a", "b"])
        self.assertTrue(all(r.skipped and r.returncode == 0 for r in results))

    def test_run_script_real_tcsh_success_log_and_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok_script = root / "ok.csh"
            ok_script.write_text("#!/usr/bin/env tcsh\necho hello_kemu\nexit 0\n", encoding="utf-8")
            log_path = root / "logs" / "ok.log"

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
            self.assertEqual(rel_res.command, ("tcsh", str(rel_script)))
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

    def test_run_parallel_preserves_order_and_executes_concurrently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tasks: list[RunTask] = []
            for idx in range(3):
                p = root / f"t{idx}.csh"
                p.write_text("#!/usr/bin/env tcsh\nexit 0\n", encoding="utf-8")
                tasks.append(RunTask(name=f"task_{idx}", script_path=p, cwd=root))

            barrier = threading.Barrier(3, timeout=5.0)

            def concurrent_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                barrier.wait()
                return 0

            results = run_parallel(tasks, _env(), max_workers=3, executor=concurrent_exec)
            self.assertEqual([r.name for r in results], ["task_0", "task_1", "task_2"])
            self.assertEqual([r.returncode for r in results], [0, 0, 0])
            self.assertEqual(run_parallel([], _env()), [])

            for bad_workers in (0, True, "4", 2.5, None):
                with self.subTest(max_workers=bad_workers):
                    with self.assertRaisesRegex(RunError, "max_workers"):
                        run_parallel(tasks, _env(), max_workers=bad_workers)  # type: ignore[arg-type]

            invoked_before_reject: list[list[str]] = []

            def never_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                invoked_before_reject.append(cmd)
                return 0

            dup_log_tasks = [
                RunTask(name="d1", script_path=root / "t0.csh", cwd=root, log_path=Path("logs/dup.log")),
                RunTask(name="d2", script_path=root / "t1.csh", log_path=root / "logs" / "dup.log"),
            ]
            for gen_flag in (False, True):
                with self.subTest(gen_only=gen_flag):
                    with self.assertRaisesRegex(RunError, "Duplicate log_path in run_parallel"):
                        run_parallel(
                            dup_log_tasks, _env(), gen_only=gen_flag, executor=never_exec
                        )

            dup_name_tasks = [
                RunTask(name="dup_task", script_path=root / "t0.csh"),
                RunTask(name="dup_task", script_path=root / "t1.csh"),
            ]
            with self.assertRaisesRegex(RunError, "Duplicate task name in run_parallel"):
                run_parallel(dup_name_tasks, _env(), executor=never_exec)
            self.assertEqual(invoked_before_reject, [])

    def test_run_parallel_collects_multiple_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s_ok = root / "ok.csh"
            s_fail1 = root / "fail1.csh"
            s_fail2 = root / "fail2.csh"
            for p in (s_ok, s_fail1, s_fail2):
                p.write_text("#!/usr/bin/env tcsh\nexit 0\n", encoding="utf-8")

            tasks = [
                RunTask(name="u_ok", script_path=s_ok),
                RunTask(name="u_fail1", script_path=s_fail1),
                RunTask(
                    name="u_missing",
                    script_path=Path("missing.csh"),
                    cwd=root,
                    log_path=Path("logs/missing.log"),
                ),
                RunTask(name="u_fail2", script_path=s_fail2),
            ]

            def fake_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                script = Path(cmd[-1]).name
                if script == "fail1.csh":
                    return 3
                if script == "fail2.csh":
                    return 9
                return 0

            with self.assertRaises(RunError) as ctx:
                run_parallel(tasks, _env(), max_workers=2, executor=fake_exec)

            self.assertEqual(
                [f.name for f in ctx.exception.failures],
                ["u_fail1", "u_missing", "u_fail2"],
            )
            missing_failure = ctx.exception.failures[1]
            self.assertEqual(missing_failure.script_path, root / "missing.csh")
            self.assertEqual(missing_failure.log_path, root / "logs" / "missing.log")
            self.assertEqual(missing_failure.command, ("tcsh", str(root / "missing.csh")))
            self.assertEqual(missing_failure.returncode, -1)
            self.assertIn("3 parallel task(s) failed", str(ctx.exception))

            with self.assertRaises(RunError) as build_ctx:
                run_parallel(
                    [
                        RunTask(
                            name="u_bad_bsub",
                            script_path=Path("ok.csh"),
                            cwd=root,
                            log_path=Path("logs/bad.log"),
                            job_name="job1",
                        )
                    ],
                    _env(bsub=True, bsub_opts=["-J dup"]),
                    executor=fake_exec,
                )
            bad_bsub_failure = build_ctx.exception.failures[0]
            self.assertEqual(bad_bsub_failure.script_path, root / "ok.csh")
            self.assertEqual(bad_bsub_failure.log_path, root / "logs" / "bad.log")
            self.assertEqual(bad_bsub_failure.command, ())
            self.assertEqual(bad_bsub_failure.returncode, -1)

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


if __name__ == "__main__":
    unittest.main()
