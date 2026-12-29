"""Unit tests for `kemu_src.db_config`."""

from __future__ import annotations

import contextlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from kemu_src.db_config import (
    ConfigError,
    load_db_config,
    parse_build_actions,
    validate_for_command,
    validate_name,
)

_REPO_ROOT = Path(__file__).resolve().parent.parent


_MIN_EMULATOR = "[emulator]\nactive='z2'\n[emulator.machines]\nz2={host='z2'}\n"


class TestDbConfig(unittest.TestCase):
    """Test strict 8-section TOML parsing, path resolution, and error checks."""

    def _write_toml(self, directory: Path, content: str, name: str = "db.toml") -> Path:
        path = directory / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_load_example_ixcom_database_toml(self) -> None:
        example_no_ext = str(_REPO_ROOT / "examples" / "ixcom_database")
        cfg = load_db_config(example_no_ext)
        self.assertEqual(cfg.database.name, "ixcom_database")
        self.assertEqual(cfg.database.top, "tb_dut_top")
        self.assertEqual(cfg.env.emu_root, Path("/proj/soc/emu"))
        self.assertEqual(cfg.env.setup_scripts, ["/proj/soc/emu/env/setup_palladium.csh"])
        self.assertEqual(cfg.emulator.active, "horizon_z2")
        self.assertEqual(
            cfg.emulator.machines["emu_z2"].et3confg,
            "/proj/soc/emu/match3/scd.et3confg.emu_z2",
        )
        self.assertEqual(len(cfg.analysis.modules), 3)
        self.assertEqual(cfg.analysis.modules[0].worklib, "dut_lib")
        self.assertEqual(cfg.analysis.modules[1].worklib, "gdc_lib")
        self.assertEqual(cfg.analysis.modules[2].worklib, "tb_lib")
        self.assertEqual(cfg.ixcom.boards, "0-11")
        self.assertEqual(cfg.sim.tcl_file, "/proj/soc/emu/sim/run_sa.tcl")
        self.assertEqual(
            cfg.sim.runtime_options,
            [
                "xeset allowExtraForcing warn",
                "xeset mtHost {host1 host2}",
                "xc on -xt0 -zt0 -tbrun",
                "run -swap",
            ],
        )
        self.assertEqual(cfg.release.dest_dir, "/proj/soc/emu/release")
        for cmd, act in [("build", "all"), ("sim", ""), ("release", "")]:
            validate_for_command(cfg, cmd, act=act)

    def test_missing_toml_file_raises_config_error(self) -> None:
        with self.assertRaisesRegex(ConfigError, "not found"):
            load_db_config("/nonexistent/does_not_exist")

    def test_filename_stem_mismatch_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = self._write_toml(
                Path(tmp),
                "[database]\nname='different_db'\n[env]\nemu_root='/proj/emu'\n",
                "expected_db.toml",
            )
            with self.assertRaisesRegex(ConfigError, "does not match"):
                load_db_config(str(p))

    def test_emulator_active_required_on_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cases = [
                ("missing_emu.toml", "[database]\nname='missing_emu'\n[env]\nemu_root='/proj/emu'\n", "Missing required \\[emulator\\]"),
                ("empty_active.toml", "[database]\nname='empty_active'\n[env]\nemu_root='/proj/emu'\n[emulator]\nactive=''\n", "\\[emulator\\]\\.active is required"),
                ("undef_active.toml", "[database]\nname='undef_active'\n[env]\nemu_root='/proj/emu'\n[emulator]\nactive='z3'\n[emulator.machines]\nz2={host='z2'}\n", "not defined in \\[emulator.machines\\]"),
            ]
            for fname, body, pattern in cases:
                p = self._write_toml(Path(tmp), body, fname)
                with self.subTest(fname=fname):
                    with self.assertRaisesRegex(ConfigError, pattern):
                        load_db_config(str(p))

    def test_unknown_top_section_and_unknown_key_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p1 = self._write_toml(
                Path(tmp),
                "[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n[bogus]\na=1\n",
                "sec.toml",
            )
            with self.assertRaisesRegex(ConfigError, "Unknown top-level section"):
                load_db_config(str(p1))

            p2 = self._write_toml(
                Path(tmp),
                "[database]\nname='x'\nlegacy_flag=true\n[env]\nemu_root='/proj/emu'\n",
                "key.toml",
            )
            with self.assertRaisesRegex(ConfigError, "Unknown key\\(s\\) in \\[database\\]: legacy_flag"):
                load_db_config(str(p2))

    def test_strict_env_isolation_and_var_expansion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = self._write_toml(
                Path(tmp),
                """
[database]
name = 'soc_db'
top = 'tb_top'

[env]
emu_root = '/proj/soc/emu'
setup_scripts = ['../common/setup.csh', '${EMU_ROOT}/env/${TAG}.csh']

[env.vars]
TAG = 'rtl_v1'
SUB = '${TAG}_sub'
EXT_LEAK_GUARD = 'ok'

[emulator]
active = 'z2'

[emulator.machines]
z2 = { host = 'z2' }

[xrun]
cpp_files = ['tb/${SUB}/avip.cpp']
""",
                "soc_db.toml",
            )
            with mock.patch.dict(os.environ, {"UNDECLARED_EXT": "leak"}, clear=False):
                cfg = load_db_config(str(p))

            self.assertEqual(
                cfg.env.setup_scripts,
                ["/proj/soc/common/setup.csh", "/proj/soc/emu/env/rtl_v1.csh"],
            )
            self.assertEqual(cfg.xrun.cpp_files, ["/proj/soc/emu/tb/rtl_v1_sub/avip.cpp"])
            self.assertEqual(cfg.resolve_path("../rel/${SUB}"), Path("/proj/soc/rel/rtl_v1_sub"))

            p_leak = self._write_toml(
                Path(tmp),
                "[database]\nname='leak'\n[env]\nemu_root='/proj/emu'\nsetup_scripts=['${UNDECLARED_EXT}/s.csh']\n",
                "leak.toml",
            )
            with mock.patch.dict(os.environ, {"UNDECLARED_EXT": "leak"}, clear=False):
                with self.assertRaisesRegex(ConfigError, "undefined variable"):
                    load_db_config(str(p_leak))

    def test_bare_dollar_var_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = self._write_toml(
                Path(tmp),
                "[database]\nname='x'\n[env]\nemu_root='/proj/emu'\nsetup_scripts=['$EMU_ROOT/s.csh']\n",
            )
            with self.assertRaisesRegex(ConfigError, "bare variable syntax"):
                load_db_config(str(p))

    def test_malformed_and_unclosed_brace_var_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cases = [
                ("bad_num.toml", "${1BAD}/s.csh", "malformed variable syntax"),
                ("bad_dash.toml", "${FOO-BAR}/s.csh", "malformed variable syntax"),
                ("bad_empty.toml", "${}/s.csh", "malformed variable syntax"),
                ("bad_nested.toml", "${FOO_${EMU_ROOT}}/s.csh", "malformed variable syntax"),
                ("bad_unclosed.toml", "${UNCLOSED/s.csh", "unclosed variable syntax"),
            ]
            for fname, script_val, pattern in cases:
                stem = Path(fname).stem
                p = self._write_toml(
                    Path(tmp),
                    (
                        f"[database]\nname='{stem}'\n[env]\nemu_root='/proj/emu'\n"
                        f"setup_scripts=['{script_val}']\n{_MIN_EMULATOR}"
                    ),
                    fname,
                )
                with self.subTest(fname=fname):
                    with self.assertRaisesRegex(ConfigError, pattern):
                        load_db_config(str(p))

    def test_env_constraints_and_type_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cases = [
                (
                    "rel_root.toml",
                    "[database]\nname='x'\n[env]\nemu_root='relative/path'\n",
                    "absolute path",
                ),
                (
                    "emu_root_in_vars.toml",
                    "[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n[env.vars]\nEMU_ROOT='/other'\n",
                    "must not define EMU_ROOT",
                ),
                (
                    "both_xe_host.toml",
                    "[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n[env.vars]\nXE_HOST='h'\nXE_HOST_FILE='f'\n",
                    "XE_HOST and XE_HOST_FILE",
                ),
                (
                    "bad_var_num.toml",
                    "[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n[env.vars]\n'1BAD'='x'\n",
                    "Invalid \\[env\\.vars\\] key",
                ),
                (
                    "bad_var_dash.toml",
                    "[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n[env.vars]\n'FOO-BAR'='x'\n",
                    "Invalid \\[env\\.vars\\] key",
                ),
                (
                    "bad_var_space.toml",
                    "[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n[env.vars]\n'A B'='x'\n",
                    "Invalid \\[env\\.vars\\] key",
                ),
                (
                    "bool_workers.toml",
                    f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n{_MIN_EMULATOR}[analysis]\nmax_workers=true\n",
                    "must be an integer",
                ),
                (
                    "bad_tie_net.toml",
                    f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n{_MIN_EMULATOR}[ixcom]\ntie_nets=[['only_one']]\n",
                    "2-element list",
                ),
                (
                    "empty_tie_net_var.toml",
                    (
                        f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n"
                        f"[env.vars]\nEMPTY=''\n{_MIN_EMULATOR}[ixcom]\ntie_nets=[['${{EMPTY}}', '0']]\n"
                    ),
                    "2-element list of non-empty strings",
                ),
                (
                    "space_tie_net_var.toml",
                    (
                        f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n"
                        f"[env.vars]\nSPACE='   '\n{_MIN_EMULATOR}[ixcom]\ntie_nets=[['sig', '${{SPACE}}']]\n"
                    ),
                    "2-element list of non-empty strings",
                ),
                (
                    "bad_wipe.toml",
                    f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n{_MIN_EMULATOR}[ixcom]\nwipe_modules=['bad.mod']\n",
                    "Invalid \\[ixcom\\]\\.wipe_modules\\[0\\]",
                ),
                (
                    "no_flist.toml",
                    f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n{_MIN_EMULATOR}[[analysis.module]]\nname='dut'\n",
                    "at least one of verilog_filelist or vhdl_filelist",
                ),
                (
                    "dup_mod.toml",
                    (
                        f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n{_MIN_EMULATOR}"
                        "[[analysis.module]]\nname='dut'\nverilog_filelist=['a.f']\n"
                        "[[analysis.module]]\nname='dut'\nverilog_filelist=['b.f']\n"
                    ),
                    "Duplicate \\[\\[analysis\\.module\\]\\] name: 'dut'",
                ),
                (
                    "multi_vhdl_flist.toml",
                    (
                        f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n{_MIN_EMULATOR}"
                        "[[analysis.module]]\nname='dut'\nvhdl_filelist=['gdc_lib.f', 'isp_lib.f']\n"
                    ),
                    "at most 1 filelist per \\[\\[analysis\\.module\\]\\]",
                ),
                (
                    "vlog_non_dot_f_sv.toml",
                    (
                        f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n{_MIN_EMULATOR}"
                        "[[analysis.module]]\nname='dut'\nverilog_filelist=['rtl/top.sv']\n"
                    ),
                    "must be a '\\*\\.f' filelist path",
                ),
                (
                    "vlog_non_dot_f_list.toml",
                    (
                        f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n{_MIN_EMULATOR}"
                        "[[analysis.module]]\nname='dut'\nverilog_filelist=['rtl/rtl.list']\n"
                    ),
                    "must be a '\\*\\.f' filelist path",
                ),
                (
                    "vlog_non_dot_f_upper.toml",
                    (
                        f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n{_MIN_EMULATOR}"
                        "[[analysis.module]]\nname='dut'\nverilog_filelist=['rtl/RTL.F']\n"
                    ),
                    "must be a '\\*\\.f' filelist path",
                ),
                (
                    "vlog_empty_stem_dot_f.toml",
                    (
                        f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n{_MIN_EMULATOR}"
                        "[[analysis.module]]\nname='dut'\nverilog_filelist=['dir/.f']\n"
                    ),
                    "must be a '\\*\\.f' filelist path",
                ),
                (
                    "vlog_trailing_slash_dot_f.toml",
                    (
                        f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n{_MIN_EMULATOR}"
                        "[[analysis.module]]\nname='dut'\nverilog_filelist=['rtl/a.f/']\n"
                    ),
                    "must be a '\\*\\.f' filelist path",
                ),
                (
                    "vhdl_non_dot_f.toml",
                    (
                        f"[database]\nname='x'\n[env]\nemu_root='/proj/emu'\n{_MIN_EMULATOR}"
                        "[[analysis.module]]\nname='dut'\nvhdl_filelist=['rtl/ip.vhd']\n"
                    ),
                    "must be a '\\*\\.f' filelist path",
                ),
            ]
            for fname, body, pattern in cases:
                stem = Path(fname).stem
                p = self._write_toml(Path(tmp), body.replace("name='x'", f"name='{stem}'"), fname)
                with self.subTest(fname=fname):
                    with self.assertRaisesRegex(ConfigError, pattern):
                        load_db_config(str(p))

    def test_on_demand_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = self._write_toml(
                Path(tmp),
                """
[database]
name = 'min_db'

[env]
emu_root = '/proj/emu'

[emulator]
active = 'z2'

[emulator.machines]
z2 = { host = 'z2' }

[release]
dest_dir = 'rel'
include = ['xc_work']
""",
                "min_db.toml",
            )
            cfg = load_db_config(str(p))
            # `release` does not need `[database].top` or `[[analysis.module]]`
            validate_for_command(cfg, "release")

            # `build` requires `[database].top` and `analysis`/`all` require `[[analysis.module]]`
            with self.assertRaisesRegex(ConfigError, "top"):
                validate_for_command(cfg, "build", act="analysis")
            with self.assertRaisesRegex(ConfigError, "top"):
                validate_for_command(cfg, "build", act="ixcom")

            p_with_top = self._write_toml(
                Path(tmp),
                """
[database]
name = 'top_only'
top = 'tb_top'

[env]
emu_root = '/proj/emu'

[emulator]
active = 'z2'

[emulator.machines]
z2 = { host = 'z2' }
""",
                "top_only.toml",
            )
            cfg2 = load_db_config(str(p_with_top))
            validate_for_command(cfg2, "build", act="ixcom")
            validate_for_command(cfg2, "sim")
            with self.assertRaisesRegex(ConfigError, "analysis.module"):
                validate_for_command(cfg2, "build", act="analysis")
            with self.assertRaisesRegex(ConfigError, "release"):
                validate_for_command(cfg2, "release")

    def test_trailing_newline_in_name_rejected(self) -> None:
        with self.assertRaisesRegex(ConfigError, "Invalid test"):
            validate_name("test", "dut\n")

        with tempfile.TemporaryDirectory() as tmp:
            p = self._write_toml(
                Path(tmp),
                (
                    f"[database]\nname='nl_db'\ntop='top'\n[env]\nemu_root='/proj/emu'\n{_MIN_EMULATOR}"
                    '[[analysis.module]]\nname="dut\\n"\nverilog_filelist=["a.f"]\n'
                ),
                "nl_db.toml",
            )
            with self.assertRaisesRegex(ConfigError, "Invalid \\[analysis\\.module\\[0\\]\\]\\.name"):
                load_db_config(str(p))

    def test_parse_build_actions_and_multi_act_validation(self) -> None:
        self.assertEqual(parse_build_actions("all"), ("analysis", "ixcom", "xrun"))
        self.assertEqual(parse_build_actions("analysis"), ("analysis",))
        self.assertEqual(parse_build_actions("analysis,ixcom"), ("analysis", "ixcom"))
        self.assertEqual(parse_build_actions("ixcom,xrun"), ("ixcom", "xrun"))
        self.assertEqual(parse_build_actions("analysis,xrun"), ("analysis", "xrun"))
        self.assertEqual(parse_build_actions("analysis,ixcom,xrun"), ("analysis", "ixcom", "xrun"))

        invalid_acts = (
            "",
            "bogus",
            "comp",
            "all,ixcom",
            "ixcom,all",
            "analysis,analysis",
            "analysis,",
            ",ixcom",
            "analysis,,ixcom",
            "analysis, ixcom",
        )
        for bad in invalid_acts:
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_build_actions(bad)

        with tempfile.TemporaryDirectory() as tmp:
            p_with_top = self._write_toml(
                Path(tmp),
                (
                    "[database]\nname = 'top_only'\ntop = 'tb_top'\n"
                    "[env]\nemu_root = '/proj/emu'\n"
                    f"{_MIN_EMULATOR}"
                ),
                "top_only.toml",
            )
            cfg = load_db_config(str(p_with_top))
            validate_for_command(cfg, "build", act="ixcom,xrun")
            with self.assertRaisesRegex(ConfigError, "analysis.module"):
                validate_for_command(cfg, "build", act="analysis,ixcom")
            with self.assertRaisesRegex(ConfigError, "Cannot combine 'all'"):
                validate_for_command(cfg, "build", act="all,ixcom")

    def test_strict_list_path_and_file_read_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Non-UTF-8 TOML file raises ConfigError instead of uncaught UnicodeDecodeError
            bad_utf8 = root / "bad_utf8.toml"
            bad_utf8.write_bytes(b"\xff\xfe[database]\n")
            with self.assertRaisesRegex(ConfigError, "Failed to read config"):
                load_db_config(str(bad_utf8))

            header = "[database]\nname = 'guard_db'\ntop = 'tb'\n"
            bad_configs = [
                ("quote_emu_root", f"{header}[env]\nemu_root = \"/proj/a'b\"\n{_MIN_EMULATOR}", "quotes or control"),
                ("ctrl_env_var", f'{header}[env]\nemu_root = "/proj/emu"\n[env.vars]\nA = "x\\ny"\n{_MIN_EMULATOR}', "control characters"),
                ("quote_path", f'{header}[env]\nemu_root = "/proj/emu"\nsetup_scripts = ["a\'b.csh"]\n{_MIN_EMULATOR}', "quotes or control"),
                ("blank_queue", f"{header}[env]\nemu_root = '/proj/emu'\nqueues = ['  ']\n{_MIN_EMULATOR}", "must not be empty"),
                ("space_queue", f"{header}[env]\nemu_root = '/proj/emu'\nqueues = ['q 1']\n{_MIN_EMULATOR}", "must not contain whitespace"),
                ("space_libmaprc", f"{header}[env]\nemu_root = '/proj/emu'\n{_MIN_EMULATOR}[analysis]\ndefault_libmaprc = 'my dir/libmap.rc'\n", "must not contain whitespace"),
                ("blank_define", f"{header}[env]\nemu_root = '/proj/emu'\n{_MIN_EMULATOR}[analysis]\ndefine_list = ['']\n", "must not be empty"),
                ("space_define", f"{header}[env]\nemu_root = '/proj/emu'\n{_MIN_EMULATOR}[analysis]\ndefine_list = ['A B']\n", "must not contain whitespace"),
                ("ctrl_tie_nets", f'{header}[env]\nemu_root = "/proj/emu"\n{_MIN_EMULATOR}[ixcom]\ntie_nets = [["tb.sig", "1\\u0001"]]\n', "must not contain control characters"),
                ("blank_sim_opt", f"{header}[env]\nemu_root = '/proj/emu'\n{_MIN_EMULATOR}[sim]\nopts = ['   ']\n", "must not be empty"),
            ]
            for label, body, pattern in bad_configs:
                with self.subTest(case=label):
                    p = self._write_toml(root, body, "guard_db.toml")
                    with self.assertRaisesRegex(ConfigError, pattern):
                        load_db_config(str(p))

            valid = self._write_toml(
                root,
                f"{header}[env]\nemu_root = '/proj/emu'\n[env.vars]\nSUB = 'out'\n{_MIN_EMULATOR}",
                "guard_db.toml",
            )
            cfg = load_db_config(str(valid))
            with contextlib.chdir(root):
                self.assertEqual(cfg.resolve_cli_path("./db", "--comdir"), (root / "db").resolve())
                self.assertEqual(cfg.resolve_cli_path("${SUB}/work", "--comdir"), (root / "out" / "work").resolve())
                self.assertEqual(cfg.resolve_cli_path("${EMU_ROOT}/work", "--comdir"), Path("/proj/emu/work"))
            with self.assertRaisesRegex(ConfigError, "--comdir must not be empty"):
                cfg.resolve_cli_path("   ", "--comdir")

    def test_load_example_mixed_hdl_demo_and_render_gen_only(self) -> None:
        from kemu_src.build import run_build
        from kemu_src.sim import run_sim

        demo_dir = _REPO_ROOT / "examples" / "mixed_hdl_demo"
        cfg = load_db_config(str(demo_dir / "mixed_hdl_demo"))
        self.assertEqual(cfg.database.name, "mixed_hdl_demo")
        self.assertEqual(cfg.database.top, "tb_mixed_top")
        for cmd, act in [("build", "all"), ("sim", ""), ("release", "")]:
            validate_for_command(cfg, cmd, act=act)

        companion_rel_paths = (
            "flist/vhdl_core.f",
            "flist/dut_rtl.f",
            "flist/tb_top.f",
            "rtl/vhdl/vhdl_mac_core.vhd",
            "rtl/sv/demo_pkg.sv",
            "rtl/sv/sv_post_stage.sv",
            "rtl/verilog/ana_sensor_stub.v",
            "rtl/verilog/verilog_dut_top.v",
            "tb/tb_mixed_top.sv",
            "tb/sw_sim_mon.sv",
            "tb/dpi_mon.cpp",
            "sim/run_sa.tcl",
            "clocks/mixed_hdl_clocks.xlsx",
            "clocks/clocks.qel",
        )
        for rel in companion_rel_paths:
            self.assertTrue((demo_dir / rel).is_file(), msg=f"Missing demo file: {rel}")

        for fl_rel in ("flist/vhdl_core.f", "flist/dut_rtl.f", "flist/tb_top.f"):
            self.assertNotIn("#", (demo_dir / fl_rel).read_text(encoding="utf-8"))

        dut_v = (demo_dir / "rtl" / "verilog" / "verilog_dut_top.v").read_text(encoding="utf-8")
        for inst_marker in ("vhdl_mac_core u_vhdl_mac", "sv_post_stage u_sv_post", "ana_sensor_stub u_ana_sensor"):
            self.assertIn(inst_marker, dut_v)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            com_dir = root / "com"
            sim_dir = root / "sim"
            build_summary = run_build(cfg, com_dir, "all", gen_only=True)
            db_workdir = build_summary.workdir
            self.assertEqual(db_workdir, com_dir / "mixed_hdl_demo")

            libmap_text = (db_workdir / "libmap.rc").read_text(encoding="utf-8")
            for token in (
                "include /tools/cadence/IXCOM/2508.s003/share/packages/libmaprc",
                "vhdl_lib => ./WORK/vhdl_lib",
                "dut_lib => ./WORK/dut_lib",
                "tb_lib => ./WORK/tb_lib",
                "ixcom_clks => ./WORK/ixcom_clks",
            ):
                self.assertIn(token, libmap_text)

            gen_clk_text = (db_workdir / "gen_clk.csh").read_text(encoding="utf-8")
            self.assertIn("ixclkgen", gen_clk_text)
            self.assertIn("clocks/clocks.qel", gen_clk_text)
            self.assertIn('-hierarchy "tb_mixed_top."', gen_clk_text)

            clk_vlan_text = (db_workdir / "analysis_ixcom_clks_vlan.csh").read_text(encoding="utf-8")
            self.assertIn("-work ixcom_clks", clk_vlan_text)
            self.assertIn("'./ixcom_clks.sv'", clk_vlan_text)

            vhan_text = (db_workdir / "analysis_vhdl_core_vhan.csh").read_text(encoding="utf-8")
            for token in ("vhan", "-work vhdl_lib", "-64", "-93", "flist/vhdl_core.f"):
                self.assertIn(token, vhan_text)

            dut_vlan_text = (db_workdir / "analysis_dut_rtl_vlan.csh").read_text(encoding="utf-8")
            self.assertIn("-work dut_lib", dut_vlan_text)
            self.assertIn("flist/dut_rtl.f", dut_vlan_text)

            tb_vlan_text = (db_workdir / "analysis_tb_top_vlan.csh").read_text(encoding="utf-8")
            self.assertIn("-work tb_lib", tb_vlan_text)
            self.assertIn("flist/tb_top.f", tb_vlan_text)

            compiler_opts_text = (db_workdir / "compilerOptions.qel").read_text(encoding="utf-8")
            self.assertIn("compilerOption -add {SAProtocol CLASSIC}", compiler_opts_text)
            self.assertIn("source ./tieNet.qel", compiler_opts_text)
            self.assertIn("source ./keepNet.qel", compiler_opts_text)

            keep_text = (db_workdir / "keepNet.qel").read_text(encoding="utf-8")
            self.assertIn("keepNet -add {tb_mixed_top.u_dut.vhdl_mac_val}", keep_text)

            tie_text = (db_workdir / "tieNet.qel").read_text(encoding="utf-8")
            self.assertIn("tieNet -add {tb_mixed_top.u_dut.scan_mode 0}", tie_text)

            stub_text = (db_workdir / "stubConfig").read_text(encoding="utf-8")
            self.assertIn("tb_mixed_top.u_dut.u_ana_sensor", stub_text)

            ixcom_text = (db_workdir / "ixcom_build.csh").read_text(encoding="utf-8")
            for token in (
                "+dut+tb_mixed_top+ixcom_clks",
                "-top tb_mixed_top",
                "-top ixcom_clks",
                "-timescale 1ps/1ps",
                "-instanceStubFile ./stubConfig",
                "-xmcompile",
                "-work tb_lib",
                "-L dut_lib",
                "-L vhdl_lib",
                "-L ixcom_clks",
            ):
                self.assertIn(token, ixcom_text)

            xrun_text = (db_workdir / "xrun_comp.csh").read_text(encoding="utf-8")
            for token in ("-dpi", "-top sw_sim_mon", "tb/sw_sim_mon.sv", "tb/dpi_mon.cpp"):
                self.assertIn(token, xrun_text)

            sim_summary = run_sim(cfg, db_workdir, sim_dir, "mixed_smoke_01", gen_only=True)
            run_tcl = (sim_summary.workdir / "run.tcl").read_text(encoding="utf-8")
            expected_run_sa = cfg.resolve_path("${DEMO_DIR}/sim/run_sa.tcl")
            for token in (
                "xc on -xt0 -zt0 -tbrun",
                "run -swap",
                f'source "{expected_run_sa}"',
            ):
                self.assertIn(token, run_tcl)

    def test_load_example_cdn_vuart_avip_toml_and_render_gen_only(self) -> None:
        from kemu_src.build import run_build
        from kemu_src.sim import run_sim

        demo_dir = _REPO_ROOT / "examples" / "cdn_vuart_avip"
        cfg = load_db_config(str(demo_dir / "cdn_vuart_avip"))
        self.assertEqual(cfg.database.name, "cdn_vuart_avip")
        self.assertEqual(cfg.database.top, "hw_top")
        for cmd, act in [("build", "all"), ("sim", ""), ("release", "")]:
            validate_for_command(cfg, cmd, act=act)

        flist_path = demo_dir / "vuart_hw.f"
        tcl_path = demo_dir / "run_sa.tcl"
        self.assertTrue(flist_path.is_file())
        self.assertTrue(tcl_path.is_file())
        flist_text = flist_path.read_text(encoding="utf-8")
        self.assertNotIn("#", flist_text)
        for token in (
            "+incdir+${AVIP_UTILS_DIR}/hdl",
            "+incdir+${VUART_AVIP_DIR}/hdl",
            "+libext+.sv",
            "-y ${VUART_AVIP_DIR}/hdl",
            "${AVIP_UTILS_DIR}/hdl/cdn_avip_utils_top.sv",
            "${VUART_CASE_DIR}/hw_top.sv",
            "${VUART_CASE_DIR}/dut0.sv",
            "${VUART_CASE_DIR}/dut1.sv",
        ):
            self.assertIn(token, flist_text)
        tcl_text = tcl_path.read_text(encoding="utf-8")
        self.assertIn("\nrun\n", tcl_text)
        self.assertIn("\nexit\n", tcl_text)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            com_dir = root / "com"
            sim_dir = root / "sim"
            build_summary = run_build(cfg, com_dir, "all", gen_only=True)
            db_workdir = build_summary.workdir
            self.assertEqual(db_workdir, com_dir / "cdn_vuart_avip")

            libmap_text = (db_workdir / "libmap.rc").read_text(encoding="utf-8")
            self.assertIn("vuart_lib => ./WORK/vuart_lib", libmap_text)

            vlan_text = (db_workdir / "analysis_vuart_hw_vlan.csh").read_text(encoding="utf-8")
            expected_vuart_f = cfg.resolve_path("${KEMU_HOME}/examples/cdn_vuart_avip/vuart_hw.f")
            for token in (
                "-vtimescale 1ns/1ns",
                "+define+CDN_AVIP_USING_DPI_AND_MULTI_CHANNEL",
                "+define+C_TEST_CONFIG",
                "+define+VUART_AVIP_FLOW",
                f"-f '{expected_vuart_f}'",
            ):
                self.assertIn(token, vlan_text)

            ixcom_text = (db_workdir / "ixcom_build.csh").read_text(encoding="utf-8")
            for token in (
                "-xmcompile",
                "-work vuart_lib",
                "+dut+hw_top",
                "-top hw_top",
                "+dut+cdn_avip_utils_top",
                "-top cdn_avip_utils_top",
            ):
                self.assertIn(token, ixcom_text)

            xrun_text = (db_workdir / "xrun_comp.csh").read_text(encoding="utf-8")
            for token in (
                "-dpi",
                "-top cdn_avip_sv_event",
                "-lAVIP_vuart_cpp",
                "cdn_avip_tool_dep_layer.cpp",
                "SendData/test.cpp",
            ):
                self.assertIn(token, xrun_text)

            sim_summary = run_sim(cfg, db_workdir, sim_dir, "send_data_01", gen_only=True)
            sim_csh = (sim_summary.workdir / "sim.csh").read_text(encoding="utf-8")
            run_tcl = (sim_summary.workdir / "run.tcl").read_text(encoding="utf-8")
            self.assertIn(
                "-sv_lib /proj/emu/avip_packages/cdn_vuart_avip/lib/64bit/libAVIP_vuart_cpp.so",
                sim_csh,
            )
            expected_vuart_tcl = cfg.resolve_path("${KEMU_HOME}/examples/cdn_vuart_avip/run_sa.tcl")
            for token in (
                "xc on -xt0 -zt0 -tbrun",
                "run -swap",
                f'source "{expected_vuart_tcl}"',
            ):
                self.assertIn(token, run_tcl)

    def test_sim_sw_fields_and_mode_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = self._write_toml(
                root,
                "\n".join(
                    [
                        "[database]",
                        "name = 'sw_cfg_db'",
                        "[env]",
                        f"emu_root = '{root}'",
                        "[env.vars]",
                        "SIM_DIR = 'sim'",
                        "[emulator]",
                        "active = 'z2'",
                        "[emulator.machines]",
                        "z2 = { host = 'emu1' }",
                        "[sim]",
                        "sw_tcl_file = '${SIM_DIR}/run_sw.tcl'",
                        "sw_opts = ['-xmfatal NOTEXP', '-status', '-exit']",
                    ]
                )
                + "\n",
                "sw_cfg_db.toml",
            )
            cfg = load_db_config(str(p))
            self.assertEqual(cfg.sim.sw_tcl_file, str(root / "sim" / "run_sw.tcl"))
            self.assertEqual(cfg.sim.sw_opts, ["-xmfatal NOTEXP", "-status", "-exit"])
            # `sw` mode skips [emulator].active requirement; `hw` mode enforces it
            from kemu_src.db_config import DbConfig, EmulatorSection

            no_emu_cfg = DbConfig(
                source_file=cfg.source_file,
                database=cfg.database,
                env=cfg.env,
                emulator=EmulatorSection(active="", machines={}),
                analysis=cfg.analysis,
                ixcom=cfg.ixcom,
                xrun=cfg.xrun,
                sim=cfg.sim,
                release=cfg.release,
            )
            validate_for_command(no_emu_cfg, "sim", sim_mode="sw")
            with self.assertRaisesRegex(ConfigError, r"\[emulator\]\.active is required"):
                validate_for_command(no_emu_cfg, "sim", sim_mode="hw")
            with self.assertRaisesRegex(ConfigError, "Unsupported simulation --mode"):
                validate_for_command(no_emu_cfg, "sim", sim_mode="bogus")


if __name__ == "__main__":
    unittest.main()
