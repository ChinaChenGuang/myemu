"""M5 release packager (`kemu release --type tar|DB`)."""

from __future__ import annotations

import fnmatch
import os
import shutil
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath

from kemu_src.db_config import (
    ConfigError,
    DbConfig,
    _expand_vars,
    validate_for_command,
)

VALID_RELEASE_TYPES = frozenset({"tar", "DB"})
TIMESTAMP_FORMAT = "%y%m%d%H%M"


class ReleaseError(RuntimeError):
    """Raised when release selection, destination preparation, or packaging fails."""


@dataclass(frozen=True)
class ReleaseEntry:
    """One selected relative path under the compiled database directory."""

    relative: Path
    is_dir: bool


@dataclass(frozen=True)
class ReleaseSummary:
    """Structured outcome of `kemu release`."""

    source_dir: Path
    dest_dir: Path
    release_type: str
    output_path: Path
    entries: tuple[Path, ...]


def resolve_release_source_dir(cfg: DbConfig, comdir: str | Path) -> Path:
    """Resolve `<comdir>/<database.name>` against `[env].emu_root`."""
    if not isinstance(comdir, (str, Path)):
        raise ConfigError("--comdir must be a path string")
    raw_comdir = str(comdir).strip()
    if not raw_comdir:
        raise ConfigError("--comdir must not be empty")
    expanded = _expand_vars(raw_comdir, cfg.env_table(), "--comdir").strip()
    if not expanded:
        raise ConfigError("--comdir must not be empty")
    return cfg.resolve_path(expanded, "--comdir") / cfg.database.name


def _validate_relative_pattern(pattern: str, field_name: str) -> str:
    """Require a non-empty relative pattern without parent-directory traversal."""
    if not isinstance(pattern, str):
        raise ConfigError(f"{field_name} must be a string")
    stripped = pattern.strip()
    if not stripped:
        raise ConfigError(f"{field_name} must not be empty")
    if stripped != pattern:
        raise ConfigError(f"{field_name} must not contain surrounding whitespace: '{pattern}'")
    if os.path.isabs(pattern):
        raise ConfigError(f"{field_name} must be a relative pattern: '{pattern}'")
    if any(part == ".." for part in PurePosixPath(pattern).parts):
        raise ConfigError(f"{field_name} must not escape the database directory: '{pattern}'")
    return pattern


def _scan_source_tree(source_dir: Path) -> tuple[ReleaseEntry, ...]:
    """Enumerate the source tree without following directory symlinks."""
    entries: list[ReleaseEntry] = []
    for current, dirnames, filenames in os.walk(source_dir, followlinks=False):
        dirnames.sort()
        filenames.sort()
        current_path = Path(current)
        current_rel = current_path.relative_to(source_dir)
        for dirname in dirnames:
            child = current_path / dirname
            entries.append(ReleaseEntry(current_rel / dirname, not child.is_symlink()))
        for filename in filenames:
            entries.append(ReleaseEntry(current_rel / filename, False))
    return tuple(sorted(entries, key=lambda entry: entry.relative.as_posix()))


def _split_pattern(pattern: str) -> tuple[str, ...]:
    """Split a validated relative pattern into POSIX path segments."""
    return PurePosixPath(pattern).parts


def _match_pattern_parts(parts: tuple[str, ...], pattern_parts: tuple[str, ...]) -> bool:
    """Match path segments against a glob pattern where `**` spans directories."""
    if not pattern_parts:
        return not parts
    head = pattern_parts[0]
    if head == "**":
        if _match_pattern_parts(parts, pattern_parts[1:]):
            return True
        return bool(parts) and _match_pattern_parts(parts[1:], pattern_parts)
    if not parts:
        return False
    return fnmatch.fnmatchcase(parts[0], head) and _match_pattern_parts(parts[1:], pattern_parts[1:])


def _entry_matches_pattern(entry: ReleaseEntry, pattern_parts: tuple[str, ...]) -> bool:
    """Return whether an entry path or one of its directory ancestors matches a pattern."""
    if not pattern_parts:
        return True
    parts = entry.relative.parts
    for end in range(1, len(parts) + 1):
        if _match_pattern_parts(parts[:end], pattern_parts):
            return True
    return False


def _collect_release_entries(
    source_dir: Path,
    include: list[str],
    exclude: list[str],
) -> tuple[ReleaseEntry, ...]:
    """Expand include patterns over the source tree and apply exclude filters."""
    include_patterns = [
        _validate_relative_pattern(pattern, f"[release].include[{idx}]")
        for idx, pattern in enumerate(include)
    ]
    exclude_patterns = [
        _validate_relative_pattern(pattern, f"[release].exclude[{idx}]")
        for idx, pattern in enumerate(exclude)
    ]

    all_entries = _scan_source_tree(source_dir)
    candidates: dict[str, ReleaseEntry] = {}

    for pattern in include_patterns:
        pattern_parts = _split_pattern(pattern)
        if pattern_parts:
            matched_entries = [
                entry for entry in all_entries if _entry_matches_pattern(entry, pattern_parts)
            ]
            matched_any = bool(matched_entries)
        else:
            matched_entries = list(all_entries)
            matched_any = True
        if not matched_any:
            raise ReleaseError(
                f"[release].include item '{pattern}' matched nothing under {source_dir}"
            )
        for entry in matched_entries:
            candidates.setdefault(entry.relative.as_posix(), entry)

    selected: list[ReleaseEntry] = []
    for key in sorted(candidates):
        entry = candidates[key]
        parts = entry.relative.parts
        prefixes = ["/".join(parts[: idx + 1]) for idx in range(len(parts))]
        if any(
            fnmatch.fnmatchcase(prefix, pattern)
            for prefix in prefixes
            for pattern in exclude_patterns
        ):
            continue
        selected.append(entry)

    if not selected:
        raise ReleaseError("Release selection is empty after applying [release].exclude")
    return tuple(selected)


def _prepare_dest_dir(dest_dir: Path) -> None:
    """Create release destination root, failing closed if it is not a directory."""
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ReleaseError(f"Failed to prepare release directory '{dest_dir}': {exc}") from exc


def _write_tar_archive(
    source_dir: Path,
    entries: tuple[ReleaseEntry, ...],
    dest_dir: Path,
    target: Path,
) -> None:
    """Write `.tar.gz` atomically via a temporary file in `dest_dir`."""
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=dest_dir,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
        with tarfile.open(tmp_path, mode="w:gz") as archive:
            for entry in entries:
                src = source_dir / entry.relative
                archive.add(src, arcname=entry.relative.as_posix(), recursive=False)
        os.replace(tmp_path, target)
        tmp_path = None
    except (OSError, tarfile.TarError) as exc:
        raise ReleaseError(f"Failed to create release archive '{target}': {exc}") from exc
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _copy_db_directory(
    source_dir: Path,
    entries: tuple[ReleaseEntry, ...],
    dest_dir: Path,
    target: Path,
) -> None:
    """Copy selected entries into a temporary directory, then atomically rename to `target`."""
    tmp_dir: Path | None = None
    try:
        tmp_dir = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=dest_dir))
        os.chmod(tmp_dir, 0o755)
        for entry in entries:
            src = source_dir / entry.relative
            dst = tmp_dir / entry.relative
            if entry.is_dir:
                dst.mkdir(parents=True, exist_ok=True)
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst, follow_symlinks=False)
        os.replace(tmp_dir, target)
        tmp_dir = None
    except (OSError, shutil.Error) as exc:
        raise ReleaseError(f"Failed to create release directory '{target}': {exc}") from exc
    finally:
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def run_release(
    cfg: DbConfig,
    comdir: str | Path,
    release_type: str,
    *,
    now: datetime | None = None,
) -> ReleaseSummary:
    """Collect `[release].include` entries and emit a timestamped tar archive or DB directory."""
    if release_type not in VALID_RELEASE_TYPES:
        raise ReleaseError(
            f"Unsupported release type: '{release_type}' (expected one of {sorted(VALID_RELEASE_TYPES)})"
        )
    validate_for_command(cfg, "release")
    source_dir = resolve_release_source_dir(cfg, comdir)
    if not source_dir.is_dir():
        raise ReleaseError(f"Compiled database directory not found: {source_dir}")

    entries = _collect_release_entries(source_dir, cfg.release.include, cfg.release.exclude)
    dest_dir = Path(cfg.release.dest_dir)
    timestamp = (now if now is not None else datetime.now()).strftime(TIMESTAMP_FORMAT)
    stem = f"{cfg.release.db_prefix}_{cfg.database.name}_{timestamp}"
    target = dest_dir / (f"{stem}.tar.gz" if release_type == "tar" else stem)
    if target.exists() or target.is_symlink():
        raise ReleaseError(f"Release target already exists: {target}")

    _prepare_dest_dir(dest_dir)
    if release_type == "tar":
        _write_tar_archive(source_dir, entries, dest_dir, target)
    else:
        _copy_db_directory(source_dir, entries, dest_dir, target)

    return ReleaseSummary(
        source_dir=source_dir,
        dest_dir=dest_dir,
        release_type=release_type,
        output_path=target,
        entries=tuple(entry.relative for entry in entries),
    )
