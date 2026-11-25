"""Zsh test harness: offline fake oh-my-zsh, isolated zsh -f runner, and PTY driver."""

from __future__ import annotations

import errno
import fcntl
import functools
import os
import pty
import select
import shutil
import subprocess
import termios
import time
import unittest
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from tests.common import IsolatedEnv, ZSH_CONFIG_DIR, ZSH_DIR

ZSH = shutil.which("zsh")

CORE_MODULES = ("env.zsh", "omz.zsh", "vi.zsh", "theme.zsh", "tmux.zsh")


def requires_zsh(obj: Any) -> Any:
    """Skip test or TestCase when zsh is not installed."""
    return unittest.skipUnless(ZSH, "zsh binary not found")(obj)


@functools.lru_cache(maxsize=1)
def can_open_pty() -> tuple[bool, str]:
    """Probe whether pty.openpty() works in this environment."""
    try:
        master, slave = pty.openpty()
    except OSError as exc:
        return (False, f"PTY unavailable: {exc}")
    os.close(master)
    os.close(slave)
    return (True, "")


def requires_pty(obj: Any) -> Any:
    """Skip test or TestCase when PTYs cannot be allocated."""
    ok, reason = can_open_pty()
    return unittest.skipUnless(ok, reason)(obj)


_FAKE_OMZ_TEMPLATE = r"""# Lightweight offline Oh-My-Zsh test double.
# Records pre-source state, simulates OMZ defaults, and loads the selected theme.
{
  print -r -- "ZSH=${ZSH:-}"
  print -r -- "ZSH_CUSTOM=${ZSH_CUSTOM:-}"
  print -r -- "ZSH_THEME=${ZSH_THEME:-}"
  print -r -- "PLUGINS=${(j:,:)plugins}"
  print -r -- "PATH=${PATH:-}"
  print -r -- "VISUAL=${VISUAL:-}"
  print -r -- "EDITOR=${EDITOR:-}"
  local _upd=""
  zstyle -s ':omz:update' mode _upd
  print -r -- "OMZ_UPDATE_MODE=${_upd}"
} >| "__OMZ_LOG__"

if [[ -n ${ZSH_TRACE_FILE:-} ]]; then
  print -r -- "omz" >> "$ZSH_TRACE_FILE"
fi

autoload -U colors && colors
setopt PROMPT_SUBST

# Simulate OMZ defaults that .zshrc and vi.zsh must override.
HISTSIZE=2000
SAVEHIST=10000
setopt BEEP
unsetopt HIST_IGNORE_ALL_DUPS
bindkey -e

typeset -ga _FAKE_COMPDEF_CALLS
compdef() {
  _FAKE_COMPDEF_CALLS+=("$*")
}

git_prompt_info() {
  if [[ -n ${FAKE_GIT_BRANCH:-} ]]; then
    print -rn -- "${ZSH_THEME_GIT_PROMPT_PREFIX:-}${FAKE_GIT_BRANCH}${ZSH_THEME_GIT_PROMPT_SUFFIX:-}"
  elif [[ -n ${FAKE_GIT_PROMPT_INFO:-} ]]; then
    print -rn -- "${FAKE_GIT_PROMPT_INFO}"
  fi
}

if [[ -n ${ZSH_THEME:-} && -r "${ZSH_CUSTOM:-}/themes/${ZSH_THEME}.zsh-theme" ]]; then
  source "${ZSH_CUSTOM}/themes/${ZSH_THEME}.zsh-theme"
fi
__OMZ_EXTRA__
"""


class ZshHarness:
    """Isolated Zsh environment for testing core modules without touching $HOME."""

    def __init__(self, prefix: str = "zsh_test_") -> None:
        self.iso = IsolatedEnv(prefix=prefix)
        self.omz_log = self.iso.root / "omz_state.txt"
        self.zsh_config_dir = self.iso.config / "zsh"

    def cleanup(self) -> None:
        self.iso.cleanup()

    def __enter__(self) -> ZshHarness:
        return self

    def __exit__(self, *exc: object) -> None:
        self.cleanup()

    def stage_core(
        self,
        *,
        include_personal_layer: bool = False,
        layers: Mapping[str, str] | None = None,
        local_zsh: str | None = None,
        fake_omz: bool = True,
        omz_dir: Path | None = None,
        omz_extra: str = "",
        xdg_config_home: Path | None = None,
    ) -> Path:
        """Stage core zsh files into an isolated config dir (mimicking GNU Stow)."""
        cfg_root = Path(xdg_config_home) if xdg_config_home is not None else self.iso.config
        zsh_cfg = cfg_root / "zsh"
        zsh_cfg.mkdir(parents=True, exist_ok=True)
        self.zsh_config_dir = zsh_cfg

        zshrc_dst = self.iso.home / ".zshrc"
        if zshrc_dst.exists() or zshrc_dst.is_symlink():
            zshrc_dst.unlink()
        zshrc_dst.symlink_to(ZSH_DIR / ".zshrc")

        for mod in CORE_MODULES:
            dst = zsh_cfg / mod
            if dst.exists() or dst.is_symlink():
                dst.unlink()
            dst.symlink_to(ZSH_CONFIG_DIR / mod)

        omz_custom_dst = zsh_cfg / "omz"
        if omz_custom_dst.exists() or omz_custom_dst.is_symlink():
            if omz_custom_dst.is_symlink() or omz_custom_dst.is_file():
                omz_custom_dst.unlink()
            else:
                shutil.rmtree(omz_custom_dst)
        omz_custom_dst.symlink_to(ZSH_CONFIG_DIR / "omz")

        keep = set(CORE_MODULES) | {"omz", "local.zsh"}
        if include_personal_layer:
            keep.add("dsoman24")
        for entry in list(zsh_cfg.iterdir()):
            if entry.name not in keep:
                if entry.is_symlink() or not entry.is_dir():
                    entry.unlink()
                else:
                    shutil.rmtree(entry)

        if include_personal_layer:
            personal_dst = zsh_cfg / "dsoman24"
            if personal_dst.exists() or personal_dst.is_symlink():
                if personal_dst.is_symlink() or not personal_dst.is_dir():
                    personal_dst.unlink()
                else:
                    shutil.rmtree(personal_dst)
            personal_dst.symlink_to(ZSH_CONFIG_DIR / "dsoman24")

        if layers:
            for name, body in layers.items():
                ldir = zsh_cfg / name
                ldir.mkdir(parents=True, exist_ok=True)
                (ldir / "layer.zsh").write_text(body, encoding="utf-8")

        local_dst = zsh_cfg / "local.zsh"
        if local_dst.exists() or local_dst.is_symlink():
            if local_dst.is_symlink() or not local_dst.is_dir():
                local_dst.unlink()
            else:
                shutil.rmtree(local_dst)
        if local_zsh is not None:
            local_dst.write_text(local_zsh, encoding="utf-8")

        if fake_omz:
            self.install_fake_omz(omz_dir=omz_dir, extra=omz_extra)

        return zsh_cfg

    def install_fake_omz(
        self,
        *,
        omz_dir: Path | None = None,
        extra: str = "",
    ) -> Path:
        """Write an offline fake oh-my-zsh.sh into the isolated HOME (or custom dir)."""
        target_dir = Path(omz_dir) if omz_dir is not None else (self.iso.home / ".oh-my-zsh")
        target_dir.mkdir(parents=True, exist_ok=True)
        body = (
            _FAKE_OMZ_TEMPLATE
            .replace("__OMZ_LOG__", str(self.omz_log))
            .replace("__OMZ_EXTRA__", extra)
        )
        script = target_dir / "oh-my-zsh.sh"
        script.write_text(body, encoding="utf-8")
        return script

    def read_omz_log(self) -> dict[str, str]:
        """Parse key=value lines logged by the fake oh-my-zsh.sh."""
        if not self.omz_log.exists():
            return {}
        data: dict[str, str] = {}
        for line in self.omz_log.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                data[k] = v
        return data

    def run(
        self,
        script: str,
        *,
        extra_env: Mapping[str, str | None] | None = None,
        path: str | None = None,
        cwd: str | Path | None = None,
        timeout: float = 10.0,
    ) -> subprocess.CompletedProcess[str]:
        """Run a zsh -f snippet in the isolated environment."""
        assert ZSH is not None
        env = self.iso.base_env(extra_env, path=path)
        return subprocess.run(
            [ZSH, "-f", "-c", script],
            cwd=str(cwd) if cwd is not None else str(self.iso.root),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def run_pty_script(
        self,
        script: str,
        *,
        extra_env: Mapping[str, str | None] | None = None,
        path: str | None = None,
        cwd: str | Path | None = None,
        term: str = "xterm-256color",
        timeout: float = 8.0,
    ) -> tuple[int, bytes]:
        """Run zsh -f -c <script> attached to a real controlling PTY."""
        assert ZSH is not None
        merged: dict[str, str | None] = {"TERM": term}
        if extra_env:
            merged.update(extra_env)
        env = self.iso.base_env(merged, path=path)

        master, slave = pty.openpty()
        chunks: list[bytes] = []

        def _preexec() -> None:
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

        proc = subprocess.Popen(
            [ZSH, "-f", "-c", script],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=str(cwd) if cwd is not None else str(self.iso.root),
            env=env,
            close_fds=True,
            preexec_fn=_preexec,
        )
        os.close(slave)
        try:
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    proc.kill()
                    proc.wait(timeout=2.0)
                    raise TimeoutError(f"PTY script timed out after {timeout}s; output={b''.join(chunks)!r}")
                r, _, _ = select.select([master], [], [], min(0.1, remaining))
                if r:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            break
                        raise
                    if not chunk:
                        break
                    chunks.append(chunk)
                elif proc.poll() is not None:
                    # Drain any remaining buffered bytes.
                    while True:
                        r2, _, _ = select.select([master], [], [], 0.02)
                        if not r2:
                            break
                        try:
                            chunk = os.read(master, 4096)
                        except OSError:
                            break
                        if not chunk:
                            break
                        chunks.append(chunk)
                    break
            rc = proc.wait(timeout=2.0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)
            os.close(master)
        return rc, b"".join(chunks)

    def run_pty_interactive(
        self,
        zshrc_body: str,
        actions: Sequence[tuple[bytes, Callable[[bytes], bool] | bytes | None]],
        *,
        ready_marker: Callable[[bytes], bool] | bytes,
        extra_env: Mapping[str, str | None] | None = None,
        path: str | None = None,
        term: str = "xterm-256color",
        step_timeout: float = 3.0,
    ) -> tuple[int, list[bytes]]:
        """Drive an interactive zsh -o NO_GLOBAL_RCS -i over a real PTY.

        Each action is (bytes_to_send, expect) where expect is:
        - bytes: wait until those bytes appear in this step's output
        - callable(buf) -> bool: wait until predicate is truthy
        - None: send bytes and wait for process exit (for final 'exit\\r')
        Returns (exit_code, [init_output, step1_output, ...]).
        """
        assert ZSH is not None
        zdot = self.iso.root / f"zdot_{time.monotonic_ns()}"
        zdot.mkdir(parents=True, exist_ok=True)
        (zdot / ".zshrc").write_text(zshrc_body, encoding="utf-8")

        merged: dict[str, str | None] = {"ZDOTDIR": str(zdot), "TERM": term}
        if extra_env:
            merged.update(extra_env)
        env = self.iso.base_env(merged, path=path)

        master, slave = pty.openpty()

        def _preexec() -> None:
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

        proc = subprocess.Popen(
            [ZSH, "-o", "NO_GLOBAL_RCS", "-i"],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=str(self.iso.root),
            env=env,
            close_fds=True,
            preexec_fn=_preexec,
        )
        os.close(slave)

        def _read_until(pred: Callable[[bytes], bool], timeout: float) -> bytes:
            buf = bytearray()
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if pred(bytes(buf)):
                    # Brief settle read for trailing escape sequences in same redraw.
                    r_tail, _, _ = select.select([master], [], [], 0.04)
                    if r_tail:
                        try:
                            extra = os.read(master, 4096)
                            if extra:
                                buf.extend(extra)
                        except OSError:
                            pass
                    return bytes(buf)
                remaining = deadline - time.monotonic()
                r, _, _ = select.select([master], [], [], min(0.05, max(0.01, remaining)))
                if r:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            break
                        raise
                    if not chunk:
                        break
                    buf.extend(chunk)
                elif proc.poll() is not None:
                    break
            return bytes(buf)

        def _drain_until_exit(timeout: float) -> bytes:
            buf = bytearray()
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                remaining = deadline - time.monotonic()
                r, _, _ = select.select([master], [], [], min(0.05, max(0.01, remaining)))
                if r:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            break
                        raise
                    if not chunk:
                        break
                    buf.extend(chunk)
                elif proc.poll() is not None:
                    break
            return bytes(buf)

        outputs: list[bytes] = []
        try:
            ready_pred = (
                (lambda b, target=ready_marker: target in b)
                if isinstance(ready_marker, bytes)
                else ready_marker
            )
            init_out = _read_until(ready_pred, step_timeout)
            outputs.append(init_out)
            if not ready_pred(init_out):
                raise AssertionError(
                    f"Interactive zsh never satisfied ready condition {ready_marker!r}; got {init_out!r}"
                )

            for payload, expect in actions:
                if payload:
                    os.write(master, payload)
                if expect is None:
                    outputs.append(_drain_until_exit(step_timeout))
                elif isinstance(expect, bytes):
                    out = _read_until(lambda b, target=expect: target in b, step_timeout)
                    outputs.append(out)
                else:
                    outputs.append(_read_until(expect, step_timeout))

            if proc.poll() is None:
                proc.terminate()
            rc = proc.wait(timeout=3.0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)
            os.close(master)

        return rc, outputs
