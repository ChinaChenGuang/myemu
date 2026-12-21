"""Unit tests for `docs/build_dict.py`."""

from __future__ import annotations

import importlib.util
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
        self.assertGreaterEqual(len(payload["code_reviews"]), 90)
        self.assertEqual(len(payload["test_cases"]), 115)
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


if __name__ == "__main__":
    unittest.main()
