"""Unit and end-to-end `tcsh` tests for Rocky 8 deployment packaging and `tools/deploy.csh`."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PACK_TOOL = _REPO_ROOT / "tools" / "emu_pack_deploy"


class TestDeploy(unittest.TestCase):
    """Test offline tarball bundling (`tools/emu_pack_deploy`) and `tools/deploy.csh`."""

    def test_pack_deploy_creates_clean_offline_tarball_without_so_or_junk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            res = subprocess.run(
                [
                    sys.executable,
                    str(_PACK_TOOL),
                    "--out-dir",
                    str(out_dir),
                    "--name",
                    "kemu_pkg_test",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)
            tar_path = out_dir / "kemu_pkg_test.tar.gz"
            self.assertTrue(tar_path.is_file())

            with tarfile.open(tar_path, "r:gz") as tf:
                members = {m.name: m for m in tf.getmembers()}

            names = sorted(members.keys())
            self.assertTrue(all(n == "kemu_pkg_test" or n.startswith("kemu_pkg_test/") for n in names))
            for exe_rel in (
                "kemu_pkg_test/deploy.csh",
                "kemu_pkg_test/kemu",
                "kemu_pkg_test/tools/emu_gen_clocks",
                "kemu_pkg_test/tools/emu_gen_computefarm",
                "kemu_pkg_test/tools/emu_gen_verdi_lib",
                "kemu_pkg_test/tools/emu_scan_log",
            ):
                self.assertIn(exe_rel, members)
                self.assertEqual(stat.S_IMODE(members[exe_rel].mode), 0o755)

            self.assertIn("kemu_pkg_test/DEPLOY_README.txt", members)
            self.assertIn("kemu_pkg_test/tools/kemu.modulefile", members)
            self.assertEqual(stat.S_IMODE(members["kemu_pkg_test/tools/kemu.modulefile"].mode), 0o644)
            self.assertIn("kemu_pkg_test/examples/mixed_hdl_demo/mixed_hdl_demo.toml", members)
            self.assertIn("kemu_pkg_test/examples/mixed_hdl_demo/rtl/vhdl/vhdl_mac_core.vhd", members)
            self.assertIn("kemu_pkg_test/examples/mixed_hdl_demo/tb/dpi_mon.cpp", members)
            self.assertIn("kemu_pkg_test/examples/mixed_hdl_demo/clocks/mixed_hdl_clocks.xlsx", members)
            self.assertIn("kemu_pkg_test/examples/mixed_hdl_demo/clocks/clocks.qel", members)
            self.assertIn("kemu_pkg_test/examples/cdn_vuart_avip/cdn_vuart_avip.toml", members)
            self.assertIn("kemu_pkg_test/examples/cdn_vuart_avip/vuart_hw.f", members)
            self.assertIn("kemu_pkg_test/examples/cdn_vuart_avip/run_sa.tcl", members)
            with tarfile.open(tar_path, "r:gz") as tf:
                readme_file = tf.extractfile("kemu_pkg_test/DEPLOY_README.txt")
                assert readme_file is not None
                deploy_readme = readme_file.read().decode("utf-8")
            self.assertIn("module use", deploy_readme)
            self.assertIn("module load kemu", deploy_readme)
            self.assertNotIn("setup_kemu.csh", deploy_readme)
            self.assertIn("kemu_pkg_test/vendor/jinja2/__init__.py", members)
            self.assertIn("kemu_pkg_test/vendor/markupsafe/_native.py", members)
            self.assertIn("kemu_pkg_test/tests/test_build.py", members)

            for bad_fragment in (
                "__pycache__",
                ".pyc",
                ".so",
                "/.git",
                "Makefile",
                "TAGS",
                "cdn_vuart_avip.tar.gz",
                "setup_kemu.csh",
                "test_build_dict.py",
                "test_deploy.py",
                "emu_pack_deploy",
            ):
                self.assertFalse(
                    any(bad_fragment in n for n in names),
                    msg=f"Unexpected archive entry matching {bad_fragment!r}",
                )

            for bad_name in ("bad/name", "..", "has space"):
                res_bad = subprocess.run(
                    [sys.executable, str(_PACK_TOOL), "--out-dir", str(out_dir), "--name", bad_name],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res_bad.returncode, 2)
                self.assertIn("ERROR:", res_bad.stderr)

    def test_deploy_csh_end_to_end_unpack_install_and_selftest(self) -> None:
        self.assertIsNotNone(shutil.which("tcsh"), "tcsh is required to run deploy.csh tests")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "dist"
            unpack_root = root / "unpack"
            prefix = root / "install_kemu"
            smoke_com = root / "smoke_com"
            fake_home = root / "fake_home"
            fake_home.mkdir()
            # Simulate Rocky 8 ~/.cshrc / ~/.tcshrc that break scripts missing `#!/usr/bin/env -S tcsh -f`
            for rc_name in (".cshrc", ".tcshrc"):
                (fake_home / rc_name).write_text("set boom = $argv[99]\nshift\n", encoding="utf-8")

            # Simulate invoking deploy.csh from a working directory containing a stale/incompatible kemu_src/
            poison_cwd = root / "caller_stale_workspace"
            (poison_cwd / "kemu_src").mkdir(parents=True)
            (poison_cwd / "kemu_src" / "__init__.py").write_text(
                'raise RuntimeError("caller CWD kemu_src shadowed deployed prefix")\n',
                encoding="utf-8",
            )

            pack_res = subprocess.run(
                [sys.executable, str(_PACK_TOOL), "--out-dir", str(out_dir), "--name", "kemu_e2e"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(pack_res.returncode, 0, msg=pack_res.stderr or pack_res.stdout)

            with tarfile.open(out_dir / "kemu_e2e.tar.gz", "r:gz") as tf:
                tf.extractall(unpack_root, filter="data")

            unpacked = unpack_root / "kemu_e2e"
            # Simulate Rocky 8 where `/usr/bin/python3` is Python 3.6 (lacks PEP 563 annotations),
            # ensuring deploy.csh, bin/ wrappers, and all deployed runtime tests use --python / sys.executable
            py36_bin = root / "rocky8_py36_bin"
            py36_bin.mkdir()
            fake_py36 = py36_bin / "python3"
            fake_py36.write_text(
                '#!/bin/sh\necho "SyntaxError: future feature annotations is not defined" >&2\nexit 1\n',
                encoding="utf-8",
            )
            fake_py36.chmod(0o755)
            deploy_env = {
                **os.environ,
                "HOME": str(fake_home),
                "PATH": f"{py36_bin}:{os.environ.get('PATH', '')}",
            }
            # Invoke deploy.csh directly via its `#!/usr/bin/env -S tcsh -f` shebang from poison_cwd
            deploy_res = subprocess.run(
                [
                    str(unpacked / "deploy.csh"),
                    "--prefix",
                    f"{prefix}/",
                    "--python",
                    sys.executable,
                ],
                cwd=poison_cwd,
                capture_output=True,
                text=True,
                env=deploy_env,
                check=False,
            )
            self.assertEqual(
                deploy_res.returncode,
                0,
                msg=f"STDOUT:\n{deploy_res.stdout}\nSTDERR:\n{deploy_res.stderr}",
            )
            self.assertIn("KEMU deployment succeeded!", deploy_res.stdout)
            self.assertIn("module use", deploy_res.stdout)
            self.assertIn("module load kemu", deploy_res.stdout)
            self.assertFalse((prefix / "setup_kemu.csh").exists())
            mod_file = prefix / "modulefiles" / "kemu" / "0.1.0"
            ver_file = prefix / "modulefiles" / "kemu" / ".version"
            self.assertTrue(mod_file.is_file())
            self.assertTrue(ver_file.is_file())
            self.assertIn('set ModulesVersion "0.1.0"', ver_file.read_text(encoding="utf-8"))
            self.assertTrue((prefix / "bin" / "kemu").is_file())
            for tool_name in ("emu_gen_clocks", "emu_gen_computefarm", "emu_gen_verdi_lib", "emu_scan_log"):
                self.assertTrue((prefix / "bin" / tool_name).is_file())
                self.assertTrue((prefix / "tools" / tool_name).is_file())
            self.assertTrue((prefix / "vendor" / "jinja2" / "__init__.py").is_file())
            deployed_mixed_toml = (
                prefix / "examples" / "mixed_hdl_demo" / "mixed_hdl_demo.toml"
            ).read_text(encoding="utf-8")
            self.assertIn(f"KEMU_HOME = '{prefix}'", deployed_mixed_toml)
            self.assertIn(f"emu_root = '{prefix}/examples/mixed_hdl_demo'", deployed_mixed_toml)
            deployed_vuart_toml = (
                prefix / "examples" / "cdn_vuart_avip" / "cdn_vuart_avip.toml"
            ).read_text(encoding="utf-8")
            self.assertIn(f"KEMU_HOME = '{prefix}'", deployed_vuart_toml)

            # Direct wrapper execution must also bypass hostile ~/.cshrc/.tcshrc
            direct_wrapper = subprocess.run(
                [str(prefix / "bin" / "kemu"), "help"],
                capture_output=True,
                text=True,
                env=deploy_env,
                check=False,
            )
            self.assertEqual(direct_wrapper.returncode, 0, msg=direct_wrapper.stderr)
            self.assertIn("Usage: kemu", direct_wrapper.stdout)

            # Verify bundled pure-Python jinja2/markupsafe work in isolated mode (-I, no site-packages)
            iso_res = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-c",
                    (
                        "import sys; "
                        f"sys.path.insert(0, {str(prefix / 'vendor')!r}); "
                        "import jinja2, markupsafe; "
                        "assert 'vendor/jinja2' in jinja2.__file__; "
                        "assert jinja2.Template('{{ a }}').render(a='r8') == 'r8'"
                    ),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(iso_res.returncode, 0, msg=iso_res.stderr or iso_res.stdout)

            # Evaluate the deployed modulefile via real tclsh (emulating `modulecmd tcsh load kemu`)
            # and apply its emitted tcsh setenv statements in a clean tcsh -f session
            if shutil.which("tclsh") is None:
                self.skipTest("tclsh not available")
            tcl_shim = (
                "proc module-whatis {msg} {}\n"
                "proc conflict {name} {}\n"
                'proc module-info {sub {arg ""}} {\n'
                '    if { $sub eq "mode" && $arg eq "load" } { return 1 }\n'
                "    return 0\n"
                "}\n"
                "proc csh_quote {s} {\n"
                "    string map {\"'\" \"'\\\\''\"} $s\n"
                "}\n"
                "proc setenv {k v} {\n"
                "    puts \"setenv $k '[csh_quote $v]'\"\n"
                "}\n"
                "proc prepend-path {k v} {\n"
                "    set q [csh_quote $v]\n"
                '    puts "if ( \\$?$k ) then"\n'
                '    puts "    setenv $k \'$q\':\\"\\${$k}\\""\n'
                '    puts "else"\n'
                "    puts \"    setenv $k '$q'\"\n"
                "    puts \"endif\"\n"
                "}\n"
                f"source {{{mod_file}}}\n"
            )
            mod_eval = subprocess.run(
                ["tclsh"],
                input=tcl_shim,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(mod_eval.returncode, 0, msg=mod_eval.stderr or mod_eval.stdout)
            module_env_csh = root / "module_load_eval.csh"
            module_env_csh.write_text(mod_eval.stdout + "rehash\n", encoding="utf-8")

            smoke_com.mkdir(parents=True, exist_ok=True)
            csh_cmd = (
                f'source "{module_env_csh}" && '
                "kemu help >/dev/null && "
                "emu_gen_clocks --help >/dev/null && "
                "emu_gen_computefarm --help >/dev/null && "
                "emu_gen_verdi_lib --help >/dev/null && "
                "emu_scan_log --help >/dev/null && "
                f'kemu build --db-cfg "$KEMU_HOME/examples/ixcom_database" --comdir "{smoke_com}" --act all --gen-only && '
                f'kemu build --db-cfg "$KEMU_HOME/examples/mixed_hdl_demo/mixed_hdl_demo" --comdir ./rel_db --act all --gen-only && '
                f'kemu sim --db-cfg "$KEMU_HOME/examples/mixed_hdl_demo/mixed_hdl_demo" '
                f'--db-path ./rel_db/mixed_hdl_demo --simdir ./sim --session smoke_mixed --gen-only && '
                f'kemu build --db-cfg "$KEMU_HOME/examples/cdn_vuart_avip/cdn_vuart_avip" --comdir "{smoke_com}" --act all --gen-only && '
                f'kemu sim --db-cfg "$KEMU_HOME/examples/cdn_vuart_avip/cdn_vuart_avip" '
                f'--db-path "{smoke_com}/cdn_vuart_avip" --simdir "{smoke_com}/sim" --session smoke_vuart --gen-only'
            )
            csh_res = subprocess.run(
                ["tcsh", "-f", "-c", csh_cmd],
                cwd=smoke_com,
                capture_output=True,
                text=True,
                env=deploy_env,
                check=False,
            )
            self.assertEqual(csh_res.returncode, 0, msg=csh_res.stderr or csh_res.stdout)
            self.assertTrue((smoke_com / "ixcom_database" / "libmap.rc").is_file())
            self.assertTrue((smoke_com / "ixcom_database" / "ixcom_build.csh").is_file())
            self.assertTrue((smoke_com / "rel_db" / "mixed_hdl_demo" / "gen_clk.csh").is_file())
            self.assertTrue((smoke_com / "rel_db" / "mixed_hdl_demo" / "analysis_ixcom_clks_vlan.csh").is_file())
            self.assertTrue((smoke_com / "rel_db" / "mixed_hdl_demo" / "analysis_vhdl_core_vhan.csh").is_file())
            self.assertTrue((smoke_com / "rel_db" / "mixed_hdl_demo" / "compilerOptions.qel").is_file())
            self.assertTrue((smoke_com / "rel_db" / "mixed_hdl_demo" / "stubConfig").is_file())
            self.assertTrue((smoke_com / "sim" / "smoke_mixed" / "run.tcl").is_file())
            self.assertTrue((smoke_com / "cdn_vuart_avip" / "ixcom_build.csh").is_file())
            self.assertTrue((smoke_com / "cdn_vuart_avip" / "xrun_comp.csh").is_file())
            self.assertTrue((smoke_com / "sim" / "smoke_vuart" / "run.tcl").is_file())

    def test_deploy_csh_cli_errors_and_redeploy_idempotency(self) -> None:
        self.assertIsNotNone(shutil.which("tcsh"), "tcsh is required to run deploy.csh tests")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "dist"
            unpack_root = root / "unpack"
            prefix = root / "install_kemu"

            pack_res = subprocess.run(
                [sys.executable, str(_PACK_TOOL), "--out-dir", str(out_dir), "--name", "kemu_cli"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(pack_res.returncode, 0, msg=pack_res.stderr or pack_res.stdout)
            with tarfile.open(out_dir / "kemu_cli.tar.gz", "r:gz") as tf:
                tf.extractall(unpack_root, filter="data")
            deploy_script = unpack_root / "kemu_cli" / "deploy.csh"

            help_res = subprocess.run(
                ["tcsh", "-f", str(deploy_script), "--help"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(help_res.returncode, 0)
            self.assertIn("Usage: ./deploy.csh --prefix", help_res.stdout)

            bad_cases = [
                [],
                ["--unknown"],
                ["--prefix", str(unpack_root / "kemu_cli")],
                ["--prefix", str(prefix), "--python", str(root / "no_such_python3")],
            ]
            for extra_args in bad_cases:
                with self.subTest(extra_args=extra_args):
                    bad_res = subprocess.run(
                        ["tcsh", "-f", str(deploy_script), *extra_args],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(bad_res.returncode, 2)
                    self.assertIn("ERROR:", bad_res.stdout + bad_res.stderr)

            # Redeploy idempotency: stale files, obsolete setup_kemu.csh, and old modulefile versions must be cleaned
            stale_file = prefix / "kemu_src" / "stale_obsolete.py"
            stale_file.parent.mkdir(parents=True, exist_ok=True)
            stale_file.write_text("# stale\n", encoding="utf-8")
            legacy_setup = prefix / "setup_kemu.csh"
            legacy_setup.write_text("# legacy\n", encoding="utf-8")
            stale_mod = prefix / "modulefiles" / "kemu" / "0.0.1"
            stale_mod.parent.mkdir(parents=True, exist_ok=True)
            stale_mod.write_text("#%Module1.0\n", encoding="utf-8")

            re_res = subprocess.run(
                [
                    "tcsh",
                    "-f",
                    str(deploy_script),
                    "--prefix",
                    str(prefix),
                    "--python",
                    sys.executable,
                    "--skip-test",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(re_res.returncode, 0, msg=re_res.stderr or re_res.stdout)
            self.assertFalse(stale_file.exists())
            self.assertFalse(legacy_setup.exists())
            self.assertFalse(stale_mod.exists())
            self.assertTrue((prefix / "bin" / "kemu").is_file())
            self.assertTrue((prefix / "modulefiles" / "kemu" / "0.1.0").is_file())
            self.assertTrue((prefix / "modulefiles" / "kemu" / ".version").is_file())

    def test_modulefile_tcl_semantics_help_unload_and_missing_path_guard(self) -> None:
        if shutil.which("tclsh") is None:
            self.skipTest("tclsh not available")
        tpl_path = _REPO_ROOT / "tools" / "kemu.modulefile"
        self.assertTrue(tpl_path.is_file())

        # 1) Unrendered template in load mode must abort cleanly via Tcl `break` (code 3) without exporting env vars
        load_unrendered = (
            "set called {}\n"
            "proc module-whatis {msg} {}\n"
            "proc conflict {name} {}\n"
            'proc module-info {sub {arg ""}} { expr {$sub eq "mode" && $arg eq "load"} }\n'
            "proc setenv {k v} { global called; lappend called $k }\n"
            "proc prepend-path {k v} { global called; lappend called $k }\n"
            f"set rc [catch {{ source {{{tpl_path}}} }} err]\n"
            'puts "RC=$rc CALLED=[join $called ,]"\n'
        )
        res_load = subprocess.run(["tclsh"], input=load_unrendered, capture_output=True, text=True, check=False)
        self.assertEqual(res_load.returncode, 0, msg=res_load.stderr)
        self.assertIn("RC=3 CALLED=", res_load.stdout)
        self.assertIn("ERROR: KEMU bin directory not found:", res_load.stderr)

        # 2) Unrendered template in unload mode must NOT fail even when bin/ does not exist
        unload_unrendered = (
            "set removed {}\n"
            "proc module-whatis {msg} {}\n"
            "proc conflict {name} {}\n"
            'proc module-info {sub {arg ""}} { expr {$sub eq "mode" && $arg eq "remove"} }\n'
            "proc setenv {k v} { global removed; lappend removed $k }\n"
            "proc prepend-path {k v} { global removed; lappend removed $k }\n"
            f"set rc [catch {{ source {{{tpl_path}}} }} err]\n"
            'puts "RC=$rc REMOVED=[join $removed ,]"\n'
        )
        res_unload = subprocess.run(["tclsh"], input=unload_unrendered, capture_output=True, text=True, check=False)
        self.assertEqual(res_unload.returncode, 0, msg=res_unload.stderr)
        self.assertIn("RC=0 REMOVED=KEMU_HOME,KEMU_PYTHON,PATH", res_unload.stdout)

        # 3) Rendered modulefile with Tcl-metacharacter directory name must preserve exact paths & support ModulesHelp
        with tempfile.TemporaryDirectory() as tmp:
            special_prefix = Path(tmp) / "kemu$demo[1]"
            (special_prefix / "bin").mkdir(parents=True)
            tcl_esc = lambda s: (
                s.replace("\\", "\\\\")
                .replace('"', '\\"')
                .replace("$", "\\$")
                .replace("[", "\\[")
                .replace("]", "\\]")
            )
            rendered_mod = Path(tmp) / "0.1.0"
            rendered_mod.write_text(
                tpl_path.read_text(encoding="utf-8")
                .replace("@KEMU_VERSION@", "0.1.0")
                .replace("@KEMU_HOME@", tcl_esc(str(special_prefix)))
                .replace("@KEMU_PYTHON@", tcl_esc(sys.executable)),
                encoding="utf-8",
            )
            verify_rendered = (
                "array set envmap {}\n"
                "set paths {}\n"
                "set conflicts {}\n"
                'set whatis ""\n'
                "proc module-whatis {msg} { global whatis; set whatis $msg }\n"
                "proc conflict {name} { global conflicts; lappend conflicts $name }\n"
                'proc module-info {sub {arg ""}} { expr {$sub eq "mode" && $arg eq "load"} }\n'
                "proc setenv {k v} { global envmap; set envmap($k) $v }\n"
                "proc prepend-path {k v} { global paths; lappend paths [list $k $v] }\n"
                f"source {{{rendered_mod}}}\n"
                "ModulesHelp\n"
                'puts "HOME=$envmap(KEMU_HOME)"\n'
                'puts "PY=$envmap(KEMU_PYTHON)"\n'
                'puts "PATH0=[lindex [lindex $paths 0] 1]"\n'
                'puts "CONFLICT=[join $conflicts ,]"\n'
                'puts "WHATIS=$whatis"\n'
            )
            res_ok = subprocess.run(["tclsh"], input=verify_rendered, capture_output=True, text=True, check=False)
            self.assertEqual(res_ok.returncode, 0, msg=res_ok.stderr)
            self.assertIn(f"HOME={special_prefix}", res_ok.stdout)
            self.assertIn(f"PY={sys.executable}", res_ok.stdout)
            self.assertIn(f"PATH0={special_prefix / 'bin'}", res_ok.stdout)
            self.assertIn("CONFLICT=kemu", res_ok.stdout)
            self.assertIn("WHATIS=KEMU 0.1.0", res_ok.stdout)
            self.assertIn("Commands    : kemu, emu_gen_clocks, emu_gen_computefarm, emu_gen_verdi_lib, emu_scan_log", res_ok.stderr)

    def test_keyboard_interrupt_returns_130(self) -> None:
        loader = importlib.machinery.SourceFileLoader("emu_pack_deploy", str(_PACK_TOOL))
        spec = importlib.util.spec_from_loader("emu_pack_deploy", loader)
        assert spec is not None
        pack_tool = importlib.util.module_from_spec(spec)
        sys.modules["emu_pack_deploy"] = pack_tool
        loader.exec_module(pack_tool)

        err = io.StringIO()
        with mock.patch.object(pack_tool, "build_deploy_tarball", side_effect=KeyboardInterrupt):
            with redirect_stderr(err):
                rc = pack_tool.main([])
        self.assertEqual(rc, 130)
        self.assertIn("ERROR: Interrupted by user (Ctrl+C)", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())


if __name__ == "__main__":
    unittest.main()
