"""Unit tests for `kemu_src/render.py`."""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from kemu_src.db_config import load_db_config
from kemu_src.render import (
    DEFAULT_TEMPLATES_DIR,
    RenderError,
    TemplateRenderer,
    build_env_header_context,
    validate_template_contracts,
)


def _sample_header(stage_name: str, workdir: str = "/emu/com/database/db1") -> dict[str, object]:
    return {
        "stage_name": stage_name,
        "db_name": "db1",
        "emu_root": "/emu",
        "env_vars": {"XE_SA_FAST_DOWNLOAD": "1", "CUSTOM_FLAG": "on"},
        "setup_scripts": ["/emu/env/setup.csh"],
        "workdir": workdir,
    }


class TestRender(unittest.TestCase):
    """Test AST contract checks, StrictUndefined rendering, and file output behavior."""

    def test_validate_template_contracts_all_15_templates(self) -> None:
        contracts = validate_template_contracts()
        self.assertEqual(len(contracts), 15)
        self.assertIn("shared/_env_header.csh.j2", contracts)
        self.assertIn("ixcom/ixcom_build.csh.j2", contracts)
        self.assertIn("ixcom/run.tcl.j2", contracts)
        self.assertIn("ixcom/sim_sw.csh.j2", contracts)
        self.assertIn("ixcom/sw_run.tcl.j2", contracts)

    def test_validate_template_contracts_detects_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpl_dir = Path(tmp) / "templates"
            shutil.copytree(DEFAULT_TEMPLATES_DIR, tpl_dir)
            extra = tpl_dir / "ixcom" / "extra_unknown.j2"
            extra.write_text("hello {{ x }}\n", encoding="utf-8")
            with self.assertRaisesRegex(RenderError, "Template set mismatch"):
                validate_template_contracts(tpl_dir)
            extra.unlink()

            # Drift undeclared variable in stubConfig.j2
            stub_file = tpl_dir / "ixcom" / "stubConfig.j2"
            stub_file.write_text("{{ instance_stubs }}\n{{ unexpected_var }}\n", encoding="utf-8")
            with self.assertRaisesRegex(RenderError, "AST variable contract mismatch"):
                validate_template_contracts(tpl_dir)

            # Restore stubConfig and drop _env_header include from gen_clk.csh.j2
            shutil.copy2(DEFAULT_TEMPLATES_DIR / "ixcom" / "stubConfig.j2", stub_file)
            gen_clk = tpl_dir / "ixcom" / "gen_clk.csh.j2"
            gen_clk.write_text(
                "{{ clocks_qel }} {{ clk_module }} {{ clk_timescale }} {{ clk_hierarchy }}\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RenderError, "AST include contract mismatch"):
                validate_template_contracts(tpl_dir)

            # Restore gen_clk and test dynamic include rejection in stubConfig.j2
            shutil.copy2(DEFAULT_TEMPLATES_DIR / "ixcom" / "gen_clk.csh.j2", gen_clk)
            stub_file.write_text(
                "{% set t = 'shared/_env_header.csh.j2' %}{% include t %}\n{{ instance_stubs }}\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RenderError, "Dynamic include/import is not allowed"):
                validate_template_contracts(tpl_dir)

            # Non-UTF-8 template raises RenderError
            stub_file.write_bytes(b"\xff\xfe{{ instance_stubs }}\n")
            with self.assertRaisesRegex(RenderError, "Failed to read template"):
                validate_template_contracts(tpl_dir)

            # OSError / PermissionError reading template raises RenderError
            shutil.copy2(DEFAULT_TEMPLATES_DIR / "ixcom" / "stubConfig.j2", stub_file)
            with mock.patch.object(Path, "read_text", side_effect=PermissionError("permission denied")):
                with self.assertRaisesRegex(RenderError, "Failed to read template"):
                    validate_template_contracts(tpl_dir)

    def test_render_all_15_templates_success(self) -> None:
        renderer = TemplateRenderer()

        # 1. shared/_env_header.csh.j2
        hdr = renderer.render_string("shared/_env_header.csh.j2", _sample_header("hdr_stage"))
        self.assertIn("setenv EMU_ROOT '/emu'", hdr)
        self.assertIn("setenv XE_SA_FAST_DOWNLOAD '1'", hdr)
        self.assertIn('source "/emu/env/setup.csh"\nif ( $status != 0 ) exit $status', hdr)
        self.assertIn('cd "/emu/com/database/db1"', hdr)

        # XE_HOST_FILE triggers unsetenv XE_HOST in shared header
        hdr_with_host_file = renderer.render_string(
            "shared/_env_header.csh.j2",
            {
                **_sample_header("hdr_hostfile", workdir=""),
                "env_vars": {"XE_HOST_FILE": "/emu/scd.et3confg"},
            },
        )
        self.assertIn("unsetenv XE_HOST", hdr_with_host_file)
        self.assertNotIn("cd ", hdr_with_host_file)

        # XE_HOST triggers symmetric unsetenv XE_HOST_FILE and single quotes in env_vars are escaped
        hdr_with_host_and_quote = renderer.render_string(
            "shared/_env_header.csh.j2",
            {
                **_sample_header("hdr_host", workdir=""),
                "env_vars": {"XE_HOST": "emu_z2", "NOTE": "a'b"},
            },
        )
        self.assertIn("unsetenv XE_HOST_FILE", hdr_with_host_and_quote)
        self.assertIn("setenv NOTE 'a'\\''b'", hdr_with_host_and_quote)

        # 2. ixcom/libmaprc.j2
        libmap = renderer.render_string(
            "ixcom/libmaprc.j2",
            {
                "default_libmaprc": "/emu/default_libmap.rc",
                "worklibs": [{"name": "rtl_lib", "path": "./WORK/rtl_lib"}],
            },
        )
        self.assertIn("include /emu/default_libmap.rc", libmap)
        self.assertIn("rtl_lib => ./WORK/rtl_lib", libmap)

        # 3. ixcom/gen_clk.csh.j2 (including empty-string defaults via `default(..., true)`)
        gen_clk = renderer.render_string(
            "ixcom/gen_clk.csh.j2",
            {
                **_sample_header("gen_clk"),
                "clocks_qel": "/emu/clocks.qel",
                "clk_module": "",
                "clk_timescale": "",
                "clk_hierarchy": "tb_top.",
            },
        )
        self.assertIn("-input '/emu/clocks.qel'", gen_clk)
        self.assertIn("-output ixcom_clks.sv", gen_clk)
        self.assertIn("-module ixcom_clks", gen_clk)
        self.assertIn("-timescale 1ps/1ps", gen_clk)

        # 4. ixcom/analysis_vlan.csh.j2
        vlan = renderer.render_string(
            "ixcom/analysis_vlan.csh.j2",
            {
                **_sample_header("analysis_vlan"),
                "module_name": "soc",
                "worklib": "soc_lib",
                "libmaprc": "",
                "define_list": ["PALLADIUM"],
                "opts": ["-timescale 1ns/1ps"],
                "filelists": ["/emu/rtl.f"],
                "extra_sources": ["./ixcom_clks.sv"],
            },
        )
        self.assertIn("-libmaprc libmap.rc", vlan)
        self.assertIn('"+incdir+${IXCOM_HOME}/share/etc/ixcom" \\', vlan)
        self.assertIn('"+incdir+${MMP_HOME}/utils/cdn_mmp_utils/sv" \\', vlan)
        self.assertIn('-v "${IXCOM_HOME}/share/etc/ixcom/IXCclkgen.sv" \\', vlan)
        self.assertIn('-v "${MMP_HOME}/utils/cdn_mmp_utils/sv/cdn_mmp_utils.sv" \\', vlan)
        self.assertIn("+define+PALLADIUM", vlan)
        self.assertIn("-f '/emu/rtl.f' \\", vlan)
        self.assertIn("'./ixcom_clks.sv'", vlan)

        # 5. ixcom/analysis_vhan.csh.j2
        vhan = renderer.render_string(
            "ixcom/analysis_vhan.csh.j2",
            {
                **_sample_header("analysis_vhan"),
                "module_name": "ip_vhdl",
                "worklib": "ip_lib",
                "libmaprc": "libmap.rc",
                "opts": ["-93"],
                "filelists": ["/emu/vhdl.f"],
            },
        )
        self.assertIn("vhan \\", vhan)
        self.assertIn("-work ip_lib \\", vhan)
        self.assertIn("-l analysis_ip_vhdl_vhan.log \\", vhan)
        self.assertNotIn("-append_log", vhan)
        self.assertIn("-f '/emu/vhdl.f'", vhan)

        vhan_multi = renderer.render_string(
            "ixcom/analysis_vhan.csh.j2",
            {
                **_sample_header("analysis_vhan"),
                "module_name": "ip_vhdl",
                "worklib": "ip_lib",
                "libmaprc": "libmap.rc",
                "opts": [],
                "filelists": ["/emu/a.f", "/emu/b.f"],
            },
        )
        self.assertEqual(vhan_multi.count("vhan \\\n"), 2)
        self.assertEqual(vhan_multi.count("-work ip_lib \\"), 2)
        self.assertEqual(vhan_multi.count("if ( $rc != 0 ) exit $rc"), 2)
        self.assertIn("-append_log", vhan_multi)
        self.assertIn("-f '/emu/a.f'", vhan_multi)
        self.assertIn("-f '/emu/b.f'", vhan_multi)

        # 6. ixcom/compilerOptions.qel.j2
        comp_opts = renderer.render_string(
            "ixcom/compilerOptions.qel.j2",
            {
                "compiler_options": ["compilerOptions -set x"],
                "tie_nets": [["tb.sig", "1'b0"]],
                "keep_nets": ["tb.dbg_sig"],
            },
        )
        self.assertIn("source ./tieNet.qel", comp_opts)
        self.assertIn("source ./keepNet.qel", comp_opts)

        # 7. ixcom/tieNet.qel.j2
        tie_net = renderer.render_string(
            "ixcom/tieNet.qel.j2", {"tie_nets": [["tb.sig", "1'b0"]]}
        )
        self.assertIn("tieNet -add {tb.sig 1'b0}", tie_net)

        # 8. ixcom/keepNet.qel.j2
        keep_net = renderer.render_string("ixcom/keepNet.qel.j2", {"keep_nets": ["tb.dbg_sig"]})
        self.assertIn("keepNet -add {tb.dbg_sig}", keep_net)

        # 9. ixcom/stubConfig.j2
        stub_cfg = renderer.render_string("ixcom/stubConfig.j2", {"instance_stubs": ["tb.u_stub"]})
        self.assertEqual(stub_cfg.strip(), "tb.u_stub")

        # 10. ixcom/ixcom_build.csh.j2 (both et3confg and emu_host fallback branches)
        ixcom_build_et3 = renderer.render_string(
            "ixcom/ixcom_build.csh.j2",
            {
                **_sample_header("ixcom_build"),
                "emu_host": "horizon_z2",
                "et3confg": "/emu/scd.et3confg",
                "boards": "0-11",
                "libmaprc": "",
                "top": "tb_top",
                "clk_module": "ixcom_clks",
                "clk_timescale": "",
                "vaelab_opts": ["-parallel 64"],
                "wipe_modules": ["analog_pll"],
                "instance_stubs": ["tb.u_stub"],
                "opts": ["-64", "-xmcompile"],
            },
        )
        self.assertIn('if ( ! -f "libmap.rc" ) then', ixcom_build_et3)
        self.assertIn("unsetenv XE_HOST\nsetenv XE_HOST_FILE '/emu/scd.et3confg'", ixcom_build_et3)
        self.assertIn("+dut+tb_top+ixcom_clks", ixcom_build_et3)
        self.assertIn('-vaelabargs "-parallel 64"', ixcom_build_et3)
        self.assertNotIn("-iscDelay", ixcom_build_et3)
        self.assertIn("-bbcell analog_pll", ixcom_build_et3)
        self.assertIn("-instanceStubFile ./stubConfig", ixcom_build_et3)

        ixcom_build_host = renderer.render_string(
            "ixcom/ixcom_build.csh.j2",
            {
                **_sample_header("ixcom_build"),
                "emu_host": "emu_z2",
                "et3confg": "",
                "boards": "",
                "libmaprc": "libmap.rc",
                "top": "tb_top",
                "clk_module": "",
                "clk_timescale": "",
                "vaelab_opts": [],
                "wipe_modules": [],
                "instance_stubs": [],
                "opts": [],
            },
        )
        self.assertIn("setenv XE_HOST 'emu_z2'", ixcom_build_host)
        self.assertIn("unsetenv XE_HOST_FILE", ixcom_build_host)
        self.assertNotIn("setenv XE_HOST_FILE '", ixcom_build_host)

        # 11. ixcom/xrun_comp.csh.j2
        xrun_comp = renderer.render_string(
            "ixcom/xrun_comp.csh.j2",
            {**_sample_header("xrun_comp"), "opts": ["-dpi"], "cpp_files": ["/emu/tb/dpi.cpp"]},
        )
        self.assertIn("-xmlibdirname hw_lib", xrun_comp)
        self.assertIn("'/emu/tb/dpi.cpp'", xrun_comp)

        # 12. ixcom/sim.csh.j2
        sim_csh = renderer.render_string(
            "ixcom/sim.csh.j2",
            {
                **_sample_header("sim", workdir="/emu/sim/s1"),
                "emu_host": "horizon_z2",
                "et3confg": "",
                "db_path": "/emu/com/database/db1",
                "opts": ["-gui", "-sv_lib ./stb/jtag/lib/64bit/libvdserver.so"],
                "run_tcl": "",
            },
        )
        self.assertIn('if ( ! -d "/emu/com/database/db1/hw_lib" ) then', sim_csh)
        self.assertIn('ln -snf "/emu/com/database/db1/hw_lib" ./hw_lib', sim_csh)
        self.assertIn("xeDebug \\\n  -xmlibdirname hw_lib \\", sim_csh)
        self.assertIn("-sv_lib ./stb/jtag/lib/64bit/libvdserver.so", sim_csh)
        self.assertIn("--input run.tcl", sim_csh)
        self.assertNotIn("-xmlibdirpath", sim_csh)
        self.assertIn("unsetenv XE_HOST_FILE", sim_csh)
        self.assertNotIn("setenv XE_HOST_FILE '", sim_csh)

        # 13. ixcom/run.tcl.j2 (with & without optional files)
        run_tcl_full = renderer.render_string(
            "ixcom/run.tcl.j2",
            {
                "db_name": "db1",
                "db_path": "/emu/com/database/db1",
                "emu_host": "horizon_z2",
                "session_name": "chen_session_1216190342",
                "runtime_options": ["xeset allowExtraForcing warn", "xc on -xt0 -zt0 -tbrun", "run -swap"],
                "tdf_file": "/emu/trig.tdf",
                "tcl_file": "/emu/sim.tcl",
            },
        )
        self.assertIn('sdl -setFile "/emu/trig.tdf"', run_tcl_full)
        self.assertIn('source "/emu/sim.tcl"', run_tcl_full)
        self.assertIn(
            'debug "/emu/com/database/db1" -session chen_session_1216190342\nhost horizon_z2\n',
            run_tcl_full,
        )
        self.assertLess(
            run_tcl_full.index("host horizon_z2"),
            run_tcl_full.index("xeset allowExtraForcing warn"),
        )
        self.assertLess(
            run_tcl_full.index("xc on -xt0 -zt0 -tbrun"), run_tcl_full.index("sdl -setFile")
        )

        run_tcl_empty = renderer.render_string(
            "ixcom/run.tcl.j2",
            {
                "db_name": "db1",
                "db_path": "/emu/com/database/db1",
                "emu_host": "horizon_z2",
                "session_name": "chen_session_1216190342",
                "runtime_options": [],
                "tdf_file": "",
                "tcl_file": "",
            },
        )
        self.assertIn(
            'debug "/emu/com/database/db1" -session chen_session_1216190342\nhost horizon_z2\n',
            run_tcl_empty,
        )
        self.assertNotIn("Fixed runtime options", run_tcl_empty)
        self.assertNotIn("sdl -setFile", run_tcl_empty)
        self.assertNotIn('source "', run_tcl_empty)

    def test_strict_contract_rejects_missing_extra_and_unknown_template(self) -> None:
        renderer = TemplateRenderer()
        with self.assertRaisesRegex(RenderError, "missing="):
            renderer.render_string("ixcom/stubConfig.j2", {})
        with self.assertRaisesRegex(RenderError, "unexpected="):
            renderer.render_string("ixcom/stubConfig.j2", {"instance_stubs": [], "extra": 1})
        with self.assertRaisesRegex(RenderError, "Unknown template contract"):
            renderer.render_string("ixcom/does_not_exist.j2", {})

    def test_strict_undefined_in_non_contract_mode_and_nested_attr(self) -> None:
        renderer = TemplateRenderer(strict_contracts=False)
        with self.assertRaisesRegex(RenderError, "Failed to render template"):
            renderer.render_string("ixcom/stubConfig.j2", {})
        with self.assertRaisesRegex(RenderError, "Failed to render template"):
            renderer.render_string(
                "ixcom/libmaprc.j2",
                {"default_libmaprc": "", "worklibs": [{"name": "rtl_lib"}]},
            )

    def test_render_to_file_creates_dirs_sets_executable_and_no_partial_on_error(self) -> None:
        renderer = TemplateRenderer()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_exec = root / "nested" / "dir" / "gen_clk.csh"
            renderer.render_to_file(
                "ixcom/gen_clk.csh.j2",
                {
                    **_sample_header("gen_clk"),
                    "clocks_qel": "/emu/clocks.qel",
                    "clk_module": "",
                    "clk_timescale": "",
                    "clk_hierarchy": "tb.",
                },
                out_exec,
                executable=True,
            )
            self.assertTrue(out_exec.is_file())
            mode = stat.S_IMODE(out_exec.stat().st_mode)
            self.assertEqual(mode & 0o111, 0o111)
            self.assertEqual(out_exec.read_bytes().count(b"\r\n"), 0)

            out_qel = root / "cfg" / "keepNet.qel"
            renderer.render_to_file(
                "ixcom/keepNet.qel.j2", {"keep_nets": ["tb.clk"]}, out_qel, executable=False
            )
            self.assertEqual(stat.S_IMODE(out_qel.stat().st_mode) & 0o111, 0)

            bad_out = root / "never_created" / "bad.csh"
            with self.assertRaises(RenderError):
                renderer.render_to_file("ixcom/stubConfig.j2", {}, bad_out, executable=True)
            self.assertFalse(bad_out.exists())
            self.assertFalse(bad_out.parent.exists())

            # Atomic write failure (`os.replace` or `chmod`) preserves existing target and leaves no `.tmp`
            existing_content = out_qel.read_text(encoding="utf-8")
            with mock.patch("kemu_src.render.os.replace", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(RenderError, "Failed to write rendered output"):
                    renderer.render_to_file(
                        "ixcom/keepNet.qel.j2", {"keep_nets": ["tb.new_net"]}, out_qel
                    )
            self.assertEqual(out_qel.read_text(encoding="utf-8"), existing_content)
            self.assertEqual(list(out_qel.parent.glob("*.tmp")), [])

            with mock.patch.object(Path, "chmod", side_effect=PermissionError("chmod denied")):
                with self.assertRaisesRegex(RenderError, "Failed to write rendered output"):
                    renderer.render_to_file(
                        "ixcom/keepNet.qel.j2",
                        {"keep_nets": ["tb.new_net"]},
                        out_qel,
                        executable=True,
                    )
            self.assertEqual(out_qel.read_text(encoding="utf-8"), existing_content)
            self.assertEqual(list(out_qel.parent.glob("*.tmp")), [])

    def test_build_env_header_context_isolated_from_os_environ(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            toml_path = Path(tmp) / "proj1.toml"
            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'proj1'",
                        "[env]",
                        "emu_root = '/opt/emu_proj1'",
                        "setup_scripts = ['env/setup.csh']",
                        "[env.vars]",
                        "MY_VAR = 'val1'",
                        "[emulator]",
                        "active = 'm1'",
                        "[emulator.machines]",
                        "m1 = { host = 'host1' }",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            cfg = load_db_config(str(toml_path))
            old_emu_root = os.environ.get("EMU_ROOT")
            try:
                os.environ["EMU_ROOT"] = "/should/be/ignored"
                os.environ["POLLUTED_ENV_VAR"] = "polluted"
                ctx = build_env_header_context(cfg, "ixcom_build", workdir="/tmp/work")
            finally:
                if old_emu_root is None:
                    os.environ.pop("EMU_ROOT", None)
                else:
                    os.environ["EMU_ROOT"] = old_emu_root
                os.environ.pop("POLLUTED_ENV_VAR", None)

            self.assertEqual(
                ctx,
                {
                    "stage_name": "ixcom_build",
                    "db_name": "proj1",
                    "emu_root": "/opt/emu_proj1",
                    "env_vars": {"MY_VAR": "val1"},
                    "setup_scripts": ["/opt/emu_proj1/env/setup.csh"],
                    "workdir": "/tmp/work",
                },
            )
            with self.assertRaisesRegex(RenderError, "stage_name"):
                build_env_header_context(cfg, "   ")

            renderer = TemplateRenderer()
            for empty_workdir in (Path(""), "", "   ", None):
                with self.subTest(empty_workdir=repr(empty_workdir)):
                    empty_ctx = build_env_header_context(cfg, "ixcom_build", workdir=empty_workdir)
                    self.assertEqual(empty_ctx["workdir"], "")
                    rendered = renderer.render_string("shared/_env_header.csh.j2", empty_ctx)
                    self.assertNotIn("cd ", rendered)

            path_ctx = build_env_header_context(cfg, "ixcom_build", workdir=Path("/tmp/work"))
            self.assertEqual(path_ctx["workdir"], "/tmp/work")
            with self.assertRaisesRegex(RenderError, "workdir"):
                build_env_header_context(cfg, "ixcom_build", workdir=123)  # type: ignore[arg-type]

    def test_env_header_disables_modules_color_by_default_and_allows_override(self) -> None:
        renderer = TemplateRenderer()
        default_hdr = renderer.render_string(
            "shared/_env_header.csh.j2",
            {**_sample_header("analysis_rtl_vlan"), "env_vars": {"FOO": "bar"}},
        )
        self.assertIn("setenv EMU_ROOT '/emu'\nsetenv MODULES_COLOR 'never'\n", default_hdr)

        override_hdr = renderer.render_string(
            "shared/_env_header.csh.j2",
            {**_sample_header("analysis_rtl_vlan"), "env_vars": {"MODULES_COLOR": "always"}},
        )
        self.assertIn("setenv MODULES_COLOR 'always'\n", override_hdr)
        self.assertNotIn("setenv MODULES_COLOR 'never'", override_hdr)

    def test_render_sw_sim_templates(self) -> None:
        renderer = TemplateRenderer()
        sim_sw_csh = renderer.render_string(
            "ixcom/sim_sw.csh.j2",
            {
                **_sample_header("sim_sw"),
                "db_path": "/emu/com/database/db1",
                "sw_opts": ["-xmfatal NOTEXP", "-status", "-exit"],
                "sw_run_tcl": "sw_run.tcl",
            },
        )
        self.assertIn("unsetenv XE_HOST\n", sim_sw_csh)
        self.assertIn("unsetenv XE_HOST_FILE\n", sim_sw_csh)
        self.assertIn("foreach req_dir ( hw_lib xc_work )", sim_sw_csh)
        self.assertIn('if ( ! -d "/emu/com/database/db1/$req_dir" ) then', sim_sw_csh)
        self.assertIn('ln -snf "/emu/com/database/db1/$req_dir" "./$req_dir"', sim_sw_csh)
        self.assertIn(
            "foreach opt_dir ( dbFiles QTDB PDB WORK AxisWork PARTITIONS fullDesign.vwdb rmxs.sig.vwdb cellList )",
            sim_sw_csh,
        )
        self.assertIn('if ( -d "/emu/com/database/db1/$opt_dir" ) then', sim_sw_csh)
        self.assertIn('ln -snf "/emu/com/database/db1/$opt_dir" "./$opt_dir"', sim_sw_csh)
        self.assertIn('if ( -f "/emu/com/database/db1/.design" ) then', sim_sw_csh)
        self.assertIn('ln -snf "/emu/com/database/db1/.design" "./.design"', sim_sw_csh)
        self.assertIn("xrun \\\n  -R \\\n  -64 \\\n  -xmlibdirname hw_lib \\", sim_sw_csh)
        self.assertIn("  -xmfatal NOTEXP \\", sim_sw_csh)
        self.assertIn("  -input sw_run.tcl", sim_sw_csh)
        self.assertNotIn("xeDebug", sim_sw_csh)
        self.assertNotIn("\nsetenv XE_HOST", sim_sw_csh)
        self.assertNotIn("\nsetenv XE_HOST_FILE", sim_sw_csh)

        sw_run_default = renderer.render_string(
            "ixcom/sw_run.tcl.j2",
            {"db_name": "db1", "sw_tcl_file": ""},
        )
        self.assertIn("run\nexit\n", sw_run_default)
        for forbidden in ("debug ", "host ", "xc on", "run -swap", "sdl "):
            self.assertNotIn(forbidden, sw_run_default)

        sw_run_custom = renderer.render_string(
            "ixcom/sw_run.tcl.j2",
            {"db_name": "db1", "sw_tcl_file": "/emu/sim/run_sw.tcl"},
        )
        self.assertIn('if { [file exists "/emu/sim/run_sw.tcl"] } {', sw_run_custom)
        self.assertIn('source "/emu/sim/run_sw.tcl"', sw_run_custom)
        for forbidden in ("debug ", "host ", "xc on", "run -swap", "sdl "):
            self.assertNotIn(forbidden, sw_run_custom)


if __name__ == "__main__":
    unittest.main()
