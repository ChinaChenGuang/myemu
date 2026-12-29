#!/usr/bin/env python3
"""KEMU 离线知识与代码逐行字典构建器（仅依赖 Python 3.11+ 标准库）。

核心职责：
1. 读取 `docs/review_entries.json` 中的结构化讲解（配置段、逐行代码解析、测试清单、术语卡片）。
2. 自动校验每条代码解析的源文件路径、行号范围与函数调用链（`calls` / `called_by`），并实时截取源码行。
3. 使用 Python `ast` 解析全部 `tests/test_*.py`，强约束测试清单与实时单测代码 100% 同步。
4. 将项目核心 Markdown 规范文档（README / TOML_SPEC / TEMPLATE_SPEC / PLAN / GEMINI）转换为语义化 HTML。
5. 生成单个完全自包含、零外部 CDN 依赖的离线网页 `docs/kemu_dictionary.html`，内置：
   - 暗/亮双主题自适配的多语言语法高亮器（Python / TOML / tcsh / Tcl / Jinja2 / JSON）
   - 多级代码折叠（语法缩进/段落级折叠、整块源码收起、讲解卡片折叠、侧边栏层级分组折叠）
   - 源码行内三维详细注解（`写的什么` / `做了什么` / `为什么这么写`）与代码行双向定位高亮
"""

from __future__ import annotations

import ast
import html
import json
import re
from pathlib import Path
from typing import Any

# ============================================================================
# 1. 路径常量与规范文档清单
# ============================================================================
DOCS_DIR = Path(__file__).resolve().parent
REPO_ROOT = DOCS_DIR.parent
ENTRIES_FILE = DOCS_DIR / "review_entries.json"
EXAMPLE_TOML_FILE = REPO_ROOT / "examples" / "ixcom_database.toml"
OUTPUT_HTML_FILE = DOCS_DIR / "kemu_dictionary.html"

# 纳入离线知识字典「项目规范文档」栏目的 Markdown 文件清单：(页面 ID, 相对路径, 展示标题)
DOC_FILES: list[tuple[str, str, str]] = [
    ("doc-readme", "README.md", "快速上手与工具速查 (README)"),
    ("doc-toml-spec", "TOML_SPEC.md", "TOML 配置规范 (8-Section)"),
    ("doc-template-spec", "TEMPLATE_SPEC.md", "Jinja2 模板变量契约"),
    ("doc-plan", "PLAN.md", "开发路线图与里程碑 (M0–M7)"),
    ("doc-gemini", "GEMINI.md", "KEMU 工程守则与协作规范"),
]

# ============================================================================
# 2. GFM Markdown 解析正则与转换函数（零第三方 Markdown 依赖）
# ============================================================================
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
    """转义 HTML 特殊字符，并安全渲染行内代码、链接、粗体与斜体。

    关键防坑设计：
    先将 `` `...` `` 行内代码提取为 `\x00CODE{idx}\x00` 占位符，再对正文做 `html.escape`
    及粗体/斜体替换，最后回填已转义的 `<code>...</code>`，避免代码里的 `*` 或 `[...]` 被误解析。
    """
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
        # 本地相对文档链接在单文件离线 HTML 中渲染为带提示气泡的引用标签，避免死链
        return f'<span class="doc-ref" title="{href}">{label}</span>'

    escaped = _LINK_RE.sub(_replace_link, escaped)
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _ITALIC_RE.sub(r"<em>\1</em>", escaped)

    for idx, snippet in enumerate(code_placeholders):
        escaped = escaped.replace(f"\x00CODE{idx}\x00", snippet)
    return escaped


def _split_table_row(line: str) -> list[str]:
    """按未转义的竖线 `|` 拆分单行 GFM 表格单元格，保留单元格内 `\\|` 转义符。"""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", stripped)]


def markdown_to_html(md_text: str) -> str:
    """将标准 GFM Markdown 子集转换为干净的语义化 HTML。

    支持：围栏代码块（带语言类名，供前端高亮与折叠增强）、水平分割线、1-6 级标题、
    引用块、GFM 表格、无序/有序列表与段落；末尾段落循环含防死循环保底推进。
    """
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

        # 围栏代码块（支持 ``` 或 ````，保留语言标识供前端代码高亮与折叠器接管）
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
            out.append(
                f'<pre class="md-pre"><code{lang_cls}>{html.escape("\n".join(code_lines))}</code></pre>'
            )
            continue

        # 水平分割线（--- 或 ***）
        if _HR_RE.match(stripped):
            out.append("<hr>")
            i += 1
            continue

        # 标题（# ~ ######）
        h_match = _HEADING_RE.match(stripped)
        if h_match:
            level = len(h_match.group(1))
            out.append(f"<h{level}>{_format_inline(h_match.group(2).strip())}</h{level}>")
            i += 1
            continue

        # 引用块（> ...）
        if stripped.startswith(">"):
            bq_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                bq_lines.append(lines[i].strip()[1:].lstrip())
                i += 1
            inner_html = "<br>".join(_format_inline(x) for x in bq_lines if x)
            out.append(f"<blockquote>{inner_html}</blockquote>")
            continue

        # GFM 表格（当前行含 | 且下一行匹配表头分隔线）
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
            out.append(
                f'<div class="table-wrap"><table><thead><tr>{th_html}</tr></thead>'
                f'<tbody>{"".join(tr_html)}</tbody></table></div>'
            )
            continue

        # 无序列表（- 或 *）
        if _UNORDERED_RE.match(stripped):
            items: list[str] = []
            while i < n and _UNORDERED_RE.match(lines[i].strip()):
                m = _UNORDERED_RE.match(lines[i].strip())
                assert m is not None
                items.append(f"<li>{_format_inline(m.group(1))}</li>")
                i += 1
            out.append(f"<ul>{''.join(items)}</ul>")
            continue

        # 有序列表（1. 2. ...）
        if _ORDERED_RE.match(stripped):
            items = []
            while i < n and _ORDERED_RE.match(lines[i].strip()):
                m = _ORDERED_RE.match(lines[i].strip())
                assert m is not None
                items.append(f"<li>{_format_inline(m.group(1))}</li>")
                i += 1
            out.append(f"<ol>{''.join(items)}</ol>")
            continue

        # 普通段落：一直吞并直到遇到空行或下一个块级语法起始行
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
            # 防御性兜底：即使遇到如 `#hashtag` / `---foo` 等边界文本也保证至少推进一行，绝不死循环
            para_lines.append(stripped)
            i += 1
        out.append(f"<p>{_format_inline(' '.join(para_lines))}</p>")

    return "\n".join(out)


# ============================================================================
# 3. 知识库校验、源码实时切片与调用链反向索引构建
# ============================================================================
def _load_and_validate_reviews(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """校验所有代码逐行讲解条目、实时截取源码切片并反向推导 `called_by` 上游调用链。

    校验项：
    - `id` 唯一性、`stage` 非空、`depth` 为非负整数、`calls` 为字符串列表；
    - 源文件存在且 `1 <= start_line <= end_line <= total_lines`；
    - 所有 `calls` 引用的下游 ID 均真实存在（杜绝悬空链接）。
    """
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

    # 基于正向 `calls` 邻接表自动计算反向 `called_by`，保证上下游双向导航永不失同步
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
    """通过 Python AST 解析全部 `tests/test_*.py`，返回 `{(测试文件, 用例名): '起始行-结束行'}`。"""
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
    """校验 `review_entries.json` 中的测试清单与实时 AST 1:1 对齐，并注入精确行号。"""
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
    """装配完整离线知识库 JSON 负载（示例配置、代码详解、测试清单、术语卡片与规范文档）。"""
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


# ============================================================================
# 4. 自包含离线单页 HTML 模板（采用原生 raw 字符串避免正则反斜杠转义冲突）
# ============================================================================
# 设计说明：
# - 占位符 `__KB_JSON_PAYLOAD__` 在 `render_html()` 中通过 `str.replace(..., 1)` 注入，
#   不使用 f-string，避免 CSS/JS 大括号翻倍和正则 `\b`/`\s` 触发 Python 转义警告。
# - 所有样式与脚本均内联在单 HTML 文件内，无任何外网请求，适配离线 Rocky 8 与本地浏览器。
_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>KEMU 知识与代码逐行字典</title>
<style>
  /* ================= 1. 亮/暗双主题语义色彩变量（含代码高亮 Token 调色板） ================= */
  :root {
    --bg: #f6f8fa;
    --surface: #ffffff;
    --surface-2: #f1f5f9;
    --border: #e2e8f0;
    --text: #0f172a;
    --muted: #475569;
    --accent: #2563eb;
    --accent-soft: #dbeafe;
    /* 亮色主题代码块：高对比度浅底 + GitHub Light 风格语法配色 */
    --code-bg: #f8fafc;
    --code-fg: #0f172a;
    --code-ln: #94a3b8;
    --code-hover: rgba(37, 99, 235, 0.06);
    --code-toolbar-bg: #f1f5f9;
    --code-border: #cbd5e1;
    --tok-kw: #cf222e;
    --tok-fn: #8250df;
    --tok-str: #0a3069;
    --tok-doc: #116329;
    --tok-cmt: #6e7781;
    --tok-num: #0550ae;
    --tok-dec: #953800;
    --tok-builtin: #0550ae;
    --tok-sec: #8250df;
    --tok-key: #0550ae;
    --tok-var: #953800;
    --tok-flag: #116329;
    /* 行内注解与三维讲解卡片配色 */
    --annot-bg: #f0f7ff;
    --annot-bd: #93c5fd;
    --annot-hdr-bg: #e0effe;
    --hl-pulse-bg: rgba(250, 204, 21, 0.28);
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
  }
  html[data-theme="dark"] {
    --bg: #0b1120;
    --surface: #111827;
    --surface-2: #1e293b;
    --border: #273244;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #60a5fa;
    --accent-soft: #1e3a8a;
    /* 暗色主题代码块：深海蓝底 + GitHub Dark 风格语法配色 */
    --code-bg: #0b1120;
    --code-fg: #e2e8f0;
    --code-ln: #64748b;
    --code-hover: rgba(148, 163, 184, 0.1);
    --code-toolbar-bg: #162032;
    --code-border: #2c3a50;
    --tok-kw: #ff7b72;
    --tok-fn: #d2a8ff;
    --tok-str: #a5d6ff;
    --tok-doc: #7ee787;
    --tok-cmt: #8b949e;
    --tok-num: #79c0ff;
    --tok-dec: #ffa657;
    --tok-builtin: #79c0ff;
    --tok-sec: #d2a8ff;
    --tok-key: #79c0ff;
    --tok-var: #ffa657;
    --tok-flag: #7ee787;
    --annot-bg: rgba(30, 58, 138, 0.24);
    --annot-bd: #3b82f6;
    --annot-hdr-bg: rgba(37, 99, 235, 0.22);
    --hl-pulse-bg: rgba(250, 204, 21, 0.2);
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
  }

  /* ================= 2. 全局基础布局与导航样式 ================= */
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.65;
  }
  .app { display: flex; flex-direction: column; height: 100vh; }
  .topbar {
    display: flex; align-items: center; gap: 14px;
    padding: 10px 18px; background: var(--surface);
    border-bottom: 1px solid var(--border); box-shadow: var(--shadow);
    z-index: 10;
  }
  .brand { font-weight: 700; font-size: 16px; white-space: nowrap; }
  .brand span { color: var(--accent); }
  .search-wrap { flex: 1; max-width: 560px; position: relative; }
  .search-input {
    width: 100%; padding: 8px 12px; border-radius: 8px;
    border: 1px solid var(--border); background: var(--surface-2);
    color: var(--text); font-size: 14px; outline: none;
  }
  .search-input:focus { border-color: var(--accent); }
  .btn {
    border: 1px solid var(--border); background: var(--surface-2);
    color: var(--text); padding: 6px 12px; border-radius: 7px;
    cursor: pointer; font-size: 13px; white-space: nowrap;
  }
  .btn:hover { border-color: var(--accent); color: var(--accent); }
  .btn-primary { background: var(--accent); color: #fff; border-color: var(--accent); }
  .btn-primary:hover { opacity: 0.92; color: #fff; }
  .btn-xs { padding: 3px 8px; font-size: 12px; border-radius: 6px; }
  .workspace { display: flex; flex: 1; min-height: 0; }
  .sidebar {
    width: 340px; min-width: 280px; background: var(--surface);
    border-right: 1px solid var(--border); overflow-y: auto; padding: 12px 10px;
  }
  .nav-tree-prefix { color: var(--muted); font-family: ui-monospace, monospace; font-size: 11px; margin-right: 4px; }
  .nav-label-wrap { display: flex; align-items: center; min-width: 0; overflow: hidden; }
  .nav-symbol { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .call-panel {
    margin-top: 12px; padding: 10px 12px; border-radius: 8px;
    background: var(--surface-2); border: 1px solid var(--border);
    display: flex; flex-direction: column; gap: 8px;
  }
  .call-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
  .call-label { font-size: 12px; font-weight: 700; color: var(--muted); min-width: 145px; }
  .pipeline-flow { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 10px; }
  .pipeline-arrow { color: var(--muted); font-weight: 700; }
  .nav-group { margin-bottom: 10px; }
  .nav-group-hdr {
    display: flex; align-items: center; justify-content: space-between;
    padding: 6px 8px; font-size: 13px; font-weight: 700; color: var(--muted);
    cursor: pointer; border-radius: 6px; user-select: none;
  }
  .nav-group-hdr:hover { background: var(--surface-2); }
  .nav-subgroup-hdr {
    display: flex; align-items: center; justify-content: space-between; gap: 6px;
    font-size: 11px; font-weight: 700; color: var(--muted);
    padding: 6px 8px 4px; margin-top: 4px; cursor: pointer; border-radius: 5px;
    user-select: none; letter-spacing: 0.02em;
  }
  .nav-subgroup-hdr:hover { background: var(--surface-2); color: var(--text); }
  .nav-item {
    display: flex; align-items: center; justify-content: space-between; gap: 6px;
    padding: 6px 10px; margin: 2px 0; border-radius: 6px;
    font-size: 13px; cursor: pointer; color: var(--text);
  }
  .nav-item:hover { background: var(--surface-2); }
  .nav-item.active { background: var(--accent-soft); color: var(--accent); font-weight: 600; }
  .nav-lines { font-size: 11px; color: var(--muted); font-family: ui-monospace, monospace; }
  .main { flex: 1; overflow-y: auto; padding: 24px 32px; }
  .container { max-width: 1080px; margin: 0 auto; }
  .card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 10px; padding: 18px 20px; margin-bottom: 18px;
    box-shadow: var(--shadow);
  }
  .header-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
  .title { margin: 0 0 6px; font-size: 22px; }
  .subtitle { color: var(--muted); margin: 0; font-size: 14px; }
  .tags { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
  .tag {
    font-size: 12px; padding: 2px 9px; border-radius: 999px;
    background: var(--surface-2); border: 1px solid var(--border); color: var(--muted);
  }
  .badge-link {
    font-size: 12px; padding: 3px 10px; border-radius: 999px;
    background: var(--accent-soft); color: var(--accent);
    border: 1px solid transparent; cursor: pointer; font-weight: 600;
  }
  .badge-link:hover { border-color: var(--accent); }
  .badge-req { background: var(--badge-req); color: var(--badge-req-fg); padding: 2px 7px; border-radius: 5px; font-size: 12px; font-weight: 600; white-space: nowrap; }
  .badge-opt { background: var(--badge-opt); color: var(--badge-opt-fg); padding: 2px 7px; border-radius: 5px; font-size: 12px; white-space: nowrap; }

  /* ================= 3. 代码高亮容器、工具栏、折叠槽与行内注解样式 ================= */
  .code-wrap {
    border: 1px solid var(--code-border);
    border-radius: 9px;
    overflow: hidden;
    margin: 14px 0;
    background: var(--code-bg);
  }
  .code-toolbar {
    display: flex; align-items: center; justify-content: space-between;
    flex-wrap: wrap; gap: 8px;
    padding: 7px 12px;
    background: var(--code-toolbar-bg);
    border-bottom: 1px solid var(--code-border);
    font-size: 12px;
  }
  .code-toolbar-left, .code-toolbar-right {
    display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  }
  .code-lang-badge {
    font-family: ui-monospace, Consolas, monospace;
    font-weight: 700; font-size: 11px; letter-spacing: 0.04em;
    padding: 2px 7px; border-radius: 5px;
    background: var(--accent-soft); color: var(--accent);
    text-transform: uppercase;
  }
  .code-meta { color: var(--muted); font-family: ui-monospace, Consolas, monospace; font-size: 11px; }
  .code-tool-btn {
    border: 1px solid var(--border); background: var(--surface);
    color: var(--text); padding: 3px 9px; border-radius: 6px;
    cursor: pointer; font-size: 12px; white-space: nowrap;
  }
  .code-tool-btn:hover { border-color: var(--accent); color: var(--accent); }
  .code-tool-btn.active { background: var(--accent-soft); color: var(--accent); border-color: var(--accent); font-weight: 600; }
  .code-box {
    background: var(--code-bg); color: var(--code-fg);
    overflow-x: auto; padding: 10px 0;
    font-family: ui-monospace, "SFMono-Regular", Consolas, monospace;
    font-size: 13px; line-height: 1.55; margin: 0;
  }
  .code-box.box-collapsed { display: none; }
  .code-collapsed-banner {
    display: none; padding: 10px 14px; font-size: 13px; color: var(--muted);
    background: var(--code-bg); cursor: pointer; text-align: center;
  }
  .code-collapsed-banner.show { display: block; }
  .code-line { display: flex; align-items: baseline; padding: 0 14px 0 8px; transition: background 0.25s; }
  .code-line:hover { background: var(--code-hover); }
  .code-line.folded-hidden { display: none; }
  .code-line.hl-pulse { background: var(--hl-pulse-bg); }
  .fold-gutter {
    width: 18px; min-width: 18px; display: inline-flex; justify-content: center;
    user-select: none; margin-right: 4px;
  }
  .fold-btn {
    border: none; background: transparent; color: var(--muted);
    cursor: pointer; font-size: 11px; padding: 0; line-height: 1;
    width: 16px; height: 16px; border-radius: 3px;
  }
  .fold-btn:hover { background: var(--accent-soft); color: var(--accent); }
  .ln { min-width: 40px; user-select: none; color: var(--code-ln); text-align: right; padding-right: 12px; font-size: 12px; }
  .lc { white-space: pre; flex: 1; }
  .fold-placeholder {
    display: none; margin-left: 10px; padding: 0 7px; border-radius: 4px;
    font-size: 11px; background: var(--accent-soft); color: var(--accent);
    cursor: pointer; user-select: none; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif;
  }
  .fold-placeholder.show { display: inline-block; }

  /* 语法高亮 Token 样式类 */
  .tok-kw { color: var(--tok-kw); font-weight: 600; }
  .tok-fn { color: var(--tok-fn); font-weight: 600; }
  .tok-str { color: var(--tok-str); }
  .tok-doc { color: var(--tok-doc); font-style: italic; }
  .tok-cmt { color: var(--tok-cmt); font-style: italic; }
  .tok-num { color: var(--tok-num); }
  .tok-dec { color: var(--tok-dec); font-weight: 600; }
  .tok-builtin { color: var(--tok-builtin); }
  .tok-sec { color: var(--tok-sec); font-weight: 700; }
  .tok-key { color: var(--tok-key); font-weight: 600; }
  .tok-var { color: var(--tok-var); font-weight: 600; }
  .tok-flag { color: var(--tok-flag); }

  /* 源码框内嵌入式详细注解横幅 */
  .inline-annot {
    margin: 6px 14px 4px 12px;
    border: 1px solid var(--annot-bd);
    border-left: 4px solid var(--accent);
    border-radius: 7px;
    background: var(--annot-bg);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    font-size: 13px;
    line-height: 1.55;
    color: var(--text);
    overflow: hidden;
  }
  .inline-annot.folded-hidden, .inline-annot.annot-off { display: none; }
  .inline-annot-hdr {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 5px 10px; background: var(--annot-hdr-bg);
    cursor: pointer; user-select: none; font-weight: 600; font-size: 12.5px;
  }
  .inline-annot-hdr:hover { opacity: 0.92; }
  .inline-annot-body { padding: 7px 11px; display: flex; flex-direction: column; gap: 4px; }
  .inline-annot.annot-compact .inline-annot-body { display: none; }
  .inline-dim-line { font-size: 12.5px; }
  .inline-dim-tag { font-weight: 700; margin-right: 4px; }
  .inline-dim-tag.what { color: var(--what-bd); }
  .inline-dim-tag.does { color: var(--does-bd); }
  .inline-dim-tag.why { color: var(--why-bd); }

  /* 下方三维详解卡片（支持单卡折叠与全局一键折展） */
  .chunks-bar {
    display: flex; align-items: center; justify-content: space-between;
    margin: 6px 0 12px; flex-wrap: wrap; gap: 8px;
  }
  .chunk-card { border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; margin-bottom: 14px; background: var(--surface); }
  .chunk-hdr {
    font-weight: 700; font-size: 15px; display: flex; align-items: center;
    justify-content: space-between; gap: 8px; cursor: pointer; user-select: none;
  }
  .chunk-hdr-left { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .chunk-hdr-right { display: flex; align-items: center; gap: 6px; }
  .chunk-body { margin-top: 10px; }
  .chunk-card.collapsed .chunk-body { display: none; }
  .dim { border-left: 4px solid; padding: 9px 12px; border-radius: 6px; margin-top: 8px; font-size: 14px; }
  .dim-label { font-weight: 700; font-size: 13px; display: block; margin-bottom: 3px; }
  .dim-what { background: var(--what-bg); border-color: var(--what-bd); }
  .dim-does { background: var(--does-bg); border-color: var(--does-bd); }
  .dim-why { background: var(--why-bg); border-color: var(--why-bd); }

  /* 表格、文档与术语卡片样式 */
  .table-wrap { overflow-x: auto; margin: 10px 0; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { border: 1px solid var(--border); padding: 8px 10px; text-align: left; vertical-align: top; }
  th { background: var(--surface-2); font-weight: 700; }
  code { font-family: ui-monospace, Consolas, monospace; background: var(--surface-2); padding: 1px 5px; border-radius: 4px; font-size: 0.9em; }
  .md-pre { background: var(--code-bg); color: var(--code-fg); padding: 14px; border-radius: 8px; overflow-x: auto; border: 1px solid var(--code-border); }
  .md-pre code { background: transparent; padding: 0; color: inherit; }
  blockquote { margin: 10px 0; padding: 8px 14px; border-left: 4px solid var(--accent); background: var(--surface-2); border-radius: 6px; }
  .doc-ref { color: var(--accent); border-bottom: 1px dashed var(--accent); }
  .pager { display: flex; justify-content: space-between; margin-top: 22px; padding-top: 14px; border-top: 1px solid var(--border); gap: 10px; flex-wrap: wrap; }
  .search-hit { border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px; margin-bottom: 10px; cursor: pointer; background: var(--surface); }
  .search-hit:hover { border-color: var(--accent); }
  .glossary-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 14px; }
  @media (max-width: 860px) {
    .sidebar { width: 230px; min-width: 200px; }
    .main { padding: 16px; }
  }
</style>
</head>
<body>
<div class="app">
  <header class="topbar">
    <div class="brand">KEMU <span>知识字典</span></div>
    <div class="search-wrap">
      <input id="searchInput" class="search-input" type="search" placeholder="实时搜索函数名、模板名、TOML 字段、测试场景、术语或文档...">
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
/* ============================================================================
 * 1. 内嵌知识库数据与索引构建
 * ========================================================================== */
const KB = __KB_JSON_PAYLOAD__;

const reviewMap = Object.fromEntries(KB.code_reviews.map(r => [r.id, r]));
const docMap = Object.fromEntries(KB.docs.map(d => [d.id, d]));

/**
 * 按层级前缀（L0 -> L1 -> L2 -> L3 -> L3.5 -> L4 -> L4.5 -> L4.6 -> L4.7 -> L5 -> L5.5 -> L6）
 * 对侧边栏阶段进行自然排序，确保新增工具或模板始终严格按调用层级排布。
 */
function parseStageRank(stageName) {
  const m = /^L(\d+(?:\.\d+)?)/.exec(stageName || "");
  return m ? parseFloat(m[1]) : 999;
}

const byStage = {};
const stageOrderRaw = [];
for (const r of KB.code_reviews) {
  const stageName = r.stage || r.file;
  if (!byStage[stageName]) {
    byStage[stageName] = [];
    stageOrderRaw.push(stageName);
  }
  byStage[stageName].push(r);
}
const stageOrder = stageOrderRaw
  .map((name, idx) => ({ name, idx, rank: parseStageRank(name) }))
  .sort((a, b) => (a.rank !== b.rank ? a.rank - b.rank : a.idx - b.idx))
  .map(item => item.name);

const orderedReviews = stageOrder.flatMap(st => byStage[st]);

const navPages = [
  { id: "page-example", label: "配置示例总览 (8-Section)" },
  ...orderedReviews.map(r => ({ id: r.id, label: `${r.file} :: ${r.symbol}` })),
  { id: "page-tests", label: `测试场景清单 (${KB.test_cases.length} 项)` },
  ...KB.docs.map(d => ({ id: d.id, label: d.filename })),
  { id: "page-glossary", label: `新手术语速查 (${KB.glossary.length} 条)` },
];

let currentView = "page-example";
let searchQuery = "";
let globalAnnotMode = "full"; // "full" | "compact" | "off"
const collapsedStages = new Set();
let boxCounter = 0;
const boxRegistry = {};

/** HTML 实体转义：所有原文文本均经过此函数，杜绝 XSS 注入与尖括号破坏 DOM。 */
function esc(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/* ============================================================================
 * 2. 离线零依赖语法高亮引擎（单遍词法扫描，支持 Python/TOML/tcsh/Tcl/Jinja2/JSON）
 * ========================================================================== */

/** 根据文件路径或 Markdown 围栏语言标签推导标准语法高亮语言标识。 */
function detectLang(fileOrHint) {
  const s = String(fileOrHint || "").trim().toLowerCase();
  if (!s) return "text";
  if (s === "python" || s === "py" || s.endsWith(".py") || s === "kemu" || s.startsWith("tools/emu_")) {
    return "python";
  }
  if (s === "toml" || s.endsWith(".toml")) return "toml";
  if (s === "json" || s.endsWith(".json")) return "json";
  if (s.endsWith(".csh.j2")) return "jinja-tcsh";
  if (s.endsWith(".tcl.j2") || s.endsWith(".qel.j2")) return "jinja-tcl";
  if (s === "jinja" || s === "jinja2" || s === "j2" || s.endsWith(".j2")) return "jinja";
  if (s === "tcsh" || s === "csh" || s === "bash" || s === "sh" || s === "shell" || s.endsWith(".csh") || s.endsWith(".sh")) {
    return "tcsh";
  }
  if (s === "tcl" || s === "qel" || s.endsWith(".tcl") || s.endsWith(".qel") || s.endsWith(".modulefile")) return "tcl";
  return "text";
}

/** 高亮字符串内部的 `${VAR}`（或可选 `$var`）变量引用，用于 TOML 与双引号 shell 字符串。 */
function highlightStringWithVars(rawStr, allowBareVar) {
  const re = allowBareVar
    ? /\$\{[A-Za-z0-9_?#*]+(?::[A-Za-z]+)?\}|\$[A-Za-z_][A-Za-z0-9_?]*/g
    : /\$\{[A-Za-z_][A-Za-z0-9_]*\}/g;
  let out = "";
  let pos = 0;
  let m;
  while ((m = re.exec(rawStr)) !== null) {
    if (m.index > pos) out += `<span class="tok-str">${esc(rawStr.slice(pos, m.index))}</span>`;
    out += `<span class="tok-var">${esc(m[0])}</span>`;
    pos = m.index + m[0].length;
  }
  if (pos < rawStr.length) out += `<span class="tok-str">${esc(rawStr.slice(pos))}</span>`;
  return out || `<span class="tok-str">${esc(rawStr)}</span>`;
}

// Python 单遍词法规则：注释 > 三引号 > 普通字符串 > 装饰器 > def/class 定义 > 关键字 > 内置类型 > 数字
const PY_LINE_RE = /(#.*$)|([rRfFbBuU]{0,2}(?:"{3}|'{3})[\s\S]*?(?:"{3}|'{3}))|([rRfFbBuU]{0,2}"(?:\\.|[^"\\])*"|[rRfFbBuU]{0,2}'(?:\\.|[^'\\])*')|(@[A-Za-z_][A-Za-z0-9_.]*)|(\b(?:def|class)\b)(\s+)([A-Za-z_][A-Za-z0-9_]*)|\b(def|class|return|raise|from|import|as|if|elif|else|for|while|in|not|and|or|is|try|except|finally|with|lambda|yield|pass|break|continue|assert|True|False|None|match|case|del|global|nonlocal)\b|\b(self|cls|Path|dict|list|tuple|set|frozenset|str|int|bool|float|Any|Callable|Sequence|Iterable|len|sorted|enumerate|zip|range|isinstance|issubclass|getattr|setattr|open|print|super|property|staticmethod|classmethod|dataclass|field|ValueError|RuntimeError|OSError|FileNotFoundError|PermissionError|TypeError|KeyError|Exception|SystemExit)\b|\b(0[oOxXbB][0-9a-fA-F_]+|\d+(?:\.\d+)?)\b/g;

// TOML 单遍词法规则：注释 > 段落头 [sec]/[[sec]] > 字符串 > 键名 > 布尔 > 数字
const TOML_LINE_RE = /(#.*$)|(^\s*\[\[?[^\]\n]+\]\]?)|("(?:\\.|[^"\\])*"|'[^']*')|(^\s*[A-Za-z0-9_.-]+)(?=\s*=)|\b(true|false)\b|\b(\d+(?:\.\d+)?)\b/g;

// tcsh / shell / Tcl / Jinja2 单遍词法规则
const SHELL_JINJA_RE = /(\{#[\s\S]*?#\})|(\{%[\s\S]*?%\}|\{\{[\s\S]*?\}\})|((?:^|\s)#.*$)|("(?:\\.|[^"\\])*"|'[^']*')|(\$\{?[A-Za-z0-9_?#*]+(?::[A-Za-z]+)?\}?)|\b(if|then|else|endif|foreach|end|while|switch|case|default|breaksw|endsw|set|setenv|unsetenv|source|shift|exit|exec|cd|mkdir|rm|cp|chmod|ln|cat|which|rehash|echo|kemu|vlan|vhan|ixcom|ixclkgen|xrun|xeDebug|xeCompile|bsub|vericom|vhdlcom|debug|host|xeset|sdl|tieNet|keepNet|include|xc|run)\b|((?:^|\s)(?:--?[A-Za-z0-9_.-]+|\+[A-Za-z0-9_+.-]+))|\b(\d+(?:\.\d+)?)\b/g;

// JSON 单遍词法规则
const JSON_LINE_RE = /("(?:\\.|[^"\\])*")(\s*:)|("(?:\\.|[^"\\])*")|\b(true|false|null)\b|\b(-?\d+(?:\.\d+)?)\b/g;

/** 单行 Python 词法着色（不含跨行三引号起始状态）。 */
function highlightPythonSegment(text) {
  PY_LINE_RE.lastIndex = 0;
  let out = "";
  let pos = 0;
  let m;
  while ((m = PY_LINE_RE.exec(text)) !== null) {
    if (m.index > pos) out += esc(text.slice(pos, m.index));
    if (m[1]) out += `<span class="tok-cmt">${esc(m[1])}</span>`;
    else if (m[2]) out += `<span class="tok-doc">${esc(m[2])}</span>`;
    else if (m[3]) out += `<span class="tok-str">${esc(m[3])}</span>`;
    else if (m[4]) out += `<span class="tok-dec">${esc(m[4])}</span>`;
    else if (m[5]) out += `<span class="tok-kw">${esc(m[5])}</span>${esc(m[6])}<span class="tok-fn">${esc(m[7])}</span>`;
    else if (m[8]) out += `<span class="tok-kw">${esc(m[8])}</span>`;
    else if (m[9]) out += `<span class="tok-builtin">${esc(m[9])}</span>`;
    else if (m[10]) out += `<span class="tok-num">${esc(m[10])}</span>`;
    pos = m.index + m[0].length;
  }
  if (pos < text.length) out += esc(text.slice(pos));
  return out;
}

/** 单行 TOML 词法着色（对字符串内的 `${VAR}` 自动二次高亮为变量色）。 */
function highlightTomlLine(text) {
  TOML_LINE_RE.lastIndex = 0;
  let out = "";
  let pos = 0;
  let m;
  while ((m = TOML_LINE_RE.exec(text)) !== null) {
    if (m.index > pos) out += esc(text.slice(pos, m.index));
    if (m[1]) out += `<span class="tok-cmt">${esc(m[1])}</span>`;
    else if (m[2]) out += `<span class="tok-sec">${esc(m[2])}</span>`;
    else if (m[3]) out += highlightStringWithVars(m[3], false);
    else if (m[4]) out += `<span class="tok-key">${esc(m[4])}</span>`;
    else if (m[5]) out += `<span class="tok-kw">${esc(m[5])}</span>`;
    else if (m[6]) out += `<span class="tok-num">${esc(m[6])}</span>`;
    pos = m.index + m[0].length;
  }
  if (pos < text.length) out += esc(text.slice(pos));
  return out;
}

/** 单行 tcsh / Tcl / Jinja2 词法着色。 */
function highlightShellJinjaLine(text) {
  SHELL_JINJA_RE.lastIndex = 0;
  let out = "";
  let pos = 0;
  let m;
  while ((m = SHELL_JINJA_RE.exec(text)) !== null) {
    if (m.index > pos) out += esc(text.slice(pos, m.index));
    if (m[1]) out += `<span class="tok-cmt">${esc(m[1])}</span>`;
    else if (m[2]) out += `<span class="tok-dec">${esc(m[2])}</span>`;
    else if (m[3]) {
      const lead = /^\s+/.exec(m[3])?.[0] || "";
      out += esc(lead) + `<span class="tok-cmt">${esc(m[3].slice(lead.length))}</span>`;
    } else if (m[4]) {
      out += m[4].startsWith('"') ? highlightStringWithVars(m[4], true) : `<span class="tok-str">${esc(m[4])}</span>`;
    } else if (m[5]) out += `<span class="tok-var">${esc(m[5])}</span>`;
    else if (m[6]) out += `<span class="tok-kw">${esc(m[6])}</span>`;
    else if (m[7]) {
      const lead = /^\s+/.exec(m[7])?.[0] || "";
      out += esc(lead) + `<span class="tok-flag">${esc(m[7].slice(lead.length))}</span>`;
    } else if (m[8]) out += `<span class="tok-num">${esc(m[8])}</span>`;
    pos = m.index + m[0].length;
  }
  if (pos < text.length) out += esc(text.slice(pos));
  return out;
}

/** 单行 JSON 词法着色。 */
function highlightJsonLine(text) {
  JSON_LINE_RE.lastIndex = 0;
  let out = "";
  let pos = 0;
  let m;
  while ((m = JSON_LINE_RE.exec(text)) !== null) {
    if (m.index > pos) out += esc(text.slice(pos, m.index));
    if (m[1]) out += `<span class="tok-key">${esc(m[1])}</span>${esc(m[2])}`;
    else if (m[3]) out += `<span class="tok-str">${esc(m[3])}</span>`;
    else if (m[4]) out += `<span class="tok-kw">${esc(m[4])}</span>`;
    else if (m[5]) out += `<span class="tok-num">${esc(m[5])}</span>`;
    pos = m.index + m[0].length;
  }
  if (pos < text.length) out += esc(text.slice(pos));
  return out;
}

/**
 * 扫描一行文本中是否开启了未闭合的 Python/TOML 三引号字符串（忽略注释后的引号）。
 * 返回 `{ prefixHtml, openDelim, rest }` 供跨行状态机持续着色。
 */
const TRIPLE_DOUBLE = '"'.repeat(3);
const TRIPLE_SINGLE = "'".repeat(3);

function findUnclosedTripleQuote(text) {
  let i = 0;
  let quote = null;
  while (i < text.length) {
    const ch = text[i];
    if (!quote) {
      if (ch === "#") return null;
      const tri = text.slice(i, i + 3);
      if (tri === TRIPLE_DOUBLE || tri === TRIPLE_SINGLE) {
        const closeIdx = text.indexOf(tri, i + 3);
        if (closeIdx === -1) {
          return { idx: i, delim: tri };
        }
        i = closeIdx + 3;
        continue;
      }
      if (ch === '"' || ch === "'") {
        quote = ch;
        i += 1;
        continue;
      }
    } else {
      if (ch === "\\") { i += 2; continue; }
      if (ch === quote) quote = null;
    }
    i += 1;
  }
  return null;
}

/**
 * 批量对代码行数组做语法高亮，返回与输入等长的 HTML 字符串数组。
 * 对 Python / TOML 维护跨行三引号状态（如多行 docstring），确保每行均正确着色且无 HTML 损坏。
 */
function highlightLines(lines, lang) {
  const normLang = detectLang(lang);
  if (normLang === "python" || normLang === "toml") {
    const isPy = normLang === "python";
    const segFn = isPy ? highlightPythonSegment : highlightTomlLine;
    const docCls = isPy ? "tok-doc" : "tok-str";
    let inTriple = null;
    return lines.map(item => {
      const text = item.text;
      if (inTriple) {
        const closeIdx = text.indexOf(inTriple);
        if (closeIdx === -1) {
          return `<span class="${docCls}">${esc(text)}</span>`;
        }
        const before = text.slice(0, closeIdx + 3);
        const after = text.slice(closeIdx + 3);
        inTriple = null;
        return `<span class="${docCls}">${esc(before)}</span>` + segFn(after);
      }
      const unclosed = findUnclosedTripleQuote(text);
      if (unclosed) {
        inTriple = unclosed.delim;
        // 若三引号前紧跟 r/f/b/u 前缀则一并归入 docstring/string 高亮
        let startIdx = unclosed.idx;
        while (startIdx > 0 && /[rRfFbBuU]/.test(text[startIdx - 1])) startIdx -= 1;
        return segFn(text.slice(0, startIdx)) + `<span class="${docCls}">${esc(text.slice(startIdx))}</span>`;
      }
      return segFn(text);
    });
  }
  if (normLang === "tcsh" || normLang === "tcl" || normLang.startsWith("jinja")) {
    return lines.map(item => highlightShellJinjaLine(item.text));
  }
  if (normLang === "json") {
    return lines.map(item => highlightJsonLine(item.text));
  }
  return lines.map(item => esc(item.text));
}

/* ============================================================================
 * 3. 多级代码折叠范围计算引擎（Python 缩进块 / TOML Section / tcsh-Jinja 块）
 * ========================================================================== */

/** 计算行首前导空格数（Tab 折算 4 空格）。 */
function leadingIndent(text) {
  let n = 0;
  for (const ch of text) {
    if (ch === " ") n += 1;
    else if (ch === "\t") n += 4;
    else break;
  }
  return n;
}

/**
 * 扫描代码行数组，返回可折叠代码块映射 `{ 起始行号: 结束行号 }`（仅保留跨度 >= 3 行的有效块）。
 */
function computeFoldRanges(lines, lang) {
  const normLang = detectLang(lang);
  const foldMap = {};
  const n = lines.length;
  if (n < 3) return foldMap;

  if (normLang === "toml") {
    // 按 [section] 或 [[section]] 划定折叠段
    for (let i = 0; i < n; i++) {
      if (/^\s*\[\[?[^\]\n]+\]\]?/.test(lines[i].text)) {
        let endIdx = n - 1;
        for (let j = i + 1; j < n; j++) {
          if (/^\s*\[\[?[^\]\n]+\]\]?/.test(lines[j].text) || /^\s*#\s*={4,}/.test(lines[j].text)) {
            endIdx = j - 1;
            break;
          }
        }
        while (endIdx > i && !lines[endIdx].text.trim()) endIdx -= 1;
        if (endIdx - i >= 2) foldMap[lines[i].line] = lines[endIdx].line;
      }
    }
    return foldMap;
  }

  if (normLang === "tcsh" || normLang === "tcl" || normLang.startsWith("jinja")) {
    // 栈式匹配 tcsh 控制块（if..then/endif, foreach/end, while/end, switch/endsw）与 Jinja {% if/for %}
    const stack = [];
    for (let i = 0; i < n; i++) {
      const t = lines[i].text.trim();
      if (/^if\s*\(.*\)\s*then\b/.test(t)) stack.push({ kind: "if", idx: i });
      else if (/^endif\b/.test(t)) {
        for (let s = stack.length - 1; s >= 0; s--) {
          if (stack[s].kind === "if") {
            const top = stack.splice(s, 1)[0];
            if (i - top.idx >= 2) foldMap[lines[top.idx].line] = lines[i].line;
            break;
          }
        }
      } else if (/^(?:foreach|while)\b/.test(t)) stack.push({ kind: "loop", idx: i });
      else if (/^end\b/.test(t)) {
        for (let s = stack.length - 1; s >= 0; s--) {
          if (stack[s].kind === "loop") {
            const top = stack.splice(s, 1)[0];
            if (i - top.idx >= 2) foldMap[lines[top.idx].line] = lines[i].line;
            break;
          }
        }
      } else if (/^switch\s*\(/.test(t)) stack.push({ kind: "switch", idx: i });
      else if (/^endsw\b/.test(t)) {
        for (let s = stack.length - 1; s >= 0; s--) {
          if (stack[s].kind === "switch") {
            const top = stack.splice(s, 1)[0];
            if (i - top.idx >= 2) foldMap[lines[top.idx].line] = lines[i].line;
            break;
          }
        }
      } else if (/^\{%-?\s*if\b/.test(t)) stack.push({ kind: "j_if", idx: i });
      else if (/^\{%-?\s*endif\b/.test(t)) {
        for (let s = stack.length - 1; s >= 0; s--) {
          if (stack[s].kind === "j_if") {
            const top = stack.splice(s, 1)[0];
            if (i - top.idx >= 2) foldMap[lines[top.idx].line] = lines[i].line;
            break;
          }
        }
      } else if (/^\{%-?\s*for\b/.test(t)) stack.push({ kind: "j_for", idx: i });
      else if (/^\{%-?\s*endfor\b/.test(t)) {
        for (let s = stack.length - 1; s >= 0; s--) {
          if (stack[s].kind === "j_for") {
            const top = stack.splice(s, 1)[0];
            if (i - top.idx >= 2) foldMap[lines[top.idx].line] = lines[i].line;
            break;
          }
        }
      }
    }
    return foldMap;
  }

  if (normLang === "python") {
    // 1) 连续顶层 import / from 区块（>= 4 行）
    let impStart = -1;
    let impEnd = -1;
    for (let i = 0; i < n; i++) {
      const t = lines[i].text.trim();
      if (/^(?:import|from)\s+/.test(t) && leadingIndent(lines[i].text) === 0) {
        if (impStart === -1) impStart = i;
        impEnd = i;
      } else if (impStart !== -1 && t !== "" && !t.startsWith(")") && leadingIndent(lines[i].text) === 0) {
        if (impEnd - impStart >= 3) foldMap[lines[impStart].line] = lines[impEnd].line;
        impStart = -1;
      }
    }
    if (impStart !== -1 && impEnd - impStart >= 3) {
      foldMap[lines[impStart].line] = lines[impEnd].line;
    }

    // 2) 多行三引号 docstring（>= 3 行）
    for (let i = 0; i < n; i++) {
      const unclosed = findUnclosedTripleQuote(lines[i].text);
      if (unclosed) {
        for (let j = i + 1; j < n; j++) {
          if (lines[j].text.includes(unclosed.delim)) {
            if (j - i >= 2) foldMap[lines[i].line] = lines[j].line;
            i = j;
            break;
          }
        }
      }
    }

    // 3) Python 缩进语法块（def / class / if / elif / else / for / while / try / except / finally / with）
    const blockStartRe = /^(?:async\s+)?(?:def|class|if|elif|else|for|while|try|except|finally|with)\b/;
    for (let i = 0; i < n; i++) {
      const trimmed = lines[i].text.trim();
      if (!blockStartRe.test(trimmed)) continue;
      const baseIndent = leadingIndent(lines[i].text);
      // 跳过多行函数签名 `def foo(\n  a,\n) -> None:` 直到冒号结束行
      let headerEnd = i;
      while (headerEnd < n - 1 && !lines[headerEnd].text.replace(/#.*$/, "").trim().endsWith(":")) {
        headerEnd += 1;
        if (headerEnd - i > 20) break;
      }
      if (!lines[headerEnd].text.replace(/#.*$/, "").trim().endsWith(":")) continue;

      let endIdx = headerEnd;
      for (let j = headerEnd + 1; j < n; j++) {
        const jt = lines[j].text.trim();
        if (!jt) continue;
        if (leadingIndent(lines[j].text) > baseIndent) {
          endIdx = j;
        } else {
          break;
        }
      }
      if (endIdx - i >= 2) foldMap[lines[i].line] = lines[endIdx].line;
    }
  }

  return foldMap;
}

/* ============================================================================
 * 4. 带工具栏、代码高亮、块折叠与行内三维注解的代码组件渲染器
 * ========================================================================== */

/** 解析 `"87-120"` 或 `"808-808"` 为 `{ start, end }` 数字区间。 */
function parseLineRange(rangeStr) {
  const m = /^(\d+)(?:-(\d+))?$/.exec(String(rangeStr || "").trim());
  if (!m) return null;
  const start = parseInt(m[1], 10);
  const end = parseInt(m[2] || m[1], 10);
  return { start, end };
}

/** 构造行内注解显示标签。 */
function annotModeLabel(mode) {
  if (mode === "full") return "💬 行内注解: 展开";
  if (mode === "compact") return "💬 行内注解: 摘要";
  return "💬 行内注解: 隐藏";
}

/**
 * 渲染统一代码组件（含顶部工具栏 + 语法高亮 + 缩进/段落折叠槽 + 可选行内三维注解）。
 * @param {Array<{line:number, text:string}>} lines 源码行数组
 * @param {string} langHint 语言或文件路径提示
 * @param {object} opts `{ chunks, sectionNotes, defaultCollapsed, titleLabel }`
 */
function renderCodeWidget(lines, langHint, opts = {}) {
  const boxId = `codebox-${++boxCounter}`;
  const lang = detectLang(langHint);
  const hlHtmls = highlightLines(lines, lang);
  const foldMap = computeFoldRanges(lines, lang);
  const foldCount = Object.keys(foldMap).length;
  const rawText = lines.map(item => item.text).join("\n");

  // 建立“起始行 -> 行内注解列表”映射（支持代码审查 chunks 与示例 TOML 的 8-section 说明）
  const annotByLine = {};
  const chunks = opts.chunks || [];
  chunks.forEach((c, idx) => {
    const parsed = parseLineRange(c.lines);
    if (!parsed) return;
    if (!annotByLine[parsed.start]) annotByLine[parsed.start] = [];
    annotByLine[parsed.start].push({ type: "chunk", idx, parsed, chunk: c });
  });
  const sectionNotes = opts.sectionNotes || {};
  for (const [lnKey, note] of Object.entries(sectionNotes)) {
    const ln = parseInt(lnKey, 10);
    if (!annotByLine[ln]) annotByLine[ln] = [];
    annotByLine[ln].push({ type: "section", note });
  }
  const hasAnnotations = Object.keys(annotByLine).length > 0;
  const initAnnotMode = hasAnnotations ? globalAnnotMode : "off";

  boxRegistry[boxId] = {
    rawText,
    foldMap,
    foldedStarts: new Set(),
    collapsedBox: Boolean(opts.defaultCollapsed),
    annotMode: initAnnotMode,
  };

  const rowsHtml = lines.map((item, i) => {
    const ln = item.line;
    const endFold = foldMap[ln];
    const hiddenLines = endFold ? (endFold - ln) : 0;
    const gutterBtn = endFold
      ? `<button class="fold-btn" data-fold-btn="${ln}" onclick="toggleFoldLine('${boxId}', ${ln})" title="折叠/展开 L${ln}–L${endFold}">▾</button>`
      : "";
    const placeholder = endFold
      ? `<span class="fold-placeholder" data-fold-ph="${ln}" onclick="toggleFoldLine('${boxId}', ${ln})">⋯ 已折叠 ${hiddenLines} 行（点击展开）</span>`
      : "";

    // 渲染挂载在当前行正上方的行内详细注解卡片
    let annotHtml = "";
    if (annotByLine[ln]) {
      annotHtml = annotByLine[ln].map(entry => {
        const modeCls = initAnnotMode === "off" ? "annot-off" : (initAnnotMode === "compact" ? "annot-compact" : "");
        if (entry.type === "chunk") {
          const c = entry.chunk;
          return `
            <div class="inline-annot ${modeCls}" data-annot-line="${ln}">
              <div class="inline-annot-hdr" onclick="toggleSingleInlineAnnot(this)">
                <span>📌 [L${esc(c.lines)}] ${esc(c.title)}</span>
                <span class="annot-arrow">${initAnnotMode === "compact" ? "▸" : "▾"}</span>
              </div>
              <div class="inline-annot-body">
                <div class="inline-dim-line"><span class="inline-dim-tag what">1. 写的什么：</span>${esc(c.what_written)}</div>
                <div class="inline-dim-line"><span class="inline-dim-tag does">2. 做了什么：</span>${esc(c.what_does)}</div>
                <div class="inline-dim-line"><span class="inline-dim-tag why">3. 为什么这么写：</span>${esc(c.why_written)}</div>
              </div>
            </div>
          `;
        }
        const sec = entry.note;
        return `
          <div class="inline-annot ${modeCls}" data-annot-line="${ln}">
            <div class="inline-annot-hdr" onclick="toggleSingleInlineAnnot(this)">
              <span>📌 ${esc(sec.title)} <code>${esc(sec.section)}</code>（${sec.fields.length} 个字段）</span>
              <span class="annot-arrow">${initAnnotMode === "compact" ? "▸" : "▾"}</span>
            </div>
            <div class="inline-annot-body">
              <div class="inline-dim-line"><span class="inline-dim-tag what">段职责：</span>${esc(sec.summary)}</div>
            </div>
          </div>
        `;
      }).join("");
    }

    return `${annotHtml}<div class="code-line" data-line="${ln}"><span class="fold-gutter">${gutterBtn}</span><span class="ln">${ln}</span><span class="lc">${hlHtmls[i]}${placeholder}</span></div>`;
  }).join("");

  const startLn = lines.length ? lines[0].line : 1;
  const endLn = lines.length ? lines[lines.length - 1].line : 1;
  const metaText = opts.titleLabel
    ? `${opts.titleLabel} · 共 ${lines.length} 行`
    : `L${startLn}–L${endLn} · 共 ${lines.length} 行`;

  const foldBtnsHtml = foldCount > 0 ? `
    <button class="code-tool-btn" onclick="foldAllBlocks('${boxId}', true)" title="折叠所有语法块">折叠代码块 (${foldCount})</button>
    <button class="code-tool-btn" onclick="foldAllBlocks('${boxId}', false)" title="展开所有语法块">展开代码块</button>
  ` : "";

  const annotBtnHtml = hasAnnotations ? `
    <button id="${boxId}-annot-btn" class="code-tool-btn ${initAnnotMode !== "off" ? "active" : ""}" onclick="cycleAnnotMode('${boxId}')" title="切换源码行内三维注解模式：展开 / 摘要 / 隐藏">${annotModeLabel(initAnnotMode)}</button>
  ` : "";

  return `
    <div id="${boxId}" class="code-wrap">
      <div class="code-toolbar">
        <div class="code-toolbar-left">
          <span class="code-lang-badge">${esc(lang)}</span>
          <span class="code-meta">${esc(metaText)}</span>
        </div>
        <div class="code-toolbar-right">
          ${annotBtnHtml}
          ${foldBtnsHtml}
          <button id="${boxId}-collapse-btn" class="code-tool-btn" onclick="toggleCodeBox('${boxId}')">${opts.defaultCollapsed ? "展开源码" : "收起源码"}</button>
          <button class="code-tool-btn" onclick="copyCodeBox('${boxId}', this)">复制代码</button>
        </div>
      </div>
      <div id="${boxId}-banner" class="code-collapsed-banner ${opts.defaultCollapsed ? "show" : ""}" onclick="toggleCodeBox('${boxId}')">
        ▸ 已收起 ${lines.length} 行 ${esc(lang.toUpperCase())} 源码（点击展开）
      </div>
      <div id="${boxId}-body" class="code-box ${opts.defaultCollapsed ? "box-collapsed" : ""}">${rowsHtml}</div>
    </div>
  `;
}

/** 根据当前 `foldedStarts` 集合重新同步代码框内各行及行内注解的可见状态。 */
function applyFoldVisibility(boxId) {
  const state = boxRegistry[boxId];
  const body = document.getElementById(`${boxId}-body`);
  if (!state || !body) return;

  const activeRanges = Array.from(state.foldedStarts).map(s => [s, state.foldMap[s]]);
  const isHiddenByFold = ln => activeRanges.some(([s, e]) => ln > s && ln <= e);

  body.querySelectorAll(".code-line").forEach(row => {
    const ln = parseInt(row.dataset.line, 10);
    row.classList.toggle("folded-hidden", isHiddenByFold(ln));
    const btn = row.querySelector(`[data-fold-btn="${ln}"]`);
    const ph = row.querySelector(`[data-fold-ph="${ln}"]`);
    if (btn && ph) {
      const folded = state.foldedStarts.has(ln);
      btn.textContent = folded ? "▸" : "▾";
      ph.classList.toggle("show", folded);
    }
  });

  body.querySelectorAll(".inline-annot").forEach(el => {
    const ln = parseInt(el.dataset.annotLine, 10);
    el.classList.toggle("folded-hidden", isHiddenByFold(ln));
  });
}

function toggleFoldLine(boxId, startLine) {
  const state = boxRegistry[boxId];
  if (!state || !state.foldMap[startLine]) return;
  if (state.foldedStarts.has(startLine)) state.foldedStarts.delete(startLine);
  else state.foldedStarts.add(startLine);
  applyFoldVisibility(boxId);
}

function foldAllBlocks(boxId, shouldFold) {
  const state = boxRegistry[boxId];
  if (!state) return;
  if (state.collapsedBox && !shouldFold) toggleCodeBox(boxId);
  state.foldedStarts.clear();
  if (shouldFold) {
    Object.keys(state.foldMap).forEach(k => state.foldedStarts.add(parseInt(k, 10)));
  }
  applyFoldVisibility(boxId);
}

function toggleCodeBox(boxId) {
  const state = boxRegistry[boxId];
  if (!state) return;
  state.collapsedBox = !state.collapsedBox;
  const body = document.getElementById(`${boxId}-body`);
  const banner = document.getElementById(`${boxId}-banner`);
  const btn = document.getElementById(`${boxId}-collapse-btn`);
  if (body) body.classList.toggle("box-collapsed", state.collapsedBox);
  if (banner) banner.classList.toggle("show", state.collapsedBox);
  if (btn) btn.textContent = state.collapsedBox ? "展开源码" : "收起源码";
}

function cycleAnnotMode(boxId) {
  const state = boxRegistry[boxId];
  const body = document.getElementById(`${boxId}-body`);
  const btn = document.getElementById(`${boxId}-annot-btn`);
  if (!state || !body) return;
  const order = ["full", "compact", "off"];
  const next = order[(order.indexOf(state.annotMode) + 1) % order.length];
  state.annotMode = next;
  globalAnnotMode = next;
  if (btn) {
    btn.textContent = annotModeLabel(next);
    btn.classList.toggle("active", next !== "off");
  }
  body.querySelectorAll(".inline-annot").forEach(el => {
    el.classList.toggle("annot-off", next === "off");
    el.classList.toggle("annot-compact", next === "compact");
    const arrow = el.querySelector(".annot-arrow");
    if (arrow) arrow.textContent = next === "compact" ? "▸" : "▾";
  });
}

function toggleSingleInlineAnnot(hdrEl) {
  const card = hdrEl.closest(".inline-annot");
  if (!card) return;
  const compact = card.classList.toggle("annot-compact");
  const arrow = hdrEl.querySelector(".annot-arrow");
  if (arrow) arrow.textContent = compact ? "▸" : "▾";
}

function copyCodeBox(boxId, btnEl) {
  const state = boxRegistry[boxId];
  if (!state) return;
  const done = () => {
    if (!btnEl) return;
    const orig = btnEl.textContent;
    btnEl.textContent = "已复制!";
    setTimeout(() => { btnEl.textContent = orig; }, 1400);
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(state.rawText).then(done).catch(() => {});
  }
}

/** 点击下方三维讲解卡片中的「定位代码」：自动展开源码与外层折叠块，平滑滚动并高亮对应行区间。 */
function jumpToCodeLines(boxId, startLn, endLn, event) {
  if (event) event.stopPropagation();
  const state = boxRegistry[boxId];
  const body = document.getElementById(`${boxId}-body`);
  if (!state || !body) return;
  if (state.collapsedBox) toggleCodeBox(boxId);

  // 展开所有与目标行区间 [startLn, endLn] 相交的折叠体 [s+1, e]（含 startLn === s、跨越折叠体及嵌套折叠）
  let changed = false;
  for (const s of Array.from(state.foldedStarts)) {
    const e = state.foldMap[s];
    if (startLn <= e && endLn > s) {
      state.foldedStarts.delete(s);
      changed = true;
    }
  }
  if (changed) applyFoldVisibility(boxId);

  body.querySelectorAll(".code-line.hl-pulse").forEach(el => el.classList.remove("hl-pulse"));
  let firstTarget = null;
  body.querySelectorAll(".code-line").forEach(row => {
    const ln = parseInt(row.dataset.line, 10);
    if (ln >= startLn && ln <= endLn) {
      row.classList.add("hl-pulse");
      if (!firstTarget) firstTarget = row;
    }
  });
  if (firstTarget) {
    firstTarget.scrollIntoView({ behavior: "smooth", block: "center" });
  }
}

function toggleChunkCard(hdrEl) {
  const card = hdrEl.closest(".chunk-card");
  if (!card) return;
  const collapsed = card.classList.toggle("collapsed");
  const arrow = hdrEl.querySelector(".chunk-arrow");
  if (arrow) arrow.textContent = collapsed ? "▸" : "▾";
}

function setAllChunkCards(collapse) {
  document.querySelectorAll("#content .chunk-card").forEach(card => {
    card.classList.toggle("collapsed", collapse);
    const arrow = card.querySelector(".chunk-arrow");
    if (arrow) arrow.textContent = collapse ? "▸" : "▾";
  });
}

/** 增强 Markdown 规范文档中的 `<pre class="md-pre"><code>` 围栏代码块，使其支持高亮、折叠与复制。 */
function enhanceMarkdownCodeBlocks(container) {
  container.querySelectorAll("pre.md-pre").forEach(pre => {
    const codeEl = pre.querySelector("code");
    if (!codeEl) return;
    const raw = codeEl.textContent || "";
    const langMatch = /language-([A-Za-z0-9_+-]+)/.exec(codeEl.className || "");
    const langHint = langMatch ? langMatch[1] : "text";
    const lines = raw.split("\n").map((txt, idx) => ({ line: idx + 1, text: txt }));
    const wrapper = document.createElement("div");
    wrapper.innerHTML = renderCodeWidget(lines, langHint, { defaultCollapsed: false });
    if (wrapper.firstElementChild) {
      pre.replaceWith(wrapper.firstElementChild);
    }
  });
}

/* ============================================================================
 * 5. 侧边栏导航（支持 L0–L6 阶段折叠）与主内容区视图渲染
 * ========================================================================== */

function toggleStageGroup(stageName) {
  if (collapsedStages.has(stageName)) collapsedStages.delete(stageName);
  else collapsedStages.add(stageName);
  renderSidebar();
}

function renderSidebar() {
  const q = searchQuery.trim().toLowerCase();
  const sb = document.getElementById("sidebar");

  const codeItemsHtml = stageOrder.map(stageName => {
    const matched = byStage[stageName].filter(r =>
      !q || (`${r.stage} ${r.file} ${r.symbol} ${r.summary} ${r.tags.join(" ")}`).toLowerCase().includes(q)
    );
    if (!matched.length) return "";
    const isCollapsed = collapsedStages.has(stageName);
    const links = isCollapsed ? "" : matched.map(r => {
      const depth = Number(r.depth || 0);
      const padLeft = 10 + depth * 14;
      const prefix = depth === 0 ? "•" : "└─";
      return `
      <div class="nav-item ${currentView === r.id ? "active" : ""}" style="padding-left:${padLeft}px;" onclick="navigate('${r.id}')" title="${esc(r.file)} L${r.start_line}-${r.end_line}">
        <span class="nav-label-wrap"><span class="nav-tree-prefix">${prefix}</span><span class="nav-symbol">${esc(r.symbol)}</span></span>
        <span class="nav-lines">L${r.start_line}-${r.end_line}</span>
      </div>
    `;
    }).join("");
    const safeStage = stageName.replace(/\\/g, "\\\\").replace(/'/g, "\\'");
    return `
      <div class="nav-subgroup-hdr" onclick="toggleStageGroup('${safeStage}')">
        <span>${esc(stageName)} (${matched.length})</span>
        <span>${isCollapsed ? "▸" : "▾"}</span>
      </div>
      ${links}
    `;
  }).join("");

  const docsHtml = KB.docs.filter(d =>
    !q || (`${d.filename} ${d.title}`).toLowerCase().includes(q)
  ).map(d => `
    <div class="nav-item ${currentView === d.id ? "active" : ""}" onclick="navigate('${d.id}')">
      <span>${esc(d.filename)}</span>
    </div>
  `).join("");

  sb.innerHTML = `
    <div class="nav-group">
      <div class="nav-group-hdr" onclick="toggleGroup(this)"><span>🚀 配置示例入口</span><span>▾</span></div>
      <div>
        <div class="nav-item ${currentView === "page-example" ? "active" : ""}" onclick="navigate('page-example')">
          <span>ixcom_database.toml 总览</span>
        </div>
      </div>
    </div>
    <div class="nav-group">
      <div class="nav-group-hdr" onclick="toggleGroup(this)"><span>🧩 代码逐行字典 (${KB.code_reviews.length})</span><span>▾</span></div>
      <div>${codeItemsHtml || '<div class="subtitle" style="padding:6px 10px;">无匹配条目</div>'}</div>
    </div>
    <div class="nav-group">
      <div class="nav-group-hdr" onclick="toggleGroup(this)"><span>🧪 测试场景清单 (${KB.test_cases.length})</span><span>▾</span></div>
      <div>
        <div class="nav-item ${currentView === "page-tests" ? "active" : ""}" onclick="navigate('page-tests')">
          <span>全部 ${KB.test_cases.length} 个单测总表</span>
        </div>
      </div>
    </div>
    <div class="nav-group">
      <div class="nav-group-hdr" onclick="toggleGroup(this)"><span>📚 项目规范文档 (${KB.docs.length})</span><span>▾</span></div>
      <div>${docsHtml}</div>
    </div>
    <div class="nav-group">
      <div class="nav-group-hdr" onclick="toggleGroup(this)"><span>💡 新手术语词典 (${KB.glossary.length})</span><span>▾</span></div>
      <div>
        <div class="nav-item ${currentView === "page-glossary" ? "active" : ""}" onclick="navigate('page-glossary')">
          <span>Python &amp; KEMU 术语卡片</span>
        </div>
      </div>
    </div>
  `;
}

function toggleGroup(hdr) {
  const body = hdr.nextElementSibling;
  const arrow = hdr.querySelector("span:last-child");
  const hidden = body.style.display === "none";
  body.style.display = hidden ? "block" : "none";
  arrow.textContent = hidden ? "▾" : "▸";
}

function copyExampleToml() {
  navigator.clipboard?.writeText(KB.example_toml_text).then(() => {
    const btn = document.getElementById("copyTomlBtn");
    if (btn) {
      btn.textContent = "已复制!";
      setTimeout(() => { btn.textContent = "复制完整 TOML"; }, 1500);
    }
  });
}

function renderPager(id) {
  const idx = navPages.findIndex(p => p.id === id);
  if (idx < 0) return "";
  const prev = idx > 0 ? navPages[idx - 1] : null;
  const next = idx < navPages.length - 1 ? navPages[idx + 1] : null;
  return `
    <div class="pager">
      <div>${prev ? `<button class="btn" onclick="navigate('${prev.id}')">← ${esc(prev.label)}</button>` : ""}</div>
      <div>${next ? `<button class="btn" onclick="navigate('${next.id}')">${esc(next.label)} →</button>` : ""}</div>
    </div>
  `;
}

function renderExamplePage() {
  const secCards = KB.example_sections.map(sec => {
    const rows = sec.fields.map(f => {
      const badge = f.required === "可选"
        ? `<span class="badge-opt">${esc(f.required)}</span>`
        : `<span class="badge-req">${esc(f.required)}</span>`;
      return `
        <tr>
          <td><code>${esc(f.name)}</code></td>
          <td><code>${esc(f.type)}</code></td>
          <td>${badge}</td>
          <td><code>${esc(f.default)}</code></td>
          <td><code>${esc(f.example)}</code></td>
          <td>${esc(f.desc)}</td>
        </tr>
      `;
    }).join("");
    const parser = reviewMap[sec.parser_id];
    const parserBtn = parser
      ? `<button class="badge-link" onclick="navigate('${parser.id}')">查看解析源码：${esc(parser.symbol)} →</button>`
      : "";
    return `
      <div class="card">
        <div class="header-row">
          <div>
            <h3 style="margin:0 0 4px;">${esc(sec.title)} <code>${esc(sec.section)}</code></h3>
            <p class="subtitle">${esc(sec.summary)}</p>
          </div>
          ${parserBtn}
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>字段</th><th>类型</th><th>必填</th><th>默认值</th><th>示例值</th><th>作用说明</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </div>
    `;
  }).join("");

  // 为示例 TOML 自动定位 8 个顶层 Section 行，挂载行内说明横幅
  const sectionNotes = {};
  const secByTag = {};
  for (const sec of KB.example_sections) {
    const firstTag = sec.section.split(/\s+/)[0];
    secByTag[firstTag] = sec;
  }
  for (const item of KB.example_toml_lines) {
    const t = item.text.trim();
    if (secByTag[t]) sectionNotes[item.line] = secByTag[t];
  }

  const pipelineNodes = [
    { id: "kemu-entrypoint", label: "L0 ./kemu 入口" },
    { id: "cli-main", label: "L1 cli.main() 调度" },
    { id: "dbc-load_db_config", label: "L2 db_config.load_db_config()" },
    { id: "render-render_to_file", label: "L3 TemplateRenderer.render_to_file()" },
    { id: "tpl-env_header", label: "L3.5 templates/ 13 个 Jinja2 模板" },
    { id: "runner-run_script", label: "L4 runner.run_script() tcsh -f / LSF" },
    { id: "build-run_build", label: "L4.5 build.run_build() M3 构建编排" },
    { id: "cf-main", label: "L5 tools/ 独立工程工具" },
    { id: "dict-renderer_and_main", label: "L5.5 docs/build_dict.py 离线字典构建器" },
    { id: "test_cli-header", label: "L6 tests/ 单元测试解析" },
  ];
  const pipelineHtml = pipelineNodes.map((n, idx) => {
    const pill = `<button class="badge-link" onclick="navigate('${n.id}')">${esc(n.label)}</button>`;
    return idx === 0 ? pill : `<span class="pipeline-arrow">→</span>${pill}`;
  }).join("");

  return `
    <div class="card">
      <h2 style="margin:0 0 4px;">🧭 代码调用链路全景（入口 → 调用层级）</h2>
      <p class="subtitle">左侧「代码逐行字典」已按运行阶段与调用层级（<code>L0 → L6</code>）自上而下排布，支持按阶段折叠、语法高亮、代码块折叠与行内三维注解：</p>
      <div class="pipeline-flow">${pipelineHtml}</div>
    </div>
    <div class="card">
      <div class="header-row">
        <div>
          <h1 class="title">🚀 配置示例总览：examples/ixcom_database.toml</h1>
          <p class="subtitle">覆盖 8 个规范段全部合法字段；支持按段折叠与展开行内段说明，点击下方各段右上角徽章直达 Python 解析代码。</p>
        </div>
        <button id="copyTomlBtn" class="btn btn-primary" onclick="copyExampleToml()">复制完整 TOML</button>
      </div>
      ${renderCodeWidget(KB.example_toml_lines, "examples/ixcom_database.toml", { sectionNotes })}
    </div>
    ${secCards}
    ${renderPager("page-example")}
  `;
}

function renderCallLinks(ids) {
  return ids.map(cid => {
    const target = reviewMap[cid];
    if (!target) return `<code>${esc(cid)}</code>`;
    return `<button class="badge-link" onclick="navigate('${target.id}')">${esc(target.symbol)}</button>`;
  }).join("");
}

function renderReviewPage(r) {
  const codeBoxHtml = renderCodeWidget(r.code_lines, r.file, { chunks: r.chunks });
  const activeBoxId = `codebox-${boxCounter}`;

  const chunksHtml = r.chunks.map(c => {
    const parsed = parseLineRange(c.lines);
    const jumpBtn = parsed
      ? `<button class="btn btn-xs" onclick="jumpToCodeLines('${activeBoxId}', ${parsed.start}, ${parsed.end}, event)">定位代码 L${esc(c.lines)}</button>`
      : "";
    return `
      <div class="chunk-card">
        <div class="chunk-hdr" onclick="toggleChunkCard(this)">
          <div class="chunk-hdr-left">
            <span class="tag">L${esc(c.lines)}</span>
            <span>${esc(c.title)}</span>
          </div>
          <div class="chunk-hdr-right">
            ${jumpBtn}
            <span class="chunk-arrow">▾</span>
          </div>
        </div>
        <div class="chunk-body">
          <div class="dim dim-what"><span class="dim-label">1. 写的什么？（What is written）</span>${esc(c.what_written)}</div>
          <div class="dim dim-does"><span class="dim-label">2. 做了什么？（What it does）</span>${esc(c.what_does)}</div>
          <div class="dim dim-why"><span class="dim-label">3. 为什么这么写？（Why it is written this way）</span>${esc(c.why_written)}</div>
        </div>
      </div>
    `;
  }).join("");

  const callers = r.called_by || [];
  const callees = r.calls || [];
  const callPanelHtml = (callers.length || callees.length) ? `
    <div class="call-panel">
      ${callers.length ? `<div class="call-row"><span class="call-label">⬆️ 被谁调用（上游入口）</span>${renderCallLinks(callers)}</div>` : ""}
      ${callees.length ? `<div class="call-row"><span class="call-label">⬇️ 调用了谁（下游依赖）</span>${renderCallLinks(callees)}</div>` : ""}
    </div>
  ` : "";

  const chunksBarHtml = r.chunks.length > 0 ? `
    <div class="chunks-bar">
      <h2 style="margin:0; font-size:17px;">📖 逐块三维详解（共 ${r.chunks.length} 块）</h2>
      <div style="display:flex; gap:6px;">
        <button class="btn btn-xs" onclick="setAllChunkCards(false)">全部展开详解</button>
        <button class="btn btn-xs" onclick="setAllChunkCards(true)">全部折叠详解</button>
      </div>
    </div>
  ` : "";

  return `
    <div class="card">
      <div class="header-row">
        <div>
          <div class="subtitle" style="margin-bottom:4px;"><span class="tag">${esc(r.stage || "")}</span></div>
          <h1 class="title">${esc(r.symbol)}</h1>
          <p class="subtitle"><code>${esc(r.file)}</code> · 第 ${r.start_line}–${r.end_line} 行</p>
        </div>
      </div>
      <p style="margin:10px 0 0;">${esc(r.summary)}</p>
      <div class="tags">${r.tags.map(t => `<span class="tag">${esc(t)}</span>`).join("")}</div>
      ${callPanelHtml}
      ${codeBoxHtml}
    </div>
    ${chunksBarHtml}
    ${chunksHtml}
    ${renderPager(r.id)}
  `;
}

function renderTestsPage() {
  const suiteTitles = {
    "tests/test_cli.py": "tests/test_cli.py — 命令行参数与退出码测试",
    "tests/test_db_config.py": "tests/test_db_config.py — 8-Section TOML 解析与隔离校验测试",
    "tests/test_render.py": "tests/test_render.py — M2 Jinja2 契约校验与严格渲染测试",
    "tests/test_runner.py": "tests/test_runner.py — M2 tcsh -f 执行与 LSF 调度测试",
    "tests/test_build.py": "tests/test_build.py — M3 构建编排、时钟独立库与 CLI 集成测试",
    "tests/test_sim.py": "tests/test_sim.py — M4 仿真编排、hw_lib 软链与 xeDebug 集成测试",
    "tests/test_release.py": "tests/test_release.py — M5 发布打包（tar / DB）与模式过滤测试",
    "tests/test_emu_gen_computefarm.py": "tests/test_emu_gen_computefarm.py — M7 computeFarm.json 集群探测测试",
    "tests/test_emu_gen_verdi_lib.py": "tests/test_emu_gen_verdi_lib.py — M7 Verdi 库并行构建测试",
    "tests/test_emu_scan_log.py": "tests/test_emu_scan_log.py — M7 编译与仿真日志错误扫描测试",
    "tests/test_deploy.py": "tests/test_deploy.py — Rocky 8 csh 离线部署打包与 tcsh 端到端测试",
    "tests/test_build_dict.py": "tests/test_build_dict.py — 离线知识字典构建、高亮与折叠测试",
  };
  const suiteOrder = [];
  const bySuite = {};
  for (const t of KB.test_cases) {
    if (!bySuite[t.suite]) {
      bySuite[t.suite] = [];
      suiteOrder.push(t.suite);
    }
    bySuite[t.suite].push(t);
  }
  const makeTable = (title, list) => `
    <div class="card">
      <h2 style="margin:0 0 8px;">${esc(title)}（${list.length} 项）</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>用例名</th><th>行号</th><th>测试场景</th><th>预期结果</th></tr></thead>
          <tbody>
            ${list.map(t => `
              <tr>
                <td><code>${esc(t.name)}</code></td>
                <td><code>L${esc(t.lines)}</code></td>
                <td>${esc(t.scenario)}</td>
                <td>${esc(t.expected)}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    </div>
  `;
  const tablesHtml = suiteOrder.map(s => makeTable(suiteTitles[s] || s, bySuite[s])).join("");
  return `
    <div class="card">
      <h1 class="title">🧪 单元测试场景清单</h1>
      <p class="subtitle">运行命令：<code>python3 -m unittest discover -s tests -v</code>（共 ${KB.test_cases.length} 个测试方法，零第三方测试依赖）。</p>
    </div>
    ${tablesHtml}
    ${renderPager("page-tests")}
  `;
}

function renderDocPage(d) {
  return `
    <div class="card">
      <div class="subtitle">项目规范文档 · <code>${esc(d.filename)}</code></div>
      <h1 class="title">${esc(d.title)}</h1>
      <hr>
      <div class="md-body">${d.html}</div>
    </div>
    ${renderPager(d.id)}
  `;
}

function renderGlossaryPage() {
  const cards = KB.glossary.map(g => {
    const links = g.related_ids.map(rid => {
      const rev = reviewMap[rid];
      return rev ? `<button class="badge-link" onclick="navigate('${rev.id}')">${esc(rev.symbol)}</button>` : "";
    }).join(" ");
    return `
      <div class="card" style="margin-bottom:0;">
        <span class="tag">${esc(g.category)}</span>
        <h3 style="margin:8px 0 6px;">${esc(g.term)}</h3>
        <p style="margin:0 0 10px; font-size:14px;">${esc(g.plain)}</p>
        <div class="tags">${links}</div>
      </div>
    `;
  }).join("");

  return `
    <div class="card">
      <h1 class="title">💡 新手 Python &amp; KEMU 核心术语速查</h1>
      <p class="subtitle">汇总 Code Review 过程中高频出现的技术术语与设计原则，点击卡片底部按钮可直接跳转对应代码。</p>
    </div>
    <div class="glossary-grid">${cards}</div>
    ${renderPager("page-glossary")}
  `;
}

function renderSearchResults(q) {
  const ql = q.toLowerCase();
  const hits = [];

  for (const r of orderedReviews) {
    const text = `${r.file} ${r.symbol} ${r.summary} ${r.tags.join(" ")} ` +
      r.chunks.map(c => `${c.title} ${c.what_written} ${c.what_does} ${c.why_written}`).join(" ") +
      r.code_lines.map(l => l.text).join(" ");
    if (text.toLowerCase().includes(ql)) {
      hits.push({ type: "代码字典", title: `${r.file} :: ${r.symbol} (L${r.start_line}-${r.end_line})`, desc: r.summary, target: r.id });
    }
  }
  for (const sec of KB.example_sections) {
    for (const f of sec.fields) {
      const text = `${sec.section} ${f.name} ${f.desc} ${f.example}`;
      if (text.toLowerCase().includes(ql)) {
        hits.push({ type: "TOML 字段", title: `${sec.section}.${f.name}`, desc: f.desc, target: "page-example" });
      }
    }
  }
  for (const t of KB.test_cases) {
    if (`${t.suite} ${t.name} ${t.scenario} ${t.expected}`.toLowerCase().includes(ql)) {
      hits.push({ type: "测试用例", title: `${t.suite} :: ${t.name}`, desc: t.scenario, target: "page-tests" });
    }
  }
  for (const g of KB.glossary) {
    if (`${g.term} ${g.category} ${g.plain}`.toLowerCase().includes(ql)) {
      hits.push({ type: "术语卡片", title: g.term, desc: g.plain, target: "page-glossary" });
    }
  }
  for (const d of KB.docs) {
    if (`${d.filename} ${d.title} ${d.plain}`.toLowerCase().includes(ql)) {
      hits.push({ type: "规范文档", title: `${d.filename} — ${d.title}`, desc: "文档正文中包含匹配内容，点击查看原文", target: d.id });
    }
  }

  const listHtml = hits.slice(0, 60).map(h => `
    <div class="search-hit" onclick="jumpFromSearch('${h.target}')">
      <div style="display:flex; justify-content:space-between; gap:8px;">
        <strong>${esc(h.title)}</strong>
        <span class="tag">${esc(h.type)}</span>
      </div>
      <div class="subtitle" style="margin-top:4px;">${esc(h.desc)}</div>
    </div>
  `).join("");

  return `
    <div class="card">
      <h1 class="title">🔍 全文搜索结果：“${esc(q)}”</h1>
      <p class="subtitle">共命中 ${hits.length} 条结果（展示前 60 条），点击条目直达详情。</p>
    </div>
    ${listHtml || '<div class="card">未找到匹配条目，请尝试其他关键词。</div>'}
  `;
}

function renderMain() {
  const el = document.getElementById("content");
  // 每次整页重绘前清空旧代码框注册表，避免内存累积
  Object.keys(boxRegistry).forEach(k => delete boxRegistry[k]);
  boxCounter = 0;

  if (searchQuery.trim()) {
    el.innerHTML = renderSearchResults(searchQuery.trim());
    return;
  }
  if (currentView === "page-example") {
    el.innerHTML = renderExamplePage();
  } else if (currentView === "page-tests") {
    el.innerHTML = renderTestsPage();
  } else if (currentView === "page-glossary") {
    el.innerHTML = renderGlossaryPage();
  } else if (reviewMap[currentView]) {
    el.innerHTML = renderReviewPage(reviewMap[currentView]);
  } else if (docMap[currentView]) {
    el.innerHTML = renderDocPage(docMap[currentView]);
    enhanceMarkdownCodeBlocks(el);
  } else {
    el.innerHTML = renderExamplePage();
  }
  document.getElementById("main").scrollTop = 0;
}

function navigate(viewId) {
  currentView = viewId;
  searchQuery = "";
  const targetReview = reviewMap[viewId];
  if (targetReview && targetReview.stage) {
    collapsedStages.delete(targetReview.stage);
  }
  document.getElementById("searchInput").value = "";
  renderSidebar();
  renderMain();
}

function jumpFromSearch(viewId) {
  navigate(viewId);
}

document.getElementById("searchInput").addEventListener("input", e => {
  searchQuery = e.target.value;
  if (searchQuery.trim()) {
    collapsedStages.clear();
  }
  renderSidebar();
  renderMain();
});

document.getElementById("homeBtn").addEventListener("click", () => navigate("page-example"));

document.getElementById("themeBtn").addEventListener("click", () => {
  const root = document.documentElement;
  root.setAttribute("data-theme", root.getAttribute("data-theme") === "dark" ? "light" : "dark");
});

renderSidebar();
renderMain();
</script>
</body>
</html>
"""


def render_html(payload: dict[str, Any]) -> str:
    """将校验后的知识库负载注入单页 HTML 模板，产出零外网依赖的离线字典。

    对 JSON 中的 `</` 转义为 `<\\/`，防止源码字符串里出现 `</script>` 提前截断 `<script>` 标签。
    """
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    return _HTML_TEMPLATE.replace("__KB_JSON_PAYLOAD__", safe_json, 1)


def main() -> int:
    """命令行入口：构建知识库数据、渲染离线 HTML 并打印统计摘要。"""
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
