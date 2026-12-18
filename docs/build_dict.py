#!/usr/bin/env python3
"""Build self-contained offline HTML knowledge dictionary for KEMU (stdlib only)."""

from __future__ import annotations

import ast
import html
import json
import re
from pathlib import Path
from typing import Any

DOCS_DIR = Path(__file__).resolve().parent
REPO_ROOT = DOCS_DIR.parent
ENTRIES_FILE = DOCS_DIR / "review_entries.json"
EXAMPLE_TOML_FILE = REPO_ROOT / "examples" / "ixcom_database.toml"
OUTPUT_HTML_FILE = DOCS_DIR / "kemu_dictionary.html"

DOC_FILES: list[tuple[str, str, str]] = [
    ("doc-readme", "README.md", "快速上手与工具速查 (README)"),
    ("doc-toml-spec", "TOML_SPEC.md", "TOML 配置规范 (8-Section)"),
    ("doc-template-spec", "TEMPLATE_SPEC.md", "Jinja2 模板变量契约"),
    ("doc-plan", "PLAN.md", "开发路线图与里程碑 (M0–M7)"),
    ("doc-gemini", "GEMINI.md", "KEMU 工程守则与协作规范"),
]

_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_CODE_SPAN_RE = re.compile(r"`([^`]+)`")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_FENCE_RE = re.compile(r"^(`{3,})(.*)$")
_HR_RE = re.compile(r"^(-{3,}|\*{3,})$")
_ORDERED_RE = re.compile(r"^\d+\.\s+(.*)$")
_UNORDERED_RE = re.compile(r"^[-*]\s+(.*)$")
_TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")


def _format_inline(text: str) -> str:
    """Escape HTML and format inline code, links, bold, and italic."""
    code_placeholders: list[str] = []

    def _save_code(match: re.Match[str]) -> str:
        idx = len(code_placeholders)
        code_placeholders.append(f"<code>{html.escape(match.group(1))}</code>")
        return f"\x00CODE{idx}\x00"

    protected = _CODE_SPAN_RE.sub(_save_code, text)
    escaped = html.escape(protected)

    def _replace_link(match: re.Match[str]) -> str:
        label = match.group(1)
        href = match.group(2)
        if href.startswith(("http://", "https://")):
            return f'<a href="{href}" target="_blank" rel="noopener">{label}</a>'
        return f'<span class="doc-ref" title="{href}">{label}</span>'

    escaped = _LINK_RE.sub(_replace_link, escaped)
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _ITALIC_RE.sub(r"<em>\1</em>", escaped)

    for idx, snippet in enumerate(code_placeholders):
        escaped = escaped.replace(f"\x00CODE{idx}\x00", snippet)
    return escaped


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", stripped)]


def markdown_to_html(md_text: str) -> str:
    """Convert standard GFM Markdown subset to clean semantic HTML."""
    lines = md_text.splitlines()
    out: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Fenced code block (supports ``` or ````)
        fence_match = _FENCE_RE.match(stripped)
        if fence_match:
            fence = fence_match.group(1)
            lang = fence_match.group(2).strip()
            i += 1
            code_lines: list[str] = []
            while i < n and not lines[i].strip().startswith(fence):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            lang_cls = f' class="language-{html.escape(lang)}"' if lang else ""
            out.append(f'<pre class="md-pre"><code{lang_cls}>{html.escape("\n".join(code_lines))}</code></pre>')
            continue

        # Horizontal rule
        if _HR_RE.match(stripped):
            out.append("<hr>")
            i += 1
            continue

        # Headings
        h_match = _HEADING_RE.match(stripped)
        if h_match:
            level = len(h_match.group(1))
            out.append(f"<h{level}>{_format_inline(h_match.group(2).strip())}</h{level}>")
            i += 1
            continue

        # Blockquote / GitHub Alert
        if stripped.startswith(">"):
            bq_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                bq_lines.append(lines[i].strip()[1:].lstrip())
                i += 1
            inner_html = "<br>".join(_format_inline(x) for x in bq_lines if x)
            out.append(f"<blockquote>{inner_html}</blockquote>")
            continue

        # GFM Table
        if "|" in stripped and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            headers = _split_table_row(lines[i])
            i += 2
            rows: list[list[str]] = []
            while i < n and "|" in lines[i].strip() and lines[i].strip():
                rows.append(_split_table_row(lines[i]))
                i += 1
            th_html = "".join(f"<th>{_format_inline(c)}</th>" for c in headers)
            tr_html = []
            for row in rows:
                padded = row + [""] * max(0, len(headers) - len(row))
                tds = "".join(f"<td>{_format_inline(c)}</td>" for c in padded[: len(headers)])
                tr_html.append(f"<tr>{tds}</tr>")
            out.append(f'<div class="table-wrap"><table><thead><tr>{th_html}</tr></thead><tbody>{"".join(tr_html)}</tbody></table></div>')
            continue

        # Unordered list
        if _UNORDERED_RE.match(stripped):
            items: list[str] = []
            while i < n and _UNORDERED_RE.match(lines[i].strip()):
                m = _UNORDERED_RE.match(lines[i].strip())
                assert m is not None
                items.append(f"<li>{_format_inline(m.group(1))}</li>")
                i += 1
            out.append(f"<ul>{''.join(items)}</ul>")
            continue

        # Ordered list
        if _ORDERED_RE.match(stripped):
            items = []
            while i < n and _ORDERED_RE.match(lines[i].strip()):
                m = _ORDERED_RE.match(lines[i].strip())
                assert m is not None
                items.append(f"<li>{_format_inline(m.group(1))}</li>")
                i += 1
            out.append(f"<ol>{''.join(items)}</ol>")
            continue

        # Paragraph
        para_lines: list[str] = []
        while i < n:
            cur = lines[i].strip()
            if (
                not cur
                or _FENCE_RE.match(cur)
                or _HR_RE.match(cur)
                or _HEADING_RE.match(cur)
                or cur.startswith(">")
                or _UNORDERED_RE.match(cur)
                or _ORDERED_RE.match(cur)
                or ("|" in cur and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1].strip()))
            ):
                break
            para_lines.append(cur)
            i += 1
        if not para_lines:
            # Defensive guard: always advance at least one line so the loop can never stall.
            para_lines.append(stripped)
            i += 1
        out.append(f"<p>{_format_inline(' '.join(para_lines))}</p>")

    return "\n".join(out)


def _load_and_validate_reviews(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate file existence, line bounds, call-graph hierarchy, and attach live source slices."""
    file_cache: dict[str, list[str]] = {}
    enriched: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for entry in entries:
        entry_id = entry["id"]
        if entry_id in seen_ids:
            raise ValueError(f"Duplicate review entry id: {entry_id}")
        seen_ids.add(entry_id)

        stage = entry.get("stage", "")
        if not isinstance(stage, str) or not stage.strip():
            raise ValueError(f"Missing or empty 'stage' for review '{entry_id}'")

        depth = entry.get("depth")
        if isinstance(depth, bool) or not isinstance(depth, int) or depth < 0:
            raise ValueError(f"Invalid 'depth' ({depth!r}) for review '{entry_id}'")

        calls = entry.get("calls")
        if not isinstance(calls, list) or not all(isinstance(c, str) for c in calls):
            raise ValueError(f"Invalid 'calls' list for review '{entry_id}'")

        rel_file = entry["file"]
        if rel_file not in file_cache:
            abs_path = REPO_ROOT / rel_file
            if not abs_path.is_file():
                raise FileNotFoundError(f"Source file not found for review '{entry_id}': {abs_path}")
            file_cache[rel_file] = abs_path.read_text(encoding="utf-8").splitlines()

        lines = file_cache[rel_file]
        total = len(lines)
        start = int(entry["start_line"])
        end = int(entry["end_line"])
        if not (1 <= start <= end <= total):
            raise ValueError(
                f"Invalid line range {start}-{end} for '{entry_id}' in {rel_file} (total lines: {total})"
            )

        numbered_slice = [{"line": ln, "text": lines[ln - 1]} for ln in range(start, end + 1)]
        enriched.append({**entry, "code_lines": numbered_slice})

    called_by: dict[str, list[str]] = {entry["id"]: [] for entry in enriched}
    for entry in enriched:
        caller_id = entry["id"]
        for callee_id in entry["calls"]:
            if callee_id not in seen_ids:
                raise ValueError(
                    f"Dangling call reference '{callee_id}' in review '{caller_id}'"
                )
            if caller_id not in called_by[callee_id]:
                called_by[callee_id].append(caller_id)

    for entry in enriched:
        entry["called_by"] = called_by[entry["id"]]

    return enriched


def _collect_live_test_spans(tests_dir: Path | None = None) -> dict[tuple[str, str], str]:
    """Parse all `tests/test_*.py` files via AST and return `{(suite_path, test_name): 'start-end'}`."""
    spans: dict[tuple[str, str], str] = {}
    target_dir = REPO_ROOT / "tests" if tests_dir is None else tests_dir
    for test_file in sorted(target_dir.glob("test_*.py")):
        rel_suite = f"tests/{test_file.name}"
        tree = ast.parse(test_file.read_text(encoding="utf-8"), filename=rel_suite)
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and item.name.startswith("test_"):
                        end_ln = item.end_lineno or item.lineno
                        spans[(rel_suite, item.name)] = f"{item.lineno}-{end_ln}"
    return spans


def _sync_and_validate_test_cases(
    test_cases: list[dict[str, Any]],
    tests_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Verify `test_cases` matches all `tests/test_*.py` ASTs and inject exact line spans."""
    live_spans = _collect_live_test_spans(tests_dir)
    seen: set[tuple[str, str]] = set()
    synced: list[dict[str, Any]] = []

    for item in test_cases:
        key = (item["suite"], item["name"])
        if key in seen:
            raise ValueError(f"Duplicate test case entry in review_entries.json: {key[0]}::{key[1]}")
        if key not in live_spans:
            raise ValueError(f"Test case not found in live AST: {key[0]}::{key[1]}")
        seen.add(key)
        synced.append({**item, "lines": live_spans[key]})

    missing = sorted(set(live_spans.keys()) - seen)
    if missing:
        missing_str = ", ".join(f"{s}::{n}" for s, n in missing)
        raise ValueError(f"Live test case(s) missing from review_entries.json: {missing_str}")

    return synced


def build_dictionary_data() -> dict[str, Any]:
    """Load JSON knowledge base, validate source line slices, and attach live docs."""
    raw_kb = json.loads(ENTRIES_FILE.read_text(encoding="utf-8"))
    if not EXAMPLE_TOML_FILE.is_file():
        raise FileNotFoundError(f"Example TOML not found: {EXAMPLE_TOML_FILE}")

    example_lines = EXAMPLE_TOML_FILE.read_text(encoding="utf-8").splitlines()
    code_reviews = _load_and_validate_reviews(raw_kb["code_reviews"])
    test_cases = _sync_and_validate_test_cases(raw_kb["test_cases"])

    docs: list[dict[str, str]] = []
    for doc_id, filename, title in DOC_FILES:
        doc_path = REPO_ROOT / filename
        if not doc_path.is_file():
            raise FileNotFoundError(f"Document file not found: {doc_path}")
        raw_md = doc_path.read_text(encoding="utf-8")
        docs.append(
            {
                "id": doc_id,
                "filename": filename,
                "title": title,
                "html": markdown_to_html(raw_md),
                "plain": raw_md,
            }
        )

    return {
        "example_toml_text": "\n".join(example_lines),
        "example_toml_lines": [{"line": idx + 1, "text": txt} for idx, txt in enumerate(example_lines)],
        "example_sections": raw_kb["example_sections"],
        "code_reviews": code_reviews,
        "test_cases": test_cases,
        "glossary": raw_kb["glossary"],
        "docs": docs,
    }


def render_html(payload: dict[str, Any]) -> str:
    """Render self-contained single-file HTML dictionary without external assets."""
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>KEMU 知识与代码逐行字典</title>
<style>
  :root {{
    --bg: #f6f8fa;
    --surface: #ffffff;
    --surface-2: #f1f5f9;
    --border: #e2e8f0;
    --text: #0f172a;
    --muted: #475569;
    --accent: #2563eb;
    --accent-soft: #dbeafe;
    --code-bg: #1e293b;
    --code-fg: #e2e8f0;
    --code-ln: #64748b;
    --what-bg: #eff6ff;
    --what-bd: #3b82f6;
    --does-bg: #ecfdf5;
    --does-bd: #10b981;
    --why-bg: #fffbeb;
    --why-bd: #f59e0b;
    --badge-req: #fee2e2;
    --badge-req-fg: #b91c1c;
    --badge-opt: #e2e8f0;
    --badge-opt-fg: #334155;
    --shadow: 0 1px 3px rgba(15, 23, 42, 0.06);
  }}
  html[data-theme="dark"] {{
    --bg: #0b1120;
    --surface: #111827;
    --surface-2: #1e293b;
    --border: #273244;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #60a5fa;
    --accent-soft: #1e3a8a;
    --code-bg: #020617;
    --code-fg: #e2e8f0;
    --code-ln: #475569;
    --what-bg: rgba(59, 130, 246, 0.12);
    --what-bd: #60a5fa;
    --does-bg: rgba(16, 185, 129, 0.12);
    --does-bd: #34d399;
    --why-bg: rgba(245, 158, 11, 0.12);
    --why-bd: #fbbf24;
    --badge-req: rgba(239, 68, 68, 0.2);
    --badge-req-fg: #fca5a5;
    --badge-opt: #1e293b;
    --badge-opt-fg: #cbd5e1;
    --shadow: 0 1px 3px rgba(0, 0, 0, 0.4);
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.65;
  }}
  .app {{ display: flex; flex-direction: column; height: 100vh; }}
  .topbar {{
    display: flex; align-items: center; gap: 14px;
    padding: 10px 18px; background: var(--surface);
    border-bottom: 1px solid var(--border); box-shadow: var(--shadow);
    z-index: 10;
  }}
  .brand {{ font-weight: 700; font-size: 16px; white-space: nowrap; }}
  .brand span {{ color: var(--accent); }}
  .search-wrap {{ flex: 1; max-width: 560px; position: relative; }}
  .search-input {{
    width: 100%; padding: 8px 12px; border-radius: 8px;
    border: 1px solid var(--border); background: var(--surface-2);
    color: var(--text); font-size: 14px; outline: none;
  }}
  .search-input:focus {{ border-color: var(--accent); }}
  .btn {{
    border: 1px solid var(--border); background: var(--surface-2);
    color: var(--text); padding: 6px 12px; border-radius: 7px;
    cursor: pointer; font-size: 13px; white-space: nowrap;
  }}
  .btn:hover {{ border-color: var(--accent); color: var(--accent); }}
  .btn-primary {{
    background: var(--accent); color: #fff; border-color: var(--accent);
  }}
  .btn-primary:hover {{ opacity: 0.92; color: #fff; }}
  .workspace {{ display: flex; flex: 1; min-height: 0; }}
  .sidebar {{
    width: 340px; min-width: 280px; background: var(--surface);
    border-right: 1px solid var(--border); overflow-y: auto; padding: 12px 10px;
  }}
  .nav-tree-prefix {{ color: var(--muted); font-family: ui-monospace, monospace; font-size: 11px; margin-right: 4px; }}
  .nav-label-wrap {{ display: flex; align-items: center; min-width: 0; overflow: hidden; }}
  .nav-symbol {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  .call-panel {{
    margin-top: 12px; padding: 10px 12px; border-radius: 8px;
    background: var(--surface-2); border: 1px solid var(--border);
    display: flex; flex-direction: column; gap: 8px;
  }}
  .call-row {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }}
  .call-label {{ font-size: 12px; font-weight: 700; color: var(--muted); min-width: 145px; }}
  .pipeline-flow {{
    display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 10px;
  }}
  .pipeline-arrow {{ color: var(--muted); font-weight: 700; }}
  .nav-group {{ margin-bottom: 10px; }}
  .nav-group-hdr {{
    display: flex; align-items: center; justify-content: space-between;
    padding: 6px 8px; font-size: 13px; font-weight: 700; color: var(--muted);
    cursor: pointer; border-radius: 6px; user-select: none;
  }}
  .nav-group-hdr:hover {{ background: var(--surface-2); }}
  .nav-subgroup-title {{
    font-size: 11px; font-weight: 700; color: var(--muted);
    padding: 6px 10px 2px; text-transform: uppercase; letter-spacing: 0.03em;
  }}
  .nav-item {{
    display: flex; align-items: center; justify-content: space-between; gap: 6px;
    padding: 6px 10px; margin: 2px 0; border-radius: 6px;
    font-size: 13px; cursor: pointer; color: var(--text);
  }}
  .nav-item:hover {{ background: var(--surface-2); }}
  .nav-item.active {{ background: var(--accent-soft); color: var(--accent); font-weight: 600; }}
  .nav-lines {{ font-size: 11px; color: var(--muted); font-family: ui-monospace, monospace; }}
  .main {{ flex: 1; overflow-y: auto; padding: 24px 32px; }}
  .container {{ max-width: 1040px; margin: 0 auto; }}
  .card {{
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 10px; padding: 18px 20px; margin-bottom: 18px;
    box-shadow: var(--shadow);
  }}
  .header-row {{ display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap; }}
  .title {{ margin: 0 0 6px; font-size: 22px; }}
  .subtitle {{ color: var(--muted); margin: 0; font-size: 14px; }}
  .tags {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }}
  .tag {{
    font-size: 12px; padding: 2px 9px; border-radius: 999px;
    background: var(--surface-2); border: 1px solid var(--border); color: var(--muted);
  }}
  .badge-link {{
    font-size: 12px; padding: 3px 10px; border-radius: 999px;
    background: var(--accent-soft); color: var(--accent);
    border: 1px solid transparent; cursor: pointer; font-weight: 600;
  }}
  .badge-link:hover {{ border-color: var(--accent); }}
  .badge-req {{ background: var(--badge-req); color: var(--badge-req-fg); padding: 2px 7px; border-radius: 5px; font-size: 12px; font-weight: 600; white-space: nowrap; }}
  .badge-opt {{ background: var(--badge-opt); color: var(--badge-opt-fg); padding: 2px 7px; border-radius: 5px; font-size: 12px; white-space: nowrap; }}
  .code-box {{
    background: var(--code-bg); color: var(--code-fg);
    border-radius: 8px; overflow-x: auto; padding: 12px 0;
    font-family: ui-monospace, "SFMono-Regular", Consolas, monospace;
    font-size: 13px; line-height: 1.5; margin: 12px 0;
  }}
  .code-line {{ display: flex; padding: 0 14px; }}
  .code-line:hover {{ background: rgba(255, 255, 255, 0.06); }}
  .ln {{ min-width: 44px; user-select: none; color: var(--code-ln); text-align: right; padding-right: 14px; }}
  .lc {{ white-space: pre; }}
  .chunk-card {{ border: 1px solid var(--border); border-radius: 10px; padding: 16px; margin-bottom: 14px; background: var(--surface); }}
  .chunk-hdr {{ font-weight: 700; font-size: 15px; margin-bottom: 10px; display: flex; align-items: center; gap: 8px; }}
  .dim {{ border-left: 4px solid; padding: 9px 12px; border-radius: 6px; margin-top: 8px; font-size: 14px; }}
  .dim-label {{ font-weight: 700; font-size: 13px; display: block; margin-bottom: 3px; }}
  .dim-what {{ background: var(--what-bg); border-color: var(--what-bd); }}
  .dim-does {{ background: var(--does-bg); border-color: var(--does-bd); }}
  .dim-why {{ background: var(--why-bg); border-color: var(--why-bd); }}
  .table-wrap {{ overflow-x: auto; margin: 10px 0; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ border: 1px solid var(--border); padding: 8px 10px; text-align: left; vertical-align: top; }}
  th {{ background: var(--surface-2); font-weight: 700; }}
  code {{ font-family: ui-monospace, Consolas, monospace; background: var(--surface-2); padding: 1px 5px; border-radius: 4px; font-size: 0.9em; }}
  .md-pre {{ background: var(--code-bg); color: var(--code-fg); padding: 14px; border-radius: 8px; overflow-x: auto; }}
  .md-pre code {{ background: transparent; padding: 0; color: inherit; }}
  blockquote {{ margin: 10px 0; padding: 8px 14px; border-left: 4px solid var(--accent); background: var(--surface-2); border-radius: 6px; }}
  .doc-ref {{ color: var(--accent); border-bottom: 1px dashed var(--accent); }}
  .pager {{ display: flex; justify-content: space-between; margin-top: 22px; padding-top: 14px; border-top: 1px solid var(--border); }}
  .search-hit {{ border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px; margin-bottom: 10px; cursor: pointer; background: var(--surface); }}
  .search-hit:hover {{ border-color: var(--accent); }}
  .glossary-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 14px; }}
  @media (max-width: 860px) {{
    .sidebar {{ width: 230px; min-width: 200px; }}
    .main {{ padding: 16px; }}
  }}
</style>
</head>
<body>
<div class="app">
  <header class="topbar">
    <div class="brand">KEMU <span>知识字典</span></div>
    <div class="search-wrap">
      <input id="searchInput" class="search-input" type="search" placeholder="实时搜索函数名、TOML 字段、测试场景、术语或文档...">
    </div>
    <button id="homeBtn" class="btn">配置示例总览</button>
    <button id="themeBtn" class="btn">切换暗/亮色</button>
  </header>
  <div class="workspace">
    <aside id="sidebar" class="sidebar"></aside>
    <main id="main" class="main"><div id="content" class="container"></div></main>
  </div>
</div>

<script>
const KB = {safe_json};

const reviewMap = Object.fromEntries(KB.code_reviews.map(r => [r.id, r]));
const docMap = Object.fromEntries(KB.docs.map(d => [d.id, d]));

const stageOrder = [];
const byStage = {{}};
for (const r of KB.code_reviews) {{
  const stageName = r.stage || r.file;
  if (!byStage[stageName]) {{
    byStage[stageName] = [];
    stageOrder.push(stageName);
  }}
  byStage[stageName].push(r);
}}

const navPages = [
  {{ id: "page-example", label: "配置示例总览 (8-Section)" }},
  ...KB.code_reviews.map(r => ({{ id: r.id, label: `${{r.file}} :: ${{r.symbol}}` }})),
  {{ id: "page-tests", label: `测试场景清单 (${{KB.test_cases.length}} 项)` }},
  ...KB.docs.map(d => ({{ id: d.id, label: d.filename }})),
  {{ id: "page-glossary", label: `新手术语速查 (${{KB.glossary.length}} 条)` }},
];

let currentView = "page-example";
let searchQuery = "";

function esc(str) {{
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}}

function renderCodeLines(lines) {{
  const rows = lines.map(item =>
    `<div class="code-line"><span class="ln">${{item.line}}</span><span class="lc">${{esc(item.text)}}</span></div>`
  ).join("");
  return `<div class="code-box">${{rows}}</div>`;
}}

function renderSidebar() {{
  const q = searchQuery.trim().toLowerCase();
  const sb = document.getElementById("sidebar");

  const codeItemsHtml = stageOrder.map(stageName => {{
    const matched = byStage[stageName].filter(r =>
      !q || (`${{r.stage}} ${{r.file}} ${{r.symbol}} ${{r.summary}} ${{r.tags.join(" ")}}`).toLowerCase().includes(q)
    );
    if (!matched.length) return "";
    const links = matched.map(r => {{
      const depth = Number(r.depth || 0);
      const padLeft = 10 + depth * 14;
      const prefix = depth === 0 ? "•" : "└─";
      return `
      <div class="nav-item ${{currentView === r.id ? "active" : ""}}" style="padding-left:${{padLeft}}px;" onclick="navigate('${{r.id}}')" title="${{esc(r.file)}} L${{r.start_line}}-${{r.end_line}}">
        <span class="nav-label-wrap"><span class="nav-tree-prefix">${{prefix}}</span><span class="nav-symbol">${{esc(r.symbol)}}</span></span>
        <span class="nav-lines">L${{r.start_line}}-${{r.end_line}}</span>
      </div>
    `;
    }}).join("");
    return `<div class="nav-subgroup-title">${{esc(stageName)}}</div>${{links}}`;
  }}).join("");

  const docsHtml = KB.docs.filter(d =>
    !q || (`${{d.filename}} ${{d.title}}`).toLowerCase().includes(q)
  ).map(d => `
    <div class="nav-item ${{currentView === d.id ? "active" : ""}}" onclick="navigate('${{d.id}}')">
      <span>${{esc(d.filename)}}</span>
    </div>
  `).join("");

  sb.innerHTML = `
    <div class="nav-group">
      <div class="nav-group-hdr" onclick="toggleGroup(this)"><span>🚀 配置示例入口</span><span>▾</span></div>
      <div>
        <div class="nav-item ${{currentView === "page-example" ? "active" : ""}}" onclick="navigate('page-example')">
          <span>ixcom_database.toml 总览</span>
        </div>
      </div>
    </div>
    <div class="nav-group">
      <div class="nav-group-hdr" onclick="toggleGroup(this)"><span>🧩 代码逐行字典 (${{KB.code_reviews.length}})</span><span>▾</span></div>
      <div>${{codeItemsHtml || '<div class="subtitle" style="padding:6px 10px;">无匹配函数</div>'}}</div>
    </div>
    <div class="nav-group">
      <div class="nav-group-hdr" onclick="toggleGroup(this)"><span>🧪 测试场景清单 (${{KB.test_cases.length}})</span><span>▾</span></div>
      <div>
        <div class="nav-item ${{currentView === "page-tests" ? "active" : ""}}" onclick="navigate('page-tests')">
          <span>全部 ${{KB.test_cases.length}} 个单测总表</span>
        </div>
      </div>
    </div>
    <div class="nav-group">
      <div class="nav-group-hdr" onclick="toggleGroup(this)"><span>📚 项目规范文档 (${{KB.docs.length}})</span><span>▾</span></div>
      <div>${{docsHtml}}</div>
    </div>
    <div class="nav-group">
      <div class="nav-group-hdr" onclick="toggleGroup(this)"><span>💡 新手术语词典 (${{KB.glossary.length}})</span><span>▾</span></div>
      <div>
        <div class="nav-item ${{currentView === "page-glossary" ? "active" : ""}}" onclick="navigate('page-glossary')">
          <span>Python &amp; KEMU 术语卡片</span>
        </div>
      </div>
    </div>
  `;
}}

function toggleGroup(hdr) {{
  const body = hdr.nextElementSibling;
  const arrow = hdr.querySelector("span:last-child");
  const hidden = body.style.display === "none";
  body.style.display = hidden ? "block" : "none";
  arrow.textContent = hidden ? "▾" : "▸";
}}

function copyExampleToml() {{
  navigator.clipboard?.writeText(KB.example_toml_text).then(() => {{
    const btn = document.getElementById("copyTomlBtn");
    if (btn) {{
      btn.textContent = "已复制!";
      setTimeout(() => {{ btn.textContent = "复制完整 TOML"; }}, 1500);
    }}
  }});
}}

function renderPager(id) {{
  const idx = navPages.findIndex(p => p.id === id);
  if (idx < 0) return "";
  const prev = idx > 0 ? navPages[idx - 1] : null;
  const next = idx < navPages.length - 1 ? navPages[idx + 1] : null;
  return `
    <div class="pager">
      <div>${{prev ? `<button class="btn" onclick="navigate('${{prev.id}}')">← ${{esc(prev.label)}}</button>` : ""}}</div>
      <div>${{next ? `<button class="btn" onclick="navigate('${{next.id}}')">${{esc(next.label)}} →</button>` : ""}}</div>
    </div>
  `;
}}

function renderExamplePage() {{
  const secCards = KB.example_sections.map(sec => {{
    const rows = sec.fields.map(f => {{
      const badge = f.required === "可选"
        ? `<span class="badge-opt">${{esc(f.required)}}</span>`
        : `<span class="badge-req">${{esc(f.required)}}</span>`;
      return `
        <tr>
          <td><code>${{esc(f.name)}}</code></td>
          <td><code>${{esc(f.type)}}</code></td>
          <td>${{badge}}</td>
          <td><code>${{esc(f.default)}}</code></td>
          <td><code>${{esc(f.example)}}</code></td>
          <td>${{esc(f.desc)}}</td>
        </tr>
      `;
    }}).join("");
    const parser = reviewMap[sec.parser_id];
    const parserBtn = parser
      ? `<button class="badge-link" onclick="navigate('${{parser.id}}')">查看解析源码：${{esc(parser.symbol)}} →</button>`
      : "";
    return `
      <div class="card">
        <div class="header-row">
          <div>
            <h3 style="margin:0 0 4px;">${{esc(sec.title)}} <code>${{esc(sec.section)}}</code></h3>
            <p class="subtitle">${{esc(sec.summary)}}</p>
          </div>
          ${{parserBtn}}
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>字段</th><th>类型</th><th>必填</th><th>默认值</th><th>示例值</th><th>作用说明</th></tr></thead>
            <tbody>${{rows}}</tbody>
          </table>
        </div>
      </div>
    `;
  }}).join("");

  const pipelineNodes = [
    {{ id: "kemu-entrypoint", label: "L0 ./kemu 入口" }},
    {{ id: "cli-main", label: "L1 cli.main() 调度" }},
    {{ id: "dbc-load_db_config", label: "L2 db_config.load_db_config()" }},
    {{ id: "render-render_to_file", label: "L3 TemplateRenderer.render_to_file()" }},
    {{ id: "runner-run_script", label: "L4 runner.run_script() tcsh -f / LSF" }},
    {{ id: "build-run_build", label: "L4.5 build.run_build() M3 构建编排" }},
    {{ id: "cf-main", label: "L5 tools/emu_gen_computefarm 集群探测" }},
    {{ id: "test_cli-header", label: "L6 tests/ 单元测试解析" }},
  ];
  const pipelineHtml = pipelineNodes.map((n, idx) => {{
    const pill = `<button class="badge-link" onclick="navigate('${{n.id}}')">${{esc(n.label)}}</button>`;
    return idx === 0 ? pill : `<span class="pipeline-arrow">→</span>${{pill}}`;
  }}).join("");

  return `
    <div class="card">
      <h2 style="margin:0 0 4px;">🧭 代码调用链路全景（入口 → 调用层级）</h2>
      <p class="subtitle">左侧「代码逐行字典」已按运行阶段与调用层级（<code>L0 → L6</code>）自上而下排布，点击任意阶段直达入口源码：</p>
      <div class="pipeline-flow">${{pipelineHtml}}</div>
    </div>
    <div class="card">
      <div class="header-row">
        <div>
          <h1 class="title">🚀 配置示例总览：examples/ixcom_database.toml</h1>
          <p class="subtitle">直观配置入口：覆盖 8 个规范段全部合法字段，可直接对照修改；点击下方各段右上角徽章即可跳转到对应 Python 解析代码逐行讲解。</p>
        </div>
        <button id="copyTomlBtn" class="btn btn-primary" onclick="copyExampleToml()">复制完整 TOML</button>
      </div>
      ${{renderCodeLines(KB.example_toml_lines)}}
    </div>
    ${{secCards}}
    ${{renderPager("page-example")}}
  `;
}}

function renderCallLinks(ids) {{
  return ids.map(cid => {{
    const target = reviewMap[cid];
    if (!target) return `<code>${{esc(cid)}}</code>`;
    return `<button class="badge-link" onclick="navigate('${{target.id}}')">${{esc(target.symbol)}}</button>`;
  }}).join("");
}}

function renderReviewPage(r) {{
  const chunksHtml = r.chunks.map(c => `
    <div class="chunk-card">
      <div class="chunk-hdr">
        <span class="tag">L${{esc(c.lines)}}</span>
        <span>${{esc(c.title)}}</span>
      </div>
      <div class="dim dim-what"><span class="dim-label">1. 写的什么？（What is written）</span>${{esc(c.what_written)}}</div>
      <div class="dim dim-does"><span class="dim-label">2. 做了什么？（What it does）</span>${{esc(c.what_does)}}</div>
      <div class="dim dim-why"><span class="dim-label">3. 为什么这么写？（Why it is written this way）</span>${{esc(c.why_written)}}</div>
    </div>
  `).join("");

  const callers = r.called_by || [];
  const callees = r.calls || [];
  const callPanelHtml = (callers.length || callees.length) ? `
    <div class="call-panel">
      ${{callers.length ? `<div class="call-row"><span class="call-label">⬆️ 被谁调用（上游入口）</span>${{renderCallLinks(callers)}}</div>` : ""}}
      ${{callees.length ? `<div class="call-row"><span class="call-label">⬇️ 调用了谁（下游依赖）</span>${{renderCallLinks(callees)}}</div>` : ""}}
    </div>
  ` : "";

  return `
    <div class="card">
      <div class="header-row">
        <div>
          <div class="subtitle" style="margin-bottom:4px;"><span class="tag">${{esc(r.stage || "")}}</span></div>
          <h1 class="title">${{esc(r.symbol)}}</h1>
          <p class="subtitle"><code>${{esc(r.file)}}</code> · 第 ${{r.start_line}}–${{r.end_line}} 行</p>
        </div>
      </div>
      <p style="margin:10px 0 0;">${{esc(r.summary)}}</p>
      <div class="tags">${{r.tags.map(t => `<span class="tag">${{esc(t)}}</span>`).join("")}}</div>
      ${{callPanelHtml}}
      ${{renderCodeLines(r.code_lines)}}
    </div>
    ${{chunksHtml}}
    ${{renderPager(r.id)}}
  `;
}}

function renderTestsPage() {{
  const suiteTitles = {{
    "tests/test_cli.py": "tests/test_cli.py — 命令行参数与退出码测试",
    "tests/test_db_config.py": "tests/test_db_config.py — 8-Section TOML 解析与隔离校验测试",
    "tests/test_render.py": "tests/test_render.py — M2 Jinja2 契约校验与严格渲染测试",
    "tests/test_runner.py": "tests/test_runner.py — M2 tcsh 执行、并发与 LSF 调度测试",
    "tests/test_build.py": "tests/test_build.py — M3 构建编排、时钟独立库与 CLI 集成测试",
    "tests/test_deploy.py": "tests/test_deploy.py — Rocky 8 csh 离线部署打包与 tcsh 端到端测试",
    "tests/test_build_dict.py": "tests/test_build_dict.py — 离线知识字典构建与边界测试",
  }};
  const suiteOrder = [];
  const bySuite = {{}};
  for (const t of KB.test_cases) {{
    if (!bySuite[t.suite]) {{
      bySuite[t.suite] = [];
      suiteOrder.push(t.suite);
    }}
    bySuite[t.suite].push(t);
  }}
  const makeTable = (title, list) => `
    <div class="card">
      <h2 style="margin:0 0 8px;">${{esc(title)}}（${{list.length}} 项）</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>用例名</th><th>行号</th><th>测试场景</th><th>预期结果</th></tr></thead>
          <tbody>
            ${{list.map(t => `
              <tr>
                <td><code>${{esc(t.name)}}</code></td>
                <td><code>L${{esc(t.lines)}}</code></td>
                <td>${{esc(t.scenario)}}</td>
                <td>${{esc(t.expected)}}</td>
              </tr>
            `).join("")}}
          </tbody>
        </table>
      </div>
    </div>
  `;
  const tablesHtml = suiteOrder.map(s => makeTable(suiteTitles[s] || s, bySuite[s])).join("");
  return `
    <div class="card">
      <h1 class="title">🧪 单元测试场景清单</h1>
      <p class="subtitle">运行命令：<code>python3 -m unittest discover -s tests -v</code>（共 ${{KB.test_cases.length}} 个测试方法，零第三方测试依赖）。</p>
    </div>
    ${{tablesHtml}}
    ${{renderPager("page-tests")}}
  `;
}}

function renderDocPage(d) {{
  return `
    <div class="card">
      <div class="subtitle">项目规范文档 · <code>${{esc(d.filename)}}</code></div>
      <h1 class="title">${{esc(d.title)}}</h1>
      <hr>
      <div class="md-body">${{d.html}}</div>
    </div>
    ${{renderPager(d.id)}}
  `;
}}

function renderGlossaryPage() {{
  const cards = KB.glossary.map(g => {{
    const links = g.related_ids.map(rid => {{
      const rev = reviewMap[rid];
      return rev ? `<button class="badge-link" onclick="navigate('${{rev.id}}')">${{esc(rev.symbol)}}</button>` : "";
    }}).join(" ");
    return `
      <div class="card" style="margin-bottom:0;">
        <span class="tag">${{esc(g.category)}}</span>
        <h3 style="margin:8px 0 6px;">${{esc(g.term)}}</h3>
        <p style="margin:0 0 10px; font-size:14px;">${{esc(g.plain)}}</p>
        <div class="tags">${{links}}</div>
      </div>
    `;
  }}).join("");

  return `
    <div class="card">
      <h1 class="title">💡 新手 Python &amp; KEMU 核心术语速查</h1>
      <p class="subtitle">汇总 Code Review 过程中高频出现的技术术语与设计原则，点击卡片底部按钮可直接跳转对应代码。</p>
    </div>
    <div class="glossary-grid">${{cards}}</div>
    ${{renderPager("page-glossary")}}
  `;
}}

function renderSearchResults(q) {{
  const ql = q.toLowerCase();
  const hits = [];

  for (const r of KB.code_reviews) {{
    const text = `${{r.file}} ${{r.symbol}} ${{r.summary}} ${{r.tags.join(" ")}} ` +
      r.chunks.map(c => `${{c.title}} ${{c.what_written}} ${{c.what_does}} ${{c.why_written}}`).join(" ") +
      r.code_lines.map(l => l.text).join(" ");
    if (text.toLowerCase().includes(ql)) {{
      hits.push({{ type: "代码字典", title: `${{r.file}} :: ${{r.symbol}} (L${{r.start_line}}-${{r.end_line}})`, desc: r.summary, target: r.id }});
    }}
  }}
  for (const sec of KB.example_sections) {{
    for (const f of sec.fields) {{
      const text = `${{sec.section}} ${{f.name}} ${{f.desc}} ${{f.example}}`;
      if (text.toLowerCase().includes(ql)) {{
        hits.push({{ type: "TOML 字段", title: `${{sec.section}}.${{f.name}}`, desc: f.desc, target: "page-example" }});
      }}
    }}
  }}
  for (const t of KB.test_cases) {{
    if (`${{t.suite}} ${{t.name}} ${{t.scenario}} ${{t.expected}}`.toLowerCase().includes(ql)) {{
      hits.push({{ type: "测试用例", title: `${{t.suite}} :: ${{t.name}}`, desc: t.scenario, target: "page-tests" }});
    }}
  }}
  for (const g of KB.glossary) {{
    if (`${{g.term}} ${{g.category}} ${{g.plain}}`.toLowerCase().includes(ql)) {{
      hits.push({{ type: "术语卡片", title: g.term, desc: g.plain, target: "page-glossary" }});
    }}
  }}
  for (const d of KB.docs) {{
    if (`${{d.filename}} ${{d.title}} ${{d.plain}}`.toLowerCase().includes(ql)) {{
      hits.push({{ type: "规范文档", title: `${{d.filename}} — ${{d.title}}`, desc: "文档正文中包含匹配内容，点击查看原文", target: d.id }});
    }}
  }}

  const listHtml = hits.slice(0, 60).map(h => `
    <div class="search-hit" onclick="jumpFromSearch('${{h.target}}')">
      <div style="display:flex; justify-content:space-between; gap:8px;">
        <strong>${{esc(h.title)}}</strong>
        <span class="tag">${{esc(h.type)}}</span>
      </div>
      <div class="subtitle" style="margin-top:4px;">${{esc(h.desc)}}</div>
    </div>
  `).join("");

  return `
    <div class="card">
      <h1 class="title">🔍 全文搜索结果：“${{esc(q)}}”</h1>
      <p class="subtitle">共命中 ${{hits.length}} 条结果（展示前 60 条），点击条目直达详情。</p>
    </div>
    ${{listHtml || '<div class="card">未找到匹配条目，请尝试其他关键词。</div>'}}
  `;
}}

function renderMain() {{
  const el = document.getElementById("content");
  if (searchQuery.trim()) {{
    el.innerHTML = renderSearchResults(searchQuery.trim());
    return;
  }}
  if (currentView === "page-example") {{
    el.innerHTML = renderExamplePage();
  }} else if (currentView === "page-tests") {{
    el.innerHTML = renderTestsPage();
  }} else if (currentView === "page-glossary") {{
    el.innerHTML = renderGlossaryPage();
  }} else if (reviewMap[currentView]) {{
    el.innerHTML = renderReviewPage(reviewMap[currentView]);
  }} else if (docMap[currentView]) {{
    el.innerHTML = renderDocPage(docMap[currentView]);
  }} else {{
    el.innerHTML = renderExamplePage();
  }}
  document.getElementById("main").scrollTop = 0;
}}

function navigate(viewId) {{
  currentView = viewId;
  searchQuery = "";
  document.getElementById("searchInput").value = "";
  renderSidebar();
  renderMain();
}}

function jumpFromSearch(viewId) {{
  navigate(viewId);
}}

document.getElementById("searchInput").addEventListener("input", e => {{
  searchQuery = e.target.value;
  renderSidebar();
  renderMain();
}});

document.getElementById("homeBtn").addEventListener("click", () => navigate("page-example"));

document.getElementById("themeBtn").addEventListener("click", () => {{
  const root = document.documentElement;
  root.setAttribute("data-theme", root.getAttribute("data-theme") === "dark" ? "light" : "dark");
}});

renderSidebar();
renderMain();
</script>
</body>
</html>
"""


def main() -> int:
    payload = build_dictionary_data()
    out_html = render_html(payload)
    OUTPUT_HTML_FILE.write_text(out_html, encoding="utf-8")
    print(
        f"Generated {OUTPUT_HTML_FILE} ({len(out_html)} bytes): "
        f"{len(payload['example_sections'])} example sections, "
        f"{len(payload['code_reviews'])} code review entries, "
        f"{len(payload['test_cases'])} test cases, "
        f"{len(payload['docs'])} docs, "
        f"{len(payload['glossary'])} glossary items."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
