"""Tmux-specific unit and live-server test helpers (stdlib only)."""

from __future__ import annotations

import functools
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any, Mapping, Sequence

from tests.common import IsolatedEnv, TMUX_CORE_DIR, TMUX_DIR

CORE_CONF_ORDER = (
    "defaults.conf",
    "options.conf",
    "keys.conf",
    "navigation.conf",
    "statusbar.conf",
    "panes.conf",
    "vcs.conf",
    "theme.conf",
)


@functools.lru_cache(maxsize=1)
def tmux_bin() -> str | None:
    return shutil.which("tmux")


@functools.lru_cache(maxsize=1)
def tmux_version() -> tuple[int, int] | None:
    tb = tmux_bin()
    if not tb:
        return None
    try:
        out = subprocess.check_output([tb, "-V"], text=True, stderr=subprocess.STDOUT)
    except (OSError, subprocess.CalledProcessError):
        return None
    m = re.search(r"(\d+)\.(\d+)", out)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)))


@functools.lru_cache(maxsize=1)
def can_connect_unix_socket() -> tuple[bool, str]:
    """Probe whether AF_UNIX bind+connect is allowed (detects Seatbelt/container EPERM)."""
    short_dir = Path(tempfile.mkdtemp(prefix="tmxp_", dir="/tmp"))
    sock_path = short_dir / "s"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        srv.bind(str(sock_path))
        srv.listen(1)
        cli.settimeout(1.0)
        cli.connect(str(sock_path))
        return (True, "")
    except OSError as exc:
        return (False, f"AF_UNIX socket restricted: {exc}")
    finally:
        cli.close()
        srv.close()
        shutil.rmtree(short_dir, ignore_errors=True)


def requires_tmux(min_version: tuple[int, int] = (3, 5)):
    """Skip test if tmux is absent or older than min_version (Tier 1 tmux_batch)."""
    ver = tmux_version()
    if ver is None:
        return unittest.skip("tmux not installed")
    if ver < min_version:
        return unittest.skip(f"requires tmux >= {min_version[0]}.{min_version[1]} (found {ver[0]}.{ver[1]})")
    return lambda obj: obj


def requires_tmux_server(min_version: tuple[int, int] = (3, 5)):
    """Skip test if tmux < min_version or multi-client AF_UNIX connect is restricted (Tier 2)."""
    ver = tmux_version()
    if ver is None:
        return unittest.skip("tmux not installed")
    if ver < min_version:
        return unittest.skip(f"requires tmux >= {min_version[0]}.{min_version[1]} (found {ver[0]}.{ver[1]})")
    ok, reason = can_connect_unix_socket()
    if not ok:
        return unittest.skip(reason)
    return lambda obj: obj


def make_core_only_conf(
    dest_dir: Path,
    *,
    tmux_dir: Path = TMUX_DIR,
    extra_lines: Sequence[str] = (),
) -> Path:
    """Create a wrapper conf sourcing only core/*.conf in tmux.conf order."""
    conf = dest_dir / f"core_only_{uuid.uuid4().hex[:6]}.conf"
    lines = [f"set -g @tmux_dir '{tmux_dir}'"]
    for name in CORE_CONF_ORDER:
        lines.append(f"source-file -F '#{{@tmux_dir}}/core/{name}'")
    lines.extend(extra_lines)
    conf.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return conf


def _short_sock_dir() -> Path:
    # macOS sun_path is capped at 104 bytes; always use a short /tmp path.
    return Path(tempfile.mkdtemp(prefix="tmx_", dir="/tmp"))


def tmux_batch(
    conf_path: Path | None,
    commands: Sequence[Sequence[str]],
    *,
    env: Mapping[str, str],
    cwd: Path | None = None,
    timeout: float = 10.0,
    session_name: str = "test",
) -> subprocess.CompletedProcess[str]:
    """Run commands in a single-invocation isolated tmux server (works in sandboxes)."""
    tb = tmux_bin()
    assert tb is not None, "tmux binary required"
    sock_dir = _short_sock_dir()
    sock = sock_dir / "s"
    try:
        argv: list[str] = [tb, "-S", str(sock)]
        if conf_path is not None:
            argv += ["-f", str(conf_path)]
        else:
            argv += ["-f", "/dev/null"]
        argv += ["new-session", "-d", "-s", session_name, "-x", "160", "-y", "24"]
        if cwd is not None:
            argv += ["-c", str(cwd)]
        for subcmd in commands:
            argv.append(";")
            argv.extend(subcmd)
        argv += [";", "kill-server"]
        return subprocess.run(
            argv,
            env=dict(env),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    finally:
        shutil.rmtree(sock_dir, ignore_errors=True)


class TmuxServer:
    """Tier-2 persistent isolated tmux server for multi-client / run-shell tests."""

    def __init__(
        self,
        conf_path: Path | None,
        *,
        env: Mapping[str, str],
        cwd: Path | None = None,
        session_name: str = "test",
    ) -> None:
        tb = tmux_bin()
        assert tb is not None, "tmux binary required"
        self.tb = tb
        self.env = dict(env)
        self.sock_dir = _short_sock_dir()
        self.sock = self.sock_dir / "s"
        self.pid: int | None = None
        argv = [
            tb,
            "-S",
            str(self.sock),
            "-f",
            str(conf_path) if conf_path is not None else "/dev/null",
            "new-session",
            "-d",
            "-s",
            session_name,
            "-x",
            "160",
            "-y",
            "24",
        ]
        if cwd is not None:
            argv += ["-c", str(cwd)]
        argv += [";", "display-message", "-p", "#{pid}"]
        res = subprocess.run(argv, env=self.env, capture_output=True, text=True, timeout=10.0)
        if res.returncode != 0:
            shutil.rmtree(self.sock_dir, ignore_errors=True)
            raise RuntimeError(f"Failed to start tmux server: {res.stderr}")
        pid_str = res.stdout.strip().splitlines()[-1] if res.stdout.strip() else ""
        if pid_str.isdigit():
            self.pid = int(pid_str)

    def run(self, *args: str, timeout: float = 10.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.tb, "-S", str(self.sock), *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def display(self, fmt: str, target: str | None = None) -> str:
        args = ["display-message", "-p"]
        if target is not None:
            args += ["-t", target]
        args.append(fmt)
        res = self.run(*args)
        assert res.returncode == 0, res.stderr
        return res.stdout.rstrip("\n")

    def close(self) -> None:
        try:
            subprocess.run(
                [self.tb, "-S", str(self.sock), "kill-server"],
                env=self.env,
                capture_output=True,
                timeout=5.0,
            )
        except Exception:
            pass
        if self.pid is not None:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.kill(self.pid, sig)
                except ProcessLookupError:
                    break
                except OSError:
                    break
        shutil.rmtree(self.sock_dir, ignore_errors=True)

    def __enter__(self) -> TmuxServer:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def make_git_repo(
    path: Path,
    iso: IsolatedEnv,
    *,
    branch: str = "main",
    commits: Sequence[str] = ("initial commit",),
) -> Path:
    """Create a real isolated temporary git repo with optional commits."""
    path.mkdir(parents=True, exist_ok=True)
    env = iso.base_env()
    subprocess.run(["git", "init", "-b", branch], cwd=str(path), env=env, check=True, capture_output=True)
    for idx, msg in enumerate(commits):
        f = path / f"file_{idx}.txt"
        f.write_text(f"content {idx}\n", encoding="utf-8")
        subprocess.run(["git", "add", f.name], cwd=str(path), env=env, check=True, capture_output=True)
        cmd = ["git", "commit", "--allow-empty-message", "-m", msg]
        subprocess.run(cmd, cwd=str(path), env=env, check=True, capture_output=True)
    return path


def make_jj_repo(
    path: Path,
    iso: IsolatedEnv,
    *,
    colocate: bool = False,
) -> Path:
    """Create a real isolated temporary jj repo with isolated user config."""
    path.mkdir(parents=True, exist_ok=True)
    env = iso.base_env()
    args = ["jj", "git", "init"]
    if colocate:
        args.append("--colocate")
    subprocess.run(args, cwd=str(path), env=env, check=True, capture_output=True)
    subprocess.run(
        ["jj", "config", "set", "--repo", "user.name", "Test User"],
        cwd=str(path),
        env=env,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["jj", "config", "set", "--repo", "user.email", "test@example.com"],
        cwd=str(path),
        env=env,
        check=True,
        capture_output=True,
    )
    return path


def make_fake_procfs(
    root: Path,
    procs: Sequence[Mapping[str, Any]],
    *,
    self_pid: int | None = None,
) -> Path:
    """Build a synthetic Linux /proc tree under root/proc for lib/proc.sh tests.

    Each item in `procs` supports:
      pid (int), ppid (int, default 1), pgrp (int, default pid),
      session (int, default pgrp), tty_nr (int, default 0),
      tpgid (int, default pgrp), comm (str, default 'cmd'),
      state (str, default 'S'), cmdline (bytes | Sequence[str] | None),
      children (Sequence[int] | None) -> creates task/<pid>/children,
      extra_task_children (Mapping[int, Sequence[int]]) -> extra thread children.
    """
    proc_dir = root / "proc"
    if proc_dir.exists():
        shutil.rmtree(proc_dir)
    proc_dir.mkdir(parents=True)

    for p in procs:
        pid = int(p["pid"])
        ppid = int(p.get("ppid", 1))
        pgrp = int(p.get("pgrp", pid))
        session = int(p.get("session", pgrp))
        tty_nr = int(p.get("tty_nr", 0))
        tpgid = int(p.get("tpgid", pgrp))
        comm = str(p.get("comm", "cmd"))
        state = str(p.get("state", "S"))

        pdir = proc_dir / str(pid)
        pdir.mkdir(parents=True, exist_ok=True)
        stat_line = f"{pid} ({comm}) {state} {ppid} {pgrp} {session} {tty_nr} {tpgid} 0 0 0\n"
        (pdir / "stat").write_text(stat_line, encoding="utf-8")

        cmdline = p.get("cmdline")
        if cmdline is not None:
            if isinstance(cmdline, bytes):
                (pdir / "cmdline").write_bytes(cmdline)
            else:
                raw = b"\x00".join(str(a).encode("utf-8") for a in cmdline) + b"\x00"
                (pdir / "cmdline").write_bytes(raw)

        children = p.get("children")
        if children is not None:
            tdir = pdir / "task" / str(pid)
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "children").write_text(
                " ".join(str(c) for c in children) + ("\n" if children else ""),
                encoding="utf-8",
            )
        extra_tasks = p.get("extra_task_children") or {}
        for tid, kids in extra_tasks.items():
            tdir = pdir / "task" / str(tid)
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "children").write_text(" ".join(str(c) for c in kids) + "\n", encoding="utf-8")

    # Populate /proc/self so proc.sh detects _proc_linux=1.
    self_dir = proc_dir / "self"
    self_dir.mkdir(exist_ok=True)
    if self_pid is not None and (proc_dir / str(self_pid) / "stat").exists():
        shutil.copy2(proc_dir / str(self_pid) / "stat", self_dir / "stat")
        if (proc_dir / str(self_pid) / "cmdline").exists():
            shutil.copy2(proc_dir / str(self_pid) / "cmdline", self_dir / "cmdline")
        else:
            (self_dir / "cmdline").write_bytes(b"bash\x00")
    else:
        (self_dir / "stat").write_text("9999 (bash) S 1 9999 9999 0 9999 0 0 0\n", encoding="utf-8")
        (self_dir / "cmdline").write_bytes(b"bash\x00")

    return proc_dir


def reap_pids_from_file(pid_file: Path) -> None:
    """Terminate any background PIDs recorded by mock listeners during cleanup."""
    if not pid_file.exists():
        return
    pids: list[int] = []
    for line in pid_file.read_text(encoding="utf-8", errors="ignore").splitlines():
        tok = line.strip()
        if tok.isdigit():
            pids.append(int(tok))
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in pids:
            try:
                os.kill(pid, sig)
            except OSError:
                pass
