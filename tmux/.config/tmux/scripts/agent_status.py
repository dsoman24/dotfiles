#!/usr/bin/env python3
"""Consolidated status engine for tmux agent status, chip, and jump-next.

Invoked by ``scripts/agent_status.sh`` after Bash-side adapter matching/probing
(or directly for ``--mark-seen`` and ``--record-statusline``). Python 3.7+
compatible, stdlib-only.
"""

from __future__ import annotations

import glob
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lib import agent_hook  # noqa: E402

STATUS_SCRIPT = str(SCRIPT_DIR / "agent_status.sh")
VALID_STATES = {"needs_attention", "waiting", "working", "idle"}
STATUS_RANK = {"needs_attention": 0, "waiting": 1, "working": 2, "idle": 3}
DEFAULT_TAGS = {"claude": "CC", "agy": "AGY"}


def _pane_file_path(sdir: str, pane_id: str) -> Optional[str]:
    pkey = agent_hook.safe_id(pane_id.lstrip("%"))
    if not pkey:
        return None
    return os.path.join(sdir, "panes", f"{pkey}.json")


def _default_tag(agent: str, hint: str = "") -> str:
    cleaned_hint = "".join(
        ch for ch in str(hint).strip().upper() if ch.isalnum() or ch in ("-", "_")
    )
    if cleaned_hint:
        return cleaned_hint[:8]
    if agent in DEFAULT_TAGS:
        return DEFAULT_TAGS[agent]
    cleaned = "".join(ch for ch in agent.upper() if ch.isalnum())
    return cleaned[:6] or "AGENT"


def _truncate(s: str, limit: int) -> str:
    if limit > 3 and len(s) > limit:
        return s[: limit - 3] + "..."
    return s


def _mark_pane_seen_file(sdir: str, pane_id: str) -> bool:
    pane_file = _pane_file_path(sdir, pane_id)
    if not pane_file:
        return False
    data = agent_hook.read_json(pane_file)
    if not data or data.get("state") != "waiting":
        return False
    now = round(time.time(), 3)
    data["state"] = "idle"
    data["reason"] = ""
    data["updated_at"] = now
    data["seen_at"] = now
    agent_hook.atomic_write_json(pane_file, data, mode=0o600, prefix=".seen.", ignore_errors=True)
    return True


def _display_msg(msg: str, client: str) -> None:
    cmd = ["tmux", "display-message"]
    if client:
        cmd += ["-c", client]
    cmd.append(msg)
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
    except (OSError, subprocess.SubprocessError):
        pass


def _push_status_if_changed(
    new_chip: str,
    old_chip: str,
    win_diffs: list[tuple[str, str]],
    label_diffs: list[tuple[str, str]],
) -> None:
    tmux_args: list[str] = []

    def add_cmd(*parts: str) -> None:
        if tmux_args:
            tmux_args.append(";")
        tmux_args.extend(parts)

    if new_chip != old_chip:
        if new_chip:
            add_cmd("set-option", "-g", "@agent_status_chip", new_chip)
        else:
            add_cmd("set-option", "-gu", "@agent_status_chip")

    for wid, wst in win_diffs:
        if not wid:
            continue
        if wst:
            add_cmd("set-option", "-w", "-t", wid, "@window_agent_state", wst)
        else:
            add_cmd("set-option", "-wu", "-t", wid, "@window_agent_state")

    for pid, lbl in label_diffs:
        if not pid:
            continue
        if lbl:
            add_cmd("set-option", "-p", "-t", pid, "@agent_label", lbl)
        else:
            add_cmd("set-option", "-pu", "-t", pid, "@agent_label")

    if not tmux_args:
        return

    if new_chip != old_chip or win_diffs:
        clients_out = agent_hook.run_tmux(["list-clients", "-F", "#{client_name}"])
        if clients_out:
            for c in clients_out.splitlines():
                if c:
                    add_cmd("refresh-client", "-S", "-t", c)

    try:
        subprocess.run(["tmux", *tmux_args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2.0)
    except (OSError, subprocess.SubprocessError):
        pass


def _render_chip(agent_list: list[dict[str, Any]]) -> str:
    if not agent_list:
        return ""
    counts = {"needs_attention": 0, "waiting": 0, "working": 0, "idle": 0}
    for a in agent_list:
        st = a["state"]
        if st in counts:
            counts[st] += 1

    if counts["needs_attention"] > 0:
        chip_bg_opt = "@agent_chip_attn_bg"
    elif counts["waiting"] > 0:
        chip_bg_opt = "@agent_chip_wait_bg"
    elif counts["working"] > 0:
        chip_bg_opt = "@agent_chip_work_bg"
    else:
        chip_bg_opt = "@agent_chip_idle_bg"

    parts = [f"#[default]#[range=user|agents]#[#{{E:{chip_bg_opt}}}]"]
    if counts["needs_attention"] > 0:
        parts.append(f"#[#{{E:@agent_chip_attn_fg}}] ● {counts['needs_attention']} #[nobold]")
    if counts["waiting"] > 0:
        parts.append(f"#[#{{E:@agent_chip_wait_fg}}] ◉ {counts['waiting']} ")
    if counts["working"] > 0:
        parts.append(f"#[#{{E:@agent_chip_work_fg}}] ◐ {counts['working']} ")
    if counts["idle"] > 0:
        parts.append(f"#[#{{E:@agent_chip_idle_fg}}] ○ {counts['idle']} ")
    parts.append("#[default]#[range=right]")
    return "".join(parts)


def _compute_window_diffs(
    agent_list: list[dict[str, Any]],
    agent_win_id: dict[str, str],
    win_old_list: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    best: dict[str, str] = {}
    for a in agent_list:
        wid = agent_win_id.get(a["pane_id"], "")
        st = a.get("state") or ""
        if not wid or st not in STATUS_RANK:
            continue
        prev_st = best.get(wid)
        if prev_st is None or STATUS_RANK[st] < STATUS_RANK[prev_st]:
            best[wid] = st
    diffs: list[tuple[str, str]] = []
    for wid, old_st in win_old_list:
        new_st = best.get(wid, "")
        if new_st != old_st:
            diffs.append((wid, new_st))
    return diffs


def cmd_mark_seen(sdir: str, pane_id: str) -> int:
    if not _mark_pane_seen_file(sdir, pane_id):
        return 0
    agent_hook.set_unread(pane_id, False)
    agent_hook.trigger_refresh_chip(STATUS_SCRIPT)
    return 0


def cmd_record_statusline(sdir: str, agent_name: str, tag_hint: str, pane_id: str) -> int:
    raw = sys.stdin.buffer.read()
    if not raw:
        return 0
    try:
        payload = json.loads(raw)
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0

    model = agent_hook.extract_model(payload)
    ctx_pct = agent_hook.extract_ctx_pct(payload)
    if not model and ctx_pct is None:
        return 0

    pane_file = _pane_file_path(sdir, pane_id)
    if not pane_file:
        return 0

    obj = agent_hook.read_json(pane_file)
    prev = obj if (obj and obj.get("agent") == agent_name) else None

    incoming_sid = agent_hook.safe_id(payload.get("session_id") or payload.get("conversation_id") or "")
    if prev is not None:
        record = dict(prev)
        prev_sid = str(prev.get("session_id") or "")
        if incoming_sid and prev_sid and incoming_sid != prev_sid:
            record["session_id"] = incoming_sid
            record.pop("ctx_pct", None)
            record.pop("model", None)
        elif incoming_sid and not prev_sid:
            record["session_id"] = incoming_sid
    else:
        record = {
            "agent": agent_name,
            "pane_id": pane_id,
            "session_id": incoming_sid,
            "state": "",
            "reason": "",
            "updated_at": 0,
        }
        if tag_hint:
            cleaned_tag = "".join(
                ch for ch in tag_hint.strip().upper() if ch.isalnum() or ch in ("-", "_")
            )[:8]
            if cleaned_tag:
                record["tag"] = cleaned_tag

    if model:
        record["model"] = model
    if ctx_pct is not None:
        record["ctx_pct"] = ctx_pct

    if prev == record:
        return 0

    agent_hook.atomic_write_json(pane_file, record, mode=0o600, prefix=".meta.", ignore_errors=True)
    return 0


def cmd_empty(
    mode: str,
    cur_session: str,
    cur_pane: str,
    cur_client: str,
    cur_chip: str,
    adapters_configured: bool,
) -> int:
    if mode == "--list":
        print(
            json.dumps(
                {
                    "current_session": cur_session,
                    "current_pane": cur_pane,
                    "current_client": cur_client,
                    "multi_session": False,
                    "adapters_configured": adapters_configured,
                    "agents": [],
                }
            )
        )
    elif mode == "--refresh-chip":
        win_diffs: list[tuple[str, str]] = []
        label_diffs: list[tuple[str, str]] = []
        if not adapters_configured:
            wins_raw = agent_hook.run_tmux(
                ["list-windows", "-a", "-F", "#{window_id}\x1f#{@window_agent_state}"]
            )
            if wins_raw:
                for line in wins_raw.splitlines():
                    if not line:
                        continue
                    parts = line.split("\x1f", 1)
                    wid = parts[0]
                    wst = parts[1] if len(parts) > 1 else ""
                    if wid and wst:
                        win_diffs.append((wid, ""))
            panes_raw = agent_hook.run_tmux(
                ["list-panes", "-a", "-F", "#{pane_id}\x1f#{@agent_label}"]
            )
            if panes_raw:
                for line in panes_raw.splitlines():
                    if not line:
                        continue
                    parts = line.split("\x1f", 1)
                    pid = parts[0]
                    lbl = parts[1] if len(parts) > 1 else ""
                    if pid and lbl:
                        label_diffs.append((pid, ""))
        _push_status_if_changed("", cur_chip, win_diffs, label_diffs)
    elif mode == "--jump-next":
        _display_msg("No urgent agents", cur_client)
    return 0


def _decode_stream(raw: bytes) -> tuple[list[tuple[str, str]], list[tuple[str, str]], list[list[str]]]:
    win_old: list[tuple[str, str]] = []
    seen_wins: set[str] = set()
    label_diffs: list[tuple[str, str]] = []
    pane_rows: list[list[str]] = []

    if not raw:
        return win_old, label_diffs, pane_rows

    if raw.endswith(b"\x00"):
        raw = raw[:-1]
    tokens = [tok.decode("utf-8", errors="replace") for tok in raw.split(b"\x00")]

    i = 0
    n = len(tokens)
    while i < n:
        tag = tokens[i]
        if tag == "W" and i + 2 < n:
            wid = agent_hook.strip_ctrl(tokens[i + 1]).strip()
            wst = agent_hook.strip_ctrl(tokens[i + 2]).strip()
            if wid and wid not in seen_wins:
                seen_wins.add(wid)
                win_old.append((wid, wst))
            i += 3
        elif tag == "L" and i + 2 < n:
            pid = tokens[i + 1]
            lbl = agent_hook.strip_ctrl(tokens[i + 2])
            if pid:
                label_diffs.append((pid, lbl))
            i += 3
        elif tag == "P" and i + 14 < n:
            pane_rows.append(tokens[i + 1 : i + 15])
            i += 15
        else:
            break
    return win_old, label_diffs, pane_rows


def cmd_process(
    sdir: str,
    mode: str,
    cur_session: str,
    cur_pane: str,
    max_len_raw: str,
    cur_client: str,
    cur_chip: str,
) -> int:
    try:
        max_len = max(4, int(max_len_raw))
    except ValueError:
        max_len = 50

    win_old, label_diffs, pane_rows = _decode_stream(sys.stdin.buffer.read())

    agents: list[dict[str, Any]] = []
    agent_win_id: dict[str, str] = {}
    live_pane_keys: set[str] = set()

    for parts in pane_rows:
        (
            pane_id,
            sess_raw,
            widx_s,
            pidx_s,
            agent,
            label_raw,
            ppath_raw,
            probe_state,
            probe_reason_raw,
            tag_hint_raw,
            wname_raw,
            probe_model_raw,
            probe_ctx_raw,
            wid_raw,
        ) = parts

        sess = agent_hook.strip_ctrl(sess_raw)
        label = agent_hook.strip_ctrl(label_raw)
        ppath = agent_hook.strip_ctrl(ppath_raw)
        probe_reason = agent_hook.strip_ctrl(probe_reason_raw)
        tag_hint = agent_hook.strip_ctrl(tag_hint_raw)
        wname = agent_hook.strip_ctrl(wname_raw).strip()
        probe_model = agent_hook.strip_ctrl(probe_model_raw).strip()
        probe_ctx_s = agent_hook.strip_ctrl(probe_ctx_raw).strip()
        wid = agent_hook.strip_ctrl(wid_raw).strip()

        try:
            widx = int(widx_s)
        except ValueError:
            widx = 0
        try:
            pidx = int(pidx_s)
        except ValueError:
            pidx = 0

        pkey = agent_hook.safe_id(pane_id.lstrip("%"))
        if pkey:
            live_pane_keys.add(pkey)

        # Pane-border @agent_label escapes `#` as `##`; restore literal `#` for TUI rendering.
        title = label.replace("##", "#")
        pfile = _pane_file_path(sdir, pane_id)
        st_obj = agent_hook.read_json(pfile) if pfile else None
        st_match = st_obj if (st_obj and st_obj.get("agent") == agent) else None

        if st_match and st_match.get("state") in VALID_STATES:
            state = st_match["state"]
            reason = agent_hook.strip_ctrl(st_match.get("reason") or "")
            raw_ts = st_match.get("updated_at")
            updated_at = (
                float(raw_ts)
                if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool)
                else 0.0
            )
            tag = (
                agent_hook.strip_ctrl(st_match.get("tag") or "").strip().upper()[:8]
                or _default_tag(agent, tag_hint)
            )
            # If @agent_label hasn't caught up yet for agy (still "[Antigravity]"), prefer statusLine title.
            st_title = agent_hook.strip_ctrl(st_match.get("title") or "").strip()
            if st_title and title in ("[Antigravity]", "(YOLO) [Antigravity]"):
                prefix = "(YOLO) " if title.startswith("(YOLO) ") else ""
                title = f"{prefix}[{_truncate(st_title, max_len)}]"
        else:
            state = probe_state if probe_state in VALID_STATES else "idle"
            reason = probe_reason
            updated_at = 0.0
            st_tag = (
                agent_hook.strip_ctrl(st_match.get("tag") or "").strip().upper()[:8]
                if st_match
                else ""
            )
            tag = st_tag or _default_tag(agent, tag_hint)

        raw_model = st_match.get("model") if st_match else None
        if isinstance(raw_model, dict):
            raw_model = raw_model.get("display_name") or raw_model.get("name") or raw_model.get("id") or ""
        model = (
            agent_hook.strip_ctrl(raw_model).strip()[:64]
            if isinstance(raw_model, str) and raw_model.strip()
            else probe_model[:64]
        )

        ctx_pct: Optional[float] = None
        raw_ctx = st_match.get("ctx_pct") if st_match else None
        if isinstance(raw_ctx, (int, float)) and not isinstance(raw_ctx, bool):
            ctx_pct = round(max(0.0, min(100.0, float(raw_ctx))), 1)
        elif probe_ctx_s:
            try:
                ctx_pct = round(max(0.0, min(100.0, float(probe_ctx_s))), 1)
            except ValueError:
                ctx_pct = None

        if wname:
            dir_name = wname
        elif ppath == "/":
            dir_name = "/"
        else:
            dir_name = os.path.basename(ppath.rstrip("/")) if ppath else ""

        if wid:
            agent_win_id[pane_id] = wid

        agents.append(
            {
                "pane_id": pane_id,
                "session_name": sess,
                "window_index": widx,
                "pane_index": pidx,
                "is_current": pane_id == cur_pane,
                "agent": agent,
                "tag": tag,
                "model": model,
                "ctx_pct": ctx_pct,
                "title": title,
                "dir_name": dir_name,
                "pane_path": ppath,
                "state": state,
                "reason": reason,
                "updated_at": updated_at,
            }
        )

    # Prune state files for panes that no longer run a live agent.
    panes_dir = os.path.join(sdir, "panes")
    if os.path.isdir(panes_dir):
        for path in glob.glob(os.path.join(panes_dir, "*.json")):
            stem = os.path.splitext(os.path.basename(path))[0]
            if stem not in live_pane_keys:
                try:
                    os.unlink(path)
                except OSError:
                    pass

    if mode == "--chip":
        chip = _render_chip(agents)
        if chip:
            print(chip)
        return 0

    if mode == "--refresh-chip":
        chip = _render_chip(agents)
        win_diffs = _compute_window_diffs(agents, agent_win_id, win_old)
        _push_status_if_changed(chip, cur_chip, win_diffs, label_diffs)
        return 0

    sessions = {a["session_name"] for a in agents}
    multi_session = len(sessions) > 1 or any(a["session_name"] != cur_session for a in agents)

    for a in agents:
        if a["session_name"] == cur_session or not cur_session:
            a["location"] = f"{a['window_index']}.{a['pane_index']}"
        else:
            a["location"] = f"{a['session_name']}:{a['window_index']}.{a['pane_index']}"

    agents.sort(
        key=lambda a: (
            STATUS_RANK.get(a["state"], 3),
            -a["updated_at"],
            a["session_name"],
            a["window_index"],
            a["pane_index"],
        )
    )

    if mode == "--jump-next":
        urgent = [a for a in agents if a["state"] in ("needs_attention", "waiting")]
        if not urgent:
            _display_msg("No urgent agents", cur_client)
            return 0
        cur_idx = next((idx for idx, a in enumerate(urgent) if a["pane_id"] == cur_pane), -1)
        if len(urgent) == 1 and cur_idx == 0:
            only = urgent[0]
            if only["state"] == "waiting":
                _mark_pane_seen_file(sdir, only["pane_id"])
                only["state"] = "idle"
                only["reason"] = ""
                if cur_pane:
                    agent_hook.set_unread(cur_pane, False, quiet=True)
                _push_status_if_changed(
                    _render_chip(agents),
                    cur_chip,
                    _compute_window_diffs(agents, agent_win_id, win_old),
                    [],
                )
                _display_msg("No urgent agents", cur_client)
            else:
                _display_msg("Already on only urgent agent", cur_client)
            return 0

        target = urgent[(cur_idx + 1) % len(urgent)] if cur_idx >= 0 else urgent[0]
        was_waiting = target["state"] == "waiting"
        jcmd: list[str] = []
        if was_waiting:
            _mark_pane_seen_file(sdir, target["pane_id"])
            target["state"] = "idle"
            target["reason"] = ""
            jcmd.extend(["set-option", "-puq", "-t", target["pane_id"], "@agent_unread", ";"])
        if target["session_name"] and cur_session and target["session_name"] != cur_session:
            jcmd.append("switch-client")
            if cur_client:
                jcmd.extend(["-c", cur_client])
            jcmd.extend(["-t", target["pane_id"], ";"])
        jcmd.extend(["select-window", "-t", target["pane_id"], ";", "select-pane", "-t", target["pane_id"]])
        try:
            subprocess.run(["tmux", *jcmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2.0)
        except (OSError, subprocess.SubprocessError):
            pass

        if was_waiting:
            _push_status_if_changed(
                _render_chip(agents),
                cur_chip,
                _compute_window_diffs(agents, agent_win_id, win_old),
                [],
            )
        return 0

    print(
        json.dumps(
            {
                "current_session": cur_session,
                "current_pane": cur_pane,
                "current_client": cur_client,
                "multi_session": multi_session,
                "adapters_configured": True,
                "agents": agents,
            }
        )
    )
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return 1
    cmd = argv[1]
    sdir = agent_hook.state_dir("tmux-agent-status")

    if cmd == "--mark-seen":
        if len(argv) >= 3 and argv[2]:
            return cmd_mark_seen(sdir, argv[2])
        return 0

    if cmd == "--record-statusline":
        if len(argv) < 3 or not argv[2]:
            return 0
        agent_name = argv[2]
        tag_hint = argv[3] if len(argv) >= 4 else ""
        pane_id = argv[4] if len(argv) >= 5 and argv[4] else os.environ.get("TMUX_PANE", "")
        if not pane_id:
            return 0
        return cmd_record_statusline(sdir, agent_name, tag_hint, pane_id)

    if cmd in ("--empty", "--empty-panes"):
        if len(argv) < 7:
            return 0
        return cmd_empty(
            argv[2],
            argv[3],
            argv[4],
            argv[5],
            argv[6],
            adapters_configured=(cmd == "--empty-panes"),
        )

    if cmd == "--process":
        if len(argv) < 8:
            return 0
        return cmd_process(sdir, argv[2], argv[3], argv[4], argv[5], argv[6], argv[7])

    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
