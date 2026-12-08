"""Shared stdlib-only helpers for tmux agent status, quota, and theme hooks.

Kept strictly Python 3.7+ compatible (no runtime ``X | Y`` unions, no
``str.removeprefix``) so remote/older hosts work without extra dependencies.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import tempfile
from typing import Any, Optional, Sequence

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]")


def state_dir(name: str = "tmux-agent-status") -> str:
    """Return ``$XDG_STATE_HOME/<name>`` (defaulting to ``~/.local/state/<name>``)."""
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, name)


def safe_id(val: Any) -> str:
    """Sanitize a pane/session/conversation identifier for safe filename use."""
    return _SAFE_ID_RE.sub("", str(val or ""))


def strip_ctrl(s: Any) -> str:
    """Remove ASCII control characters (< 0x20 and 0x7f) from ``s``."""
    return "".join(ch for ch in str(s) if ch >= " " and ch != "\x7f")


def read_json(path: str) -> Optional[dict[str, Any]]:
    """Read a JSON object from ``path``, returning ``None`` on error or non-dict."""
    try:
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def atomic_write_text(
    path: str,
    content: str,
    *,
    mode: Optional[int] = 0o644,
    preserve_mode: bool = False,
    prefix: str = ".tmp.",
) -> None:
    """Atomically write ``content`` to ``path`` via a temp file in the same directory."""
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    target_mode = mode if mode is not None else 0o644
    if preserve_mode and os.path.exists(path):
        target_mode = os.stat(path).st_mode & 0o777
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=prefix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(tmp, target_mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(
    path: str,
    data: Any,
    *,
    indent: Optional[int] = None,
    mode: Optional[int] = 0o600,
    preserve_mode: bool = False,
    prefix: str = ".tmp.",
    ignore_errors: bool = False,
) -> bool:
    """Atomically serialize ``data`` as JSON (+ trailing newline) to ``path``."""
    try:
        body = json.dumps(data, indent=indent) + "\n"
        atomic_write_text(
            path,
            body,
            mode=mode,
            preserve_mode=preserve_mode,
            prefix=prefix,
        )
        return True
    except (OSError, TypeError, ValueError):
        if ignore_errors:
            return False
        raise


def parse_iso_ts(val: Any) -> Optional[int]:
    """Parse an epoch timestamp (seconds or ms) or ISO-8601 string into int seconds."""
    if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
        ts = float(val)
        return int(ts / 1000.0 if ts > 1e12 else ts)
    if isinstance(val, str) and val:
        try:
            s = val[:-1] + "+00:00" if val.endswith("Z") else val
            return int(datetime.datetime.fromisoformat(s).timestamp())
        except ValueError:
            pass
    return None


def extract_model(payload: dict[str, Any]) -> str:
    """Extract a sanitized model name (<= 64 chars) from a statusLine/hook payload."""
    m = payload.get("model")
    if isinstance(m, dict):
        for k in ("display_name", "name", "id"):
            v = m.get(k)
            if isinstance(v, str):
                cleaned = strip_ctrl(v).strip()
                if cleaned:
                    return cleaned[:64]
    elif isinstance(m, str):
        cleaned = strip_ctrl(m).strip()
        if cleaned:
            return cleaned[:64]
    for k in ("model_name", "model_id"):
        v = payload.get(k)
        if isinstance(v, str):
            cleaned = strip_ctrl(v).strip()
            if cleaned:
                return cleaned[:64]
    return ""


def extract_ctx_pct(payload: dict[str, Any]) -> Optional[float]:
    """Extract clamped context-window percentage (0.0..100.0, 1 decimal) or ``None``."""
    cw = payload.get("context_window")
    if isinstance(cw, dict):
        used = cw.get("used_percentage")
        if isinstance(used, (int, float)) and not isinstance(used, bool):
            return round(max(0.0, min(100.0, float(used))), 1)
        rem = cw.get("remaining_percentage")
        if isinstance(rem, (int, float)) and not isinstance(rem, bool):
            return round(max(0.0, min(100.0, 100.0 - float(rem))), 1)
        size = cw.get("context_window_size")
        cur = cw.get("current_usage")
        if isinstance(size, (int, float)) and not isinstance(size, bool) and size > 0 and isinstance(cur, dict):
            toks = 0.0
            got = False
            for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
                v = cur.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                    toks += float(v)
                    got = True
            if got:
                return round(max(0.0, min(100.0, (toks / float(size)) * 100.0)), 1)
    for k in ("ctx_pct", "context_used_percentage", "context_pct"):
        v = payload.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return round(max(0.0, min(100.0, float(v))), 1)
    return None


def run_tmux(args: Sequence[str], *, timeout: float = 1.5) -> Optional[str]:
    """Run ``tmux <args>`` and return stdout on rc==0, else ``None``."""
    try:
        res = subprocess.run(
            ["tmux", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return res.stdout if res.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def pane_is_focused(pane_id: str, *, timeout: float = 1.5) -> bool:
    """Return True when ``pane_id`` is the active pane in an active window of an attached session."""
    out = run_tmux(
        ["display-message", "-p", "-t", pane_id, "#{pane_active}:#{window_active}:#{session_attached}"],
        timeout=timeout,
    )
    if not out:
        return False
    parts = out.strip().split(":")
    if len(parts) == 3 and parts[0] == "1" and parts[1] == "1":
        try:
            return int(parts[2]) > 0
        except ValueError:
            return False
    return False


def set_unread(pane_id: str, flag: bool, *, quiet: bool = False, timeout: float = 1.5) -> None:
    """Set or unset ``@agent_unread`` on ``pane_id`` silently."""
    unset_flag = "-puq" if quiet else "-pu"
    cmd = (
        ["tmux", "set-option", "-p", "-t", pane_id, "@agent_unread", "1"]
        if flag
        else ["tmux", "set-option", unset_flag, "-t", pane_id, "@agent_unread"]
    )
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        pass


def trigger_refresh_chip(status_script: str, *, timeout: float = 2.0) -> None:
    """Invoke ``agent_status.sh --refresh-chip`` silently if readable."""
    if status_script and os.access(status_script, os.R_OK):
        try:
            subprocess.run(
                ["bash", status_script, "--refresh-chip"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError):
            pass
