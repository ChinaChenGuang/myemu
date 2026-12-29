"""Unit tests for `tools/emu_gen_computefarm`."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parent.parent
_TOOL_PATH = _REPO_ROOT / "tools" / "emu_gen_computefarm"


def _load_tool_module():
    loader = importlib.machinery.SourceFileLoader("emu_gen_computefarm", str(_TOOL_PATH))
    spec = importlib.util.spec_from_loader("emu_gen_computefarm", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["emu_gen_computefarm"] = mod
    loader.exec_module(mod)
    return mod


tool = _load_tool_module()


def _make_fake_lsf_runner(
    *,
    bqueues_out: str,
    bmgroup_out: str = "",
    bhosts_out: str = "",
    lshosts_out: str = "",
    lsload_out: str = "",
):
    def _runner(cmd: list[str]) -> str:
        prog = cmd[0]
        if prog == "bqueues":
            return bqueues_out
        if prog == "bmgroup":
            return bmgroup_out
        if prog == "bhosts":
            return bhosts_out
        if prog == "lshosts":
            return lshosts_out
        if prog == "lsload":
            return lsload_out
        raise AssertionError(f"Unexpected LSF command: {cmd}")

    return _runner


class TestEmuGenComputefarm(unittest.TestCase):
    """Test `[env].bsub` gating, LSF probing, queue selection, and official JSON schema."""

    def _write_toml(self, directory: Path, content: str, name: str = "soc_db.toml") -> Path:
        path = directory / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_bsub_false_skips_and_removes_stale_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            abs_comdir = Path(tmp) / "com_out"
            stale_file = abs_comdir / "ixcom_database" / "computeFarm.json"
            stale_file.parent.mkdir(parents=True)
            stale_file.write_text('{"stale": true}\n', encoding="utf-8")

            out_buf = io.StringIO()
            with mock.patch.object(tool, "_run_lsf_cmd") as mocked_lsf:
                with redirect_stdout(out_buf):
                    rc = tool.main(
                        [
                            "--db-cfg",
                            str(_REPO_ROOT / "examples" / "ixcom_database"),
                            "--comdir",
                            str(abs_comdir),
                        ]
                    )
            self.assertEqual(rc, 0)
            mocked_lsf.assert_not_called()
            self.assertFalse(stale_file.exists())
            self.assertIn("SKIP: [env].bsub is false", out_buf.getvalue())

    def test_lsf_resource_aware_selection_with_host_groups(self) -> None:
        bqueues_out = """
-------------------------------------------------------------------------------
QUEUE: verif_r8
PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV
 40    0  Open:Active       -    -    -    -    24     1    23     0     0    0
HOSTS:  verif_grp/ ~h_bad

-------------------------------------------------------------------------------
QUEUE: bigmem_r8
PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV
 30    0  Open:Active       -    -    -    -    24     0    24     0     0    0
HOSTS:  h_big
"""
        bmgroup_out = """
GROUP_NAME    HOSTS
verif_grp     h_fast1 h_fast2 h_bad
"""
        bhosts_out = """
HOST_NAME          STATUS          JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV
h_fast1            ok              -       32     12     12      0      0      0
h_fast2            ok              -       32     12     12      0      0      0
h_bad              unavail         -       64      0      0      0      0      0
h_big              ok              -       32     24     24      0      0      0
"""
        lshosts_out = """
HOST_NAME      type    model  cpuf ncpus maxmem maxswp server RESOURCES
h_fast1        X86_64  Intel  10.0    32   128G    16G    Yes   ()
h_fast2        X86_64  Intel  10.0    32   128G    16G    Yes   ()
h_bad          X86_64  Intel  10.0    64  2048G    16G    Yes   ()
h_big          X86_64  Intel  10.0    32  1024G    32G    Yes   ()
"""
        lsload_out = """
HOST_NAME       status  r15s   r1m  r15m   ut    pg  ls    it   tmp   swp   mem
h_fast1             ok   0.5   0.4   0.4  10%   0.0   2     0  100G   16G   96G
h_fast2             ok   0.5   0.4   0.4  10%   0.0   2     0  100G   16G   90G
h_bad          unavail     -     -     -    -     -   -     -     -     -     -
h_big               ok   1.0   1.0   0.9  30%   0.0   4     0  200G   32G  780G
"""
        fake_runner = _make_fake_lsf_runner(
            bqueues_out=bqueues_out,
            bmgroup_out=bmgroup_out,
            bhosts_out=bhosts_out,
            lshosts_out=lshosts_out,
            lsload_out=lsload_out,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "proj" / "emu"
            root.mkdir(parents=True)
            other_emu_root = Path(tmp).resolve() / "distinct_emu_root"
            db_toml = self._write_toml(
                Path(tmp),
                f"""
[database]
name = 'soc_db'

[env]
emu_root = '{other_emu_root}'
bsub = true
queues = ['${{Q_FAST}}', 'bigmem_r8']
bsub_opts = ['-Is', '-R "rusage[mem=999]"']

[env.vars]
Q_FAST = 'verif_r8'
""",
                "soc_db.toml",
            )
            out_buf = io.StringIO()
            err_buf = io.StringIO()
            with chdir(root), mock.patch.object(tool, "_run_lsf_cmd", side_effect=fake_runner):
                with redirect_stdout(out_buf), redirect_stderr(err_buf):
                    rc = tool.main(
                        [
                            "--db-cfg",
                            str(db_toml),
                            "--comdir",
                            "../build_com",
                            "--buckets",
                            "-W 3:00",
                        ]
                    )
            self.assertEqual(rc, 0)
            expected = Path(tmp).resolve() / "proj" / "build_com" / "soc_db" / "computeFarm.json"
            self.assertEqual(out_buf.getvalue().strip(), str(expected))

            data = json.loads(expected.read_text(encoding="utf-8"))
            self.assertEqual(data["farmName"], "LSF")
            self.assertEqual(data["memoryRequests"], "auto")
            # verif_r8 free=(32-12)+(32-12)=40; bigmem_r8 free=32-24=8 => total 48
            self.assertEqual(data["maxCumulativeThreads"], 48)
            self.assertEqual(
                set(data["farmOptions"].keys()),
                {"FullDesign", "Partitions", "Buckets", "Import", "dbgPrepare", "remotePDBServers"},
            )
            self.assertEqual(data["farmOptions"]["FullDesign"], "-q bigmem_r8")
            self.assertEqual(data["farmOptions"]["Buckets"], "-q bigmem_r8 -W 3:00")
            self.assertEqual(data["farmOptions"]["dbgPrepare"], "-q bigmem_r8")
            self.assertEqual(data["farmOptions"]["Import"], "-q verif_r8")
            self.assertEqual(data["farmOptions"]["Partitions"], "-q verif_r8")
            self.assertEqual(data["farmOptions"]["remotePDBServers"], "-q verif_r8")
            # Ensure interactive `-Is` from `[env].bsub_opts` was not leaked
            self.assertNotIn("-Is", json.dumps(data))

    def test_all_active_queues_full_warns_and_falls_back_by_pend_and_mem(self) -> None:
        bqueues_out = """
QUEUE: q_low_pend
PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV
 40    0  Open:Active       -    -    -    -    64     2    64     0     0    0
HOSTS:  h1

QUEUE: q_big_busy
PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV
 30    0  Open:Active       -    -    -    -    64    12    64     0     0    0
HOSTS:  h2
"""
        bhosts_out = """
HOST_NAME          STATUS          JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV
h1                 closed_Full     -       64     64     64      0      0      0
h2                 closed_Full     -       64     64     64      0      0      0
"""
        lshosts_out = """
HOST_NAME      type    model  cpuf ncpus maxmem maxswp server RESOURCES
h1             X86_64  Intel  10.0    64   256G    16G    Yes   ()
h2             X86_64  Intel  10.0    64  1024G    16G    Yes   ()
"""
        lsload_out = """
HOST_NAME       status  r15s   r1m  r15m   ut    pg  ls    it   tmp   swp   mem
h1                  ok   8.0   8.0   8.0  99%   0.0   2     0  100G   16G   20G
h2                  ok   8.0   8.0   8.0  99%   0.0   2     0  100G   16G   40G
"""
        fake_runner = _make_fake_lsf_runner(
            bqueues_out=bqueues_out,
            bhosts_out=bhosts_out,
            lshosts_out=lshosts_out,
            lsload_out=lsload_out,
        )
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            p = self._write_toml(
                Path(tmp),
                f"[database]\nname='full_q'\n[env]\nemu_root='{tmp}'\nbsub=true\nqueues=['q_low_pend', 'q_big_busy']\n",
                "full_q.toml",
            )
            err = io.StringIO()
            with mock.patch.object(tool, "_run_lsf_cmd", side_effect=fake_runner):
                with redirect_stdout(io.StringIO()), redirect_stderr(err):
                    rc = tool.main(["--db-cfg", str(p), "--comdir", "com"])
            self.assertEqual(rc, 0)
            self.assertIn("WARNING:", err.getvalue())
            data = json.loads((Path(tmp) / "com" / "full_q" / "computeFarm.json").read_text())
            self.assertEqual(data["farmOptions"]["Buckets"], "-q q_big_busy")
            self.assertEqual(data["farmOptions"]["Import"], "-q q_low_pend")
            self.assertEqual(data["maxCumulativeThreads"], 128)

    def test_closed_queues_or_missing_lsf_fail_closed(self) -> None:
        closed_bq = """
QUEUE: q_closed
PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV
 40    0  Closed:Inact      -    -    -    -     0     0     0     0     0    0
HOSTS:  all
"""
        bhosts_ok = """
HOST_NAME          STATUS          JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV
h1                 ok              -       32      0      0      0      0      0
"""
        lshosts_ok = """
HOST_NAME      type    model  cpuf ncpus maxmem maxswp server RESOURCES
h1             X86_64  Intel  10.0    32   256G    16G    Yes   ()
"""
        lsload_ok = """
HOST_NAME       status  r15s   r1m  r15m   ut    pg  ls    it   tmp   swp   mem
h1                  ok   0.1   0.1   0.1   1%   0.0   1     0  100G   16G  200G
"""
        fake_closed = _make_fake_lsf_runner(
            bqueues_out=closed_bq,
            bhosts_out=bhosts_ok,
            lshosts_out=lshosts_ok,
            lsload_out=lsload_ok,
        )

        with tempfile.TemporaryDirectory() as tmp:
            p = self._write_toml(
                Path(tmp),
                f"[database]\nname='q_fail'\n[env]\nemu_root='{tmp}'\nbsub=true\nqueues=['q_closed']\n",
                "q_fail.toml",
            )
            err = io.StringIO()
            with mock.patch.object(tool, "_run_lsf_cmd", side_effect=fake_closed):
                with redirect_stderr(err):
                    rc = tool.main(["--db-cfg", str(p), "--comdir", "com"])
            self.assertEqual(rc, 2)
            self.assertIn("No Open:Active", err.getvalue())

            # Missing LSF command in PATH
            err2 = io.StringIO()
            with mock.patch.object(tool.subprocess, "run", side_effect=FileNotFoundError("bqueues")):
                with redirect_stderr(err2):
                    rc2 = tool.main(["--db-cfg", str(p), "--comdir", "com"])
            self.assertEqual(rc2, 2)
            self.assertIn("not found in PATH", err2.getvalue())

            # Empty queues when bsub = true
            p_empty_q = self._write_toml(
                Path(tmp),
                f"[database]\nname='empty_q'\n[env]\nemu_root='{tmp}'\nbsub=true\n",
                "empty_q.toml",
            )
            err3 = io.StringIO()
            with redirect_stderr(err3):
                rc3 = tool.main(["--db-cfg", str(p_empty_q), "--comdir", "com"])
            self.assertEqual(rc3, 2)
            self.assertIn("at least one LSF queue", err3.getvalue())

    def test_buckets_rejects_dash_r_under_auto_memory(self) -> None:
        bqueues_out = """
QUEUE: q1
PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV
 40    0  Open:Active       -    -    -    -     0     0     0     0     0    0
HOSTS:  all
"""
        bhosts_out = """
HOST_NAME          STATUS          JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV
h1                 ok              -       64      0      0      0      0      0
"""
        lshosts_out = """
HOST_NAME      type    model  cpuf ncpus maxmem maxswp server RESOURCES
h1             X86_64  Intel  10.0    64   512G    16G    Yes   ()
"""
        lsload_out = """
HOST_NAME       status  r15s   r1m  r15m   ut    pg  ls    it   tmp   swp   mem
h1                  ok   0.1   0.1   0.1   1%   0.0   1     0  100G   16G  400G
"""
        fake_runner = _make_fake_lsf_runner(
            bqueues_out=bqueues_out,
            bhosts_out=bhosts_out,
            lshosts_out=lshosts_out,
            lsload_out=lsload_out,
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = self._write_toml(
                Path(tmp),
                f"[database]\nname='bk_r'\n[env]\nemu_root='{tmp}'\nbsub=true\nqueues=['q1']\n",
                "bk_r.toml",
            )
            err = io.StringIO()
            with mock.patch.object(tool, "_run_lsf_cmd", side_effect=fake_runner):
                with redirect_stderr(err):
                    rc = tool.main(
                        [
                            "--db-cfg",
                            str(p),
                            "--comdir",
                            "com",
                            "--buckets",
                            '-R "rusage[mem=1000]"',
                        ]
                    )
            self.assertEqual(rc, 2)
            self.assertIn("ModCompileW.pdf", err.getvalue())

    def test_max_threads_override_and_invalid_value(self) -> None:
        bqueues_out = """
QUEUE: q1
PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV
 40    0  Open:Active       -    -    -    -     0     0     0     0     0    0
HOSTS:  all
"""
        bhosts_out = """
HOST_NAME          STATUS          JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV
h1                 ok              -       64      0      0      0      0      0
"""
        lshosts_out = """
HOST_NAME      type    model  cpuf ncpus maxmem maxswp server RESOURCES
h1             X86_64  Intel  10.0    64   512G    16G    Yes   ()
"""
        lsload_out = """
HOST_NAME       status  r15s   r1m  r15m   ut    pg  ls    it   tmp   swp   mem
h1                  ok   0.1   0.1   0.1   1%   0.0   1     0  100G   16G  400G
"""
        fake_runner = _make_fake_lsf_runner(
            bqueues_out=bqueues_out,
            bhosts_out=bhosts_out,
            lshosts_out=lshosts_out,
            lsload_out=lsload_out,
        )
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            p = self._write_toml(
                Path(tmp),
                f"[database]\nname='thr'\n[env]\nemu_root='{tmp}'\nbsub=true\nqueues=['q1']\n",
                "thr.toml",
            )
            with mock.patch.object(tool, "_run_lsf_cmd", side_effect=fake_runner):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    rc = tool.main(["--db-cfg", str(p), "--comdir", "com", "--max-threads", "32"])
                self.assertEqual(rc, 0)
                data = json.loads((Path(tmp) / "com" / "thr" / "computeFarm.json").read_text())
                self.assertEqual(data["maxCumulativeThreads"], 32)

                err = io.StringIO()
                with redirect_stderr(err):
                    rc_bad = tool.main(["--db-cfg", str(p), "--comdir", "com", "--max-threads", "0"])
                self.assertEqual(rc_bad, 2)
                self.assertIn("--max-threads must be >= 1", err.getvalue())

    def test_strict_env_isolation_and_stem_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cases = [
                (
                    "mismatch.toml",
                    "[database]\nname='other'\n[env]\nemu_root='/tmp'\nbsub=true\n",
                    "does not match",
                ),
                (
                    "bare_var.toml",
                    "[database]\nname='bare_var'\n[env]\nemu_root='/tmp'\nbsub=true\nqueues=['$QUEUE']\n",
                    "bare variable syntax",
                ),
                (
                    "leak_ext.toml",
                    "[database]\nname='leak_ext'\n[env]\nemu_root='/tmp'\nbsub=true\nqueues=['${EXT_Q}']\n",
                    "undefined variable",
                ),
                (
                    "newline_name.toml",
                    '[database]\nname="bad\\n"\n[env]\nemu_root="/tmp"\n',
                    "Invalid \\[database\\]\\.name",
                ),
                (
                    "bad_num_var.toml",
                    "[database]\nname='bad_num_var'\n[env]\nemu_root='/tmp'\nqueues=['${1BAD}']\n",
                    "malformed variable syntax",
                ),
                (
                    "bad_dash_var.toml",
                    "[database]\nname='bad_dash_var'\n[env]\nemu_root='/tmp'\nqueues=['${FOO-BAR}']\n",
                    "malformed variable syntax",
                ),
                (
                    "bad_unclosed_var.toml",
                    "[database]\nname='bad_unclosed_var'\n[env]\nemu_root='/tmp'\nqueues=['${UNCLOSED']\n",
                    "unclosed variable syntax",
                ),
                (
                    "bad_var_key_num.toml",
                    "[database]\nname='bad_var_key_num'\n[env]\nemu_root='/tmp'\n[env.vars]\n'1BAD'='x'\n",
                    "Invalid \\[env\\.vars\\] key",
                ),
                (
                    "bad_var_key_dash.toml",
                    "[database]\nname='bad_var_key_dash'\n[env]\nemu_root='/tmp'\n[env.vars]\n'FOO-BAR'='x'\n",
                    "Invalid \\[env\\.vars\\] key",
                ),
            ]
            for fname, body, pattern in cases:
                p = self._write_toml(Path(tmp), body, fname)
                with self.subTest(fname=fname):
                    err = io.StringIO()
                    with mock.patch.dict(os.environ, {"EXT_Q": "secret_q"}, clear=False):
                        with redirect_stderr(err):
                            rc = tool.main(["--db-cfg", str(p), "--comdir", str(tmp)])
                    self.assertEqual(rc, 2)
                    self.assertRegex(err.getvalue(), pattern)

    def test_abbreviated_cli_flag_rejected(self) -> None:
        parser = tool.build_parser()
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            parser.parse_args(["--db-cfg", "x", "--comd", "c"])
        self.assertEqual(ctx.exception.code, 2)

    def test_host_info_exact_status_matching(self) -> None:
        def _make_host(status: str) -> tool.HostInfo:
            return tool.HostInfo(
                name="h1",
                status=status,
                max_slots=32,
                used_slots=12,
                max_mem_gb=256.0,
                avail_mem_gb=200.0,
                ncpus=32,
            )

        for ok_status in ("ok", " OK "):
            h = _make_host(ok_status)
            self.assertTrue(h.is_healthy, ok_status)
            self.assertEqual(h.free_slots, 20, ok_status)

        for full_status in ("closed_Full", " closed_full "):
            h = _make_host(full_status)
            self.assertTrue(h.is_healthy, full_status)
            self.assertEqual(h.free_slots, 0, full_status)

        for bad_status in (
            "closed",
            "closed_Adm",
            "closed_full_maintenance",
            "closed_fully_unavailable",
            "unreach",
            "unavail",
            "",
        ):
            h = _make_host(bad_status)
            self.assertFalse(h.is_healthy, bad_status)
            self.assertEqual(h.free_slots, 0, bad_status)

    def test_config_read_errors_return_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_utf8 = Path(tmp) / "bad_utf8.toml"
            bad_utf8.write_bytes(b"\xff\xfe[env]\n")
            err = io.StringIO()
            with redirect_stderr(err):
                rc = tool.main(["--db-cfg", str(bad_utf8), "--comdir", "com"])
            self.assertEqual(rc, 2)
            self.assertIn("Failed to read config", err.getvalue())

            perm_toml = self._write_toml(Path(tmp), "[database]\nname='perm'\n", "perm.toml")
            err2 = io.StringIO()
            with mock.patch.object(Path, "read_text", side_effect=PermissionError("permission denied")):
                with redirect_stderr(err2):
                    rc2 = tool.main(["--db-cfg", str(perm_toml), "--comdir", "com"])
            self.assertEqual(rc2, 2)
            self.assertIn("Failed to read config", err2.getvalue())

    def test_post_expansion_empty_queue_and_unknown_keys_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                (
                    "empty_var_q.toml",
                    (
                        f"[database]\nname='empty_var_q'\n"
                        f"[env]\nemu_root='{tmp}'\nbsub=true\nqueues=['${{EMPTY}}']\n"
                        f"[env.vars]\nEMPTY=''\n"
                    ),
                    r"\[env\]\.queues\[0\] must not be empty",
                ),
                (
                    "ws_q.toml",
                    f"[database]\nname='ws_q'\n[env]\nemu_root='{tmp}'\nbsub=true\nqueues=['   ']\n",
                    r"\[env\]\.queues\[0\] must not be empty",
                ),
                (
                    "bad_sec.toml",
                    f"[database]\nname='bad_sec'\n[env]\nemu_root='{tmp}'\n[env_typo]\nx=1\n",
                    r"Unknown top-level section\(s\): env_typo",
                ),
                (
                    "bad_env_key.toml",
                    f"[database]\nname='bad_env_key'\n[env]\nemu_root='{tmp}'\nqeuues=['q1']\n",
                    r"Unknown key\(s\) in \[env\]: qeuues",
                ),
                (
                    "bad_db_key.toml",
                    f"[database]\nname='bad_db_key'\nnmae='x'\n[env]\nemu_root='{tmp}'\n",
                    r"Unknown key\(s\) in \[database\]: nmae",
                ),
                (
                    "missing_env.toml",
                    "[database]\nname='missing_env'\n",
                    r"Missing required \[env\] section",
                ),
                (
                    "empty_env.toml",
                    "[database]\nname='empty_env'\n[env]\n",
                    r"\[env\] section must not be empty",
                ),
                (
                    "missing_db.toml",
                    f"[env]\nemu_root='{tmp}'\n",
                    r"Missing required \[database\] section",
                ),
                (
                    "empty_db.toml",
                    f"[database]\n[env]\nemu_root='{tmp}'\n",
                    r"\[database\] section must not be empty",
                ),
            ]
            for filename, content, pattern in cases:
                with self.subTest(filename=filename):
                    p = self._write_toml(root, content, filename)
                    err = io.StringIO()
                    with redirect_stderr(err):
                        rc = tool.main(["--db-cfg", str(p), "--comdir", "com"])
                    self.assertEqual(rc, 2)
                    self.assertRegex(err.getvalue(), pattern)

    def test_comdir_post_expansion_whitespace_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = self._write_toml(
                Path(tmp),
                (
                    f"[database]\nname='comdir_ws'\n[env]\nemu_root='{tmp}'\n"
                    "[env.vars]\nSPACE='   '\nEMPTY=''\n"
                ),
                "comdir_ws.toml",
            )
            for comdir_arg in ("${SPACE}", "${EMPTY}"):
                with self.subTest(comdir=comdir_arg):
                    err = io.StringIO()
                    with redirect_stderr(err):
                        rc = tool.main(["--db-cfg", str(p), "--comdir", comdir_arg])
                    self.assertEqual(rc, 2)
                    self.assertIn("--comdir must not expand to empty string", err.getvalue())

    def test_lsf_command_oserror_wrapped_as_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = self._write_toml(
                Path(tmp),
                f"[database]\nname='lsf_err'\n[env]\nemu_root='{tmp}'\nbsub=true\nqueues=['q1']\n",
                "lsf_err.toml",
            )
            for exc in (PermissionError("permission denied"), OSError("exec format error")):
                with self.subTest(exc=type(exc).__name__):
                    err = io.StringIO()
                    with mock.patch.object(tool.subprocess, "run", side_effect=exc):
                        with redirect_stderr(err):
                            rc = tool.main(["--db-cfg", str(p), "--comdir", "com"])
                    self.assertEqual(rc, 2)
                    self.assertIn("Failed to execute LSF command 'bqueues'", err.getvalue())

    def test_run_lsf_cmd_handles_non_utf8_output(self) -> None:
        out = tool._run_lsf_cmd(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok\\xff\\n')"]
        )
        self.assertEqual(out, "ok\ufffd\n")

    def test_parse_table_rows_rejects_empty_missing_header_and_short_rows(self) -> None:
        with self.assertRaisesRegex(tool.ConfigError, "Empty output"):
            tool._parse_table_rows("   \n", ("HOST_NAME", "mem"), source="lsload -w")

        with self.assertRaisesRegex(tool.ConfigError, "missing expected header columns"):
            tool._parse_table_rows("COL_A COL_B\n1 2\n", ("HOST_NAME", "mem"), source="lsload -w")

        with self.assertRaisesRegex(tool.ConfigError, "Malformed row"):
            tool._parse_table_rows(
                "HOST_NAME mem\nh1\n", ("HOST_NAME", "mem"), source="lsload -w"
            )

        fake_header_only = _make_fake_lsf_runner(
            bqueues_out="",
            bhosts_out="HOST_NAME STATUS MAX NJOBS\n",
            lshosts_out="HOST_NAME ncpus maxmem\nh1 32 256G\n",
            lsload_out="HOST_NAME mem\nh1 200G\n",
        )
        with self.assertRaisesRegex(tool.ConfigError, "No host data rows returned by 'bhosts -w'"):
            tool._collect_host_info(fake_header_only)

    def test_parse_bmgroup_columns_continuations_and_malformed_lines(self) -> None:
        valid_bmgroup = """
  GROUP_NAME    HOSTS
  grp_a         h1 h2

                h3 sub_grp/
  grp_empty
  grp_b/        h4 ~h2
"""
        parsed = tool._parse_bmgroup(valid_bmgroup)
        self.assertEqual(
            parsed,
            {
                "grp_a": ["h1", "h2", "h3", "sub_grp/"],
                "grp_empty": [],
                "grp_b": ["h4", "~h2"],
            },
        )
        self.assertEqual(tool._parse_bmgroup("   \n"), {})

        bad_outputs = [
            ("missing_header", "grp_a h1 h2\n", "missing 'GROUP_NAME HOSTS' header"),
            ("separator_line", "GROUP_NAME    HOSTS\n----------\n", "Invalid group name"),
            ("misaligned_line", "GROUP_NAME    HOSTS\n  grp_indented h1\n", "misaligned line"),
            ("early_cont", "GROUP_NAME    HOSTS\n              h1\n", "before any group"),
        ]
        for label, raw_out, pattern in bad_outputs:
            with self.subTest(label=label):
                with self.assertRaisesRegex(tool.ConfigError, pattern):
                    tool._parse_bmgroup(raw_out)

    def test_expand_group_members_unknown_empty_nested_and_cyclic(self) -> None:
        all_hosts = {"h1", "h2", "h3", "h4"}
        groups = {
            "leaf": ["h1", "h2"],
            "nested": ["leaf/", "h3", "~h2"],
            "empty_grp": [],
            "cyc_a": ["cyc_b/"],
            "cyc_b": ["cyc_a/"],
        }
        self.assertEqual(tool._expand_group_members("nested/", groups, all_hosts, set()), {"h1", "h3"})
        self.assertEqual(tool._expand_group_members("empty_grp", groups, all_hosts, set()), set())
        with self.assertRaisesRegex(tool.ConfigError, "Unknown LSF host group referenced: 'no_such_grp'"):
            tool._expand_group_members("no_such_grp/", groups, all_hosts, set())
        with self.assertRaisesRegex(tool.ConfigError, "Cyclic LSF host group reference detected"):
            tool._expand_group_members("cyc_a", groups, all_hosts, set())

    def test_missing_or_empty_hosts_line_fails_closed(self) -> None:
        missing_hosts_bq = """
QUEUE: q_no_hosts
PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV
 40    0  Open:Active       -    -    -    -     0     0     0     0     0    0
"""
        empty_hosts_bq = """
QUEUE: q_empty_hosts
PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV
 40    0  Open:Active       -    -    -    -     0     0     0     0     0    0
HOSTS:
"""
        with self.assertRaisesRegex(tool.ConfigError, "missing required 'HOSTS:' line"):
            tool._parse_bqueues_l(missing_hosts_bq)
        with self.assertRaisesRegex(tool.ConfigError, "empty 'HOSTS:' declaration"):
            tool._parse_bqueues_l(empty_hosts_bq)
        with self.assertRaisesRegex(tool.ConfigError, "must not be empty"):
            tool._resolve_queue_hosts([], {}, {"h1"})
        self.assertEqual(tool._resolve_queue_hosts(["all"], {}, {"h1", "h2"}), {"h1", "h2"})
        self.assertEqual(tool._resolve_queue_hosts(["none"], {}, {"h1", "h2"}), set())

    def test_collect_host_info_rejects_missing_host_in_lshosts_or_lsload(self) -> None:
        bhosts_two = """
HOST_NAME          STATUS          JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV
h1                 ok              -       32      4      4      0      0      0
h2                 ok              -       64      8      8      0      0      0
"""
        lshosts_full = """
HOST_NAME      type    model  cpuf ncpus maxmem maxswp server RESOURCES
h1             X86_64  Intel  10.0    32   256G    16G    Yes   ()
h2             X86_64  Intel  10.0    64   512G    16G    Yes   ()
"""
        lshosts_missing_h2 = """
HOST_NAME      type    model  cpuf ncpus maxmem maxswp server RESOURCES
h1             X86_64  Intel  10.0    32   256G    16G    Yes   ()
"""
        lsload_full = """
HOST_NAME       status  r15s   r1m  r15m   ut    pg  ls    it   tmp   swp   mem
h1                  ok   0.1   0.1   0.1   1%   0.0   1     0  100G   16G  200G
h2                  ok   0.2   0.2   0.2   2%   0.0   1     0  100G   16G  400G
"""
        lsload_missing_h2 = """
HOST_NAME       status  r15s   r1m  r15m   ut    pg  ls    it   tmp   swp   mem
h1                  ok   0.1   0.1   0.1   1%   0.0   1     0  100G   16G  200G
"""
        runner_missing_lshosts = _make_fake_lsf_runner(
            bqueues_out="",
            bhosts_out=bhosts_two,
            lshosts_out=lshosts_missing_h2,
            lsload_out=lsload_full,
        )
        with self.assertRaisesRegex(tool.ConfigError, r"h2.*lshosts -w"):
            tool._collect_host_info(runner_missing_lshosts)

        runner_missing_lsload = _make_fake_lsf_runner(
            bqueues_out="",
            bhosts_out=bhosts_two,
            lshosts_out=lshosts_full,
            lsload_out=lsload_missing_h2,
        )
        with self.assertRaisesRegex(tool.ConfigError, r"h2.*lsload -w"):
            tool._collect_host_info(runner_missing_lsload)

        runner_ok = _make_fake_lsf_runner(
            bqueues_out="",
            bhosts_out=bhosts_two,
            lshosts_out=lshosts_full,
            lsload_out=lsload_full,
        )
        hosts = tool._collect_host_info(runner_ok)
        self.assertEqual(set(hosts.keys()), {"h1", "h2"})

    def test_shared_hosts_between_queues_not_double_counted_in_max_threads(self) -> None:
        bqueues_shared = """
QUEUE: q_heavy
PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV
 40    0  Open:Active       -    -    -    -     0     1     0     0     0    0
HOSTS:  h_shared h_mem

QUEUE: q_fast
PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV
 40    0  Open:Active       -    -    -    -     0     0     0     0     0    0
HOSTS:  h_shared h_fast
"""
        bhosts_shared_free = """
HOST_NAME          STATUS          JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV
h_shared           ok              -       64     40     40      0      0      0
h_mem              ok              -       32     22     22      0      0      0
h_fast             ok              -       64     14     14      0      0      0
"""
        lshosts_shared = """
HOST_NAME      type    model  cpuf ncpus maxmem maxswp server RESOURCES
h_shared       X86_64  Intel  10.0    64   512G    16G    Yes   ()
h_mem          X86_64  Intel  10.0    32  1024G    16G    Yes   ()
h_fast         X86_64  Intel  10.0    64   256G    16G    Yes   ()
"""
        lsload_shared = """
HOST_NAME       status  r15s   r1m  r15m   ut    pg  ls    it   tmp   swp   mem
h_shared            ok   0.1   0.1   0.1   1%   0.0   1     0  100G   16G  400G
h_mem               ok   0.1   0.1   0.1   1%   0.0   1     0  100G   16G  900G
h_fast              ok   0.1   0.1   0.1   1%   0.0   1     0  100G   16G  200G
"""
        fake_free = _make_fake_lsf_runner(
            bqueues_out=bqueues_shared,
            bhosts_out=bhosts_shared_free,
            lshosts_out=lshosts_shared,
            lsload_out=lsload_shared,
        )
        metrics_free = tool.probe_lsf_queues(["q_heavy", "q_fast"], runner=fake_free)
        phase_queues_free = tool.select_phase_queues(metrics_free, err_stream=io.StringIO())
        self.assertEqual(phase_queues_free["Buckets"].name, "q_heavy")
        self.assertEqual(phase_queues_free["Import"].name, "q_fast")
        # h_shared free=24, h_mem free=10, h_fast free=50 => 24 + 10 + 50 = 84 (not 34 + 74 = 108)
        self.assertEqual(tool.compute_max_threads(phase_queues_free, None), 84)

        bhosts_shared_full = """
HOST_NAME          STATUS          JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV
h_shared           closed_Full     -       64     64     64      0      0      0
h_mem              closed_Full     -       32     32     32      0      0      0
h_fast             closed_Full     -       64     64     64      0      0      0
"""
        fake_full = _make_fake_lsf_runner(
            bqueues_out=bqueues_shared,
            bhosts_out=bhosts_shared_full,
            lshosts_out=lshosts_shared,
            lsload_out=lsload_shared,
        )
        metrics_full = tool.probe_lsf_queues(["q_heavy", "q_fast"], runner=fake_full)
        phase_queues_full = tool.select_phase_queues(metrics_full, err_stream=io.StringIO())
        # h_shared max=64, h_mem max=32, h_fast max=64 => 64 + 32 + 64 = 160 (not 96 + 128 = 224)
        self.assertEqual(tool.compute_max_threads(phase_queues_full, None), 160)

    def test_file_write_and_unlink_oserror_return_exit_2_without_partial_files(self) -> None:
        bqueues_ok = """
QUEUE: q1
PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV
 40    0  Open:Active       -    -    -    -     0     0     0     0     0    0
HOSTS:  all
"""
        bhosts_ok = """
HOST_NAME          STATUS          JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV
h1                 ok              -       32      0      0      0      0      0
"""
        lshosts_ok = """
HOST_NAME      type    model  cpuf ncpus maxmem maxswp server RESOURCES
h1             X86_64  Intel  10.0    32   256G    16G    Yes   ()
"""
        lsload_ok = """
HOST_NAME       status  r15s   r1m  r15m   ut    pg  ls    it   tmp   swp   mem
h1                  ok   0.1   0.1   0.1   1%   0.0   1     0  100G   16G  200G
"""
        fake_runner = _make_fake_lsf_runner(
            bqueues_out=bqueues_ok,
            bhosts_out=bhosts_ok,
            lshosts_out=lshosts_ok,
            lsload_out=lsload_ok,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p_bsub_true = self._write_toml(
                root,
                f"[database]\nname='io_err'\n[env]\nemu_root='{tmp}'\nbsub=true\nqueues=['q1']\n",
                "io_err.toml",
            )
            with chdir(root):
                # Case 1: mkdir failure when comdir points to an existing regular file
                (root / "file_as_comdir").write_text("not a dir", encoding="utf-8")
                err1 = io.StringIO()
                with mock.patch.object(tool, "_run_lsf_cmd", side_effect=fake_runner):
                    with redirect_stderr(err1):
                        rc1 = tool.main(["--db-cfg", str(p_bsub_true), "--comdir", "file_as_comdir"])
                self.assertEqual(rc1, 2)
                self.assertIn("ERROR: Failed to write", err1.getvalue())

                # Case 2: os.replace failure cleans up temp file and leaves no partial computeFarm.json
                err2 = io.StringIO()
                with mock.patch.object(tool, "_run_lsf_cmd", side_effect=fake_runner):
                    with mock.patch.object(tool.os, "replace", side_effect=PermissionError("disk full")):
                        with redirect_stderr(err2):
                            rc2 = tool.main(["--db-cfg", str(p_bsub_true), "--comdir", "com_replace_fail"])
                self.assertEqual(rc2, 2)
                self.assertIn("ERROR: Failed to write", err2.getvalue())
                target_dir = root / "com_replace_fail" / "io_err"
                self.assertFalse((target_dir / "computeFarm.json").exists())
                self.assertEqual(list(target_dir.glob(".computeFarm.json.*.tmp")), [])

                # Case 3: bsub=false stale unlink OSError returns exit code 2
                p_bsub_false = self._write_toml(
                    root,
                    f"[database]\nname='rm_err'\n[env]\nemu_root='{tmp}'\nbsub=false\n",
                    "rm_err.toml",
                )
                stale_file = root / "com_unlink_fail" / "rm_err" / "computeFarm.json"
                stale_file.parent.mkdir(parents=True)
                stale_file.write_text("stale", encoding="utf-8")
                err3 = io.StringIO()
                with mock.patch.object(tool.Path, "unlink", side_effect=PermissionError("read-only")):
                    with redirect_stderr(err3):
                        rc3 = tool.main(["--db-cfg", str(p_bsub_false), "--comdir", "com_unlink_fail"])
                self.assertEqual(rc3, 2)
                self.assertIn("ERROR: Failed to remove stale", err3.getvalue())

    def test_executable_smoke_help_and_example_bsub_false(self) -> None:
        res_help = subprocess.run(
            [sys.executable, str(_TOOL_PATH), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_help.returncode, 0)
        self.assertIn("Probe LSF queues", res_help.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            res_ex = subprocess.run(
                [
                    sys.executable,
                    str(_TOOL_PATH),
                    "--db-cfg",
                    str(_REPO_ROOT / "examples" / "ixcom_database"),
                    "--comdir",
                    tmp,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_ex.returncode, 0)
            self.assertIn("SKIP: [env].bsub is false", res_ex.stdout)

    def test_keyboard_interrupt_returns_130(self) -> None:
        err = io.StringIO()
        with mock.patch.object(tool, "load_farm_inputs", side_effect=KeyboardInterrupt):
            with redirect_stderr(err):
                rc = tool.main(["--db-cfg", "any", "--comdir", "com"])
        self.assertEqual(rc, 130)
        self.assertIn("ERROR: Interrupted by user (Ctrl+C)", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())


if __name__ == "__main__":
    unittest.main()
