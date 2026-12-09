"""Shared cross-package Python unittest harness (stdlib only, Python 3.9+)."""

from __future__ import annotations

import errno
import functools
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
TMUX_DIR = REPO_ROOT / "tmux" / ".config" / "tmux"
TMUX_CORE_DIR = TMUX_DIR / "core"
TMUX_SCRIPTS_DIR = TMUX_DIR / "scripts"
NVIM_DIR = REPO_ROOT / "nvim" / ".config" / "nvim"
ZSH_DIR = REPO_ROOT / "zsh"
ZSH_CONFIG_DIR = ZSH_DIR / ".config" / "zsh"
ALACRITTY_DIR = REPO_ROOT / "alacritty"
ALACRITTY_CONFIG_DIR = ALACRITTY_DIR / ".config" / "alacritty"
ALACRITTY_BIN_DIR = ALACRITTY_DIR / ".local" / "bin"

BASH = "/bin/bash" if Path("/bin/bash").is_file() else (shutil.which("bash") or "bash")
PYTHON = sys.executable

SCRUB_ENV_VARS = (
    "TMUX",
    "TMUX_PANE",
    "TMUX_TMPDIR",
    "TMUX_CONF_DIR",
    "TMUX_DISABLE_LAYERS",
    "TMUX_PLUGIN_MANAGER_PATH",
    "TMUX_PROC_SNAPSHOT",
    "TMUX_PROC_ROOT",
    "AGY_TITLE_TTL",
    "AGY_CONFIG_DIR",
    "AGY_HOOKS_DIR",
    "CLAUDE_CONFIG_DIR",
    "SWITCHER_CLIENT",
    "SWITCHER_PANE",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_CONFIG",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_PARAMETERS",
    "NVIM",
    "NVIM_APPNAME",
    "NVIM_LISTEN_ADDRESS",
    "NVIM_LOG_FILE",
    "NVIM_DISABLE_LAYERS",
    "VIM",
    "VIMRUNTIME",
    "MYVIMRC",
    "VIMINIT",
    "EXINIT",
    "ZDOTDIR",
    "ZSH",
    "ZSH_CUSTOM",
    "ZSH_THEME",
    "ZSH_CONFIG",
    "ZSH_DISABLE_LAYERS",
    "ZSH_TMUX_ATTACH",
    "ZSH_TRACE_FILE",
    "BASH_ENV",
    "ENV",
    "CDPATH",
    "GLOBIGNORE",
    "POSIXLY_CORRECT",
    "VSCODE_INJECTION",
    "TERM",
    "TERM_PROGRAM",
    "TERMINFO",
    "TERMINFO_DIRS",
    "VISUAL",
    "EDITOR",
    "LESS",
    "LESSOPEN",
    "PAGER",
    "HISTFILE",
    "HISTSIZE",
    "SAVEHIST",
    "KEYTIMEOUT",
    "XDG_CONFIG_DIRS",
    "XDG_DATA_DIRS",
)

_SCRUB_ENV_PREFIXES = (
    "GIT_CONFIG_KEY_",
    "GIT_CONFIG_VALUE_",
)

# Common POSIX/system utilities scripts rely on when testing restricted PATHs.
CORE_POSIX_TOOLS = (
    "bash",
    "sh",
    "cat",
    "chmod",
    "cksum",
    "cut",
    "date",
    "dirname",
    "env",
    "grep",
    "head",
    "ln",
    "mkdir",
    "mktemp",
    "mv",
    "nohup",
    "od",
    "printf",
    "readlink",
    "rm",
    "rmdir",
    "sed",
    "sleep",
    "sort",
    "stat",
    "tail",
    "touch",
    "tr",
    "uname",
    "wc",
)

_DISPATCHER_TEMPLATE = """import fcntl, json, os, re, sys

cfg_path = {cfg_path!r}
log_path = {log_path!r}
tool_name = {tool_name!r}
argv = sys.argv[1:]

with open(cfg_path, "r", encoding="utf-8") as f:
    cfg = json.load(f)

env_keys = cfg.get("log_env") or []
record = {{
    "tool": tool_name,
    "argv": argv,
    "cwd": os.getcwd(),
    "env": {{k: os.environ.get(k) for k in env_keys if k in os.environ}},
}}
if cfg.get("log_stdin"):
    record["stdin"] = sys.stdin.read()

os.makedirs(os.path.dirname(log_path), exist_ok=True)
with open(log_path, "a", encoding="utf-8") as lf:
    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
    lf.write(json.dumps(record) + "\\n")
    lf.flush()
    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

def matches(rule, args):
    if "exact" in rule and args != rule["exact"]:
        return False
    if "prefix" in rule:
        p = rule["prefix"]
        if args[:len(p)] != p:
            return False
    if "contains" in rule:
        for tok in rule["contains"]:
            if tok not in args:
                return False
    if "regex" in rule:
        joined = " ".join(args)
        if not re.search(rule["regex"], joined):
            return False
    return True

chosen = cfg.get("default", {{"stdout": "", "stderr": "", "rc": 0}})
for rule in cfg.get("rules", []):
    if matches(rule, argv):
        chosen = rule
        break

if chosen.get("stdout"):
    sys.stdout.write(chosen["stdout"])
    sys.stdout.flush()
if chosen.get("stderr"):
    sys.stderr.write(chosen["stderr"])
    sys.stderr.flush()
sys.exit(int(chosen.get("rc", 0)))
"""


@functools.lru_cache(maxsize=1)
def utf8_locale() -> str:
    """Return a UTF-8 locale supported by this system."""
    try:
        out = subprocess.check_output(["locale", "-a"], text=True, stderr=subprocess.DEVNULL)
        locales = {line.strip() for line in out.splitlines() if line.strip()}
    except OSError:
        locales = set()
    for candidate in ("en_US.UTF-8", "C.UTF-8", "en_US.utf8", "C.utf8", "UTF-8"):
        if candidate in locales:
            return candidate
    return os.environ.get("LC_ALL") or os.environ.get("LANG") or "en_US.UTF-8"


def wait_for(
    predicate: Callable[[], Any],
    timeout: float = 3.0,
    interval: float = 0.01,
) -> Any:
    """Poll predicate until truthy or timeout expires; returns last value."""
    deadline = time.monotonic() + timeout
    val = predicate()
    while not val and time.monotonic() < deadline:
        time.sleep(interval)
        val = predicate()
    return val


class IsolatedEnv:
    """Per-test isolated temp directories, clean env vars, and PATH shims."""

    def __init__(self, prefix: str = "dotfiles_test_", *, base_dir: str | Path | None = None) -> None:
        self._td = tempfile.TemporaryDirectory(
            prefix=prefix,
            dir=str(base_dir) if base_dir is not None else None,
        )
        self.root = Path(self._td.name).resolve()
        self.home = self.root / "home"
        self.config = self.root / "config"
        self.state = self.root / "state"
        self.cache = self.root / "cache"
        self.data = self.root / "data"
        self.runtime = self.root / "run"
        self.tmp = self.root / "tmp"
        self.bin_dir = self.root / "bin"
        self.calls_dir = self.root / "calls"
        for d in (
            self.home,
            self.config,
            self.state,
            self.cache,
            self.data,
            self.runtime,
            self.tmp,
            self.bin_dir,
            self.calls_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)
        self.jj_config = self.root / "jj-config.toml"
        self.jj_config.write_text("", encoding="utf-8")
        self.call_log = self.calls_dir / "calls.jsonl"
        self._shim_seq = 0
        self._sysbin_seq = 0

    def cleanup(self) -> None:
        # Detached background helpers (e.g., theme_listeners.sh / osascript) can
        # briefly finish writing inside the temp dir during tearDown.
        for attempt in range(25):
            try:
                self._td.cleanup()
                return
            except OSError as exc:
                if exc.errno not in (errno.ENOTEMPTY, errno.EBUSY) or attempt == 24:
                    raise
                time.sleep(0.02)

    def __enter__(self) -> IsolatedEnv:
        return self

    def __exit__(self, *exc: object) -> None:
        self.cleanup()

    @staticmethod
    def _host_user_bin_dirs() -> set[str]:
        host_home = os.environ.get("HOME")
        if not host_home:
            return set()
        blocked: set[str] = set()
        for rel in ((".local", "bin"), (".cargo", "bin")):
            candidate = os.path.join(host_home, *rel)
            blocked.add(os.path.normpath(candidate))
            blocked.add(os.path.realpath(candidate))
        return blocked

    @classmethod
    def _is_host_user_bin(cls, entry: str, blocked: set[str]) -> bool:
        if not blocked:
            return False
        expanded = os.path.expanduser(entry)
        return os.path.normpath(expanded) in blocked or os.path.realpath(expanded) in blocked

    @classmethod
    def _filter_host_path(cls, raw_path: str) -> str:
        blocked = cls._host_user_bin_dirs()
        kept = [
            entry
            for entry in raw_path.split(os.pathsep)
            if entry and not cls._is_host_user_bin(entry, blocked)
        ]
        return os.pathsep.join(kept) if kept else "/usr/bin:/bin"

    def sanitize_path(self, *, prepend_shims: bool = True) -> str:
        """Filter host PATH to existing readable directories (avoids libuv EPERM)."""
        raw = os.environ.get("PATH", "/usr/bin:/bin")
        blocked = self._host_user_bin_dirs()
        dirs: list[str] = []
        if prepend_shims:
            dirs.append(str(self.bin_dir))
        for entry in raw.split(os.pathsep):
            if not entry or self._is_host_user_bin(entry, blocked):
                continue
            try:
                if os.path.isdir(entry) and os.access(entry, os.R_OK | os.X_OK):
                    if entry not in dirs:
                        dirs.append(entry)
            except OSError:
                continue
        return os.pathsep.join(dirs)

    def base_env(
        self,
        extra: Mapping[str, str | None] | None = None,
        *,
        path: str | None = None,
    ) -> dict[str, str]:
        env = os.environ.copy()
        for key in SCRUB_ENV_VARS:
            env.pop(key, None)
        for key in list(env):
            if key.startswith(_SCRUB_ENV_PREFIXES):
                env.pop(key, None)
        env.update(
            {
                "HOME": str(self.home),
                "XDG_CONFIG_HOME": str(self.config),
                "XDG_STATE_HOME": str(self.state),
                "XDG_CACHE_HOME": str(self.cache),
                "XDG_DATA_HOME": str(self.data),
                "XDG_RUNTIME_DIR": str(self.runtime),
                "TMPDIR": str(self.tmp),
                "TMUX_TMPDIR": str(self.tmp),
                "TERM": "xterm-256color",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_AUTHOR_NAME": "Test User",
                "GIT_AUTHOR_EMAIL": "test@example.com",
                "GIT_COMMITTER_NAME": "Test User",
                "GIT_COMMITTER_EMAIL": "test@example.com",
                "JJ_CONFIG": str(self.jj_config),
                "LC_ALL": utf8_locale(),
                "LANG": utf8_locale(),
            }
        )
        if path is not None:
            env["PATH"] = path
        else:
            inherited = self._filter_host_path(env.get("PATH", "/usr/bin:/bin"))
            env["PATH"] = f"{self.bin_dir}:{inherited}"
        if extra:
            for k, v in extra.items():
                if v is None:
                    env.pop(k, None)
                else:
                    env[k] = v
        return env

    def add_script_shim(self, name: str, body: str) -> Path:
        """Install an executable script shim into bin_dir."""
        path = self.bin_dir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
        return path

    def add_dispatcher(
        self,
        name: str,
        rules: Sequence[Mapping[str, Any]] = (),
        *,
        default: Mapping[str, Any] | None = None,
        log_env: Sequence[str] = (),
        log_stdin: bool = False,
    ) -> Path:
        """Install a JSON-driven Python shim that logs calls and dispatches by argv."""
        self._shim_seq += 1
        cfg_path = self.calls_dir / f"{name}_{self._shim_seq}.json"
        cfg = {
            "rules": list(rules),
            "default": dict(default) if default is not None else {"stdout": "", "stderr": "", "rc": 0},
            "log_env": list(log_env),
            "log_stdin": log_stdin,
        }
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        script_path = self.calls_dir / f"{name}_{self._shim_seq}.py"
        script_path.write_text(
            _DISPATCHER_TEMPLATE.format(
                cfg_path=str(cfg_path),
                log_path=str(self.call_log),
                tool_name=name,
            ),
            encoding="utf-8",
        )
        wrapper = f"#!/bin/sh\nexec {shlex.quote(PYTHON)} {shlex.quote(str(script_path))} \"$@\"\n"
        return self.add_script_shim(name, wrapper)

    def read_calls(self, tool: str | None = None) -> list[dict[str, Any]]:
        if not self.call_log.exists():
            return []
        entries: list[dict[str, Any]] = []
        for line in self.call_log.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if tool is None or rec.get("tool") == tool:
                entries.append(rec)
        return entries

    def clear_calls(self) -> None:
        if self.call_log.exists():
            self.call_log.unlink()

    def make_restricted_path(
        self,
        *,
        include: Iterable[str] | None = None,
        exclude: Iterable[str] = (),
        extra_tools: Iterable[str] = (),
        prepend_shims: bool = True,
    ) -> str:
        """Create a curated PATH dir containing only selected system binaries."""
        self._sysbin_seq += 1
        sysbin = self.root / f"sysbin_{self._sysbin_seq}"
        sysbin.mkdir(parents=True, exist_ok=True)
        excluded = set(exclude)
        tools = list(CORE_POSIX_TOOLS if include is None else include) + list(extra_tools)
        search_path = os.environ.get("PATH", "/usr/bin:/bin")
        for tool in dict.fromkeys(tools):
            if tool in excluded:
                continue
            target = shutil.which(tool, path=search_path)
            if target is None and tool == "python3":
                target = PYTHON
            if target:
                link = sysbin / tool
                if not link.exists():
                    link.symlink_to(target)
        if prepend_shims:
            return f"{self.bin_dir}:{sysbin}"
        return str(sysbin)

    def run_bash(
        self,
        script_or_cmd: str | Path,
        args: Sequence[str] = (),
        *,
        cwd: str | Path | None = None,
        extra_env: Mapping[str, str | None] | None = None,
        path: str | None = None,
        stdin: str = "",
        timeout: float = 10.0,
        cmd_string: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        if cmd_string:
            cmd = [BASH, "-c", str(script_or_cmd), "_", *args]
        else:
            cmd = [BASH, str(script_or_cmd), *args]
        return subprocess.run(
            cmd,
            cwd=str(cwd) if cwd is not None else str(self.root),
            env=self.base_env(extra_env, path=path),
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
        )


@functools.lru_cache(maxsize=1)
def can_connect_unix_socket() -> tuple[bool, str]:
    """Probe whether AF_UNIX bind+connect is allowed (detects Seatbelt/container EPERM)."""
    short_dir = Path(tempfile.mkdtemp(prefix="sockp_", dir="/tmp"))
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
        subprocess.run(
            ["git", "commit", "--allow-empty-message", "-m", msg],
            cwd=str(path),
            env=env,
            check=True,
            capture_output=True,
        )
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
