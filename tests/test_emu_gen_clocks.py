"""Unit tests for `tools/emu_gen_clocks`."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parent.parent
_TOOL_PATH = _REPO_ROOT / "tools" / "emu_gen_clocks"


def _load_tool_module():
    loader = importlib.machinery.SourceFileLoader("emu_gen_clocks_mod", str(_TOOL_PATH))
    spec = importlib.util.spec_from_loader("emu_gen_clocks_mod", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


tool = _load_tool_module()


def _write_multi_sheet_xlsx_with_shared_strings(path: Path) -> None:
    """Create a 2-sheet `.xlsx` using sharedStrings, numeric, bool, and sparse cells."""
    shared = [
        "clock_signal",
        "frequency",
        "primary",
        "enabled",
        "comment",
        "dut.clk_fast",
        "500 MHz",
        "yes",
        "dut.clk_slow",
        "25000 kHz",
        "dut.clk_disabled",
        "disabled row",
        "main fast clock",
        "unused",
    ]
    si_xml = "".join(f"<si><t>{s}</t></si>" for s in shared)
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet2.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<sheets>"
        '<sheet name="notes" sheetId="1" r:id="rId1"/>'
        '<sheet name="crg" sheetId="2" r:id="rId2"/>'
        "</sheets></workbook>"
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="/xl/worksheets/sheet2.xml"/>'
        '<Relationship Id="rId3" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" '
        'Target="sharedStrings.xml"/>'
        "</Relationships>"
    )
    sheet1 = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData><row r="1"><c r="A1" t="s"><v>13</v></c></row></sheetData></worksheet>'
    )
    # Row 3 skips column C (primary defaults to false) and uses boolean cell D3=1 and comment E3
    # Row 4 is disabled (D4=0)
    # Row 5 uses bare numeric frequency (defaults to MHz)
    sheet2 = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>"
        '<row r="1">'
        '<c r="A1" t="s"><v>0</v></c>'
        '<c r="B1" t="s"><v>1</v></c>'
        '<c r="C1" t="s"><v>2</v></c>'
        '<c r="D1" t="s"><v>3</v></c>'
        '<c r="E1" t="s"><v>4</v></c>'
        "</row>"
        '<row r="2">'
        '<c r="A2" t="s"><v>5</v></c>'
        '<c r="B2" t="s"><v>6</v></c>'
        '<c r="C2" t="s"><v>7</v></c>'
        '<c r="E2" t="s"><v>12</v></c>'
        "</row>"
        '<row r="3">'
        '<c r="A3" t="s"><v>8</v></c>'
        '<c r="B3" t="s"><v>9</v></c>'
        '<c r="D3" t="b"><v>1</v></c>'
        "</row>"
        '<row r="4">'
        '<c r="A4" t="s"><v>10</v></c>'
        '<c r="B4"><v>50</v></c>'
        '<c r="D4" t="b"><v>0</v></c>'
        '<c r="E4" t="s"><v>11</v></c>'
        "</row>"
        '<row r="5">'
        '<c r="A5" t="inlineStr"><is><t>u_sub.clk_aux</t></is></c>'
        '<c r="B5"><v>125</v></c>'
        "</row>"
        "</sheetData></worksheet>"
    )
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"{si_xml}</sst>"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/sharedStrings.xml", shared_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1)
        zf.writestr("xl/worksheets/sheet2.xml", sheet2)


class TestEmuGenClocks(unittest.TestCase):
    """Test stdlib Excel parsing, validation, CAKE QEL rendering, and CLI behavior."""

    def test_mixed_hdl_demo_excel_matches_checked_in_clocks_qel(self) -> None:
        clocks_dir = _REPO_ROOT / "examples" / "mixed_hdl_demo" / "clocks"
        xlsx_path = clocks_dir / "mixed_hdl_clocks.xlsx"
        checked_in_qel = clocks_dir / "clocks.qel"
        self.assertTrue(xlsx_path.is_file())
        self.assertTrue(checked_in_qel.is_file())

        with tempfile.TemporaryDirectory() as tmp:
            out_qel = Path(tmp) / "clocks.qel"
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc = tool.main(["--input", str(xlsx_path), "--output", str(out_qel)])
            self.assertEqual(rc, 0)
            self.assertIn("1 clock(s), CAKE 1X", out_buf.getvalue())
            generated = out_qel.read_text(encoding="utf-8")
            self.assertEqual(generated, checked_in_qel.read_text(encoding="utf-8"))
            self.assertIn("clockOption -add { technology CAKE 1 }", generated)
            self.assertIn("clockFrequency -add { clk 100 MHz }", generated)
            self.assertIn("primaryClockSource -add clk", generated)

    def test_multi_clock_sheet_selection_cake2_disabled_row_and_sparse_cells(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            xlsx_path = Path(tmp) / "multi.xlsx"
            out_qel = Path(tmp) / "out" / "clocks.qel"
            _write_multi_sheet_xlsx_with_shared_strings(xlsx_path)

            with redirect_stdout(io.StringIO()):
                rc = tool.main(
                    [
                        "--input",
                        str(xlsx_path),
                        "--output",
                        str(out_qel),
                        "--sheet",
                        "crg",
                        "--cake-mode",
                        "2",
                    ]
                )
            self.assertEqual(rc, 0)
            text = out_qel.read_text(encoding="utf-8")
            self.assertIn("clockOption -add { technology CAKE 2 }", text)
            self.assertIn("# main fast clock", text)
            self.assertIn("clockFrequency -add { dut.clk_fast 500 MHz }", text)
            self.assertIn("primaryClockSource -add dut.clk_fast", text)
            self.assertIn("clockFrequency -add { dut.clk_slow 25000 kHz }", text)
            self.assertIn("clockFrequency -add { u_sub.clk_aux 125 MHz }", text)
            self.assertNotIn("clk_disabled", text)

            # Missing worksheet name fails cleanly with exit code 2
            err = io.StringIO()
            with redirect_stderr(err):
                rc_bad = tool.main(
                    ["--input", str(xlsx_path), "--output", str(out_qel), "--sheet", "no_such"]
                )
            self.assertEqual(rc_bad, 2)
            self.assertIn("not found", err.getvalue())

    def test_rejects_invalid_excel_schema_values_duplicates_and_multiple_primaries(self) -> None:
        cases = [
            ("empty_table", [], "is empty"),
            ("missing_col", [["clock_signal"]], "Missing required column"),
            ("unknown_col", [["clock_signal", "frequency", "bogus"]], "Unknown column"),
            ("dup_col", [["clock_signal", "frequency", "FREQUENCY"]], "Duplicate column"),
            ("no_enabled", [["clock_signal", "frequency", "enabled"], ["clk", "100 MHz", "no"]], "no enabled clock"),
            ("bad_sig", [["clock_signal", "frequency"], ["bad sig", "100 MHz"]], "is invalid"),
            ("dup_sig", [["clock_signal", "frequency"], ["clk", "100 MHz"], ["clk", "50 MHz"]], "Duplicate clock_signal"),
            ("bad_freq", [["clock_signal", "frequency"], ["clk", "100 THz"]], "invalid value"),
            ("zero_freq", [["clock_signal", "frequency"], ["clk", "0 MHz"]], "must be > 0"),
            ("bad_bool", [["clock_signal", "frequency", "primary"], ["clk", "100 MHz", "maybe"]], "invalid boolean"),
            (
                "two_primaries",
                [
                    ["clock_signal", "frequency", "primary"],
                    ["clk_a", "100 MHz", "yes"],
                    ["clk_b", "50 MHz", "1"],
                ],
                "Multiple primary clocks",
            ),
        ]
        for label, rows, pattern in cases:
            with self.subTest(case=label):
                with self.assertRaisesRegex(tool.ClockGenError, pattern):
                    tool.parse_clock_entries(rows, label)

    def test_cli_main_io_errors_executable_smoke_and_keyboard_interrupt_130(self) -> None:
        self.assertTrue(os.access(_TOOL_PATH, os.X_OK))
        help_proc = subprocess.run(
            [sys.executable, str(_TOOL_PATH), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(help_proc.returncode, 0, msg=help_proc.stderr)
        self.assertIn("--input INPUT", help_proc.stdout)
        self.assertIn("--output OUTPUT", help_proc.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            err = io.StringIO()
            with redirect_stderr(err):
                rc_missing = tool.main(
                    ["--input", str(root / "missing.xlsx"), "--output", str(root / "out.qel")]
                )
            self.assertEqual(rc_missing, 2)
            self.assertIn("not found", err.getvalue())

            bad_zip = root / "bad.xlsx"
            bad_zip.write_text("not a zip", encoding="utf-8")
            err_zip = io.StringIO()
            with redirect_stderr(err_zip):
                rc_zip = tool.main(["--input", str(bad_zip), "--output", str(root / "out.qel")])
            self.assertEqual(rc_zip, 2)
            self.assertIn("Failed to open Excel file", err_zip.getvalue())

        # Abbreviated flags rejected
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                tool.main(["--in", "a.xlsx", "--output", "b.qel"])
        self.assertEqual(ctx.exception.code, 2)

        # Ctrl+C returns POSIX 130 with clean single-line message
        err_int = io.StringIO()
        with mock.patch.object(tool, "read_xlsx_rows", side_effect=KeyboardInterrupt):
            with redirect_stderr(err_int):
                rc_int = tool.main(["--input", "a.xlsx", "--output", "b.qel"])
        self.assertEqual(rc_int, 130)
        self.assertIn("ERROR: Interrupted by user (Ctrl+C)", err_int.getvalue())
        self.assertNotIn("Traceback", err_int.getvalue())


if __name__ == "__main__":
    unittest.main()
