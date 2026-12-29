"""Jinja2 StrictUndefined template renderer and contract validator for KEMU."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jinja2 import (
    Environment,
    FileSystemLoader,
    StrictUndefined,
    TemplateError,
    TemplateNotFound,
    UndefinedError,
    meta,
)

from kemu_src.db_config import DbConfig

DEFAULT_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
ENV_HEADER_TEMPLATE = "shared/_env_header.csh.j2"

ENV_HEADER_VARS: frozenset[str] = frozenset(
    {"stage_name", "db_name", "emu_root", "env_vars", "setup_scripts", "workdir"}
)

TEMPLATE_OWN_VARS: dict[str, frozenset[str]] = {
    "shared/_env_header.csh.j2": ENV_HEADER_VARS,
    "ixcom/libmaprc.j2": frozenset({"default_libmaprc", "worklibs"}),
    "ixcom/gen_clk.csh.j2": frozenset(
        {"clocks_qel", "clk_module", "clk_timescale", "clk_hierarchy"}
    ),
    "ixcom/analysis_vlan.csh.j2": frozenset(
        {"module_name", "worklib", "libmaprc", "define_list", "opts", "filelists", "extra_sources"}
    ),
    "ixcom/analysis_vhan.csh.j2": frozenset(
        {"module_name", "worklib", "libmaprc", "opts", "filelists"}
    ),
    "ixcom/compilerOptions.qel.j2": frozenset({"compiler_options", "tie_nets", "keep_nets"}),
    "ixcom/tieNet.qel.j2": frozenset({"tie_nets"}),
    "ixcom/keepNet.qel.j2": frozenset({"keep_nets"}),
    "ixcom/stubConfig.j2": frozenset({"instance_stubs"}),
    "ixcom/ixcom_build.csh.j2": frozenset(
        {
            "emu_host",
            "et3confg",
            "boards",
            "libmaprc",
            "top",
            "clk_module",
            "clk_timescale",
            "vaelab_opts",
            "wipe_modules",
            "instance_stubs",
            "opts",
        }
    ),
    "ixcom/xrun_comp.csh.j2": frozenset({"opts", "cpp_files"}),
    "ixcom/sim.csh.j2": frozenset({"emu_host", "et3confg", "db_path", "opts", "run_tcl"}),
    "ixcom/sim_sw.csh.j2": frozenset({"db_path", "sw_opts", "sw_run_tcl"}),
    "ixcom/run.tcl.j2": frozenset(
        {
            "db_name",
            "db_path",
            "emu_host",
            "session_name",
            "runtime_options",
            "tdf_file",
            "tcl_file",
        }
    ),
    "ixcom/sw_run.tcl.j2": frozenset({"db_name", "sw_tcl_file"}),
}

TEMPLATES_WITH_ENV_HEADER: frozenset[str] = frozenset(
    {
        "ixcom/gen_clk.csh.j2",
        "ixcom/analysis_vlan.csh.j2",
        "ixcom/analysis_vhan.csh.j2",
        "ixcom/ixcom_build.csh.j2",
        "ixcom/xrun_comp.csh.j2",
        "ixcom/sim.csh.j2",
        "ixcom/sim_sw.csh.j2",
    }
)

TEMPLATE_REQUIRED_CONTEXT: dict[str, frozenset[str]] = {
    name: (vars_set | ENV_HEADER_VARS if name in TEMPLATES_WITH_ENV_HEADER else vars_set)
    for name, vars_set in TEMPLATE_OWN_VARS.items()
}


class RenderError(RuntimeError):
    """Raised when template loading, AST contract validation, or rendering fails."""


def _normalize_template_name(template_name: str) -> str:
    """Normalize template name to forward-slash relative path."""
    return template_name.replace("\\", "/")


def build_env_header_context(
    cfg: DbConfig, stage_name: str, workdir: Path | str | None = ""
) -> dict[str, Any]:
    """Build `_env_header.csh.j2` context strictly from `DbConfig` without reading `os.environ`."""
    if not isinstance(stage_name, str) or not stage_name.strip():
        raise RenderError("stage_name must be a non-empty string")
    if workdir is None:
        workdir_str = ""
    elif isinstance(workdir, Path):
        workdir_str = str(workdir) if workdir.parts else ""
    elif isinstance(workdir, str):
        workdir_str = workdir.strip()
    else:
        raise RenderError("workdir must be a Path, str, or None")
    return {
        "stage_name": stage_name.strip(),
        "db_name": cfg.database.name,
        "emu_root": str(cfg.env.emu_root),
        "env_vars": dict(cfg.env.vars),
        "setup_scripts": list(cfg.env.setup_scripts),
        "workdir": workdir_str,
    }


def validate_template_contracts(
    templates_dir: Path = DEFAULT_TEMPLATES_DIR,
) -> dict[str, frozenset[str]]:
    """Verify all `.j2` files under `templates_dir` match `TEMPLATE_SPEC.md` AST contracts."""
    if not templates_dir.is_dir():
        raise RenderError(f"Templates directory not found: {templates_dir}")

    discovered = {
        p.relative_to(templates_dir).as_posix() for p in sorted(templates_dir.rglob("*.j2"))
    }
    expected = set(TEMPLATE_OWN_VARS.keys())
    missing_files = sorted(expected - discovered)
    extra_files = sorted(discovered - expected)
    if missing_files or extra_files:
        parts: list[str] = []
        if missing_files:
            parts.append(f"missing: {', '.join(missing_files)}")
        if extra_files:
            parts.append(f"unexpected: {', '.join(extra_files)}")
        raise RenderError(f"Template set mismatch in {templates_dir} ({'; '.join(parts)})")

    env = Environment(loader=FileSystemLoader(str(templates_dir)))
    for rel_name in sorted(TEMPLATE_OWN_VARS):
        template_path = templates_dir / rel_name
        try:
            source = template_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise RenderError(f"Failed to read template '{rel_name}': {exc}") from exc
        try:
            ast = env.parse(source)
        except TemplateError as exc:
            raise RenderError(f"Failed to parse template '{rel_name}': {exc}") from exc

        actual_vars = frozenset(meta.find_undeclared_variables(ast))
        expected_vars = TEMPLATE_OWN_VARS[rel_name]
        if actual_vars != expected_vars:
            missing_vars = sorted(expected_vars - actual_vars)
            extra_vars = sorted(actual_vars - expected_vars)
            raise RenderError(
                f"AST variable contract mismatch for '{rel_name}': "
                f"missing={missing_vars}, unexpected={extra_vars}"
            )

        raw_refs = set(meta.find_referenced_templates(ast))
        if None in raw_refs:
            raise RenderError(f"Dynamic include/import is not allowed in template '{rel_name}'")
        actual_refs = {ref for ref in raw_refs if ref is not None}
        expected_refs = {ENV_HEADER_TEMPLATE} if rel_name in TEMPLATES_WITH_ENV_HEADER else set()
        if actual_refs != expected_refs:
            raise RenderError(
                f"AST include contract mismatch for '{rel_name}': "
                f"expected={sorted(expected_refs)}, actual={sorted(actual_refs)}"
            )

    return {rel_name: TEMPLATE_REQUIRED_CONTEXT[rel_name] for rel_name in sorted(TEMPLATE_OWN_VARS)}


class TemplateRenderer:
    """Strict Jinja2 renderer aligned with `TEMPLATE_SPEC.md`."""

    def __init__(
        self, templates_dir: Path = DEFAULT_TEMPLATES_DIR, *, strict_contracts: bool = True
    ) -> None:
        if not templates_dir.is_dir():
            raise RenderError(f"Templates directory not found: {templates_dir}")
        self.templates_dir = templates_dir
        self.strict_contracts = strict_contracts
        self.env = Environment(
            loader=FileSystemLoader(str(templates_dir)),
            undefined=StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
            keep_trailing_newline=True,
            autoescape=False,
        )

    def render_string(self, template_name: str, context: Mapping[str, Any]) -> str:
        """Validate contract keys (when enabled) and render `template_name` with `StrictUndefined`."""
        normalized = _normalize_template_name(template_name)
        if self.strict_contracts:
            expected_keys = TEMPLATE_REQUIRED_CONTEXT.get(normalized)
            if expected_keys is None:
                raise RenderError(f"Unknown template contract: '{normalized}'")
            provided_keys = set(context.keys())
            missing = sorted(expected_keys - provided_keys)
            unexpected = sorted(provided_keys - expected_keys)
            if missing or unexpected:
                parts: list[str] = []
                if missing:
                    parts.append(f"missing={missing}")
                if unexpected:
                    parts.append(f"unexpected={unexpected}")
                raise RenderError(
                    f"Context mismatch for template '{normalized}': {', '.join(parts)}"
                )

        try:
            template = self.env.get_template(normalized)
            return template.render(dict(context))
        except (TemplateNotFound, UndefinedError, TemplateError) as exc:
            raise RenderError(f"Failed to render template '{normalized}': {exc}") from exc

    def render_to_file(
        self,
        template_name: str,
        context: Mapping[str, Any],
        output_path: Path,
        *,
        executable: bool = False,
    ) -> Path:
        """Atomically render template content to `output_path` without leaving partial files."""
        rendered = self.render_string(template_name, context)
        tmp_path: Path | None = None
        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=output_path.parent,
                prefix=f".{output_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                fh.write(rendered)
            tmp_path.chmod(0o755 if executable else 0o644)
            os.replace(tmp_path, output_path)
        except OSError as exc:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise RenderError(f"Failed to write rendered output '{output_path}': {exc}") from exc
        return output_path
