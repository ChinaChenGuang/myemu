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
                "kemu_pkg_test/tools/emu_gen_computefarm",
                "kemu_pkg_test/tools/emu_gen_verdi_lib",
                "kemu_pkg_test/tools/emu_scan_log",
            ):
                self.assertIn(exe_rel, members)
                self.assertEqual(stat.S_IMODE(members[exe_rel].mode), 0o755)

            self.assertIn("kemu_pkg_test/DEPLOY_README.txt", members)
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
            deploy_env = {**os.environ, "HOME": str(fake_home)}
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
            self.assertTrue((prefix / "setup_kemu.csh").is_file())
            self.assertTrue((prefix / "bin" / "kemu").is_file())
            for tool_name in ("emu_gen_computefarm", "emu_gen_verdi_lib", "emu_scan_log"):
                self.assertTrue((prefix / "bin" / tool_name).is_file())
                self.assertTrue((prefix / "tools" / tool_name).is_file())
            self.assertTrue((prefix / "vendor" / "jinja2" / "__init__.py").is_file())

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

            # Source setup_kemu.csh in a clean tcsh and verify CLI + all 3 tools + build --gen-only
            csh_cmd = (
                f'source "{prefix}/setup_kemu.csh" && '
                "kemu help >/dev/null && "
                "emu_gen_computefarm --help >/dev/null && "
                "emu_gen_verdi_lib --help >/dev/null && "
                "emu_scan_log --help >/dev/null && "
                f'kemu build --db "{prefix}/examples/ixcom_database" --comdir "{smoke_com}" --act all --gen-only'
            )
            csh_res = subprocess.run(["tcsh", "-f", "-c", csh_cmd], capture_output=True, text=True, check=False)
            self.assertEqual(csh_res.returncode, 0, msg=csh_res.stderr or csh_res.stdout)
            self.assertTrue((smoke_com / "ixcom_database" / "libmap.rc").is_file())
            self.assertTrue((smoke_com / "ixcom_database" / "ixcom_build.csh").is_file())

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

            # Redeploy idempotency: stale files in managed subdirs must be removed cleanly
            stale_file = prefix / "kemu_src" / "stale_obsolete.py"
            stale_file.parent.mkdir(parents=True, exist_ok=True)
            stale_file.write_text("# stale\n", encoding="utf-8")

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
            self.assertTrue((prefix / "bin" / "kemu").is_file())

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
