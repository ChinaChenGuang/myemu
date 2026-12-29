"""M4 simulation orchestrator (`kemu sim`)."""

from __future__ import annotations

import os
import pwd
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from kemu_src.db_config import (
    SIM_MODES,
    DbConfig,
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
SIM_SW_SCRIPT_NAME = "sim_sw.csh"
SW_RUN_TCL_NAME = "sw_run.tcl"
SIM_SW_LOG_NAME = "sim_sw.run.log"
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
    mode: str = "hw"


def resolve_sim_db_path(cfg: DbConfig, db_path: str | Path) -> Path:
    """Resolve CLI `--db-path` against the current working directory."""
    return cfg.resolve_cli_path(db_path, "--db-path")


def resolve_sim_workdir(cfg: DbConfig, simdir: str | Path, session: str) -> Path:
    """Validate `--session` and resolve `<simdir>/<session>` against the current working directory."""
    validated_session = validate_name("--session", session)
    return cfg.resolve_cli_path(simdir, "--simdir") / validated_session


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
    mode: str = "hw",
    gen_only: bool = False,
    templates_dir: Path | None = None,
    executor: CommandExecutor | None = None,
    now: datetime | None = None,
) -> SimSummary:
    """Render and execute SA hardware (`xeDebug`) or software (`xrun -R` on `hw_lib`) sim."""
    validate_for_command(cfg, "sim", sim_mode=mode)
    resolved_db_path = resolve_sim_db_path(cfg, db_path)
    workdir = resolve_sim_workdir(cfg, simdir, session)

    _ensure_workdir(workdir)
    renderer = TemplateRenderer(templates_dir or DEFAULT_TEMPLATES_DIR)

    if mode == "sw":
        sw_run_tcl = renderer.render_to_file(
            "ixcom/sw_run.tcl.j2",
            {
                "db_name": cfg.database.name,
                "sw_tcl_file": cfg.sim.sw_tcl_file,
            },
            workdir / SW_RUN_TCL_NAME,
            executable=False,
        )
        sim_sw_ctx = build_env_header_context(cfg, "sim_sw", workdir)
        sim_sw_ctx.update(
            {
                "db_path": str(resolved_db_path),
                "sw_opts": list(cfg.sim.sw_opts),
                "sw_run_tcl": SW_RUN_TCL_NAME,
            }
        )
        sim_sw_script = renderer.render_to_file(
            "ixcom/sim_sw.csh.j2",
            sim_sw_ctx,
            workdir / SIM_SW_SCRIPT_NAME,
            executable=True,
        )
        result = run_script(
            sim_sw_script,
            cfg.env,
            name="sim_sw",
            cwd=workdir,
            log_path=workdir / SIM_SW_LOG_NAME,
            job_name=f"{cfg.database.name}_sim_sw_{session}",
            gen_only=gen_only,
            check=True,
            interactive=True,
            executor=executor,
        )
        return SimSummary(
            workdir=workdir,
            db_path=resolved_db_path,
            session=session,
            gen_only=gen_only,
            generated_files=(sw_run_tcl, sim_sw_script),
            run_result=result,
            mode=mode,
        )

    machine = cfg.active_machine()
    session_name = build_session_name(now=now)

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
        interactive=True,
        executor=executor,
    )
    return SimSummary(
        workdir=workdir,
        db_path=resolved_db_path,
        session=session,
        gen_only=gen_only,
        generated_files=(run_tcl, sim_script),
        run_result=result,
        mode=mode,
    )
