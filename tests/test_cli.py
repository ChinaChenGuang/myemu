"""Unit tests for `kemu_src.cli`."""

from __future__ import annotations

import io
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from kemu_src.cli import build_parser, main

_REPO_ROOT = Path(__file__).resolve().parent.parent
_EXAMPLE_DB = str(_REPO_ROOT / "examples" / "ixcom_database")


class TestCli(unittest.TestCase):
    """Test rigid CLI arguments, help output, and error codes."""

    def test_help_and_no_args(self) -> None:
        for argv in ([], ["help"]):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(argv)
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("kemu build", out)
            self.assertIn("kemu sim", out)
            self.assertIn("kemu release", out)

    def test_canonical_flags_only_no_legacy_aliases(self) -> None:
        parser = build_parser()
        # `-db` / `--db` legacy aliases must be rejected cleanly
        for legacy_db_flag in ("-db", "--db"):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                parser.parse_args(["build", legacy_db_flag, _EXAMPLE_DB, "--comdir", "c", "--act", "analysis"])
            self.assertEqual(ctx.exception.code, 2)

        # Legacy action names `comp` / `swcomp` must be rejected
        for legacy_act in ("comp", "swcomp"):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                parser.parse_args(
                    ["build", "--db-cfg", _EXAMPLE_DB, "--comdir", "c", "--act", legacy_act]
                )
            self.assertEqual(ctx.exception.code, 2)

        # Abbreviated long options must be rejected (`allow_abbrev=False`)
        abbrev_cases = [
            ["build", "--db-cfg", _EXAMPLE_DB, "--comd", "c", "--act", "all"],
            ["build", "--db-cfg", _EXAMPLE_DB, "--comdir", "c", "--ac", "all"],
            ["build", "--db-cfg", _EXAMPLE_DB, "--comdir", "c", "--act", "all", "--gen"],
            ["sim", "--db-cfg", _EXAMPLE_DB, "--db-p", "d", "--simdir", "s", "--session", "s1"],
            ["release", "--db-cfg", _EXAMPLE_DB, "--comdir", "c", "--typ", "tar"],
        ]
        for argv in abbrev_cases:
            with self.subTest(argv=argv):
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                    parser.parse_args(argv)
                self.assertEqual(ctx.exception.code, 2)

        # Valid canonical build actions parse cleanly
        for act in ("analysis", "ixcom", "xrun", "all"):
            ns = parser.parse_args(
                ["build", "--db-cfg", _EXAMPLE_DB, "--comdir", "c", "--act", act, "--gen-only"]
            )
            self.assertEqual(ns.act, act)
            self.assertTrue(ns.gen_only)

    def test_multi_stage_act_parsing_and_rejection(self) -> None:
        parser = build_parser()
        for act in ("analysis,ixcom", "ixcom,xrun", "analysis,xrun", "analysis,ixcom,xrun"):
            with self.subTest(act=act):
                ns = parser.parse_args(
                    ["build", "--db-cfg", _EXAMPLE_DB, "--comdir", "c", "--act", act]
                )
                self.assertEqual(ns.act, act)

        for bad in (
            "all,ixcom",
            "analysis,analysis",
            "analysis,",
            ",ixcom",
            "analysis, ixcom",
            "analysis,bogus",
            "",
        ):
            with self.subTest(bad=bad):
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                    parser.parse_args(
                        ["build", "--db-cfg", _EXAMPLE_DB, "--comdir", "c", "--act", bad]
                    )
                self.assertEqual(ctx.exception.code, 2)

    def test_sim_invalid_session_returns_2(self) -> None:
        err = io.StringIO()
        with redirect_stderr(err):
            rc = main(
                [
                    "sim",
                    "--db-cfg",
                    _EXAMPLE_DB,
                    "--db-path",
                    "com/db",
                    "--simdir",
                    "sim",
                    "--session",
                    "bad/session",
                ]
            )
        self.assertEqual(rc, 2)
        self.assertIn("ERROR:", err.getvalue())

    def test_missing_config_returns_2(self) -> None:
        err = io.StringIO()
        with redirect_stderr(err):
            rc = main(["release", "--db-cfg", "no_such_db", "--comdir", "c", "--type", "tar"])
        self.assertEqual(rc, 2)
        self.assertIn("not found", err.getvalue())

    def test_validated_dispatch_stub_hook(self) -> None:
        with mock.patch("kemu_src.cli._dispatch", return_value=0) as mocked:
            rc = main(["build", "--db-cfg", _EXAMPLE_DB, "--comdir", "com", "--act", "all"])
        self.assertEqual(rc, 0)
        mocked.assert_called_once()

    def test_executable_script_smoke(self) -> None:
        res = subprocess.run(
            [sys.executable, str(_REPO_ROOT / "kemu"), "help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0)
        self.assertIn("Usage: kemu", res.stdout)

    def test_keyboard_interrupt_prints_clean_error_and_returns_130(self) -> None:
        err = io.StringIO()
        with mock.patch("kemu_src.cli._dispatch", side_effect=KeyboardInterrupt):
            with mock.patch("kemu_src.cli.terminate_active_processes") as mock_term:
                with redirect_stderr(err):
                    rc = main(["build", "--db-cfg", _EXAMPLE_DB, "--comdir", "com", "--act", "all"])
        self.assertEqual(rc, 130)
        self.assertIn("ERROR: Interrupted by user (Ctrl+C)", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        mock_term.assert_called_once()


if __name__ == "__main__":
    unittest.main()
