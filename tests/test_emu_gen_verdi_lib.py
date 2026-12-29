"""Unit tests for `tools/emu_gen_verdi_lib`."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parent.parent
_TOOL_PATH = _REPO_ROOT / "tools" / "emu_gen_verdi_lib"


def _load_tool_module():
    loader = importlib.machinery.SourceFileLoader("emu_gen_verdi_lib", str(_TOOL_PATH))
    spec = importlib.util.spec_from_loader("emu_gen_verdi_lib", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["emu_gen_verdi_lib"] = mod
    loader.exec_module(mod)
    return mod


tool = _load_tool_module()


class TestEmuGenVerdiLib(unittest.TestCase):
    """Test strict TOML parsing, tcsh script generation, parallel scheduling, and CLI behavior."""

    def test_load_verdi_inputs_parses_schema_and_isolates_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            toml_path = root / "proj_db.toml"
            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'proj_db'",
                        "top = 'tb_top'",
                        "[env]",
                        f"emu_root = '{root}'",
                        "setup_scripts = ['env/setup.csh', '${CFG_DIR}/extra.csh']",
                        "[env.vars]",
                        "CFG_DIR = 'cfg'",
                        "LATE = '${CFG_DIR}/rtl'",
                        "EMU_COPY = '${EMU_ROOT}/copy'",
                        "[analysis]",
                        "max_workers = 7",
                        "default_libmaprc = 'cfg/default_libmap.rc'",
                        "define_list = ['GLOBAL', 'VALUE=${CFG_DIR}']",
                        "vlog_opts = ['-timescale 1ns/1ps', '-incdir ${LATE}']",
                        "vhdl_opts = ['-v93']",
                        "[[analysis.module]]",
                        "name = 'vhdl_mod'",
                        "vhdl_filelist = ['${LATE}/vhdl.f']",
                        "vhdl_opts = ['-relax']",
                        "[[analysis.module]]",
                        "name = 'verilog_mod'",
                        "worklib = 'vlog_lib'",
                        "verilog_filelist = ['rtl/vlog.f']",
                        "define_list = ['MOD_DEF']",
                        "vlog_opts = ['+max_error_count+1000']",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            old_emu_root = os.environ.get("EMU_ROOT")
            old_polluted = os.environ.get("POLLUTED_VERDI_VAR")
            try:
                os.environ["EMU_ROOT"] = "/should/be/ignored"
                os.environ["POLLUTED_VERDI_VAR"] = "polluted"
                inputs = tool.load_verdi_inputs(str(root / "proj_db"))
            finally:
                if old_emu_root is None:
                    os.environ.pop("EMU_ROOT", None)
                else:
                    os.environ["EMU_ROOT"] = old_emu_root
                if old_polluted is None:
                    os.environ.pop("POLLUTED_VERDI_VAR", None)
                else:
                    os.environ["POLLUTED_VERDI_VAR"] = old_polluted

            self.assertEqual(inputs.db_name, "proj_db")
            self.assertEqual(inputs.emu_root, root)
            self.assertEqual(
                inputs.env_vars,
                {
                    "CFG_DIR": "cfg",
                    "LATE": "cfg/rtl",
                    "EMU_COPY": str(root / "copy"),
                },
            )
            self.assertEqual(inputs.env_table["EMU_ROOT"], str(root))
            self.assertEqual(
                inputs.setup_scripts,
                [str(root / "env" / "setup.csh"), str(root / "cfg" / "extra.csh")],
            )
            self.assertEqual(inputs.max_workers, 7)
            self.assertEqual(inputs.define_list, ["GLOBAL", "VALUE=cfg"])
            self.assertEqual(
                inputs.vlog_opts,
                ["-timescale 1ns/1ps", "-incdir cfg/rtl"],
            )
            self.assertEqual(inputs.vhdl_opts, ["-v93"])

            vhdl_mod, verilog_mod = inputs.modules
            self.assertEqual(vhdl_mod.name, "vhdl_mod")
            self.assertEqual(vhdl_mod.worklib, "vhdl_mod")
            self.assertEqual(
                vhdl_mod.vhdl_filelists,
                [str(root / "cfg" / "rtl" / "vhdl.f")],
            )
            self.assertEqual(vhdl_mod.verilog_filelists, [])
            self.assertEqual(vhdl_mod.vhdl_opts, ["-relax"])
            self.assertEqual(vhdl_mod.define_list, [])
            self.assertEqual(vhdl_mod.vlog_opts, [])

            self.assertEqual(verilog_mod.name, "verilog_mod")
            self.assertEqual(verilog_mod.worklib, "vlog_lib")
            self.assertEqual(verilog_mod.verilog_filelists, [str(root / "rtl" / "vlog.f")])
            self.assertEqual(verilog_mod.define_list, ["MOD_DEF"])
            self.assertEqual(verilog_mod.vlog_opts, ["+max_error_count+1000"])

    def test_load_verdi_inputs_rejects_invalid_configs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def write_case(name: str, content: str) -> Path:
                path = root / name
                path.write_text(content, encoding="utf-8")
                return path

            def valid_env(extra: str = "") -> str:
                return "\n".join(["[database]", "name = 'db'", "[env]", f"emu_root = '{root}'"] + ([extra] if extra else []))

            module_line = "\n".join(
                ["[analysis]", "[[analysis.module]]", "name = 'm'", "verilog_filelist = ['rtl.f']"]
            )

            cases = [
                (
                    "missing env",
                    "[database]\nname = 'db'\n" + module_line,
                    "Missing required \\[env\\]",
                ),
                (
                    "unknown section",
                    valid_env("[bogus]\nx = 1") + "\n" + module_line,
                    "Unknown top-level section",
                ),
                (
                    "unknown env key",
                    valid_env("extra = 'x'") + "\n" + module_line,
                    "Unknown key\\(s\\) in \\[env\\]",
                ),
                (
                    "missing emu_root",
                    "[database]\nname = 'db'\n[env]\nbsub = false\n" + module_line,
                    "\\[env\\]\\.emu_root is required",
                ),
                (
                    "relative emu_root",
                    "[database]\nname = 'db'\n[env]\nemu_root = 'rel'\n" + module_line,
                    "absolute path",
                ),
                (
                    "emu_root variable syntax",
                    "[database]\nname = 'db'\n[env]\nemu_root = '${HOME}'\n" + module_line,
                    "literal absolute path without variable syntax",
                ),
                (
                    "vars redefine EMU_ROOT",
                    valid_env("[env.vars]\nEMU_ROOT = '/x'") + "\n" + module_line,
                    "must not define EMU_ROOT",
                ),
                (
                    "vars define both host styles",
                    valid_env("[env.vars]\nXE_HOST = 'h'\nXE_HOST_FILE = '/f'") + "\n" + module_line,
                    "cannot define both XE_HOST and XE_HOST_FILE",
                ),
                (
                    "env var bare syntax",
                    valid_env("[env.vars]\nBAD = '$HOME/x'") + "\n" + module_line,
                    "bare variable syntax",
                ),
                (
                    "env var undefined var",
                    valid_env("[env.vars]\nBAD = '${NOPE}/x'") + "\n" + module_line,
                    "undefined variable",
                ),
                (
                    "env var unclosed syntax",
                    valid_env("[env.vars]\nBAD = '${NOPE'") + "\n" + module_line,
                    "unclosed variable syntax",
                ),
                (
                    "env var bad key",
                    valid_env("[env.vars]\n1BAD = 'x'") + "\n" + module_line,
                    "Invalid \\[env\\.vars\\] key",
                ),
                (
                    "env var non-string",
                    valid_env("[env.vars]\nBAD = 1") + "\n" + module_line,
                    "must be a string",
                ),
                (
                    "empty setup script",
                    valid_env("setup_scripts = ['']") + "\n" + module_line,
                    "path must not be empty",
                ),
                (
                    "missing database",
                    "[env]\nemu_root = '"
                    + str(root)
                    + "'\n"
                    + module_line,
                    "Missing required \\[database\\]",
                ),
                (
                    "missing analysis",
                    valid_env(),
                    "Missing required \\[analysis\\]",
                ),
                (
                    "max_workers zero",
                    valid_env() + "\n[analysis]\nmax_workers = 0\n[[analysis.module]]\nname = 'm'\nverilog_filelist = ['rtl.f']",
                    "must be >= 1",
                ),
                (
                    "max_workers bool",
                    valid_env() + "\n[analysis]\nmax_workers = true\n[[analysis.module]]\nname = 'm'\nverilog_filelist = ['rtl.f']",
                    "must be an integer",
                ),
                (
                    "env bsub wrong type",
                    valid_env("bsub = 'yes'") + "\n" + module_line,
                    "must be a boolean",
                ),
                (
                    "env queues wrong type",
                    valid_env("queues = 'q'") + "\n" + module_line,
                    "must be a list of strings",
                ),
                (
                    "env bsub_opts bare variable",
                    valid_env("bsub_opts = ['$BAD']") + "\n" + module_line,
                    "bare variable syntax",
                ),
                (
                    "database top bare variable",
                    "[database]\nname = 'db'\ntop = '$TOP'\n[env]\nemu_root = '"
                    + str(root)
                    + "'\n"
                    + module_line,
                    "bare variable syntax",
                ),
                (
                    "default_libmaprc undefined variable",
                    valid_env()
                    + "\n[analysis]\ndefault_libmaprc = '${NOPE}/x'\n[[analysis.module]]\nname = 'm'\nverilog_filelist = ['rtl.f']",
                    "undefined variable",
                ),
                (
                    "module opts bare variable",
                    valid_env()
                    + "\n[analysis]\n[[analysis.module]]\nname = 'm'\nverilog_filelist = ['rtl.f']\nvlog_opts = ['$X']",
                    "bare variable syntax",
                ),
                (
                    "analysis opts wrong type",
                    valid_env()
                    + "\n[analysis]\nvlog_opts = '-x'\n[[analysis.module]]\nname = 'm'\nverilog_filelist = ['rtl.f']",
                    "must be a list of strings",
                ),
                (
                    "analysis opts blank item",
                    valid_env()
                    + "\n[analysis]\nvhdl_opts = ['   ']\n[[analysis.module]]\nname = 'm'\nverilog_filelist = ['rtl.f']",
                    "must not be empty",
                ),
                (
                    "analysis module not array",
                    valid_env() + "\n[analysis]\nmodule = 'x'",
                    "must be an array of tables",
                ),
                (
                    "module missing name",
                    valid_env()
                    + "\n[analysis]\n[[analysis.module]]\nverilog_filelist = ['rtl.f']",
                    "Invalid \\[analysis\\.module\\[0\\]\\]\\.name",
                ),
                (
                    "module invalid name",
                    valid_env()
                    + "\n[analysis]\n[[analysis.module]]\nname = 'bad name'\nverilog_filelist = ['rtl.f']",
                    "Invalid \\[analysis\\.module\\[0\\]\\]\\.name",
                ),
                (
                    "duplicate module name",
                    valid_env()
                    + "\n[analysis]\n[[analysis.module]]\nname = 'm'\nverilog_filelist = ['a.f']\n"
                    "[[analysis.module]]\nname = 'm'\nvhdl_filelist = ['b.f']",
                    "Duplicate \\[\\[analysis\\.module\\]\\] name",
                ),
                (
                    "module multiple vhdl filelists",
                    valid_env()
                    + "\n[analysis]\n[[analysis.module]]\nname = 'm'\n"
                    "vhdl_filelist = ['a.f', 'b.f']",
                    "at most 1 filelist per \\[\\[analysis\\.module\\]\\]",
                ),
                (
                    "module missing filelists",
                    valid_env() + "\n[analysis]\n[[analysis.module]]\nname = 'm'",
                    "must specify at least one",
                ),
                (
                    "module empty filelist",
                    valid_env()
                    + "\n[analysis]\n[[analysis.module]]\nname = 'm'\nverilog_filelist = ['']",
                    "path must not be empty",
                ),
                (
                    "module verilog non-.f sv",
                    valid_env()
                    + "\n[analysis]\n[[analysis.module]]\nname = 'm'\nverilog_filelist = ['rtl/top.sv']",
                    "must be a '\\*\\.f' filelist path",
                ),
                (
                    "module verilog uppercase .F",
                    valid_env()
                    + "\n[analysis]\n[[analysis.module]]\nname = 'm'\nverilog_filelist = ['rtl/RTL.F']",
                    "must be a '\\*\\.f' filelist path",
                ),
                (
                    "module verilog empty stem .f",
                    valid_env()
                    + "\n[analysis]\n[[analysis.module]]\nname = 'm'\nverilog_filelist = ['dir/.f']",
                    "must be a '\\*\\.f' filelist path",
                ),
                (
                    "module verilog trailing slash .f/",
                    valid_env()
                    + "\n[analysis]\n[[analysis.module]]\nname = 'm'\nverilog_filelist = ['rtl/a.f/']",
                    "must be a '\\*\\.f' filelist path",
                ),
                (
                    "module vhdl non-.f vhd",
                    valid_env()
                    + "\n[analysis]\n[[analysis.module]]\nname = 'm'\nvhdl_filelist = ['rtl/ip.vhd']",
                    "must be a '\\*\\.f' filelist path",
                ),
            ]

            for label, content, pattern in cases:
                with self.subTest(case=label):
                    path = write_case("db.toml", content)
                    with self.assertRaisesRegex(tool.ConfigError, pattern):
                        tool.load_verdi_inputs(str(path))

            mismatch = write_case(
                "other_name.toml",
                "\n".join(
                    [
                        "[database]",
                        "name = 'db'",
                        "[env]",
                        f"emu_root = '{root}'",
                        "[analysis]",
                        "[[analysis.module]]",
                        "name = 'm'",
                        "verilog_filelist = ['rtl.f']",
                    ]
                )
                + "\n",
            )
            with self.assertRaisesRegex(tool.ConfigError, "Filename stem 'other_name' does not match"):
                tool.load_verdi_inputs(str(mismatch))

            with self.assertRaisesRegex(tool.ConfigError, "--db-cfg must not be empty"):
                tool.load_verdi_inputs("   ")
            with self.assertRaisesRegex(tool.ConfigError, "config file not found"):
                tool.load_verdi_inputs(str(root / "missing_db"))

            bad_toml = write_case("bad_db.toml", "not = [toml\n")
            with self.assertRaisesRegex(tool.ConfigError, "Failed to parse TOML"):
                tool.load_verdi_inputs(str(bad_toml))

            bad_utf8 = root / "bad_utf8.toml"
            bad_utf8.write_bytes(b"\xff\xfe[env]\n")
            with self.assertRaisesRegex(tool.ConfigError, "Failed to read config"):
                tool.load_verdi_inputs(str(bad_utf8))

    def test_resolve_verdi_workdir_and_comdir_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            other_emu_root = root / "distinct_emu_root"
            env_table = {"EMU_ROOT": str(other_emu_root), "OUT_SUB": "builds/sub", "EMPTY": "   "}

            self.assertEqual(
                tool.resolve_verdi_workdir(other_emu_root, "com", "db1", env_table),
                root / "com" / "db1",
            )
            self.assertEqual(
                tool.resolve_verdi_workdir(other_emu_root, "../outside", "db1", env_table),
                (root / ".." / "outside" / "db1").resolve(),
            )
            self.assertEqual(
                tool.resolve_verdi_workdir(other_emu_root, "${OUT_SUB}", "db1", env_table),
                root / "builds" / "sub" / "db1",
            )
            self.assertEqual(
                tool.resolve_verdi_workdir(other_emu_root, "${EMU_ROOT}/com", "db1", env_table),
                other_emu_root / "com" / "db1",
            )
            self.assertEqual(
                tool.resolve_verdi_workdir(other_emu_root, str(root / "abs"), "db1", env_table),
                root / "abs" / "db1",
            )

            with self.assertRaisesRegex(tool.ConfigError, "--comdir must not be empty"):
                tool.resolve_verdi_workdir(root, "   ", "db1", env_table)
            with self.assertRaisesRegex(tool.ConfigError, "must not expand to empty string"):
                tool.resolve_verdi_workdir(root, "${EMPTY}", "db1", env_table)
            with self.assertRaisesRegex(tool.ConfigError, "undefined variable"):
                tool.resolve_verdi_workdir(root, "${NOPE}", "db1", env_table)
            with self.assertRaisesRegex(tool.ConfigError, "bare variable syntax"):
                tool.resolve_verdi_workdir(root, "$OUT_SUB", "db1", env_table)

    def test_run_verdi_lib_renders_scripts_cleans_stale_output_and_executes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            toml_path = root / "demo_db.toml"
            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'demo_db'",
                        "[env]",
                        f"emu_root = '{root}'",
                        "setup_scripts = ['env/setup.csh']",
                        "[env.vars]",
                        "XE_HOST_FILE = '/emu/scd.et3confg'",
                        "CFG = 'cfg'",
                        "[analysis]",
                        "max_workers = 2",
                        "define_list = ['GLOBAL_DEF']",
                        "vlog_opts = ['-timescale 1ns/1ps', '-incdir cfg/global_inc']",
                        "vhdl_opts = ['-v93']",
                        "[[analysis.module]]",
                        "name = 'vhd_only'",
                        "worklib = 'vhd_lib'",
                        "vhdl_filelist = ['rtl/vhd_a.f']",
                        "vhdl_opts = ['-relax', '-v2008']",
                        "[[analysis.module]]",
                        "name = 'vlog_only'",
                        "worklib = 'vlog_lib'",
                        "verilog_filelist = ['rtl/vlog_a.f', 'rtl/vlog_b.f']",
                        "define_list = ['MOD_DEF']",
                        "vlog_opts = ['-incdir ${CFG}/inc', '-debug_access+all']",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            inputs = tool.load_verdi_inputs(str(toml_path))
            workdir = root / "com_dir" / "demo_db"
            stale = workdir / "verdi_lib" / "stale_lib.txt"
            stale.parent.mkdir(parents=True)
            stale.write_text("stale\n", encoding="utf-8")

            calls: list[tuple[list[str], Path | None, Path | None]] = []

            def recording_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                calls.append((list(cmd), cwd, capture_log))
                if capture_log is not None:
                    capture_log.write_text("ok\n", encoding="utf-8")
                return 0

            results = tool.run_verdi_lib(inputs, workdir, executor=recording_exec)

            self.assertEqual(len(results), 2)
            self.assertFalse(stale.exists())
            self.assertTrue((workdir / "verdi_lib").is_dir())
            self.assertEqual(
                [Path(call[0][-1]).name for call in calls],
                ["verdi_lib_vhd_only_vhdl.csh", "verdi_lib_vlog_only_verilog.csh"],
            )
            for (cmd, cwd, capture_log), result in zip(calls, results):
                self.assertEqual(cmd, ["tcsh", "-f", str(result.job.script_path)])
                self.assertEqual(cwd, workdir)
                self.assertEqual(capture_log, result.job.log_path)
                self.assertEqual(result.returncode, 0)
                self.assertTrue(result.job.script_path.is_file())

            vhd_script_path = workdir / "verdi_lib_vhd_only_vhdl.csh"
            vhd = vhd_script_path.read_text(encoding="utf-8")
            self.assertTrue(vhd.startswith("#!/usr/bin/env tcsh\n"))
            self.assertIn(f"setenv EMU_ROOT '{root}'", vhd)
            self.assertIn("unsetenv XE_HOST\n", vhd)
            self.assertIn("setenv XE_HOST_FILE '/emu/scd.et3confg'", vhd)
            self.assertIn("setenv CFG 'cfg'", vhd)
            self.assertIn(
                f"source '{root / 'env' / 'setup.csh'}'\nif ( $status != 0 ) exit $status",
                vhd,
            )
            self.assertIn(f"cd '{workdir}'", vhd)
            self.assertIn("mkdir -p verdi_lib", vhd)
            self.assertIn("vhdlcom \\\n", vhd)
            self.assertIn("  -work 'verdi_lib/vhd_lib' \\\n", vhd)
            self.assertIn(f"  -f '{root / 'rtl' / 'vhd_a.f'}'\n", vhd)
            self.assertNotIn("+define+", vhd)
            self.assertNotIn("+max_error_count", vhd)
            for ignored_opt in ("-v93", "-relax", "-v2008"):
                self.assertNotIn(ignored_opt, vhd)

            vlog_script_path = workdir / "verdi_lib_vlog_only_verilog.csh"
            vlog = vlog_script_path.read_text(encoding="utf-8")
            self.assertIn("vericom -sv \\\n", vlog)
            self.assertIn("  -work 'verdi_lib/vlog_lib' \\\n", vlog)
            self.assertIn("  '+define+GLOBAL_DEF' \\\n", vlog)
            self.assertIn("  '+define+MOD_DEF' \\\n", vlog)
            self.assertIn(f"  -f '{root / 'rtl' / 'vlog_a.f'}' \\\n", vlog)
            self.assertIn(f"  -f '{root / 'rtl' / 'vlog_b.f'}' \\\n", vlog)
            self.assertIn("  +max_error_count+1000\n", vlog)
            self.assertEqual(vlog.count("+max_error_count+1000"), 1)
            for ignored_opt in ("-timescale", "-incdir", "-debug_access"):
                self.assertNotIn(ignored_opt, vlog)
            self.assertLess(vlog.index("GLOBAL_DEF"), vlog.index("MOD_DEF"))
            self.assertLess(vlog.index("vlog_b.f"), vlog.index("+max_error_count+1000"))

            for script_path in (vhd_script_path, vlog_script_path):
                mode = stat.S_IMODE(script_path.stat().st_mode)
                self.assertEqual(mode & 0o111, 0o111)
                self.assertEqual(script_path.read_bytes().count(b"\r\n"), 0)

            host_toml = root / "host_db.toml"
            host_toml.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'host_db'",
                        "[env]",
                        f"emu_root = '{root}'",
                        "[env.vars]",
                        "XE_HOST = 'emu_z2'",
                        "[analysis]",
                        "[[analysis.module]]",
                        "name = 'm'",
                        "verilog_filelist = ['rtl/v.f']",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            host_inputs = tool.load_verdi_inputs(str(host_toml))
            host_script = tool.render_compile_script(
                host_inputs, host_inputs.modules[0], "verilog", workdir
            )
            self.assertIn("unsetenv XE_HOST_FILE\n", host_script)
            self.assertNotIn("unsetenv XE_HOST\n", host_script)
            self.assertIn("setenv XE_HOST 'emu_z2'", host_script)

    def test_run_verdi_lib_parallel_groups_serial_within_worklib_and_failure_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            toml_path = root / "par_db.toml"
            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'par_db'",
                        "[env]",
                        f"emu_root = '{root}'",
                        "[analysis]",
                        "max_workers = 2",
                        "[[analysis.module]]",
                        "name = 'vhdl_a1'",
                        "worklib = 'lib_a'",
                        "vhdl_filelist = ['rtl/vhdl_a1.f']",
                        "[[analysis.module]]",
                        "name = 'vhdl_b1'",
                        "worklib = 'lib_b'",
                        "vhdl_filelist = ['rtl/vhdl_b1.f']",
                        "[[analysis.module]]",
                        "name = 'vhdl_a2'",
                        "worklib = 'lib_a'",
                        "vhdl_filelist = ['rtl/vhdl_a2.f']",
                        "[[analysis.module]]",
                        "name = 'vlog_b1'",
                        "worklib = 'lib_b'",
                        "verilog_filelist = ['rtl/vlog_b1.f']",
                        "[[analysis.module]]",
                        "name = 'vlog_a1'",
                        "worklib = 'lib_a'",
                        "verilog_filelist = ['rtl/vlog_a1.f']",
                        "[[analysis.module]]",
                        "name = 'vlog_b2'",
                        "worklib = 'lib_b'",
                        "verilog_filelist = ['rtl/vlog_b2.f']",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            inputs = tool.load_verdi_inputs(str(toml_path))
            workdir = root / "com" / "par_db"

            vhdl_barrier = threading.Barrier(2, timeout=5.0)
            vlog_barrier = threading.Barrier(2, timeout=5.0)
            events: list[str] = []
            lock = threading.Lock()
            all_vhdl = {
                "verdi_lib_vhdl_a1_vhdl.csh",
                "verdi_lib_vhdl_a2_vhdl.csh",
                "verdi_lib_vhdl_b1_vhdl.csh",
            }
            all_vlog = {
                "verdi_lib_vlog_a1_verilog.csh",
                "verdi_lib_vlog_b1_verilog.csh",
                "verdi_lib_vlog_b2_verilog.csh",
            }
            vhdl_barrier_scripts = {
                "verdi_lib_vhdl_a1_vhdl.csh",
                "verdi_lib_vhdl_b1_vhdl.csh",
            }
            vlog_barrier_scripts = {
                "verdi_lib_vlog_a1_verilog.csh",
                "verdi_lib_vlog_b1_verilog.csh",
            }

            def phase_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                script_name = Path(cmd[-1]).name
                if script_name in vhdl_barrier_scripts:
                    vhdl_barrier.wait()
                elif script_name in vlog_barrier_scripts:
                    vlog_barrier.wait()
                with lock:
                    events.append(script_name)
                return 0

            results = tool.run_verdi_lib(inputs, workdir, executor=phase_exec)
            self.assertEqual(len(results), 6)
            self.assertEqual(len([name for name in events if name in all_vhdl]), 3)
            self.assertEqual(len([name for name in events if name in all_vlog]), 3)
            self.assertLess(
                max(events.index(name) for name in all_vhdl),
                min(events.index(name) for name in all_vlog),
            )
            self.assertLess(
                events.index("verdi_lib_vhdl_a1_vhdl.csh"),
                events.index("verdi_lib_vhdl_a2_vhdl.csh"),
            )
            self.assertLess(
                events.index("verdi_lib_vlog_b1_verilog.csh"),
                events.index("verdi_lib_vlog_b2_verilog.csh"),
            )

            vhdl_fail_seen: list[str] = []

            def fail_vhdl_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                script_name = Path(cmd[-1]).name
                with lock:
                    vhdl_fail_seen.append(script_name)
                if script_name == "verdi_lib_vhdl_a1_vhdl.csh":
                    return 4
                return 0

            with self.assertRaises(tool.ToolError) as ctx:
                tool.run_verdi_lib(inputs, workdir, executor=fail_vhdl_exec)
            message = str(ctx.exception)
            self.assertIn("1 verdi_lib compile job(s) failed", message)
            self.assertIn("vhdl_a1/vhdl", message)
            self.assertIn("worklib=lib_a", message)
            self.assertIn("rc=4", message)
            self.assertIn("verdi_lib_vhdl_a1_vhdl.run.log", message)
            self.assertIn("verdi_lib_vhdl_b1_vhdl.csh", vhdl_fail_seen)
            self.assertNotIn("verdi_lib_vhdl_a2_vhdl.csh", vhdl_fail_seen)
            self.assertFalse(any(name.endswith("_verilog.csh") for name in vhdl_fail_seen))

            vlog_fail_seen: list[str] = []

            def fail_vlog_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                script_name = Path(cmd[-1]).name
                with lock:
                    vlog_fail_seen.append(script_name)
                if script_name == "verdi_lib_vlog_b1_verilog.csh":
                    return 5
                return 0

            with self.assertRaises(tool.ToolError) as ctx:
                tool.run_verdi_lib(inputs, workdir, executor=fail_vlog_exec)
            message = str(ctx.exception)
            self.assertIn("1 verdi_lib compile job(s) failed", message)
            self.assertIn("vlog_b1/verilog", message)
            self.assertIn("worklib=lib_b", message)
            self.assertIn("rc=5", message)
            self.assertIn("verdi_lib_vlog_b1_verilog.run.log", message)
            for name in all_vhdl:
                self.assertIn(name, vlog_fail_seen)
            self.assertIn("verdi_lib_vlog_a1_verilog.csh", vlog_fail_seen)
            self.assertNotIn("verdi_lib_vlog_b2_verilog.csh", vlog_fail_seen)

    def test_run_verdi_lib_io_and_executor_failure_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            toml_path = root / "io_db.toml"
            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'io_db'",
                        "[env]",
                        f"emu_root = '{root}'",
                        "[analysis]",
                        "[[analysis.module]]",
                        "name = 'm_vlog'",
                        "verilog_filelist = ['rtl.f']",
                        "[[analysis.module]]",
                        "name = 'm_vhdl'",
                        "vhdl_filelist = ['rtl.f']",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            inputs = tool.load_verdi_inputs(str(toml_path))

            not_dir = root / "not_a_dir"
            not_dir.write_text("x\n", encoding="utf-8")
            with self.assertRaisesRegex(tool.ToolError, "Failed to prepare output directory"):
                tool.run_verdi_lib(inputs, not_dir, executor=lambda cmd, cwd, log: 0)

            external = root / "external_target"
            external.mkdir()
            keep_file = external / "keep.txt"
            keep_file.write_text("keep\n", encoding="utf-8")
            workdir = root / "com" / "io_db"
            workdir.mkdir(parents=True)
            (workdir / "verdi_lib").symlink_to(external, target_is_directory=True)
            tool.run_verdi_lib(inputs, workdir, executor=lambda cmd, cwd, log: 0)
            self.assertFalse((workdir / "verdi_lib").is_symlink())
            self.assertTrue((workdir / "verdi_lib").is_dir())
            self.assertEqual(keep_file.read_text(encoding="utf-8"), "keep\n")

            fresh_workdir = root / "com" / "io_db_fresh"
            with mock.patch.object(Path, "chmod", side_effect=PermissionError("deny")):
                with self.assertRaisesRegex(tool.ToolError, "Failed to write script"):
                    tool.run_verdi_lib(
                        inputs, fresh_workdir, executor=lambda cmd, cwd, log: 0
                    )

            def raising_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                raise OSError("launch boom")

            with self.assertRaises(tool.ToolError) as ctx:
                tool.run_verdi_lib(inputs, root / "com" / "io_db_raise", executor=raising_exec)
            message = str(ctx.exception)
            self.assertIn("1 verdi_lib compile job(s) failed", message)
            self.assertIn("error=launch boom", message)

            with self.assertRaisesRegex(tool.ToolError, "Unsupported Verdi compile language"):
                tool.render_compile_script(inputs, inputs.modules[0], "unknown", workdir)
            vhdl_module = inputs.modules[1]
            with self.assertRaisesRegex(tool.ToolError, "has no verilog_filelist"):
                tool.render_compile_script(inputs, vhdl_module, "verilog", workdir)
            with self.assertRaisesRegex(tool.ToolError, "has no vhdl_filelist"):
                tool.render_compile_script(inputs, inputs.modules[0], "vhdl", workdir)

    def test_main_cli_exit_codes_and_allow_abbrev(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            toml_path = root / "cli_db.toml"
            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'cli_db'",
                        "[env]",
                        f"emu_root = '{root}'",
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
            err_buf = io.StringIO()
            with chdir(root), mock.patch.object(tool, "_exec_command", return_value=0) as mocked_exec:
                with redirect_stdout(out_buf), redirect_stderr(err_buf):
                    rc = tool.main(["--db-cfg", str(root / "cli_db"), "--comdir", "builds"])
            self.assertEqual(rc, 0)
            workdir = root.resolve() / "builds" / "cli_db"
            self.assertEqual(out_buf.getvalue().strip(), str(workdir / "verdi_lib"))
            self.assertIn("Generated 1 Verdi library compile job(s)", err_buf.getvalue())
            mocked_exec.assert_called_once()
            cmd, cwd, capture_log = mocked_exec.call_args.args
            self.assertEqual(cmd, ["tcsh", "-f", str(workdir / "verdi_lib_m1_verilog.csh")])
            self.assertEqual(cwd, workdir)
            self.assertEqual(capture_log, workdir / "verdi_lib_m1_verilog.run.log")

            err_fail = io.StringIO()
            with chdir(root), mock.patch.object(tool, "_exec_command", return_value=3):
                with redirect_stderr(err_fail), redirect_stdout(io.StringIO()):
                    rc_fail = tool.main(["--db-cfg", str(toml_path), "--comdir", "builds"])
            self.assertEqual(rc_fail, 1)
            self.assertIn("ERROR:", err_fail.getvalue())
            self.assertIn("verdi_lib compile job(s) failed", err_fail.getvalue())
            self.assertIn("rc=3", err_fail.getvalue())

            bad_toml = root / "bad_cfg.toml"
            bad_toml.write_text(
                "\n".join(["[database]", "name = 'bad_cfg'", "[env]", f"emu_root = '{root}'"]) + "\n",
                encoding="utf-8",
            )
            err_cfg = io.StringIO()
            with redirect_stderr(err_cfg), redirect_stdout(io.StringIO()):
                rc_cfg = tool.main(["--db-cfg", str(bad_toml), "--comdir", "builds"])
            self.assertEqual(rc_cfg, 2)
            self.assertIn("Missing required [analysis]", err_cfg.getvalue())

            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    tool.main(["--db-cfg", str(toml_path), "--com", "builds"])
            self.assertEqual(ctx.exception.code, 2)

    def test_executable_end_to_end_with_fake_tcsh_compilers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / "fake_bin"
            fake_bin.mkdir()
            vhdl_log = root / "vhdl_seen.log"
            vlog_log = root / "vlog_seen.log"

            vhdlcom = fake_bin / "vhdlcom"
            vhdlcom.write_text(
                "\n".join(
                    [
                        "#!/bin/sh",
                        "{",
                        "  printf 'cwd=%s\\n' \"$PWD\"",
                        "  printf 'emu_root=%s\\n' \"$EMU_ROOT\"",
                        "  printf 'test_env=%s\\n' \"$TEST_ENV\"",
                        "  printf 'args='; printf '%s|' \"$@\"; printf '\\n'",
                        "} > \"$VHDL_LOG\"",
                        "mkdir -p verdi_lib/vhdl_lib",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            vericom = fake_bin / "vericom"
            vericom.write_text(
                "\n".join(
                    [
                        "#!/bin/sh",
                        "{",
                        "  printf 'cwd=%s\\n' \"$PWD\"",
                        "  printf 'emu_root=%s\\n' \"$EMU_ROOT\"",
                        "  printf 'test_env=%s\\n' \"$TEST_ENV\"",
                        "  printf 'args='; printf '%s|' \"$@\"; printf '\\n'",
                        "} > \"$VLOG_LOG\"",
                        "mkdir -p verdi_lib/vlog_lib",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            vhdlcom.chmod(0o755)
            vericom.chmod(0o755)

            toml_path = root / "tool_db.toml"
            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'tool_db'",
                        "[env]",
                        f"emu_root = '{root}'",
                        "[env.vars]",
                        "TEST_ENV = 'from_toml'",
                        f"VHDL_LOG = '{vhdl_log}'",
                        f"VLOG_LOG = '{vlog_log}'",
                        "[analysis]",
                        "max_workers = 2",
                        "[[analysis.module]]",
                        "name = 'm_vhdl'",
                        "worklib = 'vhdl_lib'",
                        "vhdl_filelist = ['rtl/a.f']",
                        "vhdl_opts = ['-v93']",
                        "[[analysis.module]]",
                        "name = 'm_vlog'",
                        "worklib = 'vlog_lib'",
                        "verilog_filelist = ['rtl/v.f']",
                        "define_list = ['D1']",
                        "vlog_opts = ['-timescale 1ns/1ps']",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            self.assertTrue(os.access(_TOOL_PATH, os.X_OK))
            env = dict(os.environ)
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
            proc = subprocess.run(
                [sys.executable, str(_TOOL_PATH), "--db-cfg", str(toml_path), "--comdir", "com"],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            workdir = root / "com" / "tool_db"
            self.assertEqual(proc.stdout.strip(), str(workdir / "verdi_lib"))
            self.assertIn("Generated 2 Verdi library compile job(s)", proc.stderr)
            self.assertTrue((workdir / "verdi_lib" / "vhdl_lib").is_dir())
            self.assertTrue((workdir / "verdi_lib" / "vlog_lib").is_dir())

            vhdl_lines = vhdl_log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(vhdl_lines[0], f"cwd={workdir}")
            self.assertEqual(vhdl_lines[1], f"emu_root={root}")
            self.assertEqual(vhdl_lines[2], "test_env=from_toml")
            self.assertEqual(
                vhdl_lines[3],
                f"args=-work|verdi_lib/vhdl_lib|-f|{root / 'rtl' / 'a.f'}|",
            )

            vlog_lines = vlog_log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(vlog_lines[0], f"cwd={workdir}")
            self.assertEqual(vlog_lines[1], f"emu_root={root}")
            self.assertEqual(vlog_lines[2], "test_env=from_toml")
            self.assertEqual(
                vlog_lines[3],
                f"args=-sv|-work|verdi_lib/vlog_lib|+define+D1|"
                f"-f|{root / 'rtl' / 'v.f'}|+max_error_count+1000|",
            )

    def test_executable_help_smoke(self) -> None:
        self.assertTrue(os.access(_TOOL_PATH, os.X_OK))
        proc = subprocess.run(
            [sys.executable, str(_TOOL_PATH), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("usage: emu_gen_verdi_lib", proc.stdout)
        self.assertIn("--db-cfg DB_CFG", proc.stdout)
        self.assertIn("--comdir COMDIR", proc.stdout)

    def test_modules_color_ansi_stripping_and_keyboard_interrupt_returns_130(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod = tool.VerdiModule(name="m1", worklib="w1", verilog_filelists=["/emu/a.f"])
            default_inputs = tool.VerdiInputs(
                db_name="db1",
                emu_root=root,
                env_vars={"FOO": "1"},
                env_table={"EMU_ROOT": str(root), "FOO": "1"},
                setup_scripts=[],
                max_workers=2,
                vlog_opts=[],
                vhdl_opts=[],
                define_list=[],
                modules=[mod],
            )
            default_script = tool.render_compile_script(default_inputs, mod, "verilog", root)
            self.assertIn("setenv MODULES_COLOR 'never'\n", default_script)

            override_inputs = tool.VerdiInputs(
                db_name="db1",
                emu_root=root,
                env_vars={"MODULES_COLOR": "always"},
                env_table={"EMU_ROOT": str(root), "MODULES_COLOR": "always"},
                setup_scripts=[],
                max_workers=2,
                vlog_opts=[],
                vhdl_opts=[],
                define_list=[],
                modules=[mod],
            )
            override_script = tool.render_compile_script(override_inputs, mod, "verilog", root)
            self.assertIn("setenv MODULES_COLOR 'always'\n", override_script)
            self.assertNotIn("setenv MODULES_COLOR 'never'", override_script)

            ansi_script = root / "ansi.csh"
            ansi_script.write_text(
                "#!/usr/bin/env tcsh\n"
                "printf '\\033[0m\\033[0mLoading\\n\\033[31mOK\\033[0m\\r\\n'\n"
                "exit 0\n",
                encoding="utf-8",
            )
            log_path = root / "ansi.run.log"
            rc = tool._exec_command(["tcsh", "-f", str(ansi_script)], root, log_path)
            self.assertEqual(rc, 0)
            content = log_path.read_text(encoding="utf-8")
            self.assertNotIn("\x1b", content)
            self.assertNotIn("\r", content)
            self.assertEqual(content, "Loading\nOK\n")

            err = io.StringIO()
            with mock.patch.object(tool, "load_verdi_inputs", side_effect=KeyboardInterrupt):
                with mock.patch.object(tool, "terminate_active_processes") as mock_term:
                    with redirect_stderr(err):
                        rc_int = tool.main(["--db-cfg", "any", "--comdir", "com"])
            self.assertEqual(rc_int, 130)
            self.assertIn("ERROR: Interrupted by user (Ctrl+C)", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())
            mock_term.assert_called_once()

    def test_terminate_sigterm_ignoring_grandchild_and_worklib_group_interrupt(self) -> None:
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
            rcs: list[int] = []

            def _worker() -> None:
                rcs.append(tool._exec_command(["tcsh", "-f", str(script)], root, log_path))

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

                tool.terminate_active_processes(grace_seconds=0.2)
                thread.join(timeout=3.0)
                self.assertFalse(
                    thread.is_alive(),
                    "Verdi runner thread hung on stdout pipe after leader exited",
                )
                dead = False
                reap_deadline = time.monotonic() + 1.0
                while time.monotonic() < reap_deadline:
                    if not _is_alive(child_pid):
                        dead = True
                        break
                    time.sleep(0.02)
                self.assertTrue(dead, f"Grandchild PID {child_pid} survived SIGKILL")
                self.assertEqual(len(rcs), 1)
            finally:
                tool.terminate_active_processes(grace_seconds=0.1)
                thread.join(timeout=1.0)
                if child_pid > 0 and _is_alive(child_pid):
                    try:
                        os.kill(child_pid, 9)
                    except OSError:
                        pass

            # Verify `_run_worklib_groups` cancels pending jobs and terminates processes on Ctrl+C
            jobs = [
                tool.CompileJob(
                    module_name=f"m{idx}",
                    worklib=f"w{idx}",
                    language="verilog",
                    script_path=root / f"m{idx}.csh",
                    log_path=root / f"m{idx}.run.log",
                )
                for idx in range(3)
            ]
            groups = [[jobs[0], jobs[1]], [jobs[2]]]
            started_event = threading.Event()
            release_event = threading.Event()
            started_names: list[str] = []

            def fake_exec(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
                started_names.append(Path(cmd[-1]).stem)
                started_event.set()
                release_event.wait(timeout=3.0)
                return -15

            def interrupt_result(self_fut: Future[object], timeout: float | None = None) -> object:
                self.assertTrue(started_event.wait(timeout=3.0))
                raise KeyboardInterrupt()

            with mock.patch.object(Future, "result", interrupt_result):
                with mock.patch.object(
                    tool,
                    "terminate_active_processes",
                    side_effect=lambda: release_event.set(),
                ) as mock_term_groups:
                    with self.assertRaises(KeyboardInterrupt):
                        tool._run_worklib_groups(groups, root, max_workers=2, executor=fake_exec)
            mock_term_groups.assert_called_once()
            self.assertNotIn("m1", started_names)


if __name__ == "__main__":
    unittest.main()
