"""Unit tests for tmux/.config/tmux/scripts/lib/lock.sh."""

from __future__ import annotations

import hashlib
import os
import shutil
import signal
import subprocess
import unittest
from pathlib import Path

from tests.common import BASH, PYTHON, TMUX_SCRIPTS_DIR, wait_for
from tests.tmux.helpers import TmuxIsoTestCase, reap_pids_from_file

LOCK_SH = TMUX_SCRIPTS_DIR / "lib" / "lock.sh"


class TestLibLock(TmuxIsoTestCase):
    iso_prefix = "tmux_lock_"

    def setUp(self) -> None:
        super().setUp()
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
        return self.iso.run_bash(f'source "{LOCK_SH}" && {snippet}', args=list(args), extra_env=extra_env, path=path, cmd_string=True)

    def _assert_mutex(self, tag: str, *, key_fn=None, bash_fn: bool = False, n: int = 6, path: str | None = None) -> None:
        counter = self.iso.root / f"{tag}_counter.txt"
        counter.write_text("0\n", encoding="utf-8")
        guard = self.iso.root / f"{tag}_guard"
        overlap = self.iso.root / f"{tag}_overlap"
        env = self.iso.base_env(path=path)

        if bash_fn:
            snippet = f"""
                source "{LOCK_SH}"
                inc_fn() {{
                    if ! mkdir "{guard}" 2>/dev/null; then echo OVERLAP >> "{overlap}"; return 2; fi
                    val=$(cat "{counter}"); sleep 0.02; echo $((val + 1)) > "{counter}"
                    rmdir "{guard}"
                }}
                tmux_with_lock "$1" inc_fn
            """
        else:
            worker = self.iso.root / f"{tag}_inc.sh"
            worker.write_text(
                f'#!/usr/bin/env bash\nif ! mkdir "{guard}" 2>/dev/null; then echo OVERLAP >> "{overlap}"; exit 2; fi\n'
                f'val=$(cat "{counter}"); sleep 0.02; echo $((val + 1)) > "{counter}"; rmdir "{guard}"\n',
                encoding="utf-8",
            )
            worker.chmod(0o755)
            snippet = f'source "{LOCK_SH}" && tmux_with_lock "$1" "{worker}"'

        procs = [
            subprocess.Popen(
                [BASH, "-c", snippet, "_", key_fn(i) if key_fn else str(self.iso.root / f"{tag}.sh")],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for i in range(n)
        ]
        for p in procs:
            out, err = p.communicate(timeout=15.0)
            self.assertEqual(p.returncode, 0, f"{tag} worker failed: out={out} err={err}")
        self.assertFalse(overlap.exists(), f"{tag} critical section overlapped!")
        self.assertEqual(counter.read_text(encoding="utf-8").strip(), str(n))

    def _assert_fd_not_inherited(self, key: str, *, bash_fn: bool = False, path: str | None = None) -> None:
        if bash_fn:
            r_spawn = self._run_lib(
                f'spawn_bg() {{ sleep 30 </dev/null >/dev/null 2>&1 & echo $! >> "{self.pid_file}"; }}; tmux_with_lock "$1" spawn_bg',
                args=[key],
                path=path,
            )
        else:
            spawner = self.iso.root / "spawn_bg.sh"
            spawner.write_text(f'#!/usr/bin/env bash\nsleep 30 </dev/null >/dev/null 2>&1 &\necho $! >> "{self.pid_file}"\n', encoding="utf-8")
            spawner.chmod(0o755)
            r_spawn = self._run_lib('tmux_with_lock "$1" "$2"', args=[key, str(spawner)], path=path)
        self.assertEqual(r_spawn.returncode, 0, r_spawn.stderr)
        self.assertEqual(self._run_lib('tmux_with_lock "$1" true', args=[key], path=path).returncode, 0)

    def test_tmux_lock_dir_and_atomic_write(self) -> None:
        r1 = self._run_lib("tmux_lock_dir")
        self.assertEqual((r1.returncode, r1.stdout.strip()), (0, str(self.iso.state / "tmux-locks")))
        self.assertTrue((self.iso.state / "tmux-locks").is_dir())
        r2 = self._run_lib("tmux_lock_dir", extra_env={"XDG_STATE_HOME": None})
        self.assertEqual((r2.returncode, r2.stdout.strip()), (0, str(self.iso.home / ".local" / "state" / "tmux-locks")))

        blocker = self.iso.root / "state_file"
        blocker.write_text("not a dir", encoding="utf-8")
        self.assertNotEqual(self._run_lib("tmux_lock_dir", extra_env={"XDG_STATE_HOME": str(blocker)}).returncode, 0)

        target = self.iso.root / "nested" / "sub" / "payload.txt"
        r_aw = self._run_lib('umask 077; tmux_atomic_write "$1" "$2"', args=[str(target), "-n\nline2\\back"])
        self.assertEqual((r_aw.returncode, target.read_text(encoding="utf-8"), target.stat().st_mode & 0o777), (0, "-n\nline2\\back\n", 0o644))
        self.assertEqual([p.name for p in target.parent.iterdir()], ["payload.txt"])

        self.assertEqual(self._run_lib('tmux_atomic_write "$1" "$2"', args=[str(target), "second"]).returncode, 0)
        self.assertEqual(target.read_text(encoding="utf-8"), "second\n")

        self.iso.add_dispatcher("mv", default={"stderr": "mv boom\n", "rc": 1})
        self.assertNotEqual(self._run_lib('tmux_atomic_write "$1" "$2"', args=[str(target), "third"]).returncode, 0)
        self.assertEqual((target.read_text(encoding="utf-8"), [p.name for p in target.parent.iterdir()]), ("second\n", ["payload.txt"]))
        (self.iso.bin_dir / "mv").unlink()

        self.assertEqual(self._run_lib('tmux_atomic_write "$1" "$2"', args=[str(blocker / "child.txt"), "val"]).returncode, 1)
        self.iso.add_dispatcher("mktemp", default={"stderr": "mktemp boom\n", "rc": 1})
        self.assertEqual(self._run_lib('tmux_atomic_write "$1" "$2"', args=[str(target), "fourth"]).returncode, 1)
        self.assertEqual(target.read_text(encoding="utf-8"), "second\n")

    def test_lock_name_canonicalization_symlinks_and_hashers(self) -> None:
        real_dir, link_dir = self.iso.root / "real_agents", self.iso.root / "stowed_agents"
        real_dir.mkdir()
        link_dir.mkdir()
        for suffix in (".sh", "_theme.sh", "_quota.sh", "_status.sh"):
            (real_dir / f"claude{suffix}").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            (link_dir / f"claude{suffix}").symlink_to(Path("..") / "real_agents" / f"claude{suffix}")

        abs_link = link_dir / "abs_claude_quota.sh"
        abs_link.symlink_to(real_dir.resolve() / "claude_quota.sh")
        hop2 = link_dir / "hop2.sh"
        hop2.symlink_to(real_dir.resolve() / "claude_theme.sh")
        hop1 = link_dir / "hop1.sh"
        hop1.symlink_to(Path("hop2.sh"))

        names = [
            self._run_lib('tmux_lock_name "$1"', args=[str(p)]).stdout.strip()
            for p in (
                real_dir / "claude.sh", real_dir / "claude_theme.sh", real_dir / "claude_quota.sh", real_dir / "claude_status.sh",
                link_dir / "claude_theme.sh", link_dir / "claude_quota.sh", link_dir / "claude_status.sh", abs_link, hop1,
            )
        ]
        self.assertEqual(len(set(names)), 1, f"All hook variants & symlinks must share one lock name: {names}")
        expected_hash = hashlib.sha256(str(real_dir.resolve() / "claude").encode("utf-8")).hexdigest()[:12]
        self.assertEqual(names[0], f"claude-{expected_hash}")

        broken_link = link_dir / "broken_link.sh"
        broken_link.symlink_to(self.iso.root / "nonexistent_dir" / "ghost_quota.sh")
        self.assertTrue(self._run_lib('tmux_lock_name "$1"', args=[str(broken_link)]).stdout.strip().startswith("ghost-"))

        cyc_a, cyc_b = self.iso.root / "cyc_a.sh", self.iso.root / "cyc_b.sh"
        cyc_a.symlink_to(cyc_b)
        cyc_b.symlink_to(cyc_a)
        self.assertEqual(self._run_lib('tmux_lock_name "$1"', args=[str(cyc_a)]).returncode, 0)

        special = real_dir / "my agent@1:2_theme.sh"
        special.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        spec_hash = hashlib.sha256(str(real_dir.resolve() / "my agent@1:2").encode("utf-8")).hexdigest()[:12]
        self.assertEqual(self._run_lib('tmux_lock_name "$1"', args=[str(special)]).stdout.strip(), f"my_agent_1_2-{spec_hash}")
        self.assertTrue(self._run_lib('tmux_lock_name "$1"', args=[str(real_dir / ".sh")]).stdout.strip().startswith("listener-"))

        if shutil.which("sha256sum"):
            sha256_path = self.iso.make_restricted_path(exclude={"shasum"}, extra_tools={"sha256sum"}, prepend_shims=False)
            r_sha256 = self._run_lib('tmux_lock_name "$1"', args=[str(real_dir / "claude_theme.sh")], path=sha256_path)
        else:
            shim = self.iso.add_script_shim("sha256sum", f"#!{PYTHON}\nimport hashlib, sys\nprint(hashlib.sha256(sys.stdin.buffer.read()).hexdigest() + '  -')\n")
            try:
                r_sha256 = self._run_lib('tmux_lock_name "$1"', args=[str(real_dir / "claude_theme.sh")], path=self.iso.make_restricted_path(exclude={"shasum"}, prepend_shims=True))
            finally:
                shim.unlink(missing_ok=True)
        self.assertEqual((r_sha256.returncode, r_sha256.stdout.strip()), (0, names[0]))

        cksum_path = self.iso.make_restricted_path(exclude={"shasum", "sha256sum"}, prepend_shims=False)
        r_ck = self._run_lib('tmux_lock_name "$1"', args=[str(real_dir / "claude_theme.sh")], path=cksum_path)
        self.assertRegex(r_ck.stdout.strip(), r"^claude-[0-9]+-[0-9]+$")

    def test_with_lock_mutual_exclusion_parallel_stems_sigkill_and_fd(self) -> None:
        self.assertEqual(self._run_lib('tmux_with_lock /tmp/k.sh sh -c "exit 42"').returncode, 42)
        self._assert_mutex("stem_alias", key_fn=lambda i: str(self.iso.root / f"agent{('_theme.sh', '_quota.sh', '_status.sh')[i % 3]}"), n=8)

        # Distinct stems run in parallel without blocking each other
        e1, e2, rel = self.iso.root / "e1", self.iso.root / "e2", self.iso.root / "rel"
        gate_script = self.iso.root / "gate.sh"
        gate_script.write_text(f'#!/usr/bin/env bash\ntouch "$1"\nfor _ in $(seq 1 300); do [[ -e "{rel}" ]] && break; sleep 0.01; done\n', encoding="utf-8")
        gate_script.chmod(0o755)
        env = self.iso.base_env()
        p1 = subprocess.Popen([BASH, "-c", f'source "{LOCK_SH}" && tmux_with_lock "{self.iso.root}/one_theme.sh" "{gate_script}" "{e1}"'], env=env)
        p2 = subprocess.Popen([BASH, "-c", f'source "{LOCK_SH}" && tmux_with_lock "{self.iso.root}/two_theme.sh" "{gate_script}" "{e2}"'], env=env)
        try:
            self.assertTrue(wait_for(lambda: e1.exists() and e2.exists(), timeout=3.0))
        finally:
            rel.touch()
            p1.wait(timeout=5.0)
            p2.wait(timeout=5.0)
        self.assertEqual((p1.returncode, p2.returncode), (0, 0))

        # SIGKILL auto-releases lock + fd non-inheritance
        key = str(self.iso.root / "kill_test.sh")
        entered = self.iso.root / "entered"
        holder_script = self.iso.root / "hold.sh"
        holder_script.write_text(f'#!/usr/bin/env bash\ntouch "{entered}"\nexec sleep 30\n', encoding="utf-8")
        holder_script.chmod(0o755)
        holder = subprocess.Popen([BASH, "-c", f'source "{LOCK_SH}" && tmux_with_lock "$1" "{holder_script}"', "_", key], env=env, start_new_session=True)
        try:
            self.assertTrue(wait_for(entered.exists, timeout=3.0))
            os.killpg(holder.pid, signal.SIGKILL)
            holder.wait(timeout=5.0)
        except Exception:
            os.killpg(holder.pid, signal.SIGKILL)
            raise
        self.assertEqual(self._run_lib('tmux_with_lock "$1" true', args=[key]).returncode, 0)
        self._assert_fd_not_inherited(key, bash_fn=False)

    def test_with_lock_backends_bash_fn_python3_flock_and_unlocked(self) -> None:
        key = str(self.iso.root / "backend.sh")
        # 1. Bash function backend + dir failure + fd non-inheritance + mutex
        blocker = self.iso.root / "state_blocker"
        blocker.write_text("file", encoding="utf-8")
        marker = self.iso.root / "should_not_exist"
        self.assertEqual(self._run_lib('tmux_with_lock "$1" touch "$2"', args=[key, str(marker)], extra_env={"XDG_STATE_HOME": str(blocker)}).returncode, 1)
        self.assertFalse(marker.exists())

        self.assertEqual(self._run_lib('fail_fn() { return 29; }; tmux_with_lock "$1" fail_fn', args=[key]).returncode, 29)
        self._assert_fd_not_inherited(key, bash_fn=True)
        self._assert_mutex("fn_mutex", bash_fn=True, n=4)

        # 2. Python3 fcntl.flock tier (hide flock & lockf)
        py_only_path = self.iso.make_restricted_path(exclude={"flock", "lockf"}, extra_tools={"python3"}, prepend_shims=False)
        self.assertEqual(self._run_lib('tmux_with_lock "$1" sh -c "exit 37"', args=[key], path=py_only_path).returncode, 37)
        lock_name = self._run_lib('tmux_lock_name "$1"', args=[key], path=py_only_path).stdout.strip()
        self.assertEqual((self.iso.state / "tmux-locks" / f"{lock_name}.lock").stat().st_mode & 0o777, 0o600)
        self._assert_mutex("py_mutex", n=6, path=py_only_path)

        # 3. Unlocked fallback (hide flock, lockf, python3)
        none_path = self.iso.make_restricted_path(exclude={"flock", "lockf", "python3"}, prepend_shims=False)
        r_none = self._run_lib('tmux_with_lock "$1" printf "UNLOCKED\\n"', args=[key], path=none_path)
        self.assertEqual((r_none.returncode, r_none.stdout.strip()), (0, "UNLOCKED"))

        # 4. Shimmed flock backend
        flock_log = self.iso.root / "flock_calls.log"
        self.iso.add_script_shim(
            "flock",
            f"""#!{PYTHON}
import fcntl, sys
if len(sys.argv) >= 3 and sys.argv[1] == "-x":
    fd = int(sys.argv[2]); fcntl.flock(fd, fcntl.LOCK_EX)
    with open({str(flock_log)!r}, "a", encoding="utf-8") as lf: lf.write(f"flock:{{fd}}\\n")
    sys.exit(0)
sys.exit(2)
""",
        )
        self.assertEqual(self._run_lib('fn_err() { return 23; }; tmux_with_lock "$1" fn_err', args=[key]).returncode, 23)
        self.assertIn("flock:9", flock_log.read_text(encoding="utf-8"))
        self._assert_fd_not_inherited(key, bash_fn=True)
        self._assert_mutex("flock_mutex", bash_fn=True, n=6)

        self.iso.add_script_shim("flock", "#!/bin/sh\nexit 1\n")
        self.assertEqual(self._run_lib('tmux_with_lock "$1" touch "$2"', args=[key, str(marker)]).returncode, 1)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
