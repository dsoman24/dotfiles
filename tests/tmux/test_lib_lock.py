"""Unit tests for tmux/.config/tmux/scripts/lib/lock.sh."""

from __future__ import annotations

import hashlib
import os
import signal
import subprocess
import sys
import unittest
from pathlib import Path

from tests.common import BASH, IsolatedEnv, TMUX_SCRIPTS_DIR, wait_for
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

    def test_lock_name_canonicalization_symlinks_and_hashers(self) -> None:
        real_dir = self.iso.root / "real_agents"
        real_dir.mkdir()
        link_dir = self.iso.root / "stowed_agents"
        link_dir.mkdir()
        for suffix in (".sh", "_theme.sh", "_quota.sh"):
            f = real_dir / f"claude{suffix}"
            f.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            (link_dir / f"claude{suffix}").symlink_to(Path("..") / "real_agents" / f"claude{suffix}")

        names = []
        for p in (
            real_dir / "claude.sh",
            real_dir / "claude_theme.sh",
            real_dir / "claude_quota.sh",
            link_dir / "claude_theme.sh",
            link_dir / "claude_quota.sh",
        ):
            r = self._run_lib('tmux_lock_name "$1"', args=[str(p)])
            self.assertEqual(r.returncode, 0)
            names.append(r.stdout.strip())
        self.assertEqual(len(set(names)), 1, f"All hook variants & symlinks must share one lock name: {names}")

        # Verify SHA-256 prefix matches hashlib.sha256 of canonical stem
        canonical_stem = str(real_dir.resolve() / "claude")
        expected_hash = hashlib.sha256(canonical_stem.encode("utf-8")).hexdigest()[:12]
        self.assertEqual(names[0], f"claude-{expected_hash}")

        # Circular symlink terminates cleanly (16-hop cap)
        cyc_a = self.iso.root / "cyc_a.sh"
        cyc_b = self.iso.root / "cyc_b.sh"
        cyc_a.symlink_to(cyc_b)
        cyc_b.symlink_to(cyc_a)
        self.assertEqual(self._run_lib('tmux_lock_name "$1"', args=[str(cyc_a)]).returncode, 0)

        # Weird basename sanitization and empty stem -> listener-<hash>
        r_empty = self._run_lib('tmux_lock_name "$1"', args=[str(real_dir / ".sh")])
        self.assertTrue(r_empty.stdout.strip().startswith("listener-"), r_empty.stdout)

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
            key = str(self.iso.root / ("agent_theme.sh" if i % 2 == 0 else "agent_quota.sh"))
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


if __name__ == "__main__":
    unittest.main()
