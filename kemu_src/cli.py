"""Minimal canonical CLI entrypoint for kemu."""

from __future__ import annotations

import argparse
import sys

from kemu_src.build import BuildError, run_build
from kemu_src.db_config import (
    SIM_MODES,
    ConfigError,
    DbConfig,
    load_db_config,
    parse_build_actions,
    validate_for_command,
    validate_name,
)
from kemu_src.release import ReleaseError, run_release
from kemu_src.render import RenderError
from kemu_src.runner import RunError, terminate_active_processes
from kemu_src.sim import SimError, run_sim

RELEASE_TYPES = ("tar", "DB")


def _parse_act_arg(value: str) -> str:
    """Validate `--act` as 'all' or comma-separated unique build stages."""
    try:
        parse_build_actions(value)
    except ConfigError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return value


def format_help_text() -> str:
    """Return top-level usage text and canonical command examples."""
    return (
        "Usage: kemu <command> [options]\n\n"
        "Commands:\n"
        "  help     Show usage and canonical examples\n"
        "  build    Compile database (analysis / ixcom / xrun / all / comma-separated)\n"
        "  sim      Run SA simulation via xeDebug (hw) or xrun -R on hw_lib (sw)\n"
        "  release  Package database into tar.gz or timestamped DB directory\n\n"
        "Examples:\n"
        "  kemu build --db-cfg examples/ixcom_database --comdir com --act all [--gen-only]\n"
        "  kemu build --db-cfg examples/ixcom_database --comdir com --act analysis,ixcom [--gen-only]\n"
        "  kemu sim --db-cfg examples/ixcom_database --db-path com/ixcom_database --simdir sim --session s1 [--mode hw|sw] [--gen-only]\n"
        "  kemu release --db-cfg examples/ixcom_database --comdir com --type tar\n"
    )


def build_parser() -> argparse.ArgumentParser:
    """Construct the rigid argument parser with canonical flags only."""
    parser = argparse.ArgumentParser(
        prog="kemu",
        description="Cadence Palladium IXCOM unified-flow script orchestrator",
        add_help=True,
        allow_abbrev=False,
    )
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("help", help="Show usage and canonical examples", allow_abbrev=False)

    build_p = subparsers.add_parser("build", help="Compile database via IXCOM flow", allow_abbrev=False)
    build_p.add_argument("--db-cfg", required=True, help="Path to database.toml (.toml optional)")
    build_p.add_argument("--comdir", required=True, help="Compile output root directory")
    build_p.add_argument(
        "--act",
        required=True,
        type=_parse_act_arg,
        metavar="ACT",
        help="Build stage(s): analysis, ixcom, xrun, all, or comma-separated list (e.g. analysis,ixcom)",
    )
    build_p.add_argument("--gen-only", action="store_true", help="Render scripts only without executing")

    sim_p = subparsers.add_parser("sim", help="Run SA simulation (hw) or software simulation on hw_lib (sw)", allow_abbrev=False)
    sim_p.add_argument("--db-cfg", required=True, help="Path to database.toml (.toml optional)")
    sim_p.add_argument("--db-path", required=True, help="Compiled database directory path")
    sim_p.add_argument("--simdir", required=True, help="Simulation output root directory")
    sim_p.add_argument("--session", required=True, help="Simulation session name")
    sim_p.add_argument(
        "--mode",
        choices=SIM_MODES,
        default="hw",
        help="Simulation mode: hw (Palladium SA via xeDebug) or sw (Xcelium xrun -R on hw_lib)",
    )
    sim_p.add_argument("--gen-only", action="store_true", help="Render scripts only without executing")

    rel_p = subparsers.add_parser("release", help="Package database artifacts", allow_abbrev=False)
    rel_p.add_argument("--db-cfg", required=True, help="Path to database.toml (.toml optional)")
    rel_p.add_argument("--comdir", required=True, help="Compile output root directory")
    rel_p.add_argument(
        "--type",
        dest="release_type",
        required=True,
        choices=RELEASE_TYPES,
        help="Release packaging mode",
    )

    return parser


def _dispatch(args: argparse.Namespace, cfg: DbConfig) -> int:
    """Dispatch validated CLI arguments to command handlers."""
    if args.command == "build":
        try:
            summary = run_build(cfg, args.comdir, args.act, gen_only=args.gen_only)
        except ConfigError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        except (BuildError, RenderError, RunError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        mode = "gen-only" if summary.gen_only else "executed"
        print(
            f"OK ({mode}): build --act {summary.action} in {summary.workdir} "
            f"({len(summary.generated_files)} file(s), {len(summary.run_results)} step(s))"
        )
        return 0

    if args.command == "sim":
        try:
            summary = run_sim(
                cfg,
                args.db_path,
                args.simdir,
                args.session,
                mode=args.mode,
                gen_only=args.gen_only,
            )
        except ConfigError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        except (SimError, RenderError, RunError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        mode = "gen-only" if summary.gen_only else "executed"
        print(
            f"OK ({mode}): sim --session {summary.session} --mode {summary.mode} in {summary.workdir} "
            f"({len(summary.generated_files)} file(s), 1 step(s))"
        )
        return 0

    try:
        summary = run_release(cfg, args.comdir, args.release_type)
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except ReleaseError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(
        f"OK: release --type {summary.release_type} -> {summary.output_path} "
        f"({len(summary.entries)} entries)"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, validate TOML config on demand, and dispatch."""
    try:
        parser = build_parser()
        args = parser.parse_args(argv)

        if args.command in (None, "help"):
            print(format_help_text(), end="")
            return 0

        try:
            if args.command == "sim":
                validate_name("--session", args.session)
            cfg = load_db_config(args.db_cfg)
            act = getattr(args, "act", "")
            sim_mode = getattr(args, "mode", "hw")
            validate_for_command(cfg, args.command, act=act, sim_mode=sim_mode)
        except ConfigError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2

        return _dispatch(args, cfg)
    except KeyboardInterrupt:
        terminate_active_processes()
        print("ERROR: Interrupted by user (Ctrl+C)", file=sys.stderr)
        return 130
