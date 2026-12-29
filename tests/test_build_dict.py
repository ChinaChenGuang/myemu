"""Unit tests for `docs/build_dict.py`."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BUILD_DICT_PATH = _REPO_ROOT / "docs" / "build_dict.py"


def _load_build_dict():
    spec = importlib.util.spec_from_file_location("build_dict", str(_BUILD_DICT_PATH))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["build_dict"] = mod
    spec.loader.exec_module(mod)
    return mod


build_dict = _load_build_dict()


class TestBuildDict(unittest.TestCase):
    """Test Markdown conversion edge cases and line-range dictionary build."""

    def test_unmatched_block_prefixes_do_not_loop(self) -> None:
        cases = [
            ("#hashtag", "<p>#hashtag</p>"),
            ("#", "<p>#</p>"),
            ("---foo", "<p>---foo</p>"),
            ("***bar", "<p>***bar</p>"),
            ("text\n#hashtag\n---foo", "<p>text #hashtag ---foo</p>"),
            ("line1\n# Heading", "<p>line1</p>\n<h1>Heading</h1>"),
            ("line1\n---", "<p>line1</p>\n<hr>"),
        ]
        for md, expected in cases:
            with self.subTest(md=md):
                self.assertEqual(build_dict.markdown_to_html(md), expected)

    def test_build_dictionary_data_validates_all_line_ranges(self) -> None:
        payload = build_dict.build_dictionary_data()
        self.assertEqual(len(payload["example_sections"]), 8)
        self.assertGreaterEqual(len(payload["code_reviews"]), 130)
        self.assertEqual(len(payload["test_cases"]), 127)
        self.assertGreaterEqual(len(payload["glossary"]), 21)
        self.assertEqual(len(payload["docs"]), 5)
        review_by_id = {entry["id"]: entry for entry in payload["code_reviews"]}
        self.assertIn("kemu-entrypoint", review_by_id["cli-main"]["called_by"])
        self.assertIn("build-run_analysis_stage", review_by_id["runner-run_script"]["called_by"])
        self.assertIn("render-render_to_file", review_by_id["render-render_string"]["called_by"])
        self.assertIn("cli-dispatch", review_by_id["build-run_build"]["called_by"])
        self.assertIn("cli-dispatch", review_by_id["sim-run_sim"]["called_by"])
        self.assertIn("cli-dispatch", review_by_id["release-run_release"]["called_by"])
        self.assertIn("cf-main", review_by_id["cf-probe_lsf_queues"]["called_by"])
        rendered = build_dict.render_html(payload)
        self.assertNotIn("runner-" + "run_parallel", rendered)
        self.assertNotIn("全部 " + "15 个单测总表", rendered)
        self.assertIn("全部 ${KB.test_cases.length} 个单测总表", rendered)
        self.assertIn("代码调用链路全景", rendered)

    def test_sync_and_validate_test_cases_rejects_unregistered_suite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            (tmp_dir / "test_registered.py").write_text(
                "import unittest\n\n\n"
                "class TestRegistered(unittest.TestCase):\n"
                "    def test_ok(self) -> None:\n"
                "        pass\n",
                encoding="utf-8",
            )
            (tmp_dir / "test_unregistered.py").write_text(
                "import unittest\n\n\n"
                "class TestUnregistered(unittest.TestCase):\n"
                "    def test_missing(self) -> None:\n"
                "        pass\n",
                encoding="utf-8",
            )
            sample_cases = [
                {
                    "suite": "tests/test_registered.py",
                    "name": "test_ok",
                    "lines": "",
                    "scenario": "s",
                    "expected": "e",
                }
            ]
            with self.assertRaisesRegex(ValueError, r"tests/test_unregistered\.py::test_missing"):
                build_dict._sync_and_validate_test_cases(sample_cases, tests_dir=tmp_dir)

            (tmp_dir / "test_unregistered.py").unlink()
            synced = build_dict._sync_and_validate_test_cases(sample_cases, tests_dir=tmp_dir)
            self.assertEqual(len(synced), 1)
            self.assertEqual(synced[0]["lines"], "5-6")

    def test_all_templates_and_build_dict_covered_with_valid_chunk_ranges(self) -> None:
        payload = build_dict.build_dictionary_data()
        review_by_id = {entry["id"]: entry for entry in payload["code_reviews"]}
        covered_files = {entry["file"] for entry in payload["code_reviews"]}

        expected_templates = sorted(
            p.relative_to(_REPO_ROOT).as_posix()
            for p in (_REPO_ROOT / "templates").rglob("*.j2")
        )
        self.assertEqual(len(expected_templates), 15)
        for tpl in expected_templates:
            self.assertIn(tpl, covered_files, f"Template missing from code_reviews: {tpl}")
        self.assertIn("docs/build_dict.py", covered_files)

        # Every chunk line span must strictly follow 'start-end' within [start_line, end_line],
        # in strictly ascending, non-overlapping order
        for entry in payload["code_reviews"]:
            s_ln = int(entry["start_line"])
            e_ln = int(entry["end_line"])
            prev_ce = 0
            for chunk in entry.get("chunks", []):
                match = re.fullmatch(r"(\d+)-(\d+)", chunk["lines"].strip())
                self.assertIsNotNone(
                    match, f"Non 'a-b' chunk lines in {entry['id']}: {chunk['lines']!r}"
                )
                assert match is not None
                cs, ce = int(match.group(1)), int(match.group(2))
                self.assertTrue(
                    s_ln <= cs <= ce <= e_ln,
                    f"Chunk {chunk['lines']} out of bounds {s_ln}-{e_ln} in {entry['id']}",
                )
                self.assertGreater(
                    cs,
                    prev_ce,
                    f"Chunk {chunk['lines']} overlaps or is out of order after line {prev_ce} in {entry['id']}",
                )
                prev_ce = ce

        # Verify every pipelineNodes target ID in _HTML_TEMPLATE exists in review_by_id
        pipeline_match = re.search(
            r"const pipelineNodes = \[([\s\S]*?)\];", build_dict._HTML_TEMPLATE
        )
        self.assertIsNotNone(pipeline_match)
        assert pipeline_match is not None
        pipeline_ids = re.findall(r'id:\s*"([^"]+)"', pipeline_match.group(1))
        self.assertGreaterEqual(len(pipeline_ids), 10)
        for pid in pipeline_ids:
            self.assertIn(pid, review_by_id, f"Broken pipelineNodes target: {pid}")

    def test_offline_syntax_highlight_code_folding_and_js_syntax(self) -> None:
        payload = build_dict.build_dictionary_data()
        rendered = build_dict.render_html(payload)

        # Strict offline guarantee: zero external CDN scripts or stylesheets
        self.assertNotRegex(rendered, r"<script[^>]+src=")
        self.assertNotRegex(rendered, r'<link[^>]+href="https?://')

        for marker in (
            "function highlightLines(",
            "function computeFoldRanges(",
            "function renderCodeWidget(",
            "inline-annot",
            "fold-btn",
            "tok-kw",
        ):
            self.assertIn(marker, rendered)

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary not found in PATH")

        scripts = re.findall(r"<script>([\s\S]*?)</script>", rendered)
        self.assertEqual(len(scripts), 1)
        script_body = scripts[0]

        with tempfile.TemporaryDirectory() as tmp:
            js_file = Path(tmp) / "dict.js"
            js_file.write_text(script_body, encoding="utf-8")
            chk = subprocess.run([node_bin, "--check", str(js_file)], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, msg=chk.stderr)

            # Extract pure logic before top-level DOM event wiring and verify highlighting + folding
            dom_hook_idx = script_body.rindex('document.getElementById("searchInput").addEventListener')
            harness = (
                script_body[:dom_hook_idx]
                + "\nconst pyHl = highlightLines([\n"
                + '  {line: 1, text: \'def f(x):  # cmt\'},\n'
                + '  {line: 2, text: \'    """doc <script>\'},\n'
                + '  {line: 3, text: \'    line2"""\'},\n'
                + '  {line: 4, text: \'    return x + 1\'},\n'
                + '], "python");\n'
                + 'const tomlHl = highlightLines([{line: 1, text: "p = \'${EMU_ROOT}/a.f\'"}], "toml");\n'
                + 'const shHl = highlightLines([{line: 1, text: \'  -v "${IXCOM_HOME}/IXCclkgen.sv"\'}], "tcsh");\n'
                + "const pyFold = computeFoldRanges([\n"
                + '  {line: 10, text: "def foo():"},\n'
                + '  {line: 11, text: "    a = 1"},\n'
                + '  {line: 12, text: "    return a"},\n'
                + '], "python");\n'
                + "const tomlFold = computeFoldRanges([\n"
                + '  {line: 1, text: "[env]"},\n'
                + '  {line: 2, text: "emu_root = \'/emu\'"},\n'
                + '  {line: 3, text: "bsub = false"},\n'
                + '], "toml");\n'
                + "const shFold = computeFoldRanges([\n"
                + '  {line: 1, text: "if ( $rc != 0 ) then"},\n'
                + '  {line: 2, text: "  exit 1"},\n'
                + '  {line: 3, text: "endif"},\n'
                + '], "tcsh");\n'
                + "const makeRow = ln => ({\n"
                + "  dataset: { line: String(ln) },\n"
                + "  classes: new Set(),\n"
                + "  classList: {\n"
                + "    add(c) { this.parent.classes.add(c); },\n"
                + "    remove(c) { this.parent.classes.delete(c); },\n"
                + "    toggle(c, f) { if (f) this.parent.classes.add(c); else this.parent.classes.delete(c); },\n"
                + "  },\n"
                + "  querySelector() { return null; },\n"
                + "  scrollIntoView() {},\n"
                + "});\n"
                + "const rows = [1, 10, 20, 30, 31, 40, 50, 100, 120, 150, 223].map(ln => {\n"
                + "  const r = makeRow(ln); r.classList.parent = r; return r;\n"
                + "});\n"
                + "const mockEls = {\n"
                + '  sidebar: { innerHTML: "" },\n'
                + '  searchInput: { value: "" },\n'
                + '  main: { scrollTop: 0 },\n'
                + '  content: { innerHTML: "" },\n'
                + '  "box-1-body": {\n'
                + "    querySelectorAll(sel) {\n"
                + '      if (sel === ".code-line") return rows;\n'
                + '      if (sel === ".code-line.hl-pulse") return rows.filter(r => r.classes.has("hl-pulse"));\n'
                + "      return [];\n"
                + "    },\n"
                + "  },\n"
                + "};\n"
                + "globalThis.document = { getElementById: id => mockEls[id] || null };\n"
                + 'boxRegistry["box-1"] = {\n'
                + "  foldMap: { 1: 27, 20: 50, 30: 40, 31: 223, 100: 120, 150: 180 },\n"
                + "  foldedStarts: new Set([1, 20, 30, 31, 100, 150]),\n"
                + "  collapsedBox: false,\n"
                + "};\n"
                + 'jumpToCodeLines("box-1", 31, 223);\n'
                + 'const afterHeaderAligned = Array.from(boxRegistry["box-1"].foldedStarts).sort((a, b) => a - b);\n'
                + 'boxRegistry["box-1"].foldedStarts = new Set([1, 20, 30, 100, 150]);\n'
                + 'jumpToCodeLines("box-1", 5, 100);\n'
                + 'const afterSpanning = Array.from(boxRegistry["box-1"].foldedStarts).sort((a, b) => a - b);\n'
                + 'const cliStage = reviewMap["cli-main"].stage;\n'
                + 'navigate("cli-main");\n'
                + "toggleStageGroup(cliStage);\n"
                + "const collapsedActive = collapsedStages.has(cliStage);\n"
                + 'const hiddenWhenCollapsed = !mockEls.sidebar.innerHTML.includes("navigate(\'cli-main\')");\n'
                + "toggleStageGroup(cliStage);\n"
                + "const reexpandedActive = !collapsedStages.has(cliStage);\n"
                + 'searchQuery = "cli";\n'
                + "toggleStageGroup(cliStage);\n"
                + "const collapsedInSearch = collapsedStages.has(cliStage);\n"
                + 'const hiddenInSearch = !mockEls.sidebar.innerHTML.includes("navigate(\'cli-main\')");\n'
                + 'navigate("cli-main");\n'
                + "const expandedOnNavigate = !collapsedStages.has(cliStage);\n"
                + "console.log(JSON.stringify({\n"
                + "  pyHl, tomlHl, shHl, pyFold, tomlFold, shFold,\n"
                + "  afterHeaderAligned, afterSpanning,\n"
                + "  collapsedActive, hiddenWhenCollapsed, reexpandedActive,\n"
                + "  collapsedInSearch, hiddenInSearch, expandedOnNavigate,\n"
                + "}));\n"
            )
            run_file = Path(tmp) / "test_logic.js"
            run_file.write_text(harness, encoding="utf-8")
            run = subprocess.run([node_bin, str(run_file)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, msg=run.stderr)
            res = json.loads(run.stdout)

            self.assertIn("tok-kw", res["pyHl"][0])
            self.assertIn("tok-fn", res["pyHl"][0])
            self.assertIn("tok-cmt", res["pyHl"][0])
            self.assertIn("tok-doc", res["pyHl"][1])
            self.assertIn("&lt;script&gt;", res["pyHl"][1])
            self.assertNotIn("<script>", res["pyHl"][1])
            self.assertIn("tok-doc", res["pyHl"][2])
            self.assertIn("tok-var", res["tomlHl"][0])
            self.assertIn("tok-flag", res["shHl"][0])
            self.assertIn("tok-var", res["shHl"][0])
            self.assertEqual(res["pyFold"], {"10": 12})
            self.assertEqual(res["tomlFold"], {"1": 3})
            self.assertEqual(res["shFold"], {"1": 3})
            self.assertEqual(res["afterHeaderAligned"], [1])
            self.assertEqual(res["afterSpanning"], [100, 150])
            self.assertTrue(res["collapsedActive"])
            self.assertTrue(res["hiddenWhenCollapsed"])
            self.assertTrue(res["reexpandedActive"])
            self.assertTrue(res["collapsedInSearch"])
            self.assertTrue(res["hiddenInSearch"])
            self.assertTrue(res["expandedOnNavigate"])


if __name__ == "__main__":
    unittest.main()
