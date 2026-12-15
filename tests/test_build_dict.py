"""Unit tests for `docs/build_dict.py`."""

from __future__ import annotations

import importlib.util
import sys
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
        self.assertGreaterEqual(len(payload["code_reviews"]), 65)
        self.assertEqual(len(payload["test_cases"]), 35)
        self.assertGreaterEqual(len(payload["glossary"]), 21)
        self.assertEqual(len(payload["docs"]), 4)
        review_by_id = {entry["id"]: entry for entry in payload["code_reviews"]}
        self.assertIn("kemu-entrypoint", review_by_id["cli-main"]["called_by"])
        self.assertIn("runner-run_parallel", review_by_id["runner-run_script"]["called_by"])
        self.assertIn("render-render_to_file", review_by_id["render-render_string"]["called_by"])
        rendered = build_dict.render_html(payload)
        self.assertNotIn("全部 " + "15 个单测总表", rendered)
        self.assertIn("全部 ${KB.test_cases.length} 个单测总表", rendered)
        self.assertIn("代码调用链路全景", rendered)


if __name__ == "__main__":
    unittest.main()
