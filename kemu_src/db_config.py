"""Strict TOML configuration parser and validator for KEMU (8-section IXCOM baseline)."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

NAME_RE = re.compile(r"\A[A-Za-z0-9_-]+\Z")
VAR_BRACE_RE = re.compile(r"\$\{([^}]*)\}")
VAR_NAME_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
BARE_VAR_RE = re.compile(r"\$(?!\{)[A-Za-z_][A-Za-z0-9_]*")

BUILD_STAGES = ("analysis", "ixcom", "xrun")

ALLOWED_SECTIONS = frozenset(
    {"database", "env", "emulator", "analysis", "ixcom", "xrun", "sim", "release"}
)

SECTION_KEYS: dict[str, frozenset[str]] = {
    "database": frozenset({"name", "top"}),
    "env": frozenset({"emu_root", "setup_scripts", "bsub", "queues", "bsub_opts", "vars"}),
    "emulator": frozenset({"active", "machines"}),
    "emulator.machine": frozenset({"host", "et3confg"}),
    "analysis": frozenset(
        {"max_workers", "default_libmaprc", "vlog_opts", "vhdl_opts", "define_list", "module"}
    ),
    "analysis.module": frozenset(
        {
            "name",
            "worklib",
            "verilog_filelist",
            "vhdl_filelist",
            "define_list",
            "vlog_opts",
            "vhdl_opts",
        }
    ),
    "ixcom": frozenset(
        {
            "boards",
            "vaelab_opts",
            "wipe_modules",
            "instance_stubs",
            "compiler_options",
            "tie_nets",
            "keep_nets",
            "clocks_qel",
            "opts",
        }
    ),
    "xrun": frozenset({"opts", "cpp_files"}),
    "sim": frozenset({"tcl_file", "tdf_file", "runtime_options", "opts", "sw_tcl_file", "sw_opts"}),
    "release": frozenset({"dest_dir", "db_prefix", "include", "exclude"}),
}

SIM_MODES: tuple[str, ...] = ("hw", "sw")


class ConfigError(ValueError):
    """Raised when database.toml fails schema, type, path, or validation checks."""


@dataclass(frozen=True)
class DatabaseSection:
    """Identity and single top-level module from `[database]`."""

    name: str
    top: str = ""


@dataclass(frozen=True)
class EnvSection:
    """Runtime root, variables, and global LSF configuration from `[env]`."""

    emu_root: Path
    setup_scripts: list[str] = field(default_factory=list)
    bsub: bool = False
    queues: list[str] = field(default_factory=list)
    bsub_opts: list[str] = field(default_factory=list)
    vars: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class MachineConfig:
    """Target Palladium machine entry from `[emulator.machines]`."""

    host: str
    et3confg: str = ""


@dataclass(frozen=True)
class EmulatorSection:
    """Active hardware target selection from `[emulator]`."""

    active: str
    machines: dict[str, MachineConfig] = field(default_factory=dict)


@dataclass(frozen=True)
class AnalysisModule:
    """Single library compilation unit from `[[analysis.module]]`."""

    name: str
    worklib: str
    verilog_filelist: list[str] = field(default_factory=list)
    vhdl_filelist: list[str] = field(default_factory=list)
    define_list: list[str] = field(default_factory=list)
    vlog_opts: list[str] = field(default_factory=list)
    vhdl_opts: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AnalysisSection:
    """Frontend library mapping and analysis settings from `[analysis]`."""

    max_workers: int = 4
    default_libmaprc: str = ""
    vlog_opts: list[str] = field(default_factory=list)
    vhdl_opts: list[str] = field(default_factory=list)
    define_list: list[str] = field(default_factory=list)
    modules: list[AnalysisModule] = field(default_factory=list)


@dataclass(frozen=True)
class IxcomSection:
    """IXCOM compilation, stubbing, QEL, and clock settings from `[ixcom]`."""

    boards: str = ""
    vaelab_opts: list[str] = field(default_factory=list)
    wipe_modules: list[str] = field(default_factory=list)
    instance_stubs: list[str] = field(default_factory=list)
    compiler_options: list[str] = field(default_factory=list)
    tie_nets: list[list[str]] = field(default_factory=list)
    keep_nets: list[str] = field(default_factory=list)
    clocks_qel: str = ""
    opts: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class XrunSection:
    """HVL / software elaboration settings from `[xrun]`."""

    opts: list[str] = field(default_factory=list)
    cpp_files: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SimSection:
    """Runtime simulation settings from `[sim]`."""

    tcl_file: str = ""
    tdf_file: str = ""
    runtime_options: list[str] = field(default_factory=list)
    opts: list[str] = field(default_factory=list)
    sw_tcl_file: str = ""
    sw_opts: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ReleaseSection:
    """Delivery packaging settings from `[release]`."""

    dest_dir: str = ""
    db_prefix: str = "database"
    include: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DbConfig:
    """Validated representation of a complete `database.toml` file."""

    source_file: Path
    database: DatabaseSection
    env: EnvSection
    emulator: EmulatorSection
    analysis: AnalysisSection
    ixcom: IxcomSection
    xrun: XrunSection
    sim: SimSection
    release: ReleaseSection

    def env_table(self) -> dict[str, str]:
        """Return the isolated variable lookup table (`EMU_ROOT` + `[env.vars]`)."""
        return {"EMU_ROOT": str(self.env.emu_root), **self.env.vars}

    def resolve_path(self, raw_path: str, field_name: str = "path") -> Path:
        """Expand `${VAR}` and resolve a relative path against `[env].emu_root`."""
        return Path(_resolve_path_str(raw_path, self.env.emu_root, self.env_table(), field_name))

    def resolve_cli_path(self, raw_path: str | Path, field_name: str) -> Path:
        """Validate, expand `${VAR}`, and resolve a CLI path flag against `os.getcwd()`."""
        if not isinstance(raw_path, (str, Path)):
            raise ConfigError(f"{field_name} must be a path string")
        raw_str = str(raw_path).strip()
        if not raw_str:
            raise ConfigError(f"{field_name} must not be empty")
        expanded = _expand_vars(raw_str, self.env_table(), field_name).strip()
        if not expanded:
            raise ConfigError(f"{field_name} must not be empty")
        if any(ord(ch) < 32 or ch in ("'", '"') for ch in expanded):
            raise ConfigError(
                f"{field_name} path must not contain quotes or control characters: {expanded!r}"
            )
        resolved = expanded if os.path.isabs(expanded) else os.path.join(os.getcwd(), expanded)
        return Path(os.path.normpath(resolved))

    def active_machine(self) -> MachineConfig:
        """Return the active `MachineConfig`, raising `ConfigError` if missing."""
        if not self.emulator.active:
            raise ConfigError("[emulator].active is required for hardware build/sim")
        machine = self.emulator.machines.get(self.emulator.active)
        if machine is None:
            raise ConfigError(
                f"[emulator].active '{self.emulator.active}' is not defined in [emulator.machines]"
            )
        return machine


def resolve_db_file(db_arg: str) -> Path:
    """Normalize `--db-cfg` path (append `.toml` if omitted) and verify it exists."""
    cleaned = db_arg.strip()
    if not cleaned:
        raise ConfigError("--db-cfg must not be empty")
    candidate = Path(cleaned if cleaned.endswith(".toml") else f"{cleaned}.toml")
    if not candidate.is_file():
        raise ConfigError(f"Database config file not found: {candidate}")
    return candidate


def validate_name(field_name: str, value: Any) -> str:
    """Validate that `value` is a string matching `[A-Za-z0-9_-]+`."""
    if not isinstance(value, str) or not NAME_RE.fullmatch(value):
        raise ConfigError(f"Invalid {field_name}: '{value}' (allowed pattern: [A-Za-z0-9_-]+)")
    return value


def _check_keys(section: str, data: dict[str, Any], allowed: frozenset[str]) -> None:
    """Reject any undefined keys in a TOML section."""
    unknown = sorted(set(data.keys()) - allowed)
    if unknown:
        allowed_str = ", ".join(sorted(allowed))
        raise ConfigError(
            f"Unknown key(s) in [{section}]: {', '.join(unknown)} (allowed: {allowed_str})"
        )


def _as_table(parent: dict[str, Any], key: str, section_label: str) -> dict[str, Any]:
    """Extract an optional TOML sub-table, verifying it is a mapping."""
    val = parent.get(key)
    if val is None:
        return {}
    if not isinstance(val, dict):
        raise ConfigError(f"[{section_label}] must be a TOML table")
    return val


def _as_str(data: dict[str, Any], key: str, section: str, default: str = "") -> str:
    """Extract a string field from a TOML table with strict type check."""
    if key not in data:
        return default
    val = data[key]
    if not isinstance(val, str):
        raise ConfigError(f"[{section}].{key} must be a string")
    return val


def _as_bool(data: dict[str, Any], key: str, section: str, default: bool = False) -> bool:
    """Extract a boolean field from a TOML table with strict type check."""
    if key not in data:
        return default
    val = data[key]
    if not isinstance(val, bool):
        raise ConfigError(f"[{section}].{key} must be a boolean")
    return val


def _as_int(data: dict[str, Any], key: str, section: str, default: int) -> int:
    """Extract an integer field (excluding booleans) from a TOML table."""
    if key not in data:
        return default
    val = data[key]
    if isinstance(val, bool) or not isinstance(val, int):
        raise ConfigError(f"[{section}].{key} must be an integer")
    return val


def _as_str_list(data: dict[str, Any], key: str, section: str) -> list[str]:
    """Extract a `list[str]` field with strict element type checking."""
    if key not in data:
        return []
    val = data[key]
    if not isinstance(val, list) or not all(isinstance(item, str) for item in val):
        raise ConfigError(f"[{section}].{key} must be a list of strings")
    return list(val)


def _expand_vars(text: str, env_table: dict[str, str], field_name: str) -> str:
    """Expand `${VAR}` strictly from `env_table` and forbid bare/malformed `$` syntax."""
    bare = BARE_VAR_RE.search(text)
    if bare:
        raise ConfigError(
            f"{field_name} uses bare variable syntax '{bare.group(0)}'; use '${{VAR}}' instead"
        )
    if "${" in VAR_BRACE_RE.sub("", text):
        raise ConfigError(f"{field_name} contains unclosed variable syntax '${{'")

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if not VAR_NAME_RE.fullmatch(name):
            raise ConfigError(
                f"{field_name} uses malformed variable syntax '{match.group(0)}'; "
                "variable name must match [A-Za-z_][A-Za-z0-9_]*"
            )
        if name not in env_table:
            raise ConfigError(
                f"{field_name} references undefined variable '${{{name}}}' "
                "(only EMU_ROOT and [env.vars] are available)"
            )
        return env_table[name]

    return VAR_BRACE_RE.sub(_replace, text)


def _expand_nonempty_list(
    data: dict[str, Any],
    key: str,
    section: str,
    env_table: dict[str, str],
    field_name: str,
) -> list[str]:
    """Extract `list[str]`, expand `${VAR}`, and reject empty/whitespace-only or control-char entries."""
    items: list[str] = []
    for idx, raw in enumerate(_as_str_list(data, key, section)):
        item_label = f"{field_name}[{idx}]"
        expanded = _expand_vars(raw, env_table, item_label)
        if not expanded.strip():
            raise ConfigError(f"{item_label} must not be empty")
        if any(ord(ch) < 32 for ch in expanded):
            raise ConfigError(f"{item_label} must not contain control characters")
        items.append(expanded)
    return items


def _resolve_path_str(raw: str, emu_root: Path, env_table: dict[str, str], field_name: str) -> str:
    """Expand `${VAR}` and normalize relative paths (incl. `../`) against `emu_root`."""
    expanded = _expand_vars(raw, env_table, field_name)
    if not expanded.strip():
        raise ConfigError(f"{field_name} path must not be empty")
    if any(ord(ch) < 32 or ch in ("'", '"') for ch in expanded):
        raise ConfigError(
            f"{field_name} path must not contain quotes or control characters: {expanded!r}"
        )
    if os.path.isabs(expanded):
        return os.path.normpath(expanded)
    return os.path.normpath(os.path.join(str(emu_root), expanded))


def _resolve_optional_path(
    raw: str, emu_root: Path, env_table: dict[str, str], field_name: str
) -> str:
    """Resolve a path when non-empty, otherwise return empty string."""
    if not raw:
        return ""
    return _resolve_path_str(raw, emu_root, env_table, field_name)


def _resolve_filelist_path(
    raw: str, emu_root: Path, env_table: dict[str, str], field_name: str
) -> str:
    """Resolve a module filelist path and enforce a strict `*.f` filename."""
    expanded = _expand_vars(raw, env_table, field_name)
    if not expanded.strip():
        raise ConfigError(f"{field_name} path must not be empty")
    if expanded.rstrip() != expanded or expanded.endswith(("/", "\\")):
        raise ConfigError(f"{field_name} must be a '*.f' filelist path (got '{expanded}')")
    resolved = _resolve_path_str(raw, emu_root, env_table, field_name)
    base = os.path.basename(resolved)
    if not (base.endswith(".f") and base != ".f"):
        raise ConfigError(f"{field_name} must be a '*.f' filelist path (got '{resolved}')")
    return resolved


def _parse_env(raw_root: dict[str, Any]) -> tuple[EnvSection, dict[str, str]]:
    """Parse and validate `[env]` and `[env.vars]` without reading `os.environ`."""
    env_data = _as_table(raw_root, "env", "env")
    if not env_data:
        raise ConfigError("Missing required [env] section")
    _check_keys("env", env_data, SECTION_KEYS["env"])

    emu_root_raw = _as_str(env_data, "emu_root", "env")
    if not emu_root_raw.strip():
        raise ConfigError("[env].emu_root is required")
    if "$" in emu_root_raw:
        raise ConfigError("[env].emu_root must be a literal absolute path without variable syntax")
    if any(ord(ch) < 32 or ch in ("'", '"') for ch in emu_root_raw):
        raise ConfigError("[env].emu_root must not contain quotes or control characters")
    if not os.path.isabs(emu_root_raw):
        raise ConfigError(f"[env].emu_root must be an absolute path: '{emu_root_raw}'")
    emu_root = Path(os.path.normpath(emu_root_raw))

    vars_raw = _as_table(env_data, "vars", "env.vars")
    if "EMU_ROOT" in vars_raw:
        raise ConfigError("[env.vars] must not define EMU_ROOT; use [env].emu_root instead")
    if "XE_HOST" in vars_raw and "XE_HOST_FILE" in vars_raw:
        raise ConfigError("[env.vars] cannot define both XE_HOST and XE_HOST_FILE")

    env_vars: dict[str, str] = {}
    env_table: dict[str, str] = {"EMU_ROOT": str(emu_root)}
    for key, val in vars_raw.items():
        if not VAR_NAME_RE.fullmatch(key):
            raise ConfigError(
                f"Invalid [env.vars] key: '{key}' (allowed pattern: [A-Za-z_][A-Za-z0-9_]*)"
            )
        if not isinstance(val, str):
            raise ConfigError(f"[env.vars].{key} must be a string")
        expanded = _expand_vars(val, env_table, f"[env.vars].{key}")
        if any(ord(ch) < 32 for ch in expanded):
            raise ConfigError(f"[env.vars].{key} must not contain control characters")
        env_vars[key] = expanded
        env_table[key] = expanded

    setup_scripts = [
        _resolve_path_str(item, emu_root, env_table, f"[env].setup_scripts[{idx}]")
        for idx, item in enumerate(_as_str_list(env_data, "setup_scripts", "env"))
    ]
    bsub = _as_bool(env_data, "bsub", "env", default=False)
    queues = _expand_nonempty_list(env_data, "queues", "env", env_table, "[env].queues")
    for idx, queue in enumerate(queues):
        if any(ch.isspace() for ch in queue):
            raise ConfigError(f"[env].queues[{idx}] ('{queue}') must not contain whitespace")
    bsub_opts = _expand_nonempty_list(env_data, "bsub_opts", "env", env_table, "[env].bsub_opts")

    return EnvSection(
        emu_root=emu_root,
        setup_scripts=setup_scripts,
        bsub=bsub,
        queues=queues,
        bsub_opts=bsub_opts,
        vars=env_vars,
    ), env_table


def _parse_database(raw_root: dict[str, Any], env_table: dict[str, str]) -> DatabaseSection:
    """Parse and validate `[database]`."""
    data = _as_table(raw_root, "database", "database")
    if not data:
        raise ConfigError("Missing required [database] section")
    _check_keys("database", data, SECTION_KEYS["database"])
    name = validate_name("[database].name", _as_str(data, "name", "database"))
    top = _expand_vars(_as_str(data, "top", "database"), env_table, "[database].top")
    return DatabaseSection(name=name, top=top)


def _parse_emulator(
    raw_root: dict[str, Any], emu_root: Path, env_table: dict[str, str]
) -> EmulatorSection:
    """Parse and validate `[emulator]` and `[emulator.machines]`."""
    data = _as_table(raw_root, "emulator", "emulator")
    if not data:
        raise ConfigError("Missing required [emulator] section")
    _check_keys("emulator", data, SECTION_KEYS["emulator"])
    active = _expand_vars(_as_str(data, "active", "emulator"), env_table, "[emulator].active")
    if not active:
        raise ConfigError("[emulator].active is required")

    machines_raw = _as_table(data, "machines", "emulator.machines")
    machines: dict[str, MachineConfig] = {}
    for alias, entry in machines_raw.items():
        validate_name(f"[emulator.machines].{alias}", alias)
        if not isinstance(entry, dict):
            raise ConfigError(f"[emulator.machines].{alias} must be a TOML table")
        _check_keys(f"emulator.machines.{alias}", entry, SECTION_KEYS["emulator.machine"])
        host = _expand_vars(
            _as_str(entry, "host", f"emulator.machines.{alias}"),
            env_table,
            f"[emulator.machines].{alias}.host",
        )
        if not host:
            raise ConfigError(f"[emulator.machines].{alias}.host is required")
        et3confg = _resolve_optional_path(
            _as_str(entry, "et3confg", f"emulator.machines.{alias}"),
            emu_root,
            env_table,
            f"[emulator.machines].{alias}.et3confg",
        )
        machines[alias] = MachineConfig(host=host, et3confg=et3confg)

    if active not in machines:
        raise ConfigError(f"[emulator].active '{active}' is not defined in [emulator.machines]")

    return EmulatorSection(active=active, machines=machines)


def _parse_analysis(
    raw_root: dict[str, Any], emu_root: Path, env_table: dict[str, str]
) -> AnalysisSection:
    """Parse and validate `[analysis]` and `[[analysis.module]]`."""
    data = _as_table(raw_root, "analysis", "analysis")
    _check_keys("analysis", data, SECTION_KEYS["analysis"])

    max_workers = _as_int(data, "max_workers", "analysis", default=4)
    if max_workers < 1:
        raise ConfigError("[analysis].max_workers must be >= 1")

    default_libmaprc = _resolve_optional_path(
        _as_str(data, "default_libmaprc", "analysis"),
        emu_root,
        env_table,
        "[analysis].default_libmaprc",
    )
    if default_libmaprc and any(ch.isspace() for ch in default_libmaprc):
        raise ConfigError(
            f"[analysis].default_libmaprc path must not contain whitespace: '{default_libmaprc}'"
        )
    vlog_opts = _expand_nonempty_list(
        data, "vlog_opts", "analysis", env_table, "[analysis].vlog_opts"
    )
    vhdl_opts = _expand_nonempty_list(
        data, "vhdl_opts", "analysis", env_table, "[analysis].vhdl_opts"
    )
    define_list = _expand_nonempty_list(
        data, "define_list", "analysis", env_table, "[analysis].define_list"
    )
    for idx, macro in enumerate(define_list):
        if any(ch.isspace() for ch in macro):
            raise ConfigError(f"[analysis].define_list[{idx}] ('{macro}') must not contain whitespace")

    raw_modules = data.get("module", [])
    if not isinstance(raw_modules, list):
        raise ConfigError("[analysis].module must be an array of tables ([[analysis.module]])")

    modules: list[AnalysisModule] = []
    seen_names: set[str] = set()
    for idx, mod_raw in enumerate(raw_modules):
        sec = f"analysis.module[{idx}]"
        if not isinstance(mod_raw, dict):
            raise ConfigError(f"[{sec}] must be a TOML table")
        _check_keys(sec, mod_raw, SECTION_KEYS["analysis.module"])
        name = validate_name(f"[{sec}].name", _as_str(mod_raw, "name", sec))
        if name in seen_names:
            raise ConfigError(f"Duplicate [[analysis.module]] name: '{name}'")
        seen_names.add(name)
        worklib_raw = _as_str(mod_raw, "worklib", sec)
        worklib = validate_name(f"[{sec}].worklib", worklib_raw) if worklib_raw else name

        vlog_flists = [
            _resolve_filelist_path(fl, emu_root, env_table, f"[{sec}].verilog_filelist[{i}]")
            for i, fl in enumerate(_as_str_list(mod_raw, "verilog_filelist", sec))
        ]
        vhdl_flists = [
            _resolve_filelist_path(fl, emu_root, env_table, f"[{sec}].vhdl_filelist[{i}]")
            for i, fl in enumerate(_as_str_list(mod_raw, "vhdl_filelist", sec))
        ]
        if not vlog_flists and not vhdl_flists:
            raise ConfigError(
                f"[{sec}] ('{name}') must specify at least one of verilog_filelist or vhdl_filelist"
            )
        if len(vhdl_flists) > 1:
            raise ConfigError(
                f"[{sec}] ('{name}').vhdl_filelist accepts at most 1 filelist per [[analysis.module]] "
                "(each vhan invocation compiles into a single -work library; define one "
                "[[analysis.module]] per VHDL worklib)"
            )

        mod_defines = _expand_nonempty_list(
            mod_raw, "define_list", sec, env_table, f"[{sec}].define_list"
        )
        for i, macro in enumerate(mod_defines):
            if any(ch.isspace() for ch in macro):
                raise ConfigError(f"[{sec}].define_list[{i}] ('{macro}') must not contain whitespace")
        mod_vlog_opts = _expand_nonempty_list(
            mod_raw, "vlog_opts", sec, env_table, f"[{sec}].vlog_opts"
        )
        mod_vhdl_opts = _expand_nonempty_list(
            mod_raw, "vhdl_opts", sec, env_table, f"[{sec}].vhdl_opts"
        )
        modules.append(
            AnalysisModule(
                name=name,
                worklib=worklib,
                verilog_filelist=vlog_flists,
                vhdl_filelist=vhdl_flists,
                define_list=mod_defines,
                vlog_opts=mod_vlog_opts,
                vhdl_opts=mod_vhdl_opts,
            )
        )

    return AnalysisSection(
        max_workers=max_workers,
        default_libmaprc=default_libmaprc,
        vlog_opts=vlog_opts,
        vhdl_opts=vhdl_opts,
        define_list=define_list,
        modules=modules,
    )


def _parse_ixcom(
    raw_root: dict[str, Any], emu_root: Path, env_table: dict[str, str]
) -> IxcomSection:
    """Parse and validate `[ixcom]`."""
    data = _as_table(raw_root, "ixcom", "ixcom")
    _check_keys("ixcom", data, SECTION_KEYS["ixcom"])

    boards = _expand_vars(_as_str(data, "boards", "ixcom"), env_table, "[ixcom].boards")
    vaelab_opts = _expand_nonempty_list(
        data, "vaelab_opts", "ixcom", env_table, "[ixcom].vaelab_opts"
    )
    wipe_modules = [
        validate_name(f"[ixcom].wipe_modules[{i}]", _expand_vars(m, env_table, "[ixcom].wipe_modules"))
        for i, m in enumerate(_as_str_list(data, "wipe_modules", "ixcom"))
    ]
    instance_stubs = _expand_nonempty_list(
        data, "instance_stubs", "ixcom", env_table, "[ixcom].instance_stubs"
    )
    compiler_options = _expand_nonempty_list(
        data, "compiler_options", "ixcom", env_table, "[ixcom].compiler_options"
    )

    tie_nets_raw = data.get("tie_nets", [])
    if not isinstance(tie_nets_raw, list):
        raise ConfigError("[ixcom].tie_nets must be a list of [net, value] pairs")
    tie_nets: list[list[str]] = []
    for idx, pair in enumerate(tie_nets_raw):
        if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(x, str) for x in pair):
            raise ConfigError(
                f"[ixcom].tie_nets[{idx}] must be a 2-element list of non-empty strings [net, value]"
            )
        expanded_pair = [
            _expand_vars(pair[0], env_table, f"[ixcom].tie_nets[{idx}][0]"),
            _expand_vars(pair[1], env_table, f"[ixcom].tie_nets[{idx}][1]"),
        ]
        if not all(x.strip() for x in expanded_pair):
            raise ConfigError(
                f"[ixcom].tie_nets[{idx}] must be a 2-element list of non-empty strings [net, value]"
            )
        if any(ord(ch) < 32 for x in expanded_pair for ch in x):
            raise ConfigError(
                f"[ixcom].tie_nets[{idx}] must not contain control characters"
            )
        tie_nets.append(expanded_pair)

    keep_nets = _expand_nonempty_list(
        data, "keep_nets", "ixcom", env_table, "[ixcom].keep_nets"
    )
    clocks_qel = _resolve_optional_path(
        _as_str(data, "clocks_qel", "ixcom"), emu_root, env_table, "[ixcom].clocks_qel"
    )
    opts = _expand_nonempty_list(data, "opts", "ixcom", env_table, "[ixcom].opts")

    return IxcomSection(
        boards=boards,
        vaelab_opts=vaelab_opts,
        wipe_modules=wipe_modules,
        instance_stubs=instance_stubs,
        compiler_options=compiler_options,
        tie_nets=tie_nets,
        keep_nets=keep_nets,
        clocks_qel=clocks_qel,
        opts=opts,
    )


def _parse_xrun(
    raw_root: dict[str, Any], emu_root: Path, env_table: dict[str, str]
) -> XrunSection:
    """Parse and validate `[xrun]`."""
    data = _as_table(raw_root, "xrun", "xrun")
    _check_keys("xrun", data, SECTION_KEYS["xrun"])
    opts = _expand_nonempty_list(data, "opts", "xrun", env_table, "[xrun].opts")
    cpp_files = [
        _resolve_path_str(p, emu_root, env_table, f"[xrun].cpp_files[{i}]")
        for i, p in enumerate(_as_str_list(data, "cpp_files", "xrun"))
    ]
    return XrunSection(opts=opts, cpp_files=cpp_files)


def _parse_sim(
    raw_root: dict[str, Any], emu_root: Path, env_table: dict[str, str]
) -> SimSection:
    """Parse and validate `[sim]`."""
    data = _as_table(raw_root, "sim", "sim")
    _check_keys("sim", data, SECTION_KEYS["sim"])
    tcl_file = _resolve_optional_path(
        _as_str(data, "tcl_file", "sim"), emu_root, env_table, "[sim].tcl_file"
    )
    tdf_file = _resolve_optional_path(
        _as_str(data, "tdf_file", "sim"), emu_root, env_table, "[sim].tdf_file"
    )
    runtime_options = _expand_nonempty_list(
        data, "runtime_options", "sim", env_table, "[sim].runtime_options"
    )
    opts = _expand_nonempty_list(data, "opts", "sim", env_table, "[sim].opts")
    sw_tcl_file = _resolve_optional_path(
        _as_str(data, "sw_tcl_file", "sim"), emu_root, env_table, "[sim].sw_tcl_file"
    )
    sw_opts = _expand_nonempty_list(data, "sw_opts", "sim", env_table, "[sim].sw_opts")
    return SimSection(
        tcl_file=tcl_file,
        tdf_file=tdf_file,
        runtime_options=runtime_options,
        opts=opts,
        sw_tcl_file=sw_tcl_file,
        sw_opts=sw_opts,
    )


def _parse_release(
    raw_root: dict[str, Any], emu_root: Path, env_table: dict[str, str]
) -> ReleaseSection:
    """Parse and validate `[release]`."""
    data = _as_table(raw_root, "release", "release")
    _check_keys("release", data, SECTION_KEYS["release"])
    dest_dir = _resolve_optional_path(
        _as_str(data, "dest_dir", "release"), emu_root, env_table, "[release].dest_dir"
    )
    db_prefix = validate_name(
        "[release].db_prefix", _as_str(data, "db_prefix", "release", default="database")
    )
    include = _expand_nonempty_list(data, "include", "release", env_table, "[release].include")
    exclude = _expand_nonempty_list(data, "exclude", "release", env_table, "[release].exclude")
    return ReleaseSection(dest_dir=dest_dir, db_prefix=db_prefix, include=include, exclude=exclude)


def load_db_config(db_arg: str) -> DbConfig:
    """Load, strictly validate, and normalize a `database.toml` file."""
    db_path = resolve_db_file(db_arg)
    try:
        raw_text = db_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Failed to read config '{db_path}': {exc}") from exc
    try:
        raw_root = tomllib.loads(raw_text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Failed to parse TOML '{db_path}': {exc}") from exc

    unknown_sections = sorted(set(raw_root.keys()) - ALLOWED_SECTIONS)
    if unknown_sections:
        allowed_str = ", ".join(sorted(ALLOWED_SECTIONS))
        raise ConfigError(
            f"Unknown top-level section(s): {', '.join(unknown_sections)} (allowed: {allowed_str})"
        )

    env, env_table = _parse_env(raw_root)
    database = _parse_database(raw_root, env_table)
    if database.name != db_path.stem:
        raise ConfigError(
            f"Filename stem '{db_path.stem}' does not match [database].name '{database.name}' "
            f"in '{db_path}'"
        )
    emulator = _parse_emulator(raw_root, env.emu_root, env_table)
    analysis = _parse_analysis(raw_root, env.emu_root, env_table)
    ixcom = _parse_ixcom(raw_root, env.emu_root, env_table)
    xrun = _parse_xrun(raw_root, env.emu_root, env_table)
    sim = _parse_sim(raw_root, env.emu_root, env_table)
    release = _parse_release(raw_root, env.emu_root, env_table)

    return DbConfig(
        source_file=db_path,
        database=database,
        env=env,
        emulator=emulator,
        analysis=analysis,
        ixcom=ixcom,
        xrun=xrun,
        sim=sim,
        release=release,
    )


def parse_build_actions(act: str) -> tuple[str, ...]:
    """Parse `--act` into an ordered tuple of unique build stage names."""
    if not isinstance(act, str) or not act:
        raise ConfigError("Build action --act must be a non-empty string")
    if act == "all":
        return BUILD_STAGES

    parts = act.split(",")
    seen: set[str] = set()
    stages: list[str] = []
    for part in parts:
        if part == "":
            raise ConfigError(
                f"Empty build action segment in '{act}' "
                f"(expected 'all' or comma-separated stages from {', '.join(BUILD_STAGES)})"
            )
        if part == "all":
            raise ConfigError(f"Cannot combine 'all' with other build actions in '{act}'")
        if part not in BUILD_STAGES:
            raise ConfigError(
                f"Unsupported build action '{part}' in '{act}' "
                f"(expected 'all' or comma-separated stages from {', '.join(BUILD_STAGES)})"
            )
        if part in seen:
            raise ConfigError(f"Duplicate build action '{part}' in '{act}'")
        seen.add(part)
        stages.append(part)
    return tuple(stages)


def validate_for_command(
    cfg: DbConfig, command: str, act: str = "", sim_mode: str = "hw"
) -> None:
    """Perform on-demand validation required for the invoked CLI subcommand."""
    if command == "build":
        stages = parse_build_actions(act)
        if not cfg.database.top:
            raise ConfigError("[database].top is required for 'kemu build'")
        if "analysis" in stages and not cfg.analysis.modules:
            raise ConfigError("At least one [[analysis.module]] is required when --act includes 'analysis'")
        if "ixcom" in stages:
            cfg.active_machine()
        return

    if command == "sim":
        if sim_mode not in SIM_MODES:
            raise ConfigError(
                f"Unsupported simulation --mode '{sim_mode}' (expected one of {', '.join(SIM_MODES)})"
            )
        if sim_mode == "hw":
            cfg.active_machine()
        return

    if command == "release":
        if not cfg.release.dest_dir:
            raise ConfigError("[release].dest_dir is required for 'kemu release'")
        if not cfg.release.include:
            raise ConfigError("[release].include must specify at least one item")
        return

    raise ConfigError(f"Unsupported command for validation: '{command}'")
