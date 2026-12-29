"""M3 build orchestrator (`kemu build --act analysis|ixcom|xrun|all|<stages>`)."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from kemu_src.db_config import (
    AnalysisModule,
    ConfigError,
    DbConfig,
    EnvSection,
    parse_build_actions,
    validate_for_command,
)
from kemu_src.render import (
    DEFAULT_TEMPLATES_DIR,
    TemplateRenderer,
    build_env_header_context,
)
from kemu_src.runner import (
    CommandExecutor,
    RunError,
    RunResult,
    RunTask,
    run_script,
    terminate_active_processes,
)

LIBMAPRC_FILENAME = "libmap.rc"
CLK_MODULE_NAME = "ixcom_clks"
CLK_TIMESCALE = "1ps/1ps"
CLK_SOURCE_FILE = "./ixcom_clks.sv"


class BuildError(RuntimeError):
    """Raised when build orchestration preconditions or stage operations fail."""


@dataclass(frozen=True)
class BuildSummary:
    """Structured outcome of `kemu build` across rendered artifacts and runs."""

    workdir: Path
    action: str
    gen_only: bool
    generated_files: tuple[Path, ...]
    run_results: tuple[RunResult, ...]


def resolve_build_workdir(cfg: DbConfig, comdir: str | Path) -> Path:
    """Resolve `<comdir>/<database.name>` against the current working directory."""
    return cfg.resolve_cli_path(comdir, "--comdir") / cfg.database.name


def _ensure_workdir(workdir: Path) -> None:
    """Create build working directory if missing, failing closed on OSError."""
    try:
        workdir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BuildError(f"Failed to prepare build directory '{workdir}': {exc}") from exc


def _remove_stale_file(path: Path) -> None:
    """Delete stale optional QEL/stub file so `ixcom` cannot silently load old configs."""
    try:
        path.unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise BuildError(f"Failed to remove stale build artifact '{path}': {exc}") from exc


def _collect_worklibs(
    modules: Sequence[AnalysisModule],
    *,
    include_clocks_lib: bool = False,
) -> list[dict[str, str]]:
    """Deduplicate logical worklibs in first-seen order for `libmap.rc`."""
    seen: set[str] = set()
    worklibs: list[dict[str, str]] = []
    for mod in modules:
        if mod.worklib in seen:
            continue
        seen.add(mod.worklib)
        worklibs.append({"name": mod.worklib, "path": f"./WORK/{mod.worklib}"})
    if include_clocks_lib and CLK_MODULE_NAME not in seen:
        worklibs.append({"name": CLK_MODULE_NAME, "path": f"./WORK/{CLK_MODULE_NAME}"})
    return worklibs


def _run_worklib_groups(
    groups: Sequence[Sequence[RunTask]],
    env_cfg: EnvSection,
    *,
    max_workers: int,
    gen_only: bool,
    executor: CommandExecutor | None = None,
) -> list[RunResult]:
    """Run distinct worklib groups concurrently while keeping tasks within one worklib serial."""
    if isinstance(max_workers, bool) or not isinstance(max_workers, int) or max_workers < 1:
        raise BuildError("max_workers must be an integer >= 1")
    if not groups:
        return []

    if gen_only:
        skipped: list[RunResult] = []
        for group in groups:
            for task in group:
                skipped.append(
                    run_script(
                        task.script_path,
                        env_cfg,
                        name=task.name,
                        cwd=task.cwd,
                        log_path=task.log_path,
                        job_name=task.job_name,
                        gen_only=True,
                        check=False,
                        executor=executor,
                    )
                )
        return skipped

    cancel_event = threading.Event()

    def _run_group(
        group: Sequence[RunTask],
    ) -> tuple[list[RunResult], list[RunResult], list[str]]:
        group_results: list[RunResult] = []
        group_failures: list[RunResult] = []
        group_msgs: list[str] = []
        for task in group:
            if cancel_event.is_set():
                break
            try:
                res = run_script(
                    task.script_path,
                    env_cfg,
                    name=task.name,
                    cwd=task.cwd,
                    log_path=task.log_path,
                    job_name=task.job_name,
                    gen_only=False,
                    check=False,
                    executor=executor,
                )
            except RunError as exc:
                err_result = (
                    exc.failures[0]
                    if exc.failures
                    else RunResult(
                        name=task.name or task.script_path.stem,
                        script_path=task.script_path,
                        command=(),
                        returncode=-1,
                        log_path=task.log_path,
                        skipped=False,
                    )
                )
                group_results.append(err_result)
                group_failures.append(err_result)
                group_msgs.append(f"{err_result.name} ({exc})")
                # Stop later tasks sharing the same worklib directory once an earlier compile fails.
                break

            group_results.append(res)
            if cancel_event.is_set():
                break
            if res.returncode != 0:
                group_failures.append(res)
                log_suffix = f", log={res.log_path}" if res.log_path is not None else ""
                group_msgs.append(f"{res.name} (exit {res.returncode}{log_suffix})")
                break
        return group_results, group_failures, group_msgs

    all_results: list[RunResult] = []
    all_failures: list[RunResult] = []
    all_msgs: list[str] = []

    worker_count = min(max_workers, len(groups))
    pool = ThreadPoolExecutor(max_workers=worker_count)
    interrupted = False
    try:
        futures = [pool.submit(_run_group, group) for group in groups]
        for fut in futures:
            group_results, group_failures, group_msgs = fut.result()
            all_results.extend(group_results)
            all_failures.extend(group_failures)
            all_msgs.extend(group_msgs)
    except KeyboardInterrupt:
        interrupted = True
        cancel_event.set()
        pool.shutdown(wait=False, cancel_futures=True)
        terminate_active_processes()
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=interrupted)

    if all_failures:
        raise RunError(
            f"{len(all_failures)} analysis task(s) failed: {'; '.join(all_msgs)}",
            failures=tuple(all_failures),
        )

    return all_results


def _render_vlan_task(
    cfg: DbConfig,
    workdir: Path,
    renderer: TemplateRenderer,
    *,
    module_name: str,
    worklib: str,
    define_list: list[str],
    opts: list[str],
    filelists: list[str],
    extra_sources: list[str],
) -> tuple[Path, RunTask]:
    """Render one `vlan` script and build its scheduling `RunTask`."""
    vlan_ctx = build_env_header_context(cfg, f"analysis_{module_name}_vlan", workdir)
    vlan_ctx.update(
        {
            "module_name": module_name,
            "worklib": worklib,
            "libmaprc": LIBMAPRC_FILENAME,
            "define_list": define_list,
            "opts": opts,
            "filelists": filelists,
            "extra_sources": extra_sources,
        }
    )
    vlan_script = renderer.render_to_file(
        "ixcom/analysis_vlan.csh.j2",
        vlan_ctx,
        workdir / f"analysis_{module_name}_vlan.csh",
        executable=True,
    )
    task = RunTask(
        name=f"analysis_{module_name}_vlan",
        script_path=vlan_script,
        cwd=workdir,
        log_path=workdir / f"analysis_{module_name}_vlan.run.log",
        job_name=f"{cfg.database.name}_{module_name}_vlan",
    )
    return vlan_script, task


def run_analysis_stage(
    cfg: DbConfig,
    workdir: Path,
    renderer: TemplateRenderer,
    *,
    gen_only: bool = False,
    executor: CommandExecutor | None = None,
) -> tuple[list[Path], list[RunResult]]:
    """Render `libmap.rc`, optional `gen_clk.csh` + `ixcom_clks` lib, and `vhan`/`vlan` scripts."""
    modules = cfg.analysis.modules
    if not modules:
        raise BuildError("At least one [[analysis.module]] is required for analysis")

    has_clocks = bool(cfg.ixcom.clocks_qel)
    if has_clocks:
        for mod in modules:
            if mod.name == CLK_MODULE_NAME or mod.worklib == CLK_MODULE_NAME:
                raise BuildError(
                    f"Reserved clock module/worklib name '{CLK_MODULE_NAME}' cannot be used by "
                    "[[analysis.module]] when [ixcom].clocks_qel is configured"
                )

    _ensure_workdir(workdir)
    generated: list[Path] = []
    results: list[RunResult] = []

    libmap_path = renderer.render_to_file(
        "ixcom/libmaprc.j2",
        {
            "default_libmaprc": cfg.analysis.default_libmaprc,
            "worklibs": _collect_worklibs(modules, include_clocks_lib=has_clocks),
        },
        workdir / LIBMAPRC_FILENAME,
        executable=False,
    )
    generated.append(libmap_path)

    if has_clocks:
        gen_clk_ctx = build_env_header_context(cfg, "gen_clk", workdir)
        gen_clk_ctx.update(
            {
                "clocks_qel": cfg.ixcom.clocks_qel,
                "clk_module": CLK_MODULE_NAME,
                "clk_timescale": CLK_TIMESCALE,
                "clk_hierarchy": f"{cfg.database.top}.",
            }
        )
        gen_clk_script = renderer.render_to_file(
            "ixcom/gen_clk.csh.j2",
            gen_clk_ctx,
            workdir / "gen_clk.csh",
            executable=True,
        )
        generated.append(gen_clk_script)
        clk_result = run_script(
            gen_clk_script,
            cfg.env,
            name="gen_clk",
            cwd=workdir,
            log_path=workdir / "gen_clk.run.log",
            job_name=f"{cfg.database.name}_gen_clk",
            gen_only=gen_only,
            check=True,
            executor=executor,
        )
        results.append(clk_result)

    grouped_tasks: dict[str, list[RunTask]] = {}
    for mod in modules:
        for field_name, filelists in (
            ("vhdl_filelist", mod.vhdl_filelist),
            ("verilog_filelist", mod.verilog_filelist),
        ):
            for entry in filelists:
                if (
                    not entry
                    or entry.rstrip() != entry
                    or entry.endswith(("/", "\\"))
                    or not (Path(entry).name.endswith(".f") and Path(entry).name != ".f")
                ):
                    raise BuildError(
                        f"Module '{mod.name}'.{field_name} must only contain '*.f' filelist paths "
                        f"(got '{entry}')"
                    )
        bucket = grouped_tasks.setdefault(mod.worklib, [])
        if mod.vhdl_filelist:
            if len(mod.vhdl_filelist) > 1:
                raise BuildError(
                    f"Module '{mod.name}' has {len(mod.vhdl_filelist)} vhdl_filelist entries; "
                    "each vhan invocation targets a single -work library "
                    "(define one [[analysis.module]] per VHDL worklib)"
                )
            vhan_ctx = build_env_header_context(cfg, f"analysis_{mod.name}_vhan", workdir)
            vhan_ctx.update(
                {
                    "module_name": mod.name,
                    "worklib": mod.worklib,
                    "libmaprc": LIBMAPRC_FILENAME,
                    "opts": [*cfg.analysis.vhdl_opts, *mod.vhdl_opts],
                    "filelists": list(mod.vhdl_filelist),
                }
            )
            vhan_script = renderer.render_to_file(
                "ixcom/analysis_vhan.csh.j2",
                vhan_ctx,
                workdir / f"analysis_{mod.name}_vhan.csh",
                executable=True,
            )
            generated.append(vhan_script)
            bucket.append(
                RunTask(
                    name=f"analysis_{mod.name}_vhan",
                    script_path=vhan_script,
                    cwd=workdir,
                    log_path=workdir / f"analysis_{mod.name}_vhan.run.log",
                    job_name=f"{cfg.database.name}_{mod.name}_vhan",
                )
            )

        if mod.verilog_filelist:
            vlan_script, vlan_task = _render_vlan_task(
                cfg,
                workdir,
                renderer,
                module_name=mod.name,
                worklib=mod.worklib,
                define_list=[*cfg.analysis.define_list, *mod.define_list],
                opts=[*cfg.analysis.vlog_opts, *mod.vlog_opts],
                filelists=list(mod.verilog_filelist),
                extra_sources=[],
            )
            generated.append(vlan_script)
            bucket.append(vlan_task)

    if has_clocks:
        clk_vlan_script, clk_vlan_task = _render_vlan_task(
            cfg,
            workdir,
            renderer,
            module_name=CLK_MODULE_NAME,
            worklib=CLK_MODULE_NAME,
            define_list=list(cfg.analysis.define_list),
            opts=list(cfg.analysis.vlog_opts),
            filelists=[],
            extra_sources=[CLK_SOURCE_FILE],
        )
        generated.append(clk_vlan_script)
        grouped_tasks.setdefault(CLK_MODULE_NAME, []).append(clk_vlan_task)

    worklib_groups = [group for group in grouped_tasks.values() if group]
    results.extend(
        _run_worklib_groups(
            worklib_groups,
            cfg.env,
            max_workers=cfg.analysis.max_workers,
            gen_only=gen_only,
            executor=executor,
        )
    )
    return generated, results


def run_ixcom_stage(
    cfg: DbConfig,
    workdir: Path,
    renderer: TemplateRenderer,
    *,
    gen_only: bool = False,
    executor: CommandExecutor | None = None,
) -> tuple[list[Path], list[RunResult]]:
    """Render optional QEL/stub artifacts (cleaning stale ones), `ixcom_build.csh`, and run."""
    _ensure_workdir(workdir)
    machine = cfg.active_machine()
    generated: list[Path] = []

    tie_path = workdir / "tieNet.qel"
    if cfg.ixcom.tie_nets:
        generated.append(
            renderer.render_to_file(
                "ixcom/tieNet.qel.j2",
                {"tie_nets": [list(pair) for pair in cfg.ixcom.tie_nets]},
                tie_path,
                executable=False,
            )
        )
    else:
        _remove_stale_file(tie_path)

    keep_path = workdir / "keepNet.qel"
    if cfg.ixcom.keep_nets:
        generated.append(
            renderer.render_to_file(
                "ixcom/keepNet.qel.j2",
                {"keep_nets": list(cfg.ixcom.keep_nets)},
                keep_path,
                executable=False,
            )
        )
    else:
        _remove_stale_file(keep_path)

    compiler_opts_path = workdir / "compilerOptions.qel"
    if cfg.ixcom.compiler_options or cfg.ixcom.tie_nets or cfg.ixcom.keep_nets:
        generated.append(
            renderer.render_to_file(
                "ixcom/compilerOptions.qel.j2",
                {
                    "compiler_options": list(cfg.ixcom.compiler_options),
                    "tie_nets": [list(pair) for pair in cfg.ixcom.tie_nets],
                    "keep_nets": list(cfg.ixcom.keep_nets),
                },
                compiler_opts_path,
                executable=False,
            )
        )
    else:
        _remove_stale_file(compiler_opts_path)

    stub_path = workdir / "stubConfig"
    if cfg.ixcom.instance_stubs:
        generated.append(
            renderer.render_to_file(
                "ixcom/stubConfig.j2",
                {"instance_stubs": list(cfg.ixcom.instance_stubs)},
                stub_path,
                executable=False,
            )
        )
    else:
        _remove_stale_file(stub_path)

    ixcom_ctx = build_env_header_context(cfg, "ixcom_build", workdir)
    ixcom_ctx.update(
        {
            "emu_host": machine.host,
            "et3confg": machine.et3confg,
            "boards": cfg.ixcom.boards,
            "libmaprc": LIBMAPRC_FILENAME,
            "top": cfg.database.top,
            "clk_module": CLK_MODULE_NAME if cfg.ixcom.clocks_qel else "",
            "clk_timescale": CLK_TIMESCALE if cfg.ixcom.clocks_qel else "",
            "vaelab_opts": list(cfg.ixcom.vaelab_opts),
            "wipe_modules": list(cfg.ixcom.wipe_modules),
            "instance_stubs": list(cfg.ixcom.instance_stubs),
            "opts": list(cfg.ixcom.opts),
        }
    )
    ixcom_script = renderer.render_to_file(
        "ixcom/ixcom_build.csh.j2",
        ixcom_ctx,
        workdir / "ixcom_build.csh",
        executable=True,
    )
    generated.append(ixcom_script)

    result = run_script(
        ixcom_script,
        cfg.env,
        name="ixcom_build",
        cwd=workdir,
        log_path=workdir / "ixcom_build.run.log",
        job_name=f"{cfg.database.name}_ixcom",
        gen_only=gen_only,
        check=True,
        executor=executor,
    )
    return generated, [result]


def run_xrun_stage(
    cfg: DbConfig,
    workdir: Path,
    renderer: TemplateRenderer,
    *,
    gen_only: bool = False,
    executor: CommandExecutor | None = None,
) -> tuple[list[Path], list[RunResult]]:
    """Render `xrun_comp.csh` for SA software elaboration and execute it."""
    _ensure_workdir(workdir)
    xrun_ctx = build_env_header_context(cfg, "xrun_comp", workdir)
    xrun_ctx.update(
        {
            "opts": list(cfg.xrun.opts),
            "cpp_files": list(cfg.xrun.cpp_files),
        }
    )
    xrun_script = renderer.render_to_file(
        "ixcom/xrun_comp.csh.j2",
        xrun_ctx,
        workdir / "xrun_comp.csh",
        executable=True,
    )
    result = run_script(
        xrun_script,
        cfg.env,
        name="xrun_comp",
        cwd=workdir,
        log_path=workdir / "xrun_comp.run.log",
        job_name=f"{cfg.database.name}_xrun",
        gen_only=gen_only,
        check=True,
        executor=executor,
    )
    return [xrun_script], [result]


def run_build(
    cfg: DbConfig,
    comdir: str | Path,
    act: str,
    *,
    gen_only: bool = False,
    templates_dir: Path | None = None,
    executor: CommandExecutor | None = None,
) -> BuildSummary:
    """Validate build preconditions, resolve `<comdir>/<db_name>`, and execute requested stages."""
    try:
        stages = parse_build_actions(act)
    except ConfigError as exc:
        raise BuildError(f"Unsupported build action: {exc}") from exc
    # Callers invoking `run_build` directly outside `cli.py` still get strict command validation.
    validate_for_command(cfg, "build", act=act)
    workdir = resolve_build_workdir(cfg, comdir)
    renderer = TemplateRenderer(templates_dir or DEFAULT_TEMPLATES_DIR)

    all_generated: list[Path] = []
    all_results: list[RunResult] = []

    for stage in stages:
        if stage == "analysis":
            gen, res = run_analysis_stage(
                cfg, workdir, renderer, gen_only=gen_only, executor=executor
            )
        elif stage == "ixcom":
            gen, res = run_ixcom_stage(
                cfg, workdir, renderer, gen_only=gen_only, executor=executor
            )
        else:
            gen, res = run_xrun_stage(
                cfg, workdir, renderer, gen_only=gen_only, executor=executor
            )
        all_generated.extend(gen)
        all_results.extend(res)

    return BuildSummary(
        workdir=workdir,
        action=act,
        gen_only=gen_only,
        generated_files=tuple(all_generated),
        run_results=tuple(all_results),
    )
