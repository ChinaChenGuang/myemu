"""Unit tests for `tools/emu_scan_log`."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parent.parent
_TOOL_PATH = _REPO_ROOT / "tools" / "emu_scan_log"


def _load_tool_module():
    loader = importlib.machinery.SourceFileLoader("emu_scan_log_mod", str(_TOOL_PATH))
    spec = importlib.util.spec_from_loader("emu_scan_log_mod", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


tool = _load_tool_module()


class TestEmuScanLog(unittest.TestCase):
    """Tests for error classification, log discovery, streaming scan, and CLI."""

    def test_classify_error_line_patterns_and_false_positive_filtering(self) -> None:
        matched_cases = [
            ("xmvlog: *E,CUVMUR (rtl/top.sv,12|4): instance missing.", "*E,CUVMUR"),
            ("xmelab: *F,NOSNAP: snapshot not found.", "*F,NOSNAP"),
            ("ERROR (legacy-30039): compilerOption mode not set", "ERROR (legacy-30039)"),
            ("FATAL (XE-901): hardware allocation failed", "FATAL (XE-901)"),
            ("Error-[SE] Syntax error", "Error-[SE]"),
            ("Fatal-[LIC-1] No license available", "Fatal-[LIC-1]"),
            ("ERROR: IXCOM snapshot directory not found: /tmp/hw_lib", "ERROR:"),
            ("*** FATAL: Missing design library", "FATAL:"),
            ("xeCompile: ERROR: invalid QEL syntax", "ERROR:"),
            ("ixcom: Command not found.", "SHELL: Command not found"),
            ("source: /missing/setup.csh: No such file or directory", "SHELL: No such file or directory"),
            ("/bin/sh: Permission denied", "SHELL: Permission denied"),
            ("argv: Subscript out of range.", "TCSH: Subscript out of range"),
            ("Exited with exit code 137.", "LSF: Exited with non-zero code"),
            ("TERM_MEMLIMIT: job killed after reaching LSF memory limit", "LSF: TERM_MEMLIMIT"),
            ("Errors: 0, Warnings: 2, Fatals: 1", "FATAL:"),
            ("0 errors, 1 fatal", "FATAL:"),
            ("Total errors: 0 FATAL", "FATAL:"),
            ("Errors: 0, Warnings: 2, FATAL", "FATAL:"),
            ("Errors: 0, FATAL: connection lost", "FATAL:"),
            ("FATAL", "FATAL:"),
            ("*** FATAL - simulation aborted", "FATAL:"),
            ("ERROR: 0 connection failed", "ERROR:"),
            ("FATAL: 0 connections lost", "FATAL:"),
            ("ERROR: 0 - file missing", "ERROR:"),
            ("ERROR: 0x1F bad opcode", "ERROR:"),
            (
                "Error! File/Directory (/pld_local/filelists/clocks.f) specified in option '-f' "
                "does not exist or is not accessible",
                "ERROR:",
            ),
            ("Fatal! Cannot allocate hardware board", "FATAL:"),
            ("vlan: ERROR! syntax error in filelist", "ERROR:"),
            ("*** FATAL! simulation terminated", "FATAL:"),
        ]
        for line, expected_code in matched_cases:
            with self.subTest(line=line):
                self.assertEqual(tool.classify_error_line(line), expected_code)

        ignored_cases = [
            "",
            "   ",
            "xmvlog: 0 errors, 12 warnings",
            "Errors: 0",
            "Error: 0",
            "Total errors: 0",
            "Verilog error(s): 0",
            "Fatals: 0, 0 fatals",
            "  +max_error_count+1000 \\",
            "  -rtlchk error \\",
            "  -xmfatal NOTEXP \\",
            "  -ignr_warnmax ILOBJUE \\",
            "assign bus_error_i = 1'b0;",
            'echo "ERROR: IXCOM snapshot directory not found"',
            "INFO: this option controls FATAL handling",
            "localparam FATAL = 0;",
            "# define FATAL 1",
            "routine ended without FATAL",
            "INFO: 0 errors without FATAL",
            "INFO: check Error! handling in docs",
            'echo "Error! fake error"',
        ]
        for line in ignored_cases:
            with self.subTest(ignored=line):
                self.assertIsNone(tool.classify_error_line(line))

    def test_discover_log_files_skips_binary_dirs_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            comdir = root / "com_db"
            external = root / "outside"
            external.mkdir()
            (external / "leak.log").write_text("ERROR: external leak\n", encoding="utf-8")

            for rel in (
                "ixcom_build.log",
                "ixcom_build.run.log",
                "xc_work/xeCompile.log",
                "s01/s01.session/xe.msg",
                "xrun.err",
                "ignore.txt",
                "WORK/dut_lib/noise.log",
                "hw_lib/pak.log",
                "verdi_lib/top.log",
                ".git/hook.log",
                "__pycache__/mod.log",
            ):
                p = comdir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("ok\n", encoding="utf-8")

            (comdir / "sym_dir").symlink_to(external)
            (comdir / "sym_file.log").symlink_to(external / "leak.log")

            discovered = [p.relative_to(comdir).as_posix() for p in tool.discover_log_files(comdir)]
            self.assertEqual(
                discovered,
                [
                    "ixcom_build.log",
                    "ixcom_build.run.log",
                    "s01/s01.session/xe.msg",
                    "xc_work/xeCompile.log",
                    "xrun.err",
                ],
            )
            single = tool.discover_log_files(comdir / "ixcom_build.log")
            self.assertEqual(single, [comdir / "ixcom_build.log"])

            if os.geteuid() != 0:
                locked_root = root / "locked_root"
                locked_root.mkdir()
                (locked_root / "a.log").write_text("ok\n", encoding="utf-8")
                locked_root.chmod(0o000)
                try:
                    with self.assertRaisesRegex(tool.CliError, "Failed to scan directory"):
                        tool.discover_log_files(locked_root)
                    err_buf = io.StringIO()
                    with redirect_stderr(err_buf):
                        rc_locked = tool.main(["--path", str(locked_root)])
                    self.assertEqual(rc_locked, 2)
                    self.assertIn("Failed to scan directory", err_buf.getvalue())
                finally:
                    locked_root.chmod(0o755)

                locked_sub = comdir / "locked_sub"
                locked_sub.mkdir()
                (locked_sub / "b.log").write_text("ok\n", encoding="utf-8")
                locked_sub.chmod(0o000)
                try:
                    with self.assertRaisesRegex(tool.CliError, "Failed to scan directory"):
                        tool.discover_log_files(comdir)
                finally:
                    locked_sub.chmod(0o755)

    def test_scan_log_lines_context_non_utf8_and_late_unseen_code_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "ixcom_build.log"
            raw_bytes = (
                b"info line 1\n"
                b"before 1\n"
                b"ixcom: *E,NOISE first\n"
                b"after 1\n"
                b"ixcom: *E,NOISE second \xff\xfe\n"
                b"after 2\n"
                b"ixcom: *E,NOISE third\n"
                b"after 3\n"
                b"before fatal\n"
                b"ixcom: *F,FATAL late root cause\n"
                b"after fatal\n"
            )
            log_path.write_bytes(raw_bytes)

            res = tool.scan_log_file(log_path, "ixcom_build.log", max_per_file=2, context=1)
            self.assertEqual(res.total_matches, 4)
            self.assertEqual(res.code_counts, {"*E,NOISE": 3, "*F,FATAL": 1})
            self.assertEqual([ex.line_no for ex in res.excerpts], [3, 10])
            self.assertEqual([ex.code for ex in res.excerpts], ["*E,NOISE", "*F,FATAL"])
            self.assertEqual(res.excerpts[0].before, ("before 1",))
            self.assertEqual(res.excerpts[0].after, ("after 1",))
            self.assertEqual(res.excerpts[1].before, ("before fatal",))
            self.assertEqual(res.excerpts[1].after, ("after fatal",))

            # Full unique non-fatal slots yield to a late unseen fatal error.
            res_fatal = tool.scan_log_lines(
                [
                    "xmvlog: *E,AAA first unique\n",
                    "xmvlog: *E,BBB second unique\n",
                    "xmvlog: *F,CCC late fatal\n",
                ],
                path=log_path,
                display_path="ixcom_build.log",
                max_per_file=2,
                context=0,
            )
            self.assertEqual(res_fatal.total_matches, 3)
            self.assertEqual(res_fatal.code_counts, {"*E,AAA": 1, "*E,BBB": 1, "*F,CCC": 1})
            self.assertEqual([ex.code for ex in res_fatal.excerpts], ["*E,AAA", "*F,CCC"])

            # Same-severity unique slots keep the first max_per_file while total_matches/code_counts record all.
            res_equal = tool.scan_log_lines(
                [
                    "xmvlog: *E,AAA first\n",
                    "xmvlog: *E,BBB second\n",
                    "xmvlog: *E,CCC third\n",
                ],
                path=log_path,
                display_path="ixcom_build.log",
                max_per_file=2,
                context=0,
            )
            self.assertEqual(res_equal.total_matches, 3)
            self.assertEqual(res_equal.code_counts, {"*E,AAA": 1, "*E,BBB": 1, "*E,CCC": 1})
            self.assertEqual([ex.code for ex in res_equal.excerpts], ["*E,AAA", "*E,BBB"])

    def test_format_report_clean_and_truncated_output(self) -> None:
        clean = tool.ScanSummary(
            target=Path("/tmp/com"),
            scanned_files=2,
            files_with_errors=(),
            total_matches=0,
            code_counts={},
        )
        clean_text = tool.format_report(clean)
        self.assertIn("Total error lines: 0", clean_text)
        self.assertIn("No errors found.", clean_text)

        excerpt = tool.ErrorExcerpt(
            line_no=10,
            code="*E,FOO",
            before=("prev line",),
            line="xmvlog: *E,FOO bad wire",
            after=("next line",),
        )
        dirty = tool.ScanSummary(
            target=Path("/tmp/com"),
            scanned_files=2,
            files_with_errors=(
                tool.FileScanResult(
                    path=Path("/tmp/com/ixcom_build.log"),
                    display_path="ixcom_build.log",
                    total_matches=5,
                    code_counts={"*E,FOO": 4, "*F,BAR": 1},
                    excerpts=(excerpt,),
                ),
            ),
            total_matches=5,
            code_counts={"*E,FOO": 4, "*F,BAR": 1},
        )
        dirty_text = tool.format_report(dirty)
        self.assertIn("Top Error Codes:\n  *E,FOO: 4\n  *F,BAR: 1", dirty_text)
        self.assertIn("=== ixcom_build.log (5 error(s)) ===", dirty_text)
        self.assertIn("[L10 *E,FOO]", dirty_text)
        self.assertIn("    9: prev line", dirty_text)
        self.assertIn("  > 10: xmvlog: *E,FOO bad wire", dirty_text)
        self.assertIn("    11: next line", dirty_text)
        self.assertIn("4 more error(s) omitted; re-run with --max 5", dirty_text)

    def test_main_cli_exit_codes_allow_abbrev_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clean_log = root / "clean.log"
            clean_log.write_text("Warnings: 2, Errors: 0\n", encoding="utf-8")

            bad_log = root / "fail.log"
            bad_log.write_text("ixcom: ERROR (legacy-30039): missing mode\n", encoding="utf-8")

            out_ok = io.StringIO()
            with redirect_stdout(out_ok):
                rc_ok = tool.main(["--path", str(clean_log)])
            self.assertEqual(rc_ok, 0)
            self.assertIn("No errors found.", out_ok.getvalue())

            out_err = io.StringIO()
            with redirect_stdout(out_err):
                rc_err = tool.main(["--path", str(bad_log), "--context", "0"])
            self.assertEqual(rc_err, 1)
            self.assertIn("ERROR (legacy-30039): 1", out_err.getvalue())

            for bad_argv, expected_err in [
                (["--path", str(root / "missing")], "Target path not found"),
                (["--path", str(clean_log), "--max", "0"], "--max must be >= 1"),
                (["--path", str(clean_log), "--context", "-1"], "--context must be >= 0"),
            ]:
                err_buf = io.StringIO()
                with redirect_stderr(err_buf):
                    rc_bad = tool.main(bad_argv)
                self.assertEqual(rc_bad, 2)
                self.assertIn(expected_err, err_buf.getvalue())

            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    tool.main(["--pa", str(clean_log)])
                self.assertEqual(ctx.exception.code, 2)

    def test_executable_end_to_end_smoke(self) -> None:
        self.assertTrue(os.access(_TOOL_PATH, os.X_OK))
        help_proc = subprocess.run(
            [sys.executable, str(_TOOL_PATH), "--help"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(help_proc.returncode, 0)
        self.assertIn("--path", help_proc.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            comdir = Path(tmp) / "soc_db"
            comdir.mkdir()
            (comdir / "ixcom_build.run.log").write_text(
                "SETUP ok\nixcom: Command not found.\n", encoding="utf-8"
            )
            scan_proc = subprocess.run(
                [sys.executable, str(_TOOL_PATH), "--path", str(comdir)],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(scan_proc.returncode, 1)
            self.assertIn("SHELL: Command not found: 1", scan_proc.stdout)
            self.assertIn("ixcom_build.run.log", scan_proc.stdout)

    def test_ansi_stripped_before_classification_and_keyboard_interrupt_returns_130(self) -> None:
        self.assertEqual(
            tool.classify_error_line(
                "\x1b[0m\x1b[0mError! File/Directory (/emu/a.f) does not exist"
            ),
            "ERROR:",
        )
        self.assertEqual(
            tool.classify_error_line("\x1b[0m-v: Command not found.\x1b[0m"),
            "SHELL: Command not found",
        )

        res = tool.scan_log_lines(
            [
                "\x1b[0m\x1b[0mLoading cadence/wxe/2508.s003\n",
                "\x1b[0m-v: Command not found.\x1b[0m\n",
                "\x1b[0m\x1b[0m\n",
            ],
            path=Path("/tmp/a.run.log"),
            display_path="a.run.log",
            max_per_file=5,
            context=1,
        )
        self.assertEqual(res.total_matches, 1)
        self.assertEqual(res.excerpts[0].before, ("Loading cadence/wxe/2508.s003",))
        self.assertEqual(res.excerpts[0].line, "-v: Command not found.")
        self.assertEqual(res.excerpts[0].after, ("",))

        err = io.StringIO()
        with mock.patch.object(tool, "scan_path", side_effect=KeyboardInterrupt):
            with redirect_stderr(err):
                rc = tool.main(["--path", "/tmp/any"])
        self.assertEqual(rc, 130)
        self.assertIn("ERROR: Interrupted by user (Ctrl+C)", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())


if __name__ == "__main__":
    unittest.main()
