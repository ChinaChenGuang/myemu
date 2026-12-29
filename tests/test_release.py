"""Unit tests for `kemu_src.release` and `kemu release` CLI integration."""

from __future__ import annotations

import io
import os
import tarfile
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

from kemu_src.cli import main as cli_main
from kemu_src.db_config import (
    AnalysisSection,
    ConfigError,
    DatabaseSection,
    DbConfig,
    EmulatorSection,
    EnvSection,
    IxcomSection,
    MachineConfig,
    ReleaseSection,
    SimSection,
    XrunSection,
)
from kemu_src.release import (
    ReleaseError,
    resolve_release_source_dir,
    run_release,
)


def _make_cfg(
    emu_root: Path,
    *,
    name: str = "rel_db",
    dest_dir: str | None = None,
    db_prefix: str = "database",
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    vars_dict: dict[str, str] | None = None,
) -> DbConfig:
    return DbConfig(
        source_file=emu_root / f"{name}.toml",
        database=DatabaseSection(name=name),
        env=EnvSection(
            emu_root=emu_root,
            setup_scripts=[],
            bsub=False,
            queues=[],
            bsub_opts=[],
            vars=vars_dict or {},
        ),
        emulator=EmulatorSection(
            active="z2",
            machines={"z2": MachineConfig(host="emu_host_1", et3confg="")},
        ),
        analysis=AnalysisSection(),
        ixcom=IxcomSection(),
        xrun=XrunSection(),
        sim=SimSection(),
        release=ReleaseSection(
            dest_dir=str(emu_root / "release") if dest_dir is None else dest_dir,
            db_prefix=db_prefix,
            include=list(include) if include is not None else [],
            exclude=list(exclude) if exclude is not None else [],
        ),
    )


def _create_source_tree(root: Path, name: str = "rel_db") -> Path:
    source = root / "com" / name
    files = {
        "xc_work/a.f": "a",
        "xc_work/keep.tmp": "temp",
        "xc_work/nested/b.v": "b",
        "WORK/lib1/c.vhd": "c",
        "hw_lib/sub/x.so": "x",
        "sim.csh": "#!/usr/bin/env tcsh\n",
        "top.txt": "top",
        "notes.tmp": "note",
    }
    for rel, content in files.items():
        path = source / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (source / "WORK" / "empty_dir").mkdir(parents=True, exist_ok=True)
    return source


def _archive_members(archive_path: Path) -> dict[str, bytes | None]:
    result: dict[str, bytes | None] = {}
    with tarfile.open(archive_path, mode="r:gz") as archive:
        for member in archive.getmembers():
            name = member.name.rstrip("/")
            if member.isfile():
                fh = archive.extractfile(member)
                assert fh is not None
                result[name] = fh.read()
            else:
                result[name] = None
    return result


class TestRelease(unittest.TestCase):
    """Test M5 release selection, tar/DB packaging, fail-closed checks, and CLI integration."""

    def test_resolve_release_source_dir_and_invalid_comdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            other_emu_root = root / "distinct_emu_root"
            cfg = _make_cfg(
                other_emu_root,
                name="chip_a",
                vars_dict={"OUT_SUB": "build/runs", "BLANK": "   "},
            )
            self.assertEqual(
                resolve_release_source_dir(cfg, "${OUT_SUB}"),
                root / "build" / "runs" / "chip_a",
            )
            self.assertEqual(
                resolve_release_source_dir(cfg, "${EMU_ROOT}/com"),
                other_emu_root / "com" / "chip_a",
            )
            abs_comdir = root / "abs_com"
            self.assertEqual(
                resolve_release_source_dir(cfg, abs_comdir),
                abs_comdir / "chip_a",
            )
            self.assertEqual(
                resolve_release_source_dir(cfg, "../shared/com"),
                Path(os.path.normpath(str(root / "../shared/com"))) / "chip_a",
            )
            for bad in ("", "   ", "${BLANK}"):
                with self.subTest(bad=bad):
                    with self.assertRaisesRegex(ConfigError, "--comdir must not be empty"):
                        resolve_release_source_dir(cfg, bad)
            with self.assertRaisesRegex(ConfigError, "--comdir must be a path string"):
                resolve_release_source_dir(cfg, 123)

    def test_run_release_tar_creates_timestamped_archive_with_dirs_and_excludes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            source = _create_source_tree(root)
            cfg = _make_cfg(
                root,
                include=["xc_work", "WORK", "hw_lib", "sim.csh", "top*.txt"],
                exclude=["*.tmp", "hw_lib/sub"],
            )
            summary = run_release(
                cfg,
                "com",
                "tar",
                now=datetime(2026, 12, 17, 9, 5),
            )
            target = root / "release" / "database_rel_db_2612170905.tar.gz"
            self.assertEqual(summary.source_dir, source)
            self.assertEqual(summary.dest_dir, root / "release")
            self.assertEqual(summary.release_type, "tar")
            self.assertEqual(summary.output_path, target)
            self.assertTrue(target.is_file())
            self.assertEqual(list((root / "release").iterdir()), [target])

            members = _archive_members(target)
            expected = {
                "xc_work": None,
                "xc_work/a.f": b"a",
                "xc_work/nested": None,
                "xc_work/nested/b.v": b"b",
                "WORK": None,
                "WORK/lib1": None,
                "WORK/lib1/c.vhd": b"c",
                "WORK/empty_dir": None,
                "hw_lib": None,
                "sim.csh": b"#!/usr/bin/env tcsh\n",
                "top.txt": b"top",
            }
            for name, content in expected.items():
                self.assertIn(name, members)
                self.assertEqual(members[name], content)
            for excluded in ("xc_work/keep.tmp", "hw_lib/sub", "hw_lib/sub/x.so", "notes.tmp"):
                self.assertNotIn(excluded, members)
            self.assertIn("xc_work/a.f", [entry.as_posix() for entry in summary.entries])
            self.assertTrue((source / "xc_work" / "keep.tmp").is_file())

    def test_release_does_not_follow_symlink_directories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            source = _create_source_tree(root)
            outside = root / "outside"
            outside.mkdir()
            (outside / "secret.txt").write_text("SECRET-OUTSIDE", encoding="utf-8")
            (source / "link").symlink_to(outside, target_is_directory=True)

            cfg = _make_cfg(
                root,
                dest_dir=str(root / "out_tar"),
                include=["**"],
            )
            summary = run_release(cfg, "com", "tar", now=datetime(2026, 12, 17, 10, 0))
            members = _archive_members(summary.output_path)
            self.assertIn("xc_work/a.f", members)
            self.assertNotIn("link/secret.txt", members)
            self.assertNotIn("secret.txt", members)

            cfg_link_child = _make_cfg(
                root,
                dest_dir=str(root / "out_link"),
                include=["link/*.txt"],
            )
            with self.assertRaisesRegex(ReleaseError, "matched nothing under"):
                run_release(cfg_link_child, "com", "tar", now=datetime(2026, 12, 17, 10, 0))

    def test_run_release_db_creates_single_layer_timestamped_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            source = _create_source_tree(root, name="chip_1")
            cfg = _make_cfg(
                root,
                name="chip_1",
                dest_dir=str(root / "deliver"),
                db_prefix="pkg",
                include=["xc_work", "WORK", "hw_lib", "sim.csh", "top*.txt"],
                exclude=["*.tmp", "hw_lib/sub"],
            )
            summary = run_release(
                cfg,
                "com",
                "DB",
                now=datetime(2026, 12, 17, 9, 5),
            )
            target = root / "deliver" / "pkg_chip_1_2612170905"
            self.assertEqual(summary.output_path, target)
            self.assertTrue(target.is_dir())
            self.assertEqual(target.parent, root / "deliver")
            self.assertEqual(list((root / "deliver").iterdir()), [target])
            self.assertEqual(summary.source_dir, source)

            for rel, content in {
                "xc_work/a.f": "a",
                "xc_work/nested/b.v": "b",
                "WORK/lib1/c.vhd": "c",
                "sim.csh": "#!/usr/bin/env tcsh\n",
                "top.txt": "top",
            }.items():
                self.assertEqual((target / rel).read_text(encoding="utf-8"), content)
            self.assertTrue((target / "WORK" / "empty_dir").is_dir())
            for excluded in ("xc_work/keep.tmp", "hw_lib/sub", "notes.tmp"):
                self.assertFalse((target / excluded).exists())

    def test_release_missing_include_source_and_empty_selection_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            _create_source_tree(root)
            for pattern in ("no_such_file", "no_match_*"):
                with self.subTest(pattern=pattern):
                    cfg = _make_cfg(
                        root,
                        dest_dir=str(root / f"out_{pattern.replace('*', 'star')}"),
                        include=[pattern],
                    )
                    with self.assertRaisesRegex(
                        ReleaseError,
                        "matched nothing under",
                    ):
                        run_release(cfg, "com", "tar", now=datetime(2026, 1, 2, 3, 4))
                    self.assertFalse(Path(cfg.release.dest_dir).exists())

            cfg_missing_source = _make_cfg(root, include=["anything"])
            with self.assertRaisesRegex(ReleaseError, "Compiled database directory not found"):
                run_release(cfg_missing_source, "missing_com", "DB")

            cfg_empty_selection = _make_cfg(
                root,
                include=["top.txt"],
                exclude=["*.txt"],
            )
            with self.assertRaisesRegex(ReleaseError, "Release selection is empty"):
                run_release(cfg_empty_selection, "com", "tar")

    def test_release_rejects_invalid_types_patterns_and_missing_required_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            _create_source_tree(root)

            valid_cfg = _make_cfg(root, include=["sim.csh"])
            with self.assertRaisesRegex(ReleaseError, "Unsupported release type"):
                run_release(valid_cfg, "com", "zip")

            bad_include_cases = [
                ("", "must not be empty"),
                ("   ", "must not be empty"),
                (" sim.csh", "surrounding whitespace"),
                (str(root / "abs"), "must be a relative pattern"),
                ("../escape", "must not escape"),
            ]
            for pattern, msg in bad_include_cases:
                with self.subTest(bad_include=pattern):
                    cfg = _make_cfg(root, include=[pattern])
                    with self.assertRaisesRegex(ConfigError, msg):
                        run_release(cfg, "com", "tar")

            bad_exclude_cases = [
                ("", "must not be empty"),
                (" xc_work", "surrounding whitespace"),
                ("/abs/exclude", "must be a relative pattern"),
                ("a/../b", "must not escape"),
            ]
            for pattern, msg in bad_exclude_cases:
                with self.subTest(bad_exclude=pattern):
                    cfg = _make_cfg(root, include=["sim.csh"], exclude=[pattern])
                    with self.assertRaisesRegex(ConfigError, msg):
                        run_release(cfg, "com", "DB")

            cfg_no_include = _make_cfg(root, include=[])
            with self.assertRaisesRegex(ConfigError, r"\[release\]\.include must specify"):
                run_release(cfg_no_include, "com", "tar")

            cfg_no_dest = _make_cfg(root, dest_dir="", include=["sim.csh"])
            with self.assertRaisesRegex(ConfigError, r"\[release\]\.dest_dir is required"):
                run_release(cfg_no_dest, "com", "tar")

    def test_release_refuses_to_overwrite_existing_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            _create_source_tree(root)
            cfg = _make_cfg(root, include=["sim.csh"])
            fixed_time = datetime(2026, 12, 17, 9, 5)
            tar_summary = run_release(cfg, "com", "tar", now=fixed_time)
            original_tar = tar_summary.output_path.read_bytes()
            with self.assertRaisesRegex(ReleaseError, "already exists"):
                run_release(cfg, "com", "tar", now=fixed_time)
            self.assertEqual(tar_summary.output_path.read_bytes(), original_tar)

            db_summary = run_release(cfg, "com", "DB", now=fixed_time)
            sentinel = db_summary.output_path / "sentinel.txt"
            sentinel.write_text("keep", encoding="utf-8")
            with self.assertRaisesRegex(ReleaseError, "already exists"):
                run_release(cfg, "com", "DB", now=fixed_time)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
            self.assertEqual((db_summary.output_path / "sim.csh").read_text(encoding="utf-8"), "#!/usr/bin/env tcsh\n")

    def test_release_io_failures_cleanup_temporary_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            _create_source_tree(root)

            cfg_tar = _make_cfg(root, dest_dir=str(root / "tar_out"), include=["sim.csh"])
            with mock.patch(
                "kemu_src.release.tarfile.open",
                side_effect=OSError("disk full"),
            ):
                with self.assertRaisesRegex(ReleaseError, "Failed to create release archive"):
                    run_release(cfg_tar, "com", "tar", now=datetime(2026, 1, 2, 3, 4))
            tar_dest = Path(cfg_tar.release.dest_dir)
            self.assertTrue(tar_dest.is_dir())
            self.assertEqual(list(tar_dest.iterdir()), [])

            cfg_db = _make_cfg(root, dest_dir=str(root / "db_out"), include=["sim.csh"])
            with mock.patch(
                "kemu_src.release.shutil.copy2",
                side_effect=OSError("copy failed"),
            ):
                with self.assertRaisesRegex(ReleaseError, "Failed to create release directory"):
                    run_release(cfg_db, "com", "DB", now=datetime(2026, 1, 2, 3, 4))
            db_dest = Path(cfg_db.release.dest_dir)
            self.assertTrue(db_dest.is_dir())
            self.assertEqual(list(db_dest.iterdir()), [])

            blocker = root / "dest_is_file"
            blocker.write_text("file", encoding="utf-8")
            cfg_blocked = _make_cfg(root, dest_dir=str(blocker), include=["sim.csh"])
            with self.assertRaisesRegex(ReleaseError, "Failed to prepare release directory"):
                run_release(cfg_blocked, "com", "tar")

    def test_cli_release_end_to_end_and_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp).resolve()
            toml_path = root / "rel_cli_db.toml"
            source = root / "com" / "rel_cli_db"
            source.mkdir(parents=True)
            (source / "artifact.txt").write_text("payload", encoding="utf-8")
            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'rel_cli_db'",
                        "[env]",
                        f"emu_root = '{tmp}'",
                        "[emulator]",
                        "active = 'z2'",
                        "[emulator.machines.z2]",
                        "host = 'emu1'",
                        "[release]",
                        "dest_dir = 'release'",
                        "db_prefix = 'pkg'",
                        "include = ['artifact.txt']",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            out_tar = io.StringIO()
            with redirect_stdout(out_tar):
                rc_tar = cli_main(
                    ["release", "--db-cfg", str(toml_path), "--comdir", "com", "--type", "tar"]
                )
            self.assertEqual(rc_tar, 0)
            self.assertIn("OK: release --type tar ->", out_tar.getvalue())
            tar_files = list((root / "release").glob("pkg_rel_cli_db_*.tar.gz"))
            self.assertEqual(len(tar_files), 1)

            out_db = io.StringIO()
            with redirect_stdout(out_db):
                rc_db = cli_main(
                    ["release", "--db-cfg", str(toml_path), "--comdir", "com", "--type", "DB"]
                )
            self.assertEqual(rc_db, 0)
            self.assertIn("OK: release --type DB ->", out_db.getvalue())
            db_dirs = [
                path
                for path in (root / "release").iterdir()
                if path.is_dir() and path.name.startswith("pkg_rel_cli_db_")
            ]
            self.assertEqual(len(db_dirs), 1)
            self.assertEqual((db_dirs[0] / "artifact.txt").read_text(encoding="utf-8"), "payload")

            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'rel_cli_db'",
                        "[env]",
                        f"emu_root = '{tmp}'",
                        "[emulator]",
                        "active = 'z2'",
                        "[emulator.machines.z2]",
                        "host = 'emu1'",
                        "[release]",
                        "dest_dir = 'release'",
                        "include = ['missing.txt']",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            err_missing = io.StringIO()
            with redirect_stderr(err_missing):
                rc_missing = cli_main(
                    ["release", "--db-cfg", str(toml_path), "--comdir", "com", "--type", "tar"]
                )
            self.assertEqual(rc_missing, 1)
            self.assertIn("ERROR:", err_missing.getvalue())
            self.assertIn("missing.txt", err_missing.getvalue())

            toml_path.write_text(
                "\n".join(
                    [
                        "[database]",
                        "name = 'rel_cli_db'",
                        "[env]",
                        f"emu_root = '{tmp}'",
                        "[emulator]",
                        "active = 'z2'",
                        "[emulator.machines.z2]",
                        "host = 'emu1'",
                        "[release]",
                        "include = ['artifact.txt']",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            err_cfg = io.StringIO()
            with redirect_stderr(err_cfg):
                rc_cfg = cli_main(
                    ["release", "--db-cfg", str(toml_path), "--comdir", "com", "--type", "tar"]
                )
            self.assertEqual(rc_cfg, 2)
            self.assertIn("[release].dest_dir is required", err_cfg.getvalue())

            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                cli_main(
                    ["release", "--db-cfg", str(toml_path), "--comdir", "com", "--type", "zip"]
                )
            self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
