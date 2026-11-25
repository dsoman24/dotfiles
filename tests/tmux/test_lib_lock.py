"""Unit tests for tmux/.config/tmux/scripts/lib/lock.sh."""

from __future__ import annotations

import hashlib
import os
import shutil
import signal
import subprocess
import sys
import unittest
from pathlib import Path

from tests.common import BASH, IsolatedEnv, PYTHON, TMUX_SCRIPTS_DIR, wait_for
from tests.tmux.helpers import reap_pids_from_file

LOCK_SH = TMUX_SCRIPTS_DIR / "lib" / "lock.sh"


class TestLibLock(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_lock_")
        self.addCleanup(self.iso.cleanup)
        self.pid_file = self.iso.root / "bg.pids"
        self.addCleanup(reap_pids_from_file, self.pid_file)

    def _run_lib(
        self,
        snippet: str,
        *,
        args: list[str] = (),
        extra_env: dict[str, str | None] | None = None,
        path: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        cmd = f'source "{LOCK_SH}" && {snippet}'
        return self.iso.run_bash(cmd, args=list(args), extra_env=extra_env, path=path, cmd_string=True)

    def test_tmux_lock_dir_xdg_default_and_failure(self) -> None:
        r1 = self._run_lib("tmux_lock_dir")
        self.assertEqual(r1.returncode, 0)
        self.assertEqual(r1.stdout.strip(), str(self.iso.state / "tmux-locks"))
        self.assertTrue((self.iso.state / "tmux-locks").is_dir())

        # Unset XDG_STATE_HOME -> falls back to $HOME/.local/state/tmux-locks
        r2 = self._run_lib("tmux_lock_dir", extra_env={"XDG_STATE_HOME": None})
        self.assertEqual(r2.returncode, 0)
        self.assertEqual(r2.stdout.strip(), str(self.iso.home / ".local" / "state" / "tmux-locks"))

        # Regular file blocking dir creation -> returns 1
        blocker = self.iso.root / "state_file"
        blocker.write_text("not a dir", encoding="utf-8")
        r3 = self._run_lib("tmux_lock_dir", extra_env={"XDG_STATE_HOME": str(blocker)})
        self.assertNotEqual(r3.returncode, 0)

    def test_tmux_atomic_write_permissions_content_and_cleanup(self) -> None:
        target = self.iso.root / "nested" / "sub" / "payload.txt"
        r1 = self._run_lib('umask 077; tmux_atomic_write "$1" "$2"', args=[str(target), "-n\nline2\\back"])
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(target.read_text(encoding="utf-8"), "-n\nline2\\back\n")
        self.assertEqual(target.stat().st_mode & 0o777, 0o644)
        # No leftover dot-temp files
        self.assertEqual([p.name for p in target.parent.iterdir()], ["payload.txt"])

        # Atomic replacement changes inode
        ino1 = target.stat().st_ino
        r2 = self._run_lib('tmux_atomic_write "$1" "$2"', args=[str(target), "second"])
        self.assertEqual(r2.returncode, 0)
        self.assertEqual(target.read_text(encoding="utf-8"), "second\n")
        self.assertNotEqual(target.stat().st_ino, ino1)

        # Failure in mv cleans up temp file and returns 1
        self.iso.add_dispatcher("mv", default={"stderr": "mv boom\n", "rc": 1})
        r3 = self._run_lib('tmux_atomic_write "$1" "$2"', args=[str(target), "third"])
        self.assertNotEqual(r3.returncode, 0)
        self.assertEqual(target.read_text(encoding="utf-8"), "second\n")
        self.assertEqual([p.name for p in target.parent.iterdir()], ["payload.txt"])
        (self.iso.bin_dir / "mv").unlink()

        # Failure in mkdir (parent path blocked by regular file) returns 1
        blocker = self.iso.root / "file_blocker"
        blocker.write_text("x", encoding="utf-8")
        r_mkdir = self._run_lib('tmux_atomic_write "$1" "$2"', args=[str(blocker / "child.txt"), "val"])
        self.assertEqual(r_mkdir.returncode, 1)

        # Failure in mktemp returns 1 and leaves target untouched
        self.iso.add_dispatcher("mktemp", default={"stderr": "mktemp boom\n", "rc": 1})
        r_mktemp = self._run_lib('tmux_atomic_write "$1" "$2"', args=[str(target), "fourth"])
        self.assertEqual(r_mktemp.returncode, 1)
        self.assertEqual(target.read_text(encoding="utf-8"), "second\n")

    def test_lock_name_canonicalization_symlinks_and_hashers(self) -> None:
        real_dir = self.iso.root / "real_agents"
        real_dir.mkdir()
        link_dir = self.iso.root / "stowed_agents"
        link_dir.mkdir()
        for suffix in (".sh", "_theme.sh", "_quota.sh", "_status.sh"):
            f = real_dir / f"claude{suffix}"
            f.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            (link_dir / f"claude{suffix}").symlink_to(Path("..") / "real_agents" / f"claude{suffix}")

        # Absolute symlink and multi-hop (relative -> absolute) symlink resolve to same stem
        abs_link = link_dir / "abs_claude_quota.sh"
        abs_link.symlink_to(real_dir.resolve() / "claude_quota.sh")
        hop2 = link_dir / "hop2.sh"
        hop2.symlink_to(real_dir.resolve() / "claude_theme.sh")
        hop1 = link_dir / "hop1.sh"
        hop1.symlink_to(Path("hop2.sh"))

        names = []
        for p in (
            real_dir / "claude.sh",
            real_dir / "claude_theme.sh",
            real_dir / "claude_quota.sh",
            real_dir / "claude_status.sh",
            link_dir / "claude_theme.sh",
            link_dir / "claude_quota.sh",
            link_dir / "claude_status.sh",
            abs_link,
            hop1,
        ):
            r = self._run_lib('tmux_lock_name "$1"', args=[str(p)])
            self.assertEqual(r.returncode, 0)
            names.append(r.stdout.strip())
        self.assertEqual(len(set(names)), 1, f"All hook variants & symlinks must share one lock name: {names}")

        # Verify SHA-256 prefix matches hashlib.sha256 of canonical stem
        canonical_stem = str(real_dir.resolve() / "claude")
        expected_hash = hashlib.sha256(canonical_stem.encode("utf-8")).hexdigest()[:12]
        self.assertEqual(names[0], f"claude-{expected_hash}")

        # Broken symlink resolves cleanly without error
        broken_link = link_dir / "broken_link.sh"
        broken_link.symlink_to(self.iso.root / "nonexistent_dir" / "ghost_quota.sh")
        r_broken = self._run_lib('tmux_lock_name "$1"', args=[str(broken_link)])
        self.assertEqual(r_broken.returncode, 0)
        self.assertTrue(r_broken.stdout.strip().startswith("ghost-"), r_broken.stdout)

        # Circular symlink terminates cleanly (16-hop cap)
        cyc_a = self.iso.root / "cyc_a.sh"
        cyc_b = self.iso.root / "cyc_b.sh"
        cyc_a.symlink_to(cyc_b)
        cyc_b.symlink_to(cyc_a)
        self.assertEqual(self._run_lib('tmux_lock_name "$1"', args=[str(cyc_a)]).returncode, 0)

        # Special-char basename sanitization (`my agent@1:2_theme.sh` -> `my_agent_1_2-<hash>`)
        special = real_dir / "my agent@1:2_theme.sh"
        special.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        r_spec = self._run_lib('tmux_lock_name "$1"', args=[str(special)])
        self.assertEqual(r_spec.returncode, 0)
        spec_stem = str(real_dir.resolve() / "my agent@1:2")
        spec_hash = hashlib.sha256(spec_stem.encode("utf-8")).hexdigest()[:12]
        self.assertEqual(r_spec.stdout.strip(), f"my_agent_1_2-{spec_hash}")

        # Empty stem -> listener-<hash>
        r_empty = self._run_lib('tmux_lock_name "$1"', args=[str(real_dir / ".sh")])
        self.assertTrue(r_empty.stdout.strip().startswith("listener-"), r_empty.stdout)

        # sha256sum hasher (restricted PATH with sha256sum and without shasum) matches shasum output
        if shutil.which("sha256sum"):
            sha256_path = self.iso.make_restricted_path(
                exclude={"shasum"},
                extra_tools={"sha256sum"},
                prepend_shims=False,
            )
            r_sha256 = self._run_lib('tmux_lock_name "$1"', args=[str(real_dir / "claude_theme.sh")], path=sha256_path)
        else:
            shim = self.iso.add_script_shim(
                "sha256sum",
                f"#!{PYTHON}\nimport hashlib, sys\nprint(hashlib.sha256(sys.stdin.buffer.read()).hexdigest() + '  -')\n",
            )
            try:
                sha256_path = self.iso.make_restricted_path(exclude={"shasum"}, prepend_shims=True)
                r_sha256 = self._run_lib('tmux_lock_name "$1"', args=[str(real_dir / "claude_theme.sh")], path=sha256_path)
            finally:
                shim.unlink(missing_ok=True)
        self.assertEqual(r_sha256.returncode, 0, r_sha256.stderr)
        self.assertEqual(r_sha256.stdout.strip(), names[0])

        # cksum fallback when both shasum and sha256sum are absent
        cksum_path = self.iso.make_restricted_path(exclude={"shasum", "sha256sum"}, prepend_shims=False)
        r_ck = self._run_lib('tmux_lock_name "$1"', args=[str(real_dir / "claude_theme.sh")], path=cksum_path)
        self.assertEqual(r_ck.returncode, 0)
        self.assertRegex(r_ck.stdout.strip(), r"^claude-[0-9]+-[0-9]+$")

    def test_with_lock_mutual_exclusion_parallel_stems_and_exit_codes(self) -> None:
        # Exit code propagation
        self.assertEqual(self._run_lib('tmux_with_lock /tmp/k.sh sh -c "exit 42"').returncode, 42)

        # Mutual exclusion across 8 concurrent processes on same stem (theme + quota aliases)
        counter = self.iso.root / "counter.txt"
        counter.write_text("0\n", encoding="utf-8")
        guard = self.iso.root / "active.guard"
        overlap_flag = self.iso.root / "overlap.err"
        worker = self.iso.root / "inc.sh"
        worker.write_text(
            f"""#!/usr/bin/env bash
if ! mkdir "{guard}" 2>/dev/null; then
  echo OVERLAP >> "{overlap_flag}"
  exit 2
fi
val=$(cat "{counter}")
sleep 0.02
echo $((val + 1)) > "{counter}"
rmdir "{guard}"
""",
            encoding="utf-8",
        )
        worker.chmod(0o755)

        procs = []
        env = self.iso.base_env()
        for i in range(8):
            suffix = ("_theme.sh", "_quota.sh", "_status.sh")[i % 3]
            key = str(self.iso.root / f"agent{suffix}")
            p = subprocess.Popen(
                [BASH, "-c", f'source "{LOCK_SH}" && tmux_with_lock "$1" "{worker}"', "_", key],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            procs.append(p)
        for p in procs:
            out, err = p.communicate(timeout=10.0)
            self.assertEqual(p.returncode, 0, f"worker failed: out={out} err={err}")
        self.assertFalse(overlap_flag.exists(), "Critical section overlapped!")
        self.assertEqual(counter.read_text(encoding="utf-8").strip(), "8")

        # Distinct stems run in parallel without blocking each other
        e1 = self.iso.root / "e1"
        e2 = self.iso.root / "e2"
        rel = self.iso.root / "rel"
        gate_script = self.iso.root / "gate.sh"
        gate_script.write_text(
            f"""#!/usr/bin/env bash
touch "$1"
for _ in $(seq 1 300); do [[ -e "{rel}" ]] && break; sleep 0.01; done
""",
            encoding="utf-8",
        )
        gate_script.chmod(0o755)
        p1 = subprocess.Popen(
            [BASH, "-c", f'source "{LOCK_SH}" && tmux_with_lock "{self.iso.root}/one_theme.sh" "{gate_script}" "{e1}"'],
            env=env,
        )
        p2 = subprocess.Popen(
            [BASH, "-c", f'source "{LOCK_SH}" && tmux_with_lock "{self.iso.root}/two_theme.sh" "{gate_script}" "{e2}"'],
            env=env,
        )
        try:
            self.assertTrue(wait_for(lambda: e1.exists() and e2.exists(), timeout=3.0))
        finally:
            rel.touch()
            p1.wait(timeout=5.0)
            p2.wait(timeout=5.0)
        self.assertEqual(p1.returncode, 0)
        self.assertEqual(p2.returncode, 0)

    def test_with_lock_sigkill_autorelease_and_fd_non_inheritance(self) -> None:
        env = self.iso.base_env()
        key = str(self.iso.root / "kill_test.sh")
        entered = self.iso.root / "entered"
        holder_script = self.iso.root / "hold.sh"
        holder_script.write_text(
            f"""#!/usr/bin/env bash
touch "{entered}"
exec sleep 30
""",
            encoding="utf-8",
        )
        holder_script.chmod(0o755)

        holder = subprocess.Popen(
            [BASH, "-c", f'source "{LOCK_SH}" && tmux_with_lock "$1" "{holder_script}"', "_", key],
            env=env,
            start_new_session=True,
        )
        try:
            self.assertTrue(wait_for(entered.exists, timeout=3.0))
            os.killpg(holder.pid, signal.SIGKILL)
            holder.wait(timeout=5.0)
        except Exception:
            try:
                os.killpg(holder.pid, signal.SIGKILL)
            except OSError:
                pass
            raise

        # Next waiter acquires immediately after SIGKILL
        r_after = self._run_lib('tmux_with_lock "$1" true', args=[key])
        self.assertEqual(r_after.returncode, 0)

        # Background grandchild must NOT keep the lock held after parent exits
        spawner = self.iso.root / "spawn_bg.sh"
        spawner.write_text(
            f"""#!/usr/bin/env bash
sleep 30 </dev/null >/dev/null 2>&1 &
echo $! >> "{self.pid_file}"
""",
            encoding="utf-8",
        )
        spawner.chmod(0o755)
        r_spawn = self._run_lib('tmux_with_lock "$1" "$2"', args=[key, str(spawner)])
        self.assertEqual(r_spawn.returncode, 0)
        # Re-acquiring lock must return immediately (well under 30s)
        r_reacq = self._run_lib('tmux_with_lock "$1" true', args=[key])
        self.assertEqual(r_reacq.returncode, 0)

    def test_with_lock_backends_shell_function_python3_and_unlocked_fallback(self) -> None:
        key = str(self.iso.root / "backend.sh")
        # 1. Shell function (exercises `lockf -s 9` on macOS or `flock -x 9` on Linux)
        r_fn = self._run_lib('my_fn() { printf "FROM_FN:%s\\n" "$1"; }; tmux_with_lock "$1" my_fn ok', args=[key])
        self.assertEqual(r_fn.returncode, 0, r_fn.stderr)
        self.assertEqual(r_fn.stdout.strip(), "FROM_FN:ok")

        # 2. Python3 fcntl.flock tier (hide flock and lockf from PATH)
        py_only_path = self.iso.make_restricted_path(
            exclude={"flock", "lockf"},
            extra_tools={"python3"},
            prepend_shims=False,
        )
        r_py = self._run_lib('tmux_with_lock "$1" printf "PY_LOCK\\n"', args=[key], path=py_only_path)
        self.assertEqual(r_py.returncode, 0, r_py.stderr)
        self.assertEqual(r_py.stdout.strip(), "PY_LOCK")

        # 3. Unlocked fallback (hide flock, lockf, python3)
        none_path = self.iso.make_restricted_path(
            exclude={"flock", "lockf", "python3"},
            prepend_shims=False,
        )
        r_none = self._run_lib('tmux_with_lock "$1" printf "UNLOCKED\\n"', args=[key], path=none_path)
        self.assertEqual(r_none.returncode, 0, r_none.stderr)
        self.assertEqual(r_none.stdout.strip(), "UNLOCKED")

    def test_with_lock_dir_failure_bash_fn_mutex_and_fd_non_inheritance(self) -> None:
        # tmux_lock_dir failure propagates rc=1 without executing the command
        blocker = self.iso.root / "state_blocker"
        blocker.write_text("file", encoding="utf-8")
        marker = self.iso.root / "should_not_exist"
        r_fail = self._run_lib(
            'tmux_with_lock "$1" touch "$2"',
            args=[str(self.iso.root / "dirfail.sh"), str(marker)],
            extra_env={"XDG_STATE_HOME": str(blocker)},
        )
        self.assertEqual(r_fail.returncode, 1)
        self.assertFalse(marker.exists())

        # Bash function fd non-inheritance (exercises `lockf -s 9` + `9>&-` on macOS)
        fn_key = str(self.iso.root / "fn_lock.sh")
        r_bg = self._run_lib(
            f"""
            spawn_bg() {{
                sleep 30 </dev/null >/dev/null 2>&1 &
                echo $! >> "{self.pid_file}"
            }}
            tmux_with_lock "$1" spawn_bg
            """,
            args=[fn_key],
        )
        self.assertEqual(r_bg.returncode, 0, r_bg.stderr)
        r_reacq = self._run_lib('tmux_with_lock "$1" true', args=[fn_key])
        self.assertEqual(r_reacq.returncode, 0, r_reacq.stderr)

        # Bash function non-zero exit code propagation
        r_rc = self._run_lib('fail_fn() { return 29; }; tmux_with_lock "$1" fail_fn', args=[fn_key])
        self.assertEqual(r_rc.returncode, 29)

        # Bash function mutual exclusion across 4 concurrent processes (exercises `lockf -s 9` + `9>&-` on macOS)
        counter = self.iso.root / "fn_counter.txt"
        counter.write_text("0\n", encoding="utf-8")
        guard = self.iso.root / "fn_guard"
        overlap = self.iso.root / "fn_overlap"
        snippet = f"""
            source "{LOCK_SH}"
            inc_fn() {{
                if ! mkdir "{guard}" 2>/dev/null; then
                    echo OVERLAP >> "{overlap}"
                    return 2
                fi
                val=$(cat "{counter}")
                sleep 0.03
                echo $((val + 1)) > "{counter}"
                rmdir "{guard}"
            }}
            tmux_with_lock "$1" inc_fn
        """
        env = self.iso.base_env()
        procs = [
            subprocess.Popen(
                [BASH, "-c", snippet, "_", fn_key],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(4)
        ]
        for p in procs:
            out, err = p.communicate(timeout=15.0)
            self.assertEqual(p.returncode, 0, f"fn worker failed: out={out} err={err}")
        self.assertFalse(overlap.exists(), "Bash function critical section overlapped!")
        self.assertEqual(counter.read_text(encoding="utf-8").strip(), "4")

    def test_with_lock_python3_backend_mutex_exit_code_and_mode(self) -> None:
        py_only_path = self.iso.make_restricted_path(
            exclude={"flock", "lockf"},
            extra_tools={"python3"},
            prepend_shims=False,
        )
        key = str(self.iso.root / "py_backend_only.sh")

        # Non-zero exit code propagation (37) and 0o600 lock file mode
        r_rc = self._run_lib('tmux_with_lock "$1" sh -c "exit 37"', args=[key], path=py_only_path)
        self.assertEqual(r_rc.returncode, 37)
        lock_name = self._run_lib('tmux_lock_name "$1"', args=[key], path=py_only_path).stdout.strip()
        lock_file = self.iso.state / "tmux-locks" / f"{lock_name}.lock"
        self.assertTrue(lock_file.is_file())
        self.assertEqual(lock_file.stat().st_mode & 0o777, 0o600)

        # Mutual exclusion across 6 concurrent processes using python3 fcntl.flock backend
        counter = self.iso.root / "py_counter.txt"
        counter.write_text("0\n", encoding="utf-8")
        guard = self.iso.root / "py_guard"
        overlap = self.iso.root / "py_overlap"
        worker = self.iso.root / "py_inc.sh"
        worker.write_text(
            f"""#!/usr/bin/env bash
if ! mkdir "{guard}" 2>/dev/null; then
  echo OVERLAP >> "{overlap}"
  exit 2
fi
val=$(cat "{counter}")
sleep 0.02
echo $((val + 1)) > "{counter}"
rmdir "{guard}"
""",
            encoding="utf-8",
        )
        worker.chmod(0o755)
        env = self.iso.base_env(path=py_only_path)
        procs = [
            subprocess.Popen(
                [BASH, "-c", f'source "{LOCK_SH}" && tmux_with_lock "$1" "{worker}"', "_", key],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(6)
        ]
        for p in procs:
            out, err = p.communicate(timeout=10.0)
            self.assertEqual(p.returncode, 0, f"py worker failed: out={out} err={err}")
        self.assertFalse(overlap.exists(), "Python3 lock backend overlapped!")
        self.assertEqual(counter.read_text(encoding="utf-8").strip(), "6")

    def test_with_lock_shimmed_flock_backend(self) -> None:
        flock_log = self.iso.root / "flock_calls.log"
        self.iso.add_script_shim(
            "flock",
            f"""#!{PYTHON}
import fcntl, os, sys
if len(sys.argv) >= 3 and sys.argv[1] == "-x":
    fd = int(sys.argv[2])
    fcntl.flock(fd, fcntl.LOCK_EX)
    with open({str(flock_log)!r}, "a", encoding="utf-8") as lf:
        lf.write(f"flock:{{fd}}\\n")
    sys.exit(0)
sys.exit(2)
""",
        )
        key = str(self.iso.root / "flock_shim.sh")

        # 1. Exit code propagation & bash function execution
        r_rc = self._run_lib('fn_err() { return 23; }; tmux_with_lock "$1" fn_err', args=[key])
        self.assertEqual(r_rc.returncode, 23)
        self.assertIn("flock:9", flock_log.read_text(encoding="utf-8"))

        # 2. fd non-inheritance (9>&- closes lock fd for background grandchild)
        r_bg = self._run_lib(
            f"""
            spawn_bg() {{
                sleep 30 </dev/null >/dev/null 2>&1 &
                echo $! >> "{self.pid_file}"
            }}
            tmux_with_lock "$1" spawn_bg
            """,
            args=[key],
        )
        self.assertEqual(r_bg.returncode, 0, r_bg.stderr)
        self.assertEqual(self._run_lib('tmux_with_lock "$1" true', args=[key]).returncode, 0)

        # 3. Mutual exclusion across 6 concurrent processes via shimmed flock
        counter = self.iso.root / "flock_counter.txt"
        counter.write_text("0\n", encoding="utf-8")
        guard = self.iso.root / "flock_guard"
        overlap = self.iso.root / "flock_overlap"
        snippet = f"""
            source "{LOCK_SH}"
            inc_fn() {{
                if ! mkdir "{guard}" 2>/dev/null; then
                    echo OVERLAP >> "{overlap}"
                    return 2
                fi
                val=$(cat "{counter}")
                sleep 0.02
                echo $((val + 1)) > "{counter}"
                rmdir "{guard}"
            }}
            tmux_with_lock "$1" inc_fn
        """
        env = self.iso.base_env()
        procs = [
            subprocess.Popen(
                [BASH, "-c", snippet, "_", key],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(6)
        ]
        for p in procs:
            out, err = p.communicate(timeout=10.0)
            self.assertEqual(p.returncode, 0, f"flock worker failed: out={out} err={err}")
        self.assertFalse(overlap.exists(), "Shimmed flock backend overlapped!")
        self.assertEqual(counter.read_text(encoding="utf-8").strip(), "6")

        # 4. Failing flock returns 1 without executing the guarded command
        self.iso.add_script_shim("flock", "#!/bin/sh\nexit 1\n")
        marker = self.iso.root / "flock_fail_marker"
        r_fail = self._run_lib('tmux_with_lock "$1" touch "$2"', args=[key, str(marker)])
        self.assertEqual(r_fail.returncode, 1)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
