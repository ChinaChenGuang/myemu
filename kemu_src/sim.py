"""M4 simulation orchestrator (`kemu sim`)."""

from __future__ import annotations

import os
import pwd
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from kemu_src.db_config import (
    ConfigError,
    DbConfig,
    _expand_vars,
    validate_for_command,
    validate_name,
)
from kemu_src.render import (
    DEFAULT_TEMPLATES_DIR,
    TemplateRenderer,
    build_env_header_context,
)
from kemu_src.runner import CommandExecutor, RunResult, run_script

SIM_SCRIPT_NAME = "sim.csh"
RUN_TCL_NAME = "run.tcl"
SIM_LOG_NAME = "sim.run.log"
SESSION_TIMESTAMP_FORMAT = "%m%d%H%M%S"


class SimError(RuntimeError):
    """Raised when simulation orchestration preconditions or directory setup fail."""


@dataclass(frozen=True)
class SimSummary:
    """Structured outcome of `kemu sim` across rendered artifacts and execution."""

    workdir: Path
    db_path: Path
    session: str
    gen_only: bool
    generated_files: tuple[Path, ...]
    run_result: RunResult


def _resolve_cli_path(cfg: DbConfig, raw_path: str | Path, field_name: str) -> Path:
    """Expand `${VAR}` and resolve a CLI path against `[env].emu_root`."""
    if not isinstance(raw_path, (str, Path)):
        raise ConfigError(f"{field_name} must be a path string")
    raw_str = str(raw_path).strip()
    if not raw_str:
        raise ConfigError(f"{field_name} must not be empty")
    expanded = _expand_vars(raw_str, cfg.env_table(), field_name).strip()
    if not expanded:
        raise ConfigError(f"{field_name} must not be empty")
    return cfg.resolve_path(expanded, field_name)


def resolve_sim_db_path(cfg: DbConfig, db_path: str | Path) -> Path:
    """Resolve CLI `--db-path` against `[env].emu_root`."""
    return _resolve_cli_path(cfg, db_path, "--db-path")


def resolve_sim_workdir(cfg: DbConfig, simdir: str | Path, session: str) -> Path:
    """Validate `--session` and resolve `<simdir>/<session>` against `[env].emu_root`."""
    validated_session = validate_name("--session", session)
    return _resolve_cli_path(cfg, simdir, "--simdir") / validated_session


def _ensure_workdir(workdir: Path) -> None:
    """Create simulation working directory if missing, failing closed on OSError."""
    try:
        workdir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SimError(f"Failed to prepare simulation directory '{workdir}': {exc}") from exc


def build_session_name(*, now: datetime | None = None) -> str:
    """Build `<username>_session_<MMDDHHMMSS>` without reading `os.environ`."""
    try:
        username = pwd.getpwuid(os.getuid()).pw_name
    except KeyError as exc:
        raise SimError(f"Failed to resolve current username for simulation session: {exc}") from exc
    timestamp = (now if now is not None else datetime.now()).strftime(SESSION_TIMESTAMP_FORMAT)
    return f"{username}_session_{timestamp}"


def run_sim(
    cfg: DbConfig,
    db_path: str | Path,
    simdir: str | Path,
    session: str,
    *,
    gen_only: bool = False,
    templates_dir: Path | None = None,
    executor: CommandExecutor | None = None,
    now: datetime | None = None,
) -> SimSummary:
    """Render `run.tcl` / `sim.csh` under `<simdir>/<session>` and execute `sim.csh`."""
    validate_for_command(cfg, "sim")
    resolved_db_path = resolve_sim_db_path(cfg, db_path)
    workdir = resolve_sim_workdir(cfg, simdir, session)
    machine = cfg.active_machine()
    session_name = build_session_name(now=now)

    _ensure_workdir(workdir)
    renderer = TemplateRenderer(templates_dir or DEFAULT_TEMPLATES_DIR)

    run_tcl = renderer.render_to_file(
        "ixcom/run.tcl.j2",
        {
            "db_name": cfg.database.name,
            "db_path": str(resolved_db_path),
            "emu_host": machine.host,
            "session_name": session_name,
            "runtime_options": list(cfg.sim.runtime_options),
            "tdf_file": cfg.sim.tdf_file,
            "tcl_file": cfg.sim.tcl_file,
        },
        workdir / RUN_TCL_NAME,
        executable=False,
    )

    sim_ctx = build_env_header_context(cfg, "sim", workdir)
    sim_ctx.update(
        {
            "emu_host": machine.host,
            "et3confg": machine.et3confg,
            "db_path": str(resolved_db_path),
            "opts": list(cfg.sim.opts),
            "run_tcl": RUN_TCL_NAME,
        }
    )
    sim_script = renderer.render_to_file(
        "ixcom/sim.csh.j2",
        sim_ctx,
        workdir / SIM_SCRIPT_NAME,
        executable=True,
    )

    result = run_script(
        sim_script,
        cfg.env,
        name="sim",
        cwd=workdir,
        log_path=workdir / SIM_LOG_NAME,
        job_name=f"{cfg.database.name}_sim_{session}",
        gen_only=gen_only,
        check=True,
        executor=executor,
    )
    return SimSummary(
        workdir=workdir,
        db_path=resolved_db_path,
        session=session,
        gen_only=gen_only,
        generated_files=(run_tcl, sim_script),
        run_result=result,
    )
