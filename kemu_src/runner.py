"""tcsh script execution, ThreadPoolExecutor concurrency, and global LSF scheduling."""

from __future__ import annotations

import os.path
import shlex
import subprocess
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from kemu_src.db_config import EnvSection

CommandExecutor = Callable[[list[str], Path | None, Path | None], int]

INTERACTIVE_BSUB_FLAGS = frozenset({"-I", "-Is", "-Ip"})
SYNC_BSUB_FLAGS = INTERACTIVE_BSUB_FLAGS | frozenset({"-K"})


class RunError(RuntimeError):
    """Raised when command construction, script execution, or parallel batch execution fails."""

    def __init__(self, message: str, *, failures: tuple[RunResult, ...] = ()) -> None:
        super().__init__(message)
        self.failures = failures


@dataclass(frozen=True)
class RunTask:
    """Single script execution unit for `run_parallel`."""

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
    """Build local `tcsh` or LSF `bsub` command argv from `[env]` without `shell=True`."""
    if not env_cfg.bsub:
        return ["tcsh", str(script_path)]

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
    cmd.extend(["tcsh", str(script_path)])
    return cmd


def _exec_command(cmd: list[str], cwd: Path | None, capture_log: Path | None) -> int:
    """Execute `cmd` via `subprocess.run` without reading external env vars or invoking a shell."""
    if capture_log is not None:
        capture_log.parent.mkdir(parents=True, exist_ok=True)
        with capture_log.open("w", encoding="utf-8", newline="\n") as fh:
            proc = subprocess.run(cmd, cwd=cwd, stdout=fh, stderr=subprocess.STDOUT, check=False)
            return proc.returncode
    proc = subprocess.run(cmd, cwd=cwd, check=False)
    return proc.returncode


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
    executor: CommandExecutor | None = None,
) -> RunResult:
    """Execute one tcsh script locally or via LSF `bsub`, or return skipped result under `--gen-only`."""
    resolved_cwd = _resolve_run_path(cwd, None) if cwd is not None else None
    resolved_script = _resolve_run_path(script_path, resolved_cwd)
    resolved_log = _resolve_run_path(log_path, resolved_cwd) if log_path is not None else None

    task_name = name or resolved_script.stem

    def _fail_result(command: tuple[str, ...]) -> RunResult:
        return RunResult(
            name=task_name,
            script_path=resolved_script,
            command=command,
            returncode=-1,
            log_path=resolved_log,
            skipped=False,
        )

    try:
        cmd = build_exec_command(resolved_script, env_cfg, job_name=job_name, log_path=resolved_log)
    except RunError as exc:
        raise RunError(str(exc), failures=(_fail_result(()),)) from exc

    if gen_only:
        return RunResult(
            name=task_name,
            script_path=resolved_script,
            command=tuple(cmd),
            returncode=0,
            log_path=resolved_log,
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
    lsf_owns_log = env_cfg.bsub and resolved_log is not None and "-oo" in cmd
    if lsf_owns_log and resolved_log is not None:
        try:
            resolved_log.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RunError(
                f"Failed to prepare log directory '{resolved_log.parent}' for '{task_name}': {exc}",
                failures=(_fail_result(tuple(cmd)),),
            ) from exc
        capture_log: Path | None = None
    else:
        capture_log = resolved_log

    active_executor = executor or _exec_command
    try:
        rc = active_executor(cmd, resolved_cwd, capture_log)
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
        log_path=resolved_log,
        skipped=False,
    )
    if check and rc != 0:
        raise RunError(
            f"Task '{task_name}' exited with status {rc}",
            failures=(result,),
        )
    return result


def run_parallel(
    tasks: Sequence[RunTask],
    env_cfg: EnvSection,
    *,
    max_workers: int = 4,
    gen_only: bool = False,
    executor: CommandExecutor | None = None,
) -> list[RunResult]:
    """Execute independent scripts concurrently via `ThreadPoolExecutor` while preserving task order."""
    if isinstance(max_workers, bool) or not isinstance(max_workers, int) or max_workers < 1:
        raise RunError("max_workers must be an integer >= 1")
    if not tasks:
        return []

    seen_names: set[str] = set()
    seen_logs: set[Path] = set()
    prepared: list[tuple[RunTask, Path | None, Path, Path | None, str]] = []
    for task in tasks:
        resolved_cwd = _resolve_run_path(task.cwd, None) if task.cwd is not None else None
        resolved_script = _resolve_run_path(task.script_path, resolved_cwd)
        task_name = task.name or resolved_script.stem
        if task_name in seen_names:
            raise RunError(f"Duplicate task name in run_parallel: '{task_name}'")
        seen_names.add(task_name)
        resolved_log = _resolve_run_path(task.log_path, resolved_cwd) if task.log_path is not None else None
        if resolved_log is not None:
            if resolved_log in seen_logs:
                raise RunError(f"Duplicate log_path in run_parallel: '{resolved_log}'")
            seen_logs.add(resolved_log)
        prepared.append((task, resolved_cwd, resolved_script, resolved_log, task_name))

    if gen_only:
        return [
            run_script(
                resolved_script,
                env_cfg,
                name=task_name,
                cwd=resolved_cwd,
                log_path=resolved_log,
                job_name=task.job_name,
                gen_only=True,
                check=False,
                executor=executor,
            )
            for task, resolved_cwd, resolved_script, resolved_log, task_name in prepared
        ]

    def _run_one(item: tuple[RunTask, Path | None, Path, Path | None, str]) -> tuple[RunResult | None, str | None]:
        task, resolved_cwd, resolved_script, resolved_log, task_name = item
        try:
            res = run_script(
                resolved_script,
                env_cfg,
                name=task_name,
                cwd=resolved_cwd,
                log_path=resolved_log,
                job_name=task.job_name,
                gen_only=False,
                check=False,
                executor=executor,
            )
            return res, None
        except RunError as exc:
            err_result = (
                exc.failures[0]
                if exc.failures
                else RunResult(
                    name=task_name,
                    script_path=resolved_script,
                    command=(),
                    returncode=-1,
                    log_path=resolved_log,
                    skipped=False,
                )
            )
            return err_result, str(exc)

    results: list[RunResult] = []
    failed_results: list[RunResult] = []
    failure_msgs: list[str] = []

    worker_count = min(max_workers, len(prepared))
    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        futures = [pool.submit(_run_one, item) for item in prepared]
        for fut in futures:
            res, err_msg = fut.result()
            assert res is not None
            results.append(res)
            if err_msg is not None:
                failed_results.append(res)
                failure_msgs.append(f"{res.name} ({err_msg})")
            elif res.returncode != 0:
                failed_results.append(res)
                failure_msgs.append(f"{res.name} (exit {res.returncode})")

    if failed_results:
        raise RunError(
            f"{len(failed_results)} parallel task(s) failed: {'; '.join(failure_msgs)}",
            failures=tuple(failed_results),
        )

    return results
