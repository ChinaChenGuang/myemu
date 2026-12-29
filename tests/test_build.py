"""Unit tests for `kemu_src.build` and `kemu build` CLI integration."""

from __future__ import annotations

import io
import os
import tempfile
import threading
import unittest
from concurrent.futures import Future
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from kemu_src.build import (
    BuildError,
    _run_worklib_groups,
    resolve_build_workdir,
    run_analysis_stage,
    run_build,
    run_ixcom_stage,
)
from kemu_src.cli import main as cli_main
from kemu_src.db_config import (
    AnalysisModule,
    AnalysisSection,
    ConfigError,
    DatabaseSection,
    DbConfig,
    EmulatorSection,
    EnvSection,
    IxcomSection,
    MachineConfig,
    ReleaseSection,
    SimSection,
    XrunSection,
)
from kemu_src.render import DEFAULT_TEMPLATES_DIR, TemplateRenderer
from kemu_src.runner import RunError, RunTask


def _make_cfg(
    emu_root: Path,
    *,
    name: str = "soc_db",
    top: str = "tb_dut_top",
    modules: list[AnalysisModule] | None = None,
    clocks_qel: str = "",
    wipe_modules: list[str] | None = None,
    instance_stubs: list[str] | None = None,
    compiler_options: list[str] | None = None,
    tie_nets: list[list[str]] | None = None,
    keep_nets: list[str] | None = None,
    max_workers: int = 4,
    vars_dict: dict[str, str] | None = None,
) -> DbConfig:
    return DbConfig(
        source_file=emu_root / f"{name}.toml",
        database=DatabaseSection(name=name, top=top),
        env=EnvSection(
            emu_root=emu_root,
            setup_scripts=[],
            bsub=False,
            queues=[],
            bsub_opts=[],
            vars=vars_dict or {},
        ),
        emulator=EmulatorSection(
            active="z2",
            machines={"z2": MachineConfig(host="emu_host_1", et3confg="")},
        ),
        analysis=AnalysisSection(
            max_workers=max_workers,
            default_libmaprc="std_libmap.rc",
            vlog_opts=["-vtimescale 1ps/1ps"],
            vhdl_opts=["-64"],
            define_list=["PALLADIUM"],
            modules=modules if modules is not None else [],
        ),
        ixcom=IxcomSection(
            boards="0-11",
            vaelab_opts=["-parallel 64"],
            wipe_modules=wipe_modules or [],
            instance_stubs=instance_stubs or [],
            compiler_options=compiler_options or [],
            tie_nets=tie_nets or [],
            keep_nets=keep_nets or [],
            clocks_qel=clocks_qel,
            opts=["-64", "-xmcompile"],
        ),
        xrun=XrunSection(opts=["-timescale 1ps/1ps"], cpp_files=["tb/test.cpp"]),
        sim=SimSection(),
        release=ReleaseSection(),
    )


class TestBuild(unittest.TestCase):
    """Test M3 build orchestration across analysis, ixcom, xrun, all, and CLI."""

    def test_resolve_build_workdir_and_invalid_comdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            other_emu_root = root / "distinct_emu_root"
            cfg = _make_cfg(other_emu_root, name="chip_a", vars_dict={"OUT_SUB": "build/runs", "BLANK": "   "})
            with chdir(root):
                self.assertEqual(
                    resolve_build_workdir(cfg, "./db"),
                    root / "db" / "chip_a",
                )
                self.assertEqual(
                    resolve_build_workdir(cfg, "${OUT_SUB}"),
                    root / "build" / "runs" / "chip_a",
                )
                self.assertEqual(
                    resolve_build_workdir(cfg, "${EMU_ROOT}/com"),
                    other_emu_root / "com" / "chip_a",
                )
            abs_target = root / "abs_com"
            self.assertEqual(resolve_build_workdir(cfg, str(abs_target)), abs_target / "chip_a")

            for bad in ("", "   ", "${BLANK}"):
                with self.subTest(bad=bad):
                    with self.assertRaisesRegex(ConfigError, "--comdir must not be empty"):
                        resolve_build_workdir(cfg, bad)

    def test_analysis_stage_libmap_dedup_gen_clk_and_dedicated_clocks_lib(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_cfg(
                root,
                clocks_qel=str(root / "clocks.qel"),
                vars_dict={"IXCOM_HOME": "/opt/cadence/wxe", "MMP_HOME": "/opt/cadence/mmp"},
                modules=[
                    AnalysisModule(
                        name="ip_vhdl",
                        worklib="shared_lib",
                        vhdl_filelist=[str(root / "vhdl.f")],
                    ),
                    AnalysisModule(
                        name="ip_vlog1",
                        worklib="shared_lib",
                        verilog_filelist=[str(root / "v1.f")],
                    ),
                    AnalysisModule(
                        name="ip_vlog2",
                        worklib="top_lib",
                        verilog_filelist=[str(root / "v2.f")],
                    ),
                ],
            )
            workdir = root / "com" / cfg.database.name
            renderer = TemplateRenderer(DEFAULT_TEMPLATES_DIR)
            executed: list[str] = []

            def spy_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                executed.append(Path(cmd[-1]).name)
                return 0

            generated, results = run_analysis_stage(cfg, workdir, renderer, executor=spy_exec)
            self.assertEqual(executed[0], "gen_clk.csh")
            self.assertEqual(len(results), 5)
            self.assertTrue((workdir / "libmap.rc").is_file())
            libmap_text = (workdir / "libmap.rc").read_text(encoding="utf-8")
            self.assertEqual(libmap_text.count("shared_lib => ./WORK/shared_lib"), 1)
            self.assertIn("top_lib => ./WORK/top_lib", libmap_text)
            self.assertIn("ixcom_clks => ./WORK/ixcom_clks", libmap_text)

            v1_text = (workdir / "analysis_ip_vlog1_vlan.csh").read_text(encoding="utf-8")
            v2_text = (workdir / "analysis_ip_vlog2_vlan.csh").read_text(encoding="utf-8")
            self.assertNotIn("./ixcom_clks.sv", v1_text)
            self.assertNotIn("./ixcom_clks.sv", v2_text)
            self.assertIn('"+incdir+${IXCOM_HOME}/share/etc/ixcom" \\', v1_text)
            self.assertIn('"+incdir+${MMP_HOME}/utils/cdn_mmp_utils/sv" \\', v1_text)
            self.assertIn('-v "${IXCOM_HOME}/share/etc/ixcom/IXCclkgen.sv" \\', v1_text)
            self.assertIn('-v "${MMP_HOME}/utils/cdn_mmp_utils/sv/cdn_mmp_utils.sv" \\', v1_text)

            clk_vlan_text = (workdir / "analysis_ixcom_clks_vlan.csh").read_text(encoding="utf-8")
            self.assertIn("-work ixcom_clks", clk_vlan_text)
            self.assertIn('"+incdir+${IXCOM_HOME}/share/etc/ixcom" \\', clk_vlan_text)
            self.assertIn('"+incdir+${MMP_HOME}/utils/cdn_mmp_utils/sv" \\', clk_vlan_text)
            self.assertIn('-v "${IXCOM_HOME}/share/etc/ixcom/IXCclkgen.sv" \\', clk_vlan_text)
            self.assertIn('-v "${MMP_HOME}/utils/cdn_mmp_utils/sv/cdn_mmp_utils.sv" \\', clk_vlan_text)
            self.assertIn("-vtimescale 1ps/1ps", clk_vlan_text)
            self.assertIn("+define+PALLADIUM", clk_vlan_text)
            self.assertIn("'./ixcom_clks.sv'", clk_vlan_text)
            self.assertNotIn("-f ", clk_vlan_text)
            self.assertTrue(all(p.exists() for p in generated))

            # Verify real `tcsh -f` expands ${IXCOM_HOME} and ${MMP_HOME} and passes clean argv to vlan
            fake_bin = root / "fake_bin"
            fake_bin.mkdir()
            captured_args = root / "vlan_argv.txt"
            fake_vlan = fake_bin / "vlan"
            fake_vlan.write_text(
                f"#!/usr/bin/env python3\nimport pathlib, sys\npathlib.Path({str(captured_args)!r}).write_text('\\n'.join(sys.argv[1:]), encoding='utf-8')\n",
                encoding="utf-8",
            )
            fake_vlan.chmod(0o755)
            from kemu_src.runner import run_script
            with mock.patch.dict(os.environ, {"PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"}):
                run_script(workdir / "analysis_ixcom_clks_vlan.csh", cfg.env, cwd=workdir)
            argv_lines = captured_args.read_text(encoding="utf-8").splitlines()
            self.assertIn("+incdir+/opt/cadence/wxe/share/etc/ixcom", argv_lines)
            self.assertIn("+incdir+/opt/cadence/mmp/utils/cdn_mmp_utils/sv", argv_lines)
            self.assertIn("/opt/cadence/wxe/share/etc/ixcom/IXCclkgen.sv", argv_lines)
            self.assertIn("/opt/cadence/mmp/utils/cdn_mmp_utils/sv/cdn_mmp_utils.sv", argv_lines)
            self.assertEqual(argv_lines[-1], "./ixcom_clks.sv")

    def test_analysis_stage_clocks_qel_supports_vhdl_only_and_rejects_reserved_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_vhdl = _make_cfg(
                root,
                clocks_qel=str(root / "clocks.qel"),
                modules=[
                    AnalysisModule(
                        name="only_vhdl",
                        worklib="only_vhdl",
                        vhdl_filelist=[str(root / "only.f")],
                    )
                ],
            )
            workdir = root / "com" / cfg_vhdl.database.name
            renderer = TemplateRenderer(DEFAULT_TEMPLATES_DIR)
            executed: list[str] = []

            def spy_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                executed.append(Path(cmd[-1]).name)
                return 0

            _, results = run_analysis_stage(cfg_vhdl, workdir, renderer, executor=spy_exec)
            self.assertEqual(len(results), 3)
            self.assertEqual(executed[0], "gen_clk.csh")
            self.assertIn("analysis_only_vhdl_vhan.csh", executed[1:])
            self.assertIn("analysis_ixcom_clks_vlan.csh", executed[1:])
            self.assertIn(
                "ixcom_clks => ./WORK/ixcom_clks",
                (workdir / "libmap.rc").read_text(encoding="utf-8"),
            )

            for bad_name, bad_worklib in (("ixcom_clks", "rtl_lib"), ("rtl_mod", "ixcom_clks")):
                with self.subTest(bad_name=bad_name, bad_worklib=bad_worklib):
                    cfg_reserved = _make_cfg(
                        root,
                        clocks_qel=str(root / "clocks.qel"),
                        modules=[
                            AnalysisModule(
                                name=bad_name,
                                worklib=bad_worklib,
                                verilog_filelist=[str(root / "rtl.f")],
                            )
                        ],
                    )
                    with self.assertRaisesRegex(BuildError, "ixcom_clks"):
                        run_analysis_stage(cfg_reserved, workdir, renderer, gen_only=True)

    def test_analysis_stage_parallel_across_worklibs_serial_within_worklib_and_failure_isolation(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_cfg(
                root,
                max_workers=2,
                modules=[
                    AnalysisModule(
                        name="mod_a1",
                        worklib="lib_a",
                        vhdl_filelist=[str(root / "a1.f")],
                    ),
                    AnalysisModule(
                        name="mod_a2",
                        worklib="lib_a",
                        verilog_filelist=[str(root / "a2.f")],
                    ),
                    AnalysisModule(
                        name="mod_b1",
                        worklib="lib_b",
                        verilog_filelist=[str(root / "b1.f")],
                    ),
                ],
            )
            workdir = root / "com" / cfg.database.name
            renderer = TemplateRenderer(DEFAULT_TEMPLATES_DIR)

            # Part 1: verify lib_a and lib_b execute concurrently via Barrier(2) while mod_a2 waits for mod_a1.
            barrier = threading.Barrier(2, timeout=5.0)
            events: list[str] = []
            lock = threading.Lock()

            def barrier_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                script_name = Path(cmd[-1]).name
                if script_name in {"analysis_mod_a1_vhan.csh", "analysis_mod_b1_vlan.csh"}:
                    barrier.wait()
                with lock:
                    events.append(script_name)
                return 0

            _, ok_results = run_analysis_stage(cfg, workdir, renderer, executor=barrier_exec)
            self.assertEqual(len(ok_results), 3)
            self.assertLess(
                events.index("analysis_mod_a1_vhan.csh"),
                events.index("analysis_mod_a2_vlan.csh"),
            )

            # Part 2: if mod_a1 fails, mod_a2 (same worklib) is skipped while mod_b1 (different worklib) finishes.
            seen_on_fail: list[str] = []

            def fail_a1_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                script_name = Path(cmd[-1]).name
                with lock:
                    seen_on_fail.append(script_name)
                if script_name == "analysis_mod_a1_vhan.csh":
                    return 4
                return 0

            with self.assertRaises(RunError) as ctx:
                run_analysis_stage(cfg, workdir, renderer, executor=fail_a1_exec)
            self.assertIn("log=", str(ctx.exception))
            self.assertEqual([f.name for f in ctx.exception.failures], ["analysis_mod_a1_vhan"])
            self.assertIn("analysis_mod_b1_vlan.csh", seen_on_fail)
            self.assertNotIn("analysis_mod_a2_vlan.csh", seen_on_fail)

    def test_analysis_stage_compiles_multiple_vhdl_worklibs_in_separate_modules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_cfg(
                root,
                max_workers=3,
                modules=[
                    AnalysisModule(
                        name="gdc_lib",
                        worklib="gdc_lib",
                        vhdl_filelist=[str(root / "gdc_lib.f")],
                    ),
                    AnalysisModule(
                        name="isp_lib",
                        worklib="isp_lib",
                        vhdl_filelist=[str(root / "isp_lib.f")],
                    ),
                    AnalysisModule(
                        name="linflex3_lib",
                        worklib="linflex3_lib",
                        vhdl_filelist=[str(root / "linflex3_lib.f")],
                    ),
                ],
            )
            workdir = root / "com" / cfg.database.name
            renderer = TemplateRenderer(DEFAULT_TEMPLATES_DIR)
            barrier = threading.Barrier(3, timeout=5.0)
            executed: list[str] = []
            lock = threading.Lock()

            def parallel_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                barrier.wait()
                with lock:
                    executed.append(Path(cmd[-1]).name)
                return 0

            _, results = run_analysis_stage(cfg, workdir, renderer, executor=parallel_exec)
            self.assertEqual(len(results), 3)
            self.assertEqual(
                set(executed),
                {
                    "analysis_gdc_lib_vhan.csh",
                    "analysis_isp_lib_vhan.csh",
                    "analysis_linflex3_lib_vhan.csh",
                },
            )
            libmap = (workdir / "libmap.rc").read_text(encoding="utf-8")
            for lib in ("gdc_lib", "isp_lib", "linflex3_lib"):
                self.assertIn(f"{lib} => ./WORK/{lib}", libmap)
                script_text = (workdir / f"analysis_{lib}_vhan.csh").read_text(encoding="utf-8")
                self.assertEqual(script_text.count("vhan \\\n"), 1)
                self.assertIn(f"-work {lib} \\", script_text)
                self.assertIn(f"-l analysis_{lib}_vhan.log \\", script_text)
                self.assertIn(f"-f '{root / f'{lib}.f'}'", script_text)

    def test_analysis_stage_rejects_multiple_vhdl_filelists_in_single_module(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_cfg(
                root,
                modules=[
                    AnalysisModule(
                        name="dut",
                        worklib="dut_lib",
                        vhdl_filelist=[str(root / "gdc_lib.f"), str(root / "isp_lib.f")],
                    )
                ],
            )
            workdir = root / "com" / cfg.database.name
            renderer = TemplateRenderer(DEFAULT_TEMPLATES_DIR)
            with self.assertRaisesRegex(BuildError, "single -work library"):
                run_analysis_stage(cfg, workdir, renderer, gen_only=True)

    def test_analysis_stage_rejects_non_dot_f_filelists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            renderer = TemplateRenderer(DEFAULT_TEMPLATES_DIR)
            workdir = root / "com" / "soc_db"
            bad_cases = [
                ("verilog", {"verilog_filelist": [str(root / "top.sv")]}),
                ("vhdl", {"vhdl_filelist": [str(root / "ip.vhd")]}),
                ("empty_stem", {"verilog_filelist": [str(root / ".f")]}),
                ("trailing_slash", {"verilog_filelist": [f"{root}/rtl/a.f/"]}),
            ]
            for label, kwargs in bad_cases:
                with self.subTest(case=label):
                    cfg = _make_cfg(
                        root,
                        modules=[AnalysisModule(name="dut", worklib="dut_lib", **kwargs)],
                    )
                    with self.assertRaisesRegex(BuildError, "must only contain '\\*\\.f' filelist paths"):
                        run_analysis_stage(cfg, workdir, renderer, gen_only=True)

    def test_ixcom_stage_renders_optional_artifacts_and_cleans_stale_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workdir = root / "com" / "soc_db"
            renderer = TemplateRenderer(DEFAULT_TEMPLATES_DIR)

            cfg_full = _make_cfg(
                root,
                wipe_modules=["bb_mod"],
                instance_stubs=["tb_dut_top.u_stub"],
                compiler_options=["setOpt foo bar"],
                tie_nets=[["tb_dut_top.tie0", "1'b0"]],
                keep_nets=["tb_dut_top.keep_sig"],
            )
            gen1, _ = run_ixcom_stage(cfg_full, workdir, renderer, gen_only=True)
            for fname in ("tieNet.qel", "keepNet.qel", "compilerOptions.qel", "stubConfig", "ixcom_build.csh"):
                self.assertTrue((workdir / fname).is_file(), f"Expected {fname}")
            self.assertEqual(len(gen1), 5)

            # Now empty all optional QEL/stub lists: stale files must be removed automatically.
            cfg_empty = _make_cfg(root)
            gen2, _ = run_ixcom_stage(cfg_empty, workdir, renderer, gen_only=True)
            self.assertEqual(gen2, [workdir / "ixcom_build.csh"])
            for fname in ("tieNet.qel", "keepNet.qel", "compilerOptions.qel", "stubConfig"):
                self.assertFalse((workdir / fname).exists(), f"Stale {fname} should be removed")

    def test_xrun_and_all_stage_ordering_gen_only_and_stop_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            cfg = _make_cfg(
                root,
                modules=[
                    AnalysisModule(
                        name="rtl_top",
                        worklib="rtl_top",
                        verilog_filelist=[str(root / "rtl.f")],
                    )
                ],
            )
            exec_order: list[str] = []

            def spy_all(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                exec_order.append(Path(cmd[-1]).name)
                return 0

            summary_all = run_build(cfg, "com_dir", "all", executor=spy_all)
            self.assertEqual(summary_all.workdir, root / "com_dir" / "soc_db")
            self.assertEqual(
                exec_order,
                ["analysis_rtl_top_vlan.csh", "ixcom_build.csh", "xrun_comp.csh"],
            )

            # gen_only must not invoke executor and must still render all scripts.
            summary_gen = run_build(cfg, "com_gen", "all", gen_only=True, executor=spy_all)
            self.assertEqual(len(exec_order), 3)
            self.assertTrue(all(r.skipped for r in summary_gen.run_results))

            # If ixcom fails under `--act all`, xrun must not execute.
            exec_fail: list[str] = []

            def fail_ixcom(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                sname = Path(cmd[-1]).name
                exec_fail.append(sname)
                return 5 if sname == "ixcom_build.csh" else 0

            with self.assertRaises(RunError):
                run_build(cfg, "com_fail", "all", executor=fail_ixcom)
            self.assertEqual(exec_fail, ["analysis_rtl_top_vlan.csh", "ixcom_build.csh"])

            with self.assertRaisesRegex(BuildError, "Unsupported build action"):
                run_build(cfg, "com_bad", "bogus")

    def test_cli_build_end_to_end_gen_only_and_error_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            toml_path = root / "demo_db.toml"
            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'demo_db'",
                        "top = 'top_mod'",
                        "[env]",
                        f"emu_root = '{tmp}'",
                        "[emulator]",
                        "active = 'z2'",
                        "[emulator.machines.z2]",
                        "host = 'emu1'",
                        "[analysis]",
                        "[[analysis.module]]",
                        "name = 'm1'",
                        "verilog_filelist = ['rtl.f']",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc = cli_main(
                    ["build", "--db-cfg", str(toml_path), "--comdir", "builds", "--act", "all", "--gen-only"]
                )
            self.assertEqual(rc, 0)
            self.assertIn("OK (gen-only): build --act all", out_buf.getvalue())
            workdir = root / "builds" / "demo_db"
            self.assertIn(str(workdir), out_buf.getvalue())
            for expected in (
                "libmap.rc",
                "analysis_m1_vlan.csh",
                "ixcom_build.csh",
                "xrun_comp.csh",
            ):
                self.assertTrue((workdir / expected).is_file())
            self.assertTrue(os.access(workdir / "ixcom_build.csh", os.X_OK))

            # Empty post-expansion comdir -> exit code 2 (ConfigError)
            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                rc_bad = cli_main(
                    ["build", "--db-cfg", str(toml_path), "--comdir", "   ", "--act", "all", "--gen-only"]
                )
            self.assertEqual(rc_bad, 2)
            self.assertIn("--comdir must not be empty", err_buf.getvalue())

    def test_run_build_multi_act_sequential_and_stop_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            cfg = _make_cfg(
                root,
                modules=[
                    AnalysisModule(
                        name="rtl_top",
                        worklib="rtl_top",
                        verilog_filelist=[str(root / "rtl.f")],
                    )
                ],
            )
            exec_ai: list[str] = []

            def spy_ai(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                exec_ai.append(Path(cmd[-1]).name)
                return 0

            summary_ai = run_build(cfg, "com_ai", "analysis,ixcom", executor=spy_ai)
            self.assertEqual(summary_ai.action, "analysis,ixcom")
            self.assertEqual(exec_ai, ["analysis_rtl_top_vlan.csh", "ixcom_build.csh"])
            self.assertFalse((summary_ai.workdir / "xrun_comp.csh").exists())

            exec_ix: list[str] = []

            def spy_ix(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                exec_ix.append(Path(cmd[-1]).name)
                return 0

            summary_ix = run_build(cfg, "com_ix", "ixcom,xrun", executor=spy_ix)
            self.assertEqual(summary_ix.action, "ixcom,xrun")
            self.assertEqual(exec_ix, ["ixcom_build.csh", "xrun_comp.csh"])
            self.assertFalse((summary_ix.workdir / "analysis_rtl_top_vlan.csh").exists())

            exec_fail: list[str] = []

            def fail_analysis(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                sname = Path(cmd[-1]).name
                exec_fail.append(sname)
                return 3 if sname == "analysis_rtl_top_vlan.csh" else 0

            with self.assertRaises(RunError):
                run_build(cfg, "com_fail_ai", "analysis,ixcom", executor=fail_analysis)
            self.assertEqual(exec_fail, ["analysis_rtl_top_vlan.csh"])

            for bad in ("all,ixcom", "analysis,analysis", "analysis,", "analysis, ixcom"):
                with self.subTest(bad=bad), self.assertRaisesRegex(BuildError, "Unsupported build action"):
                    run_build(cfg, "com_bad_multi", bad)

            toml_path = root / "soc_db.toml"
            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'soc_db'",
                        "top = 'tb_dut_top'",
                        "[env]",
                        f"emu_root = '{tmp}'",
                        "[emulator]",
                        "active = 'z2'",
                        "[emulator.machines.z2]",
                        "host = 'emu_z2'",
                        "[[analysis.module]]",
                        "name = 'm1'",
                        "verilog_filelist = ['rtl.f']",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc = cli_main(
                    [
                        "build",
                        "--db-cfg",
                        str(toml_path),
                        "--comdir",
                        "builds",
                        "--act",
                        "analysis,ixcom",
                        "--gen-only",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn("OK (gen-only): build --act analysis,ixcom", out_buf.getvalue())
            workdir = root / "builds" / "soc_db"
            for expected in ("libmap.rc", "analysis_m1_vlan.csh", "ixcom_build.csh"):
                self.assertTrue((workdir / expected).is_file())
            self.assertFalse((workdir / "xrun_comp.csh").exists())

    def test_run_worklib_groups_cancels_pending_and_terminates_on_keyboard_interrupt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = []
            for idx in range(3):
                script = root / f"t{idx + 1}.csh"
                script.write_text("#!/usr/bin/env tcsh\nexit 0\n", encoding="utf-8")
                scripts.append(script)

            groups = [
                [
                    RunTask(name="t1", script_path=scripts[0], cwd=root),
                    RunTask(name="t2", script_path=scripts[1], cwd=root),
                ],
                [RunTask(name="t3", script_path=scripts[2], cwd=root)],
            ]

            t1_started = threading.Event()
            release_t1 = threading.Event()
            started_scripts: list[str] = []

            def fake_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                started_scripts.append(Path(cmd[-1]).stem)
                t1_started.set()
                release_t1.wait(timeout=3.0)
                return -15

            def interrupt_wait(self_fut: Future[object], timeout: float | None = None) -> object:
                self.assertTrue(t1_started.wait(timeout=3.0))
                raise KeyboardInterrupt()

            with mock.patch.object(Future, "result", interrupt_wait):
                with mock.patch(
                    "kemu_src.build.terminate_active_processes",
                    side_effect=lambda: release_t1.set(),
                ) as mock_term:
                    with self.assertRaises(KeyboardInterrupt):
                        _run_worklib_groups(
                            groups,
                            EnvSection(emu_root=root),
                            max_workers=1,
                            gen_only=False,
                            executor=fake_exec,
                        )
            mock_term.assert_called_once()
            self.assertEqual(started_scripts, ["t1"])


if __name__ == "__main__":
    unittest.main()
