"""tcsh -f script execution and global LSF scheduling."""

from __future__ import annotations

import io
import os
import re
import shlex
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from kemu_src.db_config import EnvSection

CommandExecutor = Callable[[list[str], Path | None, Path | None], int]

INTERACTIVE_BSUB_FLAGS = frozenset({"-I", "-Is", "-Ip"})
SYNC_BSUB_FLAGS = INTERACTIVE_BSUB_FLAGS | frozenset({"-K"})
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ACTIVE_PROCS_LOCK = threading.Lock()
_ACTIVE_PROCS: dict[int, tuple[subprocess.Popen[bytes], int | None]] = {}


class RunError(RuntimeError):
    """Raised when command construction or tcsh/LSF script execution fails."""

    def __init__(self, message: str, *, failures: tuple[RunResult, ...] = ()) -> None:
        super().__init__(message)
        self.failures = failures


@dataclass(frozen=True)
class RunTask:
    """Single script execution unit for grouped concurrent scheduling."""

    name: str
    script_path: Path
    cwd: Path | None = None
    log_path: Path | None = None
    job_name: str = ""


@dataclass(frozen=True)
class RunResult:
    """Captured execution outcome for a rendered tcsh script."""

    name: str
    script_path: Path
    command: tuple[str, ...]
    returncode: int
    log_path: Path | None = None
    skipped: bool = False


def _parse_bsub_opts(raw_opts: Sequence[str], queues: Sequence[str]) -> list[str]:
    """Tokenize `[env].bsub_opts` with `shlex.split` and validate LSF flag compatibility."""
    parsed: list[str] = []
    for idx, raw in enumerate(raw_opts):
        if not raw.strip():
            raise RunError(f"[env].bsub_opts[{idx}] must not be empty")
        try:
            tokens = shlex.split(raw)
        except ValueError as exc:
            raise RunError(f"Invalid quoting in [env].bsub_opts[{idx}] ('{raw}'): {exc}") from exc
        if not tokens or any(not token.strip() for token in tokens):
            raise RunError(f"[env].bsub_opts[{idx}] must not contain empty tokens")
        parsed.extend(tokens)

    if queues and "-q" in parsed:
        raise RunError("Do not specify '-q' in [env].bsub_opts when [env].queues is set")

    parsed_set = set(parsed)
    if "-K" in parsed_set and (parsed_set & INTERACTIVE_BSUB_FLAGS):
        raise RunError("Cannot combine '-K' with interactive LSF flags (-I/-Is/-Ip)")

    return parsed


def build_exec_command(
    script_path: Path,
    env_cfg: EnvSection,
    *,
    job_name: str = "",
    log_path: Path | None = None,
) -> list[str]:
    """Build local `tcsh -f` or LSF `bsub` command argv from `[env]` without `shell=True`."""
    if not env_cfg.bsub:
        return ["tcsh", "-f", str(script_path)]

    parsed_opts = _parse_bsub_opts(env_cfg.bsub_opts, env_cfg.queues)
    for idx, queue in enumerate(env_cfg.queues):
        if not queue or any(ch.isspace() for ch in queue):
            raise RunError(f"[env].queues[{idx}] ('{queue}') must be non-empty without whitespace")

    parsed_set = set(parsed_opts)
    if job_name and "-J" in parsed_set:
        raise RunError("Do not specify '-J' in [env].bsub_opts when job_name is set")
    if log_path is not None and (parsed_set & {"-o", "-oo"}):
        raise RunError("Do not specify '-o' or '-oo' in [env].bsub_opts when log_path is set")
    cmd = ["bsub"]
    if not (parsed_set & SYNC_BSUB_FLAGS):
        cmd.append("-K")
    if env_cfg.queues:
        cmd.extend(["-q", " ".join(env_cfg.queues)])
    if job_name:
        cmd.extend(["-J", job_name])
    if log_path is not None and not (parsed_set & INTERACTIVE_BSUB_FLAGS):
        cmd.extend(["-oo", str(log_path)])
    cmd.extend(parsed_opts)
    cmd.extend(["tcsh", "-f", str(script_path)])
    return cmd


def strip_ansi(text: str) -> str:
    """Remove ANSI CSI escape sequences (e.g. `\\x1b[0m`) from tool output."""
    return ANSI_ESCAPE_RE.sub("", text)


def _pgrp_alive(pgid: int) -> bool:
    """Return True while at least one process in process group `pgid` still exists."""
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _target_alive(proc: subprocess.Popen[bytes], pgid: int | None) -> bool:
    """Reap `proc` if exited and check whether the child or its process group is still alive."""
    leader_alive = proc.poll() is None
    if pgid is not None:
        return leader_alive or _pgrp_alive(pgid)
    return leader_alive


def _signal_target(proc: subprocess.Popen[bytes], pgid: int | None, *, sig: int) -> None:
    """Send `sig` to a process group (even if the group leader already exited) or single child."""
    try:
        if pgid is not None:
            os.killpg(pgid, sig)
        elif proc.poll() is None:
            proc.send_signal(sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def terminate_active_processes(*, grace_seconds: float = 0.5) -> None:
    """Terminate all active child process groups (`SIGTERM`, then `SIGKILL` after grace period)."""
    with _ACTIVE_PROCS_LOCK:
        active = list(_ACTIVE_PROCS.values())
    if not active:
        return
    for proc, pgid in active:
        _signal_target(proc, pgid, sig=signal.SIGTERM)
    deadline = time.monotonic() + max(0.0, grace_seconds)
    while time.monotonic() < deadline:
        if not any(_target_alive(proc, pgid) for proc, pgid in active):
            break
        time.sleep(0.02)
    for proc, pgid in active:
        if _target_alive(proc, pgid):
            _signal_target(proc, pgid, sig=signal.SIGKILL)


def _exec_command(
    cmd: list[str],
    cwd: Path | None,
    capture_log: Path | None,
    *,
    interactive: bool = False,
) -> int:
    """Execute `cmd` via `Popen`, stripping ANSI from captured logs and isolating process groups."""
    is_interactive = interactive or bool(set(cmd) & INTERACTIVE_BSUB_FLAGS)
    use_pgrp = not is_interactive
    popen_kwargs: dict[str, object] = {"cwd": cwd}
    if use_pgrp:
        popen_kwargs["stdin"] = subprocess.DEVNULL
        popen_kwargs["process_group"] = 0

    if capture_log is not None:
        capture_log.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            **popen_kwargs,
        )
    else:
        proc = subprocess.Popen(cmd, **popen_kwargs)

    pgid = proc.pid if use_pgrp else None
    with _ACTIVE_PROCS_LOCK:
        _ACTIVE_PROCS[proc.pid] = (proc, pgid)
    try:
        if capture_log is not None:
            assert proc.stdout is not None
            with capture_log.open("w", encoding="utf-8", newline="\n") as fh:
                with io.TextIOWrapper(
                    proc.stdout, encoding="utf-8", errors="replace", newline=""
                ) as reader:
                    for raw_line in reader:
                        cleaned = strip_ansi(raw_line).replace("\r\n", "\n").replace("\r", "\n")
                        fh.write(cleaned)
                        fh.flush()
        return proc.wait()
    except BaseException:
        _signal_target(proc, pgid, sig=signal.SIGTERM)
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            if not _target_alive(proc, pgid):
                break
            time.sleep(0.02)
        if _target_alive(proc, pgid):
            _signal_target(proc, pgid, sig=signal.SIGKILL)
        proc.wait()
        raise
    finally:
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
        with _ACTIVE_PROCS_LOCK:
            _ACTIVE_PROCS.pop(proc.pid, None)


def _resolve_run_path(path: Path, base: Path | None) -> Path:
    """Resolve `path` against `base` (or process cwd) into a normalized absolute `Path`."""
    if path.is_absolute():
        return Path(os.path.normpath(str(path)))
    anchor = base if base is not None else Path.cwd()
    if not anchor.is_absolute():
        anchor = Path.cwd() / anchor
    return Path(os.path.normpath(str(anchor / path)))


def run_script(
    script_path: Path,
    env_cfg: EnvSection,
    *,
    name: str = "",
    cwd: Path | None = None,
    log_path: Path | None = None,
    job_name: str = "",
    gen_only: bool = False,
    check: bool = True,
    interactive: bool = False,
    executor: CommandExecutor | None = None,
) -> RunResult:
    """Execute one tcsh script locally or via LSF `bsub`, or return skipped result under `--gen-only`."""
    resolved_cwd = _resolve_run_path(cwd, None) if cwd is not None else None
    resolved_script = _resolve_run_path(script_path, resolved_cwd)
    resolved_log = _resolve_run_path(log_path, resolved_cwd) if log_path is not None else None
    effective_log = resolved_log

    task_name = name or resolved_script.stem

    def _fail_result(command: tuple[str, ...]) -> RunResult:
        return RunResult(
            name=task_name,
            script_path=resolved_script,
            command=command,
            returncode=-1,
            log_path=effective_log,
            skipped=False,
        )

    try:
        cmd = build_exec_command(resolved_script, env_cfg, job_name=job_name, log_path=resolved_log)
    except RunError as exc:
        raise RunError(str(exc), failures=(_fail_result(()),)) from exc

    is_direct_terminal = interactive and (
        not env_cfg.bsub or bool(set(cmd) & INTERACTIVE_BSUB_FLAGS)
    )
    effective_log = None if is_direct_terminal else resolved_log

    if gen_only:
        return RunResult(
            name=task_name,
            script_path=resolved_script,
            command=tuple(cmd),
            returncode=0,
            log_path=effective_log,
            skipped=True,
        )

    if resolved_cwd is not None and not resolved_cwd.is_dir():
        raise RunError(
            f"Working directory not found: {resolved_cwd}",
            failures=(_fail_result(tuple(cmd)),),
        )
    if not resolved_script.is_file():
        raise RunError(
            f"Script not found: {resolved_script}",
            failures=(_fail_result(tuple(cmd)),),
        )

    # Let LSF batch `-oo` own the log file directly to avoid concurrent double-write races.
    lsf_owns_log = env_cfg.bsub and effective_log is not None and "-oo" in cmd
    if is_direct_terminal:
        capture_log: Path | None = None
    elif lsf_owns_log and effective_log is not None:
        try:
            effective_log.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RunError(
                f"Failed to prepare log directory '{effective_log.parent}' for '{task_name}': {exc}",
                failures=(_fail_result(tuple(cmd)),),
            ) from exc
        capture_log = None
    else:
        capture_log = effective_log

    try:
        if executor is not None:
            rc = executor(cmd, resolved_cwd, capture_log)
        else:
            rc = _exec_command(
                cmd,
                resolved_cwd,
                capture_log,
                interactive=is_direct_terminal,
            )
    except OSError as exc:
        raise RunError(
            f"Failed to launch '{task_name}' ({cmd[0]}): {exc}",
            failures=(_fail_result(tuple(cmd)),),
        ) from exc

    result = RunResult(
        name=task_name,
        script_path=resolved_script,
        command=tuple(cmd),
        returncode=rc,
        log_path=effective_log,
        skipped=False,
    )
    if check and rc != 0:
        log_hint = f" (log: {effective_log})" if effective_log is not None else ""
        raise RunError(
            f"Task '{task_name}' exited with status {rc}{log_hint}",
            failures=(result,),
        )
    return result
