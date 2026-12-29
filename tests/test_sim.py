"""Unit tests for `kemu_src.sim` and `kemu sim` CLI integration."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

from kemu_src.cli import main as cli_main
from kemu_src.db_config import (
    ConfigError,
    DatabaseSection,
    DbConfig,
    EmulatorSection,
    EnvSection,
    MachineConfig,
    SimSection,
)
from kemu_src.render import DEFAULT_TEMPLATES_DIR
from kemu_src.runner import RunError
from kemu_src.sim import (
    SimError,
    resolve_sim_db_path,
    resolve_sim_workdir,
    run_sim,
)


def _make_cfg(
    emu_root: Path,
    *,
    name: str = "sim_db",
    host: str = "emu_host_1",
    et3confg: str = "",
    setup_scripts: list[str] | None = None,
    vars_dict: dict[str, str] | None = None,
    tcl_file: str = "",
    tdf_file: str = "",
    runtime_options: list[str] | None = None,
    opts: list[str] | None = None,
) -> DbConfig:
    from kemu_src.db_config import (
        AnalysisSection,
        IxcomSection,
        ReleaseSection,
        XrunSection,
    )

    return DbConfig(
        source_file=emu_root / f"{name}.toml",
        database=DatabaseSection(name=name, top="tb_dut_top"),
        env=EnvSection(
            emu_root=emu_root,
            setup_scripts=setup_scripts or [],
            bsub=False,
            queues=[],
            bsub_opts=[],
            vars=vars_dict or {},
        ),
        emulator=EmulatorSection(
            active="z2",
            machines={"z2": MachineConfig(host=host, et3confg=et3confg)},
        ),
        analysis=AnalysisSection(),
        ixcom=IxcomSection(),
        xrun=XrunSection(),
        sim=SimSection(
            tcl_file=tcl_file,
            tdf_file=tdf_file,
            runtime_options=runtime_options or [],
            opts=opts or [],
        ),
        release=ReleaseSection(),
    )


class TestSim(unittest.TestCase):
    """Test M4 simulation path resolution, rendering, execution, and CLI integration."""

    def test_resolve_sim_paths_and_session_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            other_emu_root = root / "distinct_emu_root"
            cfg = _make_cfg(
                other_emu_root,
                vars_dict={"OUT_SUB": "runs/sim", "BLANK": "   "},
            )

            self.assertEqual(
                resolve_sim_db_path(cfg, "compiled/sim_db"),
                root / "compiled" / "sim_db",
            )
            self.assertEqual(
                resolve_sim_db_path(cfg, "../shared/db"),
                Path(os.path.normpath(str(root / "../shared/db"))),
            )
            self.assertEqual(
                resolve_sim_db_path(cfg, "${OUT_SUB}/db"),
                root / "runs" / "sim" / "db",
            )
            self.assertEqual(
                resolve_sim_db_path(cfg, "${EMU_ROOT}/db"),
                other_emu_root / "db",
            )
            abs_db = root / "abs_db"
            self.assertEqual(resolve_sim_db_path(cfg, abs_db), abs_db)
            self.assertEqual(
                resolve_sim_workdir(cfg, "${OUT_SUB}", "s1"),
                root / "runs" / "sim" / "s1",
            )
            self.assertEqual(
                resolve_sim_workdir(cfg, str(root / "abs_runs"), "session_2"),
                root / "abs_runs" / "session_2",
            )

            for flag, resolver, args in (
                ("--db-path", resolve_sim_db_path, lambda raw: (cfg, raw)),
                ("--simdir", resolve_sim_workdir, lambda raw: (cfg, raw, "s1")),
            ):
                for bad in ("", "   ", "${BLANK}"):
                    with self.subTest(flag=flag, bad=bad):
                        with self.assertRaisesRegex(ConfigError, f"{flag} must not be empty"):
                            resolver(*args(bad))
                with self.subTest(flag=flag, bad_type=123):
                    with self.assertRaisesRegex(ConfigError, f"{flag} must be a path string"):
                        resolver(*args(123))

            for bad_session in ("", "bad/session", "bad session", "bad.session", "a\n"):
                with self.subTest(bad_session=bad_session):
                    with self.assertRaisesRegex(ConfigError, "Invalid --session"):
                        resolve_sim_workdir(cfg, "runs", bad_session)

    def test_run_sim_renders_templates_and_executes_with_gen_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            tcl_path = root / "sim" / "run_sa.tcl"
            tdf_path = root / "sim" / "trigger.tdf"
            et3confg_path = root / "machines" / "z2.et3confg"
            setup_script = root / "env" / "setup.csh"
            cfg = _make_cfg(
                root,
                et3confg=str(et3confg_path),
                setup_scripts=[str(setup_script)],
                vars_dict={"XE_SA_FAST_DOWNLOAD": "1", "DBE_HOST": "dbe1"},
                tcl_file=str(tcl_path),
                tdf_file=str(tdf_path),
                runtime_options=["xeset allowExtraForcing warn", "run -swap"],
                opts=["-gui", "-sv_lib simv"],
            )
            calls: list[tuple[list[str], Path | None, Path | None]] = []

            def spy_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                calls.append((cmd, cwd, capture_log))
                return 0

            fixed_now = datetime(2026, 12, 16, 19, 3, 42)
            with (
                mock.patch.dict(
                    os.environ,
                    {"XE_HOST": "external_host", "EMU_ROOT": "/external/root"},
                ),
                mock.patch(
                    "kemu_src.sim.pwd.getpwuid",
                    return_value=mock.Mock(pw_name="chen"),
                ),
            ):
                summary = run_sim(
                    cfg,
                    "compiled/db",
                    "sim_runs",
                    "s1",
                    executor=spy_exec,
                    now=fixed_now,
                )

            workdir = root / "sim_runs" / "s1"
            db_path = root / "compiled" / "db"
            self.assertEqual(summary.workdir, workdir)
            self.assertEqual(summary.db_path, db_path)
            self.assertEqual(summary.session, "s1")
            self.assertFalse(summary.gen_only)
            self.assertEqual(
                summary.generated_files,
                (workdir / "run.tcl", workdir / "sim.csh"),
            )
            self.assertFalse(summary.run_result.skipped)
            self.assertEqual(summary.run_result.name, "sim")
            self.assertEqual(summary.run_result.returncode, 0)

            self.assertEqual(len(calls), 1)
            cmd, cwd, capture_log = calls[0]
            self.assertEqual(cmd, ["tcsh", "-f", str(workdir / "sim.csh")])
            self.assertEqual(cwd, workdir)
            self.assertIsNone(capture_log)
            self.assertIsNone(summary.run_result.log_path)

            sim_text = (workdir / "sim.csh").read_text(encoding="utf-8")
            self.assertTrue(sim_text.startswith("#!/usr/bin/env tcsh\n"))
            self.assertNotIn("\r", sim_text)
            self.assertIn(f"setenv EMU_ROOT '{root}'", sim_text)
            self.assertIn("setenv XE_SA_FAST_DOWNLOAD '1'", sim_text)
            self.assertIn("setenv DBE_HOST 'dbe1'", sim_text)
            self.assertNotIn("external_host", sim_text)
            self.assertIn(f'source "{setup_script}"', sim_text)
            self.assertIn(f'cd "{workdir}"', sim_text)
            self.assertIn("unsetenv XE_HOST", sim_text)
            self.assertIn(f"setenv XE_HOST_FILE '{et3confg_path}'", sim_text)
            self.assertNotIn("setenv XE_HOST '", sim_text)
            self.assertIn(f'if ( ! -d "{db_path}/hw_lib" ) then', sim_text)
            self.assertIn(
                f'echo "ERROR: IXCOM snapshot directory not found: {db_path}/hw_lib"',
                sim_text,
            )
            self.assertIn(f'ln -snf "{db_path}/hw_lib" ./hw_lib', sim_text)
            self.assertIn("xeDebug \\\n  -xmlibdirname hw_lib \\", sim_text)
            self.assertIn("  -gui \\", sim_text)
            self.assertIn("  -sv_lib simv \\", sim_text)
            self.assertIn("  --input run.tcl", sim_text)
            self.assertNotIn("xrun -R -xeDebug", sim_text)
            self.assertNotIn("-xmlibdirpath", sim_text)
            self.assertNotIn("sim.log", sim_text)
            self.assertIn("set rc = $status\nif ( $rc != 0 ) exit $rc", sim_text)
            self.assertTrue(os.access(workdir / "sim.csh", os.X_OK))

            run_tcl_text = (workdir / "run.tcl").read_text(encoding="utf-8")
            self.assertIn("Auto-generated IXCOM (SA) simulation script for sim_db", run_tcl_text)
            self.assertIn(
                f'debug "{db_path}" -session chen_session_1216190342\nhost emu_host_1\n',
                run_tcl_text,
            )
            self.assertIn("xeset allowExtraForcing warn", run_tcl_text)
            self.assertIn("run -swap", run_tcl_text)
            self.assertLess(run_tcl_text.index("host emu_host_1"), run_tcl_text.index("xeset allowExtraForcing warn"))
            self.assertLess(run_tcl_text.index("run -swap"), run_tcl_text.index(f'sdl -setFile "{tdf_path}"'))
            self.assertIn(f'sdl -setFile "{tdf_path}"', run_tcl_text)
            self.assertIn("sdl -load", run_tcl_text)
            self.assertIn("sdl -enable", run_tcl_text)
            self.assertIn(f'source "{tcl_path}"', run_tcl_text)
            self.assertTrue(os.access(workdir / "run.tcl", os.R_OK))

            def fail_if_executed(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                raise AssertionError("executor must not be called for --gen-only")

            with mock.patch(
                "kemu_src.sim.pwd.getpwuid",
                return_value=mock.Mock(pw_name="chen"),
            ):
                gen_summary = run_sim(
                    cfg,
                    "compiled/db",
                    "sim_runs",
                    "s1",
                    gen_only=True,
                    executor=fail_if_executed,
                    now=fixed_now,
                )
            self.assertTrue(gen_summary.gen_only)
            self.assertTrue(gen_summary.run_result.skipped)
            self.assertTrue((workdir / "sim.csh").is_file())

    def test_run_sim_host_selection_empty_optional_files_and_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            cfg = _make_cfg(root, host="emu_host_1", et3confg="")
            fixed_now = datetime(2026, 12, 16, 19, 3, 42)
            with mock.patch(
                "kemu_src.sim.pwd.getpwuid",
                return_value=mock.Mock(pw_name="chen"),
            ):
                summary = run_sim(
                    cfg,
                    "db",
                    "runs",
                    "s_no_tcl",
                    gen_only=True,
                    templates_dir=DEFAULT_TEMPLATES_DIR,
                    now=fixed_now,
                )

            sim_text = (summary.generated_files[1]).read_text(encoding="utf-8")
            self.assertIn("setenv XE_HOST 'emu_host_1'", sim_text)
            self.assertIn("unsetenv XE_HOST_FILE", sim_text)
            self.assertNotIn("setenv XE_HOST_FILE '", sim_text)
            self.assertIn(f'if ( ! -d "{root}/db/hw_lib" ) then', sim_text)
            self.assertIn("xeDebug \\\n  -xmlibdirname hw_lib \\", sim_text)
            self.assertIn("--input run.tcl", sim_text)
            run_tcl_text = (summary.generated_files[0]).read_text(encoding="utf-8")
            self.assertIn(
                f'debug "{root}/db" -session chen_session_1216190342\nhost emu_host_1\n',
                run_tcl_text,
            )
            self.assertNotIn("Fixed runtime options", run_tcl_text)
            self.assertNotIn("sdl -setFile", run_tcl_text)
            self.assertNotIn('source "', run_tcl_text)

            cfg_env_host_file = _make_cfg(
                root,
                host="emu_host_1",
                et3confg="",
                vars_dict={"XE_HOST_FILE": "/tmp/emulator.et3confg"},
            )
            with mock.patch(
                "kemu_src.sim.pwd.getpwuid",
                return_value=mock.Mock(pw_name="chen"),
            ):
                env_host_file_summary = run_sim(
                    cfg_env_host_file,
                    "db",
                    "runs",
                    "s_env_host_file",
                    gen_only=True,
                    now=fixed_now,
                )
            env_host_file_text = env_host_file_summary.generated_files[1].read_text(
                encoding="utf-8"
            )
            self.assertIn("setenv XE_HOST_FILE '/tmp/emulator.et3confg'", env_host_file_text)
            self.assertLess(
                env_host_file_text.index("setenv XE_HOST_FILE"),
                env_host_file_text.index("unsetenv XE_HOST_FILE"),
            )
            self.assertIn(
                "unsetenv XE_HOST_FILE\nsetenv XE_HOST 'emu_host_1'",
                env_host_file_text,
            )

            cfg_missing_active = DbConfig(
                source_file=cfg.source_file,
                database=cfg.database,
                env=cfg.env,
                emulator=EmulatorSection(active="missing", machines={}),
                analysis=cfg.analysis,
                ixcom=cfg.ixcom,
                xrun=cfg.xrun,
                sim=cfg.sim,
                release=cfg.release,
            )
            with self.assertRaisesRegex(ConfigError, "missing"):
                run_sim(cfg_missing_active, "db", "runs", "s2", gen_only=True)

    def test_run_sim_directory_and_execution_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            cfg = _make_cfg(root)
            blocker = root / "blocked"
            blocker.write_text("file", encoding="utf-8")
            with self.assertRaisesRegex(SimError, "Failed to prepare simulation directory"):
                run_sim(cfg, "db", "blocked", "s1", gen_only=True)

            def fail_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                return 9

            with self.assertRaises(RunError) as ctx:
                run_sim(cfg, "db", "runs", "s1", executor=fail_exec)
            self.assertEqual([f.name for f in ctx.exception.failures], ["sim"])
            self.assertEqual(ctx.exception.failures[0].returncode, 9)

            with self.assertRaisesRegex(ConfigError, "Invalid --session"):
                run_sim(cfg, "db", "runs", "bad/session", gen_only=True)

    def test_cli_sim_end_to_end_gen_only_and_error_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            toml_path = root / "sim_cli_db.toml"
            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'sim_cli_db'",
                        "[env]",
                        f"emu_root = '{tmp}'",
                        "[emulator]",
                        "active = 'z2'",
                        "[emulator.machines.z2]",
                        "host = 'emu1'",
                        "[sim]",
                        "runtime_options = ['run -swap']",
                        "opts = ['-gui']",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc = cli_main(
                    [
                        "sim",
                        "--db-cfg",
                        str(toml_path),
                        "--db-path",
                        "com/sim_cli_db",
                        "--simdir",
                        "runs",
                        "--session",
                        "s01",
                        "--gen-only",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn("OK (gen-only): sim --session s01", out_buf.getvalue())
            workdir = root / "runs" / "s01"
            self.assertIn(str(workdir), out_buf.getvalue())
            self.assertTrue((workdir / "run.tcl").is_file())
            self.assertTrue((workdir / "sim.csh").is_file())
            self.assertTrue(os.access(workdir / "sim.csh", os.X_OK))
            cli_run_tcl = (workdir / "run.tcl").read_text(encoding="utf-8")
            self.assertIn(f'debug "{root}/com/sim_cli_db" -session ', cli_run_tcl)
            self.assertIn("host emu1", cli_run_tcl)
            self.assertIn("run -swap", cli_run_tcl)
            cli_sim_csh = (workdir / "sim.csh").read_text(encoding="utf-8")
            self.assertIn("xeDebug \\\n  -xmlibdirname hw_lib \\", cli_sim_csh)
            self.assertIn("  -gui \\", cli_sim_csh)
            self.assertIn("--input run.tcl", cli_sim_csh)

            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                rc_bad = cli_main(
                    [
                        "sim",
                        "--db-cfg",
                        str(toml_path),
                        "--db-path",
                        "   ",
                        "--simdir",
                        "runs",
                        "--session",
                        "s01",
                        "--gen-only",
                    ]
                )
            self.assertEqual(rc_bad, 2)
            self.assertIn("--db-path must not be empty", err_buf.getvalue())

            err_run = io.StringIO()
            with mock.patch("kemu_src.cli.run_sim", side_effect=SimError("boom")):
                with redirect_stderr(err_run):
                    rc_run = cli_main(
                        [
                            "sim",
                            "--db-cfg",
                            str(toml_path),
                            "--db-path",
                            "com/sim_cli_db",
                            "--simdir",
                            "runs",
                            "--session",
                            "s01",
                            "--gen-only",
                        ]
                    )
            self.assertEqual(rc_run, 1)
            self.assertIn("ERROR: boom", err_run.getvalue())

    def test_sim_csh_real_tcsh_hw_lib_symlink_and_real_dir_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            fake_bin = root / "fake_bin"
            fake_bin.mkdir()
            fake_xedebug = fake_bin / "xeDebug"
            fake_xedebug.write_text(
                "#!/usr/bin/env tcsh\nif ( ! -d ./hw_lib ) exit 31\necho xedebug_ok\nexit 0\n",
                encoding="utf-8",
            )
            fake_xedebug.chmod(0o755)
            setup_csh = root / "setup.csh"
            setup_csh.write_text(
                f'setenv PATH "{fake_bin}:$PATH"\n',
                encoding="utf-8",
            )

            db1 = root / "com" / "db1"
            (db1 / "hw_lib").mkdir(parents=True)
            db2 = root / "com" / "db2"
            (db2 / "hw_lib").mkdir(parents=True)

            cfg = _make_cfg(root, setup_scripts=[str(setup_csh)])
            # 1) Fresh session directory: creates ./hw_lib -> db1/hw_lib
            s1 = run_sim(cfg, str(db1), "runs", "s_fresh")
            link_path = s1.workdir / "hw_lib"
            self.assertTrue(link_path.is_symlink())
            self.assertEqual(link_path.resolve(), (db1 / "hw_lib").resolve())

            # 2) Re-running same session against db2: updates existing ./hw_lib symlink
            s2 = run_sim(cfg, str(db2), "runs", "s_fresh")
            self.assertTrue((s2.workdir / "hw_lib").is_symlink())
            self.assertEqual((s2.workdir / "hw_lib").resolve(), (db2 / "hw_lib").resolve())

            # 3) Existing real ./hw_lib directory in session: preserved untouched
            real_hw = root / "runs" / "s_real" / "hw_lib"
            real_hw.mkdir(parents=True)
            marker = real_hw / "keep.txt"
            marker.write_text("local_copy\n", encoding="utf-8")
            run_sim(cfg, str(db1), "runs", "s_real")
            self.assertFalse(real_hw.is_symlink())
            self.assertTrue(marker.is_file())

    def test_run_sim_direct_terminal_local_and_lsf_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            # 1) Local `kemu sim` (including `-gui`): direct terminal, no stdin/process_group/PIPE
            local_cfg = _make_cfg(root, opts=["-gui"])
            fake_proc = mock.Mock()
            fake_proc.pid = 515151
            fake_proc.stdout = None
            fake_proc.wait.return_value = 0
            with mock.patch("kemu_src.runner.subprocess.Popen", return_value=fake_proc) as mock_popen:
                local_sum = run_sim(local_cfg, "db", "runs", "s_local")
            local_dir = root / "runs" / "s_local"
            self.assertIsNone(local_sum.run_result.log_path)
            mock_popen.assert_called_once_with(
                ["tcsh", "-f", str(local_dir / "sim.csh")],
                cwd=local_dir,
            )

            # 2) Interactive LSF (`bsub -Is`): direct terminal, no `-oo` and no process_group
            lsf_int_cfg = DbConfig(
                source_file=local_cfg.source_file,
                database=local_cfg.database,
                env=EnvSection(
                    emu_root=root,
                    bsub=True,
                    queues=["verif_r8"],
                    bsub_opts=["-Is"],
                ),
                emulator=local_cfg.emulator,
                analysis=local_cfg.analysis,
                ixcom=local_cfg.ixcom,
                xrun=local_cfg.xrun,
                sim=local_cfg.sim,
                release=local_cfg.release,
            )
            with mock.patch("kemu_src.runner.subprocess.Popen", return_value=fake_proc) as mock_popen:
                lsf_int_sum = run_sim(lsf_int_cfg, "db", "runs", "s_lsf_int")
            lsf_int_dir = root / "runs" / "s_lsf_int"
            self.assertIsNone(lsf_int_sum.run_result.log_path)
            called_cmd = mock_popen.call_args.args[0]
            called_kwargs = mock_popen.call_args.kwargs
            self.assertIn("-Is", called_cmd)
            self.assertNotIn("-oo", called_cmd)
            self.assertNotIn("-K", called_cmd)
            self.assertEqual(called_kwargs, {"cwd": lsf_int_dir})

            # 3) Batch LSF (`bsub -K -oo sim.run.log`): LSF owns log, isolated process group
            lsf_batch_cfg = DbConfig(
                source_file=local_cfg.source_file,
                database=local_cfg.database,
                env=EnvSection(
                    emu_root=root,
                    bsub=True,
                    queues=["verif_r8"],
                ),
                emulator=local_cfg.emulator,
                analysis=local_cfg.analysis,
                ixcom=local_cfg.ixcom,
                xrun=local_cfg.xrun,
                sim=local_cfg.sim,
                release=local_cfg.release,
            )
            with mock.patch("kemu_src.runner.subprocess.Popen", return_value=fake_proc) as mock_popen:
                lsf_batch_sum = run_sim(lsf_batch_cfg, "db", "runs", "s_lsf_batch")
            lsf_batch_dir = root / "runs" / "s_lsf_batch"
            self.assertEqual(lsf_batch_sum.run_result.log_path, lsf_batch_dir / "sim.run.log")
            batch_cmd = mock_popen.call_args.args[0]
            batch_kwargs = mock_popen.call_args.kwargs
            self.assertIn("-K", batch_cmd)
            self.assertIn("-oo", batch_cmd)
            self.assertIn(str(lsf_batch_dir / "sim.run.log"), batch_cmd)
            self.assertEqual(batch_kwargs.get("process_group"), 0)

    def test_run_sim_sw_mode_renders_xrun_r_without_hw_commands_and_real_tcsh_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            fake_bin = root / "fake_bin"
            fake_bin.mkdir()
            fake_xrun = fake_bin / "xrun"
            fake_xrun.write_text(
                "#!/usr/bin/env tcsh\n"
                "if ( ! -d ./hw_lib ) exit 31\n"
                "if ( $?XE_HOST ) exit 32\n"
                "if ( $?XE_HOST_FILE ) exit 33\n"
                "if ( ! -d ./xc_work ) exit 34\n"
                "if ( ! -d ./dbFiles ) exit 35\n"
                "if ( ! -f ./.design ) exit 36\n"
                "echo xrun_sw_ok\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_xrun.chmod(0o755)
            setup_csh = root / "setup.csh"
            setup_csh.write_text(f'setenv PATH "{fake_bin}:$PATH"\n', encoding="utf-8")

            db1 = root / "com" / "db1"
            (db1 / "hw_lib").mkdir(parents=True)
            (db1 / "xc_work").mkdir(parents=True)
            (db1 / "dbFiles").mkdir(parents=True)
            (db1 / ".design").write_text("db1\n", encoding="utf-8")
            db2 = root / "com" / "db2"
            (db2 / "hw_lib").mkdir(parents=True)
            (db2 / "xc_work").mkdir(parents=True)
            (db2 / "dbFiles").mkdir(parents=True)
            (db2 / ".design").write_text("db2\n", encoding="utf-8")

            # SW mode works even when [emulator].active is empty
            sw_cfg = DbConfig(
                source_file=root / "sw_only.toml",
                database=DatabaseSection(name="sw_only", top="tb_top"),
                env=EnvSection(
                    emu_root=root,
                    setup_scripts=[str(setup_csh)],
                    vars={"XE_HOST": "stale_host", "XE_HOST_FILE": "/stale/et3confg"},
                ),
                emulator=EmulatorSection(active="", machines={}),
                analysis=_make_cfg(root).analysis,
                ixcom=_make_cfg(root).ixcom,
                xrun=_make_cfg(root).xrun,
                sim=SimSection(
                    runtime_options=["xc on -xt0 -zt0 -tbrun", "run -swap"],
                    sw_opts=["-xmfatal NOTEXP", "-status", "-exit"],
                ),
                release=_make_cfg(root).release,
            )

            with mock.patch.dict(os.environ, {"XE_HOST": "ext_host", "XE_HOST_FILE": "/ext/conf"}):
                s1 = run_sim(sw_cfg, str(db1), "runs", "sw_fresh", mode="sw")
            self.assertEqual(s1.mode, "sw")
            self.assertEqual(
                s1.generated_files,
                (s1.workdir / "sw_run.tcl", s1.workdir / "sim_sw.csh"),
            )
            self.assertTrue((s1.workdir / "hw_lib").is_symlink())
            self.assertEqual((s1.workdir / "hw_lib").resolve(), (db1 / "hw_lib").resolve())
            self.assertTrue((s1.workdir / "xc_work").is_symlink())
            self.assertEqual((s1.workdir / "xc_work").resolve(), (db1 / "xc_work").resolve())
            self.assertTrue((s1.workdir / "dbFiles").is_symlink())
            self.assertEqual((s1.workdir / "dbFiles").resolve(), (db1 / "dbFiles").resolve())
            self.assertTrue((s1.workdir / ".design").is_symlink())
            self.assertEqual((s1.workdir / ".design").resolve(), (db1 / ".design").resolve())

            sim_sw_text = (s1.workdir / "sim_sw.csh").read_text(encoding="utf-8")
            self.assertIn("unsetenv XE_HOST\n", sim_sw_text)
            self.assertIn("unsetenv XE_HOST_FILE\n", sim_sw_text)
            self.assertIn("xrun \\\n  -R \\\n  -64 \\\n  -xmlibdirname hw_lib \\", sim_sw_text)
            self.assertIn("  -xmfatal NOTEXP \\", sim_sw_text)
            self.assertIn("  -input sw_run.tcl", sim_sw_text)
            self.assertNotIn("xeDebug", sim_sw_text)

            sw_tcl_text = (s1.workdir / "sw_run.tcl").read_text(encoding="utf-8")
            self.assertIn("run\nexit\n", sw_tcl_text)
            for forbidden in ("debug ", "host ", "xc on", "run -swap", "sdl "):
                self.assertNotIn(forbidden, sw_tcl_text)

            # Re-running updates symlinks; existing real directories are preserved
            s2 = run_sim(sw_cfg, str(db2), "runs", "sw_fresh", mode="sw")
            self.assertEqual((s2.workdir / "hw_lib").resolve(), (db2 / "hw_lib").resolve())
            self.assertEqual((s2.workdir / "xc_work").resolve(), (db2 / "xc_work").resolve())
            self.assertEqual((s2.workdir / "dbFiles").resolve(), (db2 / "dbFiles").resolve())
            self.assertEqual((s2.workdir / ".design").resolve(), (db2 / ".design").resolve())

            real_hw = root / "runs" / "sw_real" / "hw_lib"
            real_hw.mkdir(parents=True)
            marker = real_hw / "keep.txt"
            marker.write_text("local_copy\n", encoding="utf-8")
            real_xc = root / "runs" / "sw_real" / "xc_work"
            real_xc.mkdir(parents=True)
            xc_marker = real_xc / "keep_xc.txt"
            xc_marker.write_text("local_xc\n", encoding="utf-8")
            run_sim(sw_cfg, str(db1), "runs", "sw_real", mode="sw")
            self.assertFalse(real_hw.is_symlink())
            self.assertTrue(marker.is_file())
            self.assertFalse(real_xc.is_symlink())
            self.assertTrue(xc_marker.is_file())

            # Custom sw_tcl_file + CLI --mode sw --gen-only & invalid mode exit 2
            custom_sw_tcl = root / "sim" / "custom_sw.tcl"
            toml_path = root / "sw_cli_db.toml"
            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'sw_cli_db'",
                        "[env]",
                        f"emu_root = '{root}'",
                        "[emulator]",
                        "active = 'z2'",
                        "[emulator.machines]",
                        "z2 = { host = 'emu1' }",
                        "[sim]",
                        "sw_tcl_file = 'sim/custom_sw.tcl'",
                        "sw_opts = ['-xmfatal NOTEXP', '-status', '-exit']",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc_sw = cli_main(
                    [
                        "sim",
                        "--db-cfg",
                        str(toml_path),
                        "--db-path",
                        "com/sw_cli_db",
                        "--simdir",
                        "runs",
                        "--session",
                        "s_sw",
                        "--mode",
                        "sw",
                        "--gen-only",
                    ]
                )
            self.assertEqual(rc_sw, 0)
            self.assertIn("OK (gen-only): sim --session s_sw --mode sw", out_buf.getvalue())
            cli_sw_tcl = (root / "runs" / "s_sw" / "sw_run.tcl").read_text(encoding="utf-8")
            self.assertIn(f'source "{custom_sw_tcl}"', cli_sw_tcl)

            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                cli_main(
                    [
                        "sim",
                        "--db-cfg",
                        str(toml_path),
                        "--db-path",
                        "com/sw_cli_db",
                        "--simdir",
                        "runs",
                        "--session",
                        "s_sw",
                        "--mode",
                        "invalid",
                    ]
                )
            self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
