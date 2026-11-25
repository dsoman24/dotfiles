#!/usr/bin/env bash
# Agent-agnostic status coordinator for the prefix a switcher popup.
# Path: scripts/agent_status.sh
#
# Subcommands:
#   --setup                Idempotently run `setup` on every <name>_status.sh
#                          companion next to adapters in @agent_adapters.
#   --mark-seen <pane_id>  Clear unread waiting -> idle on <pane_id> (leaves
#                          needs_attention and working untouched).
#   --list                 Discover live agents across all tmux panes in one
#                          batched snapshot, resolve status (push state ->
#                          adapter probe -> idle), prune stale pane files, and
#                          print sorted JSON for scripts/agent_switcher.py.
#   --chip                 Render a compact clickable status-bar chip of
#                          non-zero agent counts (empty when no agents run).
#   --refresh-chip         Recompute the chip and push it into @agent_status_chip
#                          (plus refresh-client -S on attached clients) only
#                          when it actually changes. Prints nothing to stdout.

conf_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
export TMUX_CONF_DIR=${TMUX_CONF_DIR:-$conf_dir}
state_dir=${XDG_STATE_HOME:-$HOME/.local/state}/tmux-agent-status
mode=${1:-}

case $mode in
--setup)
    adapters=$(tmux show -gv @agent_adapters 2>/dev/null)
    [[ -n $adapters ]] || exit 0
    source "$conf_dir/scripts/lib/lock.sh" 2>/dev/null || true

    seen=' '
    for adapter in $adapters; do
        hook=${adapter%.sh}_status.sh
        [[ -r $hook && $seen != *" $hook "* ]] || continue
        seen="$seen$hook "
        if declare -F tmux_with_lock >/dev/null 2>&1; then
            tmux_with_lock "$hook" bash "$hook" setup >/dev/null 2>&1
        else
            bash "$hook" setup >/dev/null 2>&1
        fi
    done
    exit 0
    ;;

--mark-seen)
    pane_id=${2:-}
    [[ -n $pane_id ]] || exit 0
    command -v python3 >/dev/null 2>&1 || exit 0
    python3 - "$state_dir" "$pane_id" "$conf_dir/scripts/agent_status.sh" 2>/dev/null <<'EOF' || exit 0
import json, os, re, subprocess, sys, tempfile, time

state_dir, pane_id, status_script = sys.argv[1], sys.argv[2], sys.argv[3]
pane_key = re.sub(r"[^A-Za-z0-9._-]", "", pane_id.lstrip("%"))
if not pane_key:
    sys.exit(0)
pane_file = os.path.join(state_dir, "panes", f"{pane_key}.json")

try:
    with open(pane_file, encoding="utf-8") as f:
        data = json.load(f)
except (OSError, ValueError):
    sys.exit(0)
if not isinstance(data, dict):
    sys.exit(0)

if data.get("state") != "waiting":
    sys.exit(0)

now = round(time.time(), 3)
data["state"] = "idle"
data["reason"] = ""
data["updated_at"] = now
data["seen_at"] = now

fd, tmp = tempfile.mkstemp(dir=os.path.dirname(pane_file), prefix=".seen.")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, pane_file)
except BaseException:
    try:
        os.unlink(tmp)
    except OSError:
        pass

try:
    subprocess.run(
        ["tmux", "set-option", "-pu", "-t", pane_id, "@agent_unread"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=1.5,
    )
except (OSError, subprocess.SubprocessError):
    pass

if os.access(status_script, os.R_OK):
    try:
        subprocess.run(
            ["bash", status_script, "--refresh-chip"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        pass
EOF
    exit 0
    ;;

--list|--chip|--refresh-chip)
    command -v python3 >/dev/null 2>&1 || {
        if [[ $mode == --list ]]; then
            printf '{"current_session":"","current_pane":"","multi_session":false,"adapters_configured":false,"agents":[]}\n'
        fi
        exit 0
    }
    source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || exit 0

    meta=$(tmux display-message -p $'#{@agent_adapters}\x1f#{@agent_title_max}\x1f#{session_name}\x1f#{pane_id}\x1f#{@agent_status_chip}' 2>/dev/null)
    IFS=$'\x1f' read -r adapters max cur_session cur_pane cur_chip <<<"$meta"
    [[ $max =~ ^[0-9]+$ && $max -gt 0 ]] || max=50
    [[ -n ${SWITCHER_PANE:-} ]] && cur_pane=$SWITCHER_PANE

    _push_chip_if_changed() {
        local new_chip=$1 old_chip=$2 clients c
        local -a tmux_args
        [[ $new_chip == "$old_chip" ]] && return 0
        if [[ -n $new_chip ]]; then
            tmux_args=("set-option" "-g" "@agent_status_chip" "$new_chip")
        else
            tmux_args=("set-option" "-gu" "@agent_status_chip")
        fi
        clients=$(tmux list-clients -F '#{client_name}' 2>/dev/null)
        while IFS= read -r c; do
            [[ -n $c ]] || continue
            tmux_args+=(";" "refresh-client" "-S" "-t" "$c")
        done <<<"$clients"
        tmux "${tmux_args[@]}" 2>/dev/null || true
    }

    if [[ -z $adapters ]]; then
        if [[ $mode == --list ]]; then
            python3 - "$cur_session" "$cur_pane" <<'EOF'
import json, sys
print(json.dumps({
    "current_session": sys.argv[1],
    "current_pane": sys.argv[2],
    "multi_session": False,
    "adapters_configured": False,
    "agents": [],
}))
EOF
        elif [[ $mode == --refresh-chip ]]; then
            _push_chip_if_changed "" "$cur_chip"
        fi
        exit 0
    fi

    panes_raw=$(tmux list-panes -a -F $'#{pane_id}\x1f#{session_name}\x1f#{window_index}\x1f#{pane_index}\x1f#{pane_pid}\x1f#{pane_tty}\x1f#{pane_current_path}\x1f#{pane_title}\x1f#{@agent_label}' 2>/dev/null)
    if [[ -z $panes_raw ]]; then
        if [[ $mode == --list ]]; then
            python3 - "$cur_session" "$cur_pane" <<'EOF'
import json, sys
print(json.dumps({
    "current_session": sys.argv[1],
    "current_pane": sys.argv[2],
    "multi_session": False,
    "adapters_configured": True,
    "agents": [],
}))
EOF
        elif [[ $mode == --refresh-chip ]]; then
            _push_chip_if_changed "" "$cur_chip"
        fi
        exit 0
    fi

    tty_csv=
    seen_ttys=' '
    declare -a p_ids p_sess p_win p_pidx p_pids p_ttys p_paths p_titles p_labels
    np=0
    while IFS=$'\x1f' read -r id sess widx pidx ppid ptty ppath ptitle plabel; do
        [[ -n $id ]] || continue
        p_ids[np]=$id
        p_sess[np]=$sess
        p_win[np]=$widx
        p_pidx[np]=$pidx
        p_pids[np]=$ppid
        p_ttys[np]=$ptty
        p_paths[np]=$ppath
        p_titles[np]=$ptitle
        p_labels[np]=$plabel
        if [[ $id == "$cur_pane" ]]; then
            cur_session=$sess
        fi
        np=$((np + 1))
        if [[ -n $ptty && $seen_ttys != *" $ptty "* ]]; then
            seen_ttys="$seen_ttys$ptty "
            tty_csv="${tty_csv:+$tty_csv,}$ptty"
        fi
    done <<<"$panes_raw"

    proc_snapshot_ttys "$tty_csv"
    export TMUX_PROC_SNAPSHOT

    claude_re='^([^ ]*/)?(node )?([^ ]*/)?claude( |$)|^[^ ]*/claude/versions/[^/ ]+( |$)|@anthropic-ai/claude-code/'
    agy_re='^([^ ]*/)?agy( |$)'
    cache_dir=${XDG_CACHE_HOME:-$HOME/.cache}/tmux-agent

    _strip_claude_glyph() {
        local t=$1 _g
        while [[ -n $t ]]; do
            case $t in
                ' '*) t=${t#' '} ;;
                $'\t'*) t=${t#$'\t'} ;;
                ✳*|⠐*|⠂*|⠄*|⠁*|⠈*|⠠*|⡀*|⢀*|⠋*|⠙*|⠹*|⠸*|⠼*|⠴*|⠦*|⠧*|⠇*|⠏*|⣾*|⣽*|⣻*|⢿*|⡿*|⣟*|⣯*|⣷*|⠉*|⠒*|⠤*|✻*|✽*|✶*|✢*|·*)
                    for _g in ✳ ⠐ ⠂ ⠄ ⠁ ⠈ ⠠ ⡀ ⢀ ⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏ ⣾ ⣽ ⣻ ⢿ ⡿ ⣟ ⣯ ⣷ ⠉ ⠒ ⠤ ✻ ✽ ✶ ✢ ·; do
                        if [[ $t == "$_g"* ]]; then t=${t#"$_g"}; break; fi
                    done
                    ;;
                *) break ;;
            esac
        done
        printf '%s' "$t"
    }

    _claude_probe_title() {
        local t=$1
        while [[ $t == ' '* || $t == $'\t'* ]]; do
            t=${t#?}
        done
        case $t in
            ⠐*|⠂*|⠄*|⠁*|⠈*|⠠*|⡀*|⢀*|⠋*|⠙*|⠹*|⠸*|⠼*|⠴*|⠦*|⠧*|⠇*|⠏*|⣾*|⣽*|⣻*|⢿*|⡿*|⣟*|⣯*|⣷*|⠉*|⠒*|⠤*)
                printf 'working'
                ;;
            *)
                printf 'idle'
                ;;
        esac
    }

    rows=
    for ((i = 0; i < np; i++)); do
        id=${p_ids[i]}
        sess=${p_sess[i]}
        widx=${p_win[i]}
        pidx=${p_pidx[i]}
        ppid=${p_pids[i]}
        full_tty=${p_ttys[i]}
        ppath=${p_paths[i]}
        ptitle=${p_titles[i]}
        plabel=${p_labels[i]}

        agent_name=
        label=
        probe_state=
        probe_reason=
        matched_adapter=

        for adapter in $adapters; do
            case $adapter in
                */claude.sh|claude.sh)
                    if proc_find_with_cmd "$ppid" "$full_tty" "$claude_re"; then
                        agent_name=claude
                        matched_adapter=$adapter
                        if [[ -n $plabel ]]; then
                            label=$plabel
                        else
                            out=
                            if [[ $_PROC_CMD =~ --dangerously-skip-permissions|--permission-mode[=\ ]bypassPermissions ]]; then
                                out='(YOLO) '
                            fi
                            title=$(_strip_claude_glyph "$ptitle")
                            title=$(proc_strip_ctrl "$title")
                            title=${title:-Claude Code}
                            title=$(proc_truncate "$title" "$max")
                            label="${out}[${title}]"
                        fi
                        break
                    fi
                    ;;
                */agy.sh|agy.sh)
                    if proc_find_with_cmd "$ppid" "$full_tty" "$agy_re"; then
                        agent_name=agy
                        matched_adapter=$adapter
                        if [[ -n $plabel ]]; then
                            label=$plabel
                        else
                            out=
                            if [[ $_PROC_CMD =~ --dangerously-skip-permissions ]]; then
                                out='(YOLO) '
                            fi
                            title=
                            cache_file=$cache_dir/agy-${_PROC_PID}.title
                            if [[ -r $cache_file ]]; then
                                IFS= read -r title <"$cache_file"
                            fi
                            title=$(proc_strip_ctrl "$title")
                            title=${title:-Antigravity}
                            title=$(proc_truncate "$title" "$max")
                            label="${out}[${title}]"
                        fi
                        break
                    fi
                    ;;
                *)
                    [[ -r $adapter ]] || continue
                    out=$(TMUX_CONF_DIR=$conf_dir bash "$adapter" "$ppid" "$full_tty" "$max" 2>/dev/null)
                    if [[ -n $out ]]; then
                        base=${adapter##*/}
                        agent_name=${base%.sh}
                        matched_adapter=$adapter
                        label=${plabel:-$out}
                        break
                    fi
                    ;;
            esac
        done

        [[ -n $agent_name ]] || continue

        # Only run probe fallback if no valid push state file exists for this pane+agent.
        pane_key=${id#%}
        pane_file=$state_dir/panes/${pane_key}.json
        need_probe=1
        if [[ -r $pane_file ]]; then
            _pf_content=$(<"$pane_file") 2>/dev/null || _pf_content=
            if [[ $_pf_content == *"\"agent\": \"$agent_name\""* || $_pf_content == *"\"agent\":\"$agent_name\""* ]]; then
                need_probe=
            fi
        fi
        if [[ -n $need_probe ]]; then
            status_hook=${matched_adapter%.sh}_status.sh
            if [[ $agent_name == claude && -r $status_hook ]]; then
                probe_state=$(_claude_probe_title "$ptitle")
            elif [[ -r $status_hook ]]; then
                probe_out=$(TMUX_CONF_DIR=$conf_dir bash "$status_hook" probe "$id" "$ppid" "$full_tty" "$ptitle" 2>/dev/null)
                read -r probe_state probe_reason _ <<<"$probe_out"
            fi
        fi

        # Strip any control characters from fields before unit-separator serialization.
        label=$(proc_strip_ctrl "$label")
        ppath=$(proc_strip_ctrl "$ppath")
        sess=$(proc_strip_ctrl "$sess")
        rows="${rows}${id}"$'\x1f'"${sess}"$'\x1f'"${widx}"$'\x1f'"${pidx}"$'\x1f'"${agent_name}"$'\x1f'"${label}"$'\x1f'"${ppath}"$'\x1f'"${probe_state}"$'\x1f'"${probe_reason}"$'\n'
    done

    py_out=$(python3 - "$state_dir" "$cur_session" "$cur_pane" "$max" "$mode" 3<<<"$rows" <<'EOF'
import glob, json, os, re, sys

state_dir, cur_session, cur_pane, max_len_raw, out_mode = sys.argv[1:6]
with os.fdopen(3, "r", encoding="utf-8", errors="replace") as rows_f:
    rows_raw = rows_f.read()
try:
    max_len = max(4, int(max_len_raw))
except ValueError:
    max_len = 50

VALID_STATES = {"needs_attention", "waiting", "working", "idle"}
STATUS_RANK = {"needs_attention": 0, "waiting": 1, "working": 2, "idle": 3}
DEFAULT_TAGS = {"claude": "CC", "agy": "AGY"}


def default_tag(agent):
    if agent in DEFAULT_TAGS:
        return DEFAULT_TAGS[agent]
    cleaned = "".join(ch for ch in agent.upper() if ch.isalnum())
    return cleaned[:6] or "AGENT"


def unescape_label(label):
    # Pane-border @agent_label escapes `#` as `##`; restore literal `#` for TUI rendering.
    return label.replace("##", "#")


def strip_ctrl(s):
    return "".join(ch for ch in str(s) if ch >= " ")


def truncate(s, limit):
    if limit > 3 and len(s) > limit:
        return s[: limit - 3] + "..."
    return s


def read_pane_state(pane_id):
    pkey = re.sub(r"[^A-Za-z0-9._-]", "", pane_id.lstrip("%"))
    if not pkey:
        return None
    path = os.path.join(state_dir, "panes", f"{pkey}.json")
    try:
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


agents = []
live_pane_keys = set()

for raw_line in rows_raw.splitlines():
    if not raw_line:
        continue
    parts = raw_line.split("\x1f")
    if len(parts) < 9:
        continue
    pane_id, sess, widx_s, pidx_s, agent, label, ppath, probe_state, probe_reason = parts[:9]
    try:
        widx = int(widx_s)
    except ValueError:
        widx = 0
    try:
        pidx = int(pidx_s)
    except ValueError:
        pidx = 0

    pkey = re.sub(r"[^A-Za-z0-9._-]", "", pane_id.lstrip("%"))
    if pkey:
        live_pane_keys.add(pkey)

    title = unescape_label(label)
    st_obj = read_pane_state(pane_id)
    if st_obj and st_obj.get("agent") == agent and st_obj.get("state") in VALID_STATES:
        state = st_obj["state"]
        reason = strip_ctrl(st_obj.get("reason") or "")
        raw_ts = st_obj.get("updated_at")
        updated_at = float(raw_ts) if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) else 0.0
        tag = strip_ctrl(st_obj.get("tag") or "").strip().upper()[:8] or default_tag(agent)
        # If @agent_label hasn't caught up yet for agy (still "[Antigravity]"), prefer statusLine title.
        st_title = strip_ctrl(st_obj.get("title") or "").strip()
        if st_title and title in ("[Antigravity]", "(YOLO) [Antigravity]"):
            prefix = "(YOLO) " if title.startswith("(YOLO) ") else ""
            title = f"{prefix}[{truncate(st_title, max_len)}]"
    else:
        state = probe_state if probe_state in VALID_STATES else "idle"
        reason = strip_ctrl(probe_reason)
        updated_at = 0.0
        tag = default_tag(agent)

    dir_name = os.path.basename(ppath.rstrip("/")) if ppath else ""
    if ppath == "/":
        dir_name = "/"

    agents.append({
        "pane_id": pane_id,
        "session_name": sess,
        "window_index": widx,
        "pane_index": pidx,
        "is_current": pane_id == cur_pane,
        "agent": agent,
        "tag": tag,
        "title": title,
        "dir_name": dir_name,
        "pane_path": ppath,
        "state": state,
        "reason": reason,
        "updated_at": updated_at,
    })

# Prune state files for panes that no longer run a live agent.
panes_dir = os.path.join(state_dir, "panes")
if os.path.isdir(panes_dir):
    for path in glob.glob(os.path.join(panes_dir, "*.json")):
        stem = os.path.splitext(os.path.basename(path))[0]
        if stem not in live_pane_keys:
            try:
                os.unlink(path)
            except OSError:
                pass

if out_mode in ("--chip", "--refresh-chip"):
    if not agents:
        sys.exit(0)
    counts = {"needs_attention": 0, "waiting": 0, "working": 0, "idle": 0}
    for a in agents:
        st = a["state"]
        if st in counts:
            counts[st] += 1

    if counts["needs_attention"] > 0:
        chip_bg = "#751f2b"
    elif counts["waiting"] > 0:
        chip_bg = "#805314"
    elif counts["working"] > 0:
        chip_bg = "#1c5466"
    else:
        chip_bg = "#586e75"

    parts = [f"#[default]#[range=user|agents]#[bg={chip_bg}]"]
    if counts["needs_attention"] > 0:
        parts.append(f"#[fg=#ffa39e,bold] ● {counts['needs_attention']} #[nobold]")
    if counts["waiting"] > 0:
        parts.append(f"#[fg=#ffd66b] ◉ {counts['waiting']} ")
    if counts["working"] > 0:
        parts.append(f"#[fg=#8ce0d8] ◐ {counts['working']} ")
    if counts["idle"] > 0:
        parts.append(f"#[fg=#eee8d5] ○ {counts['idle']} ")
    parts.append("#[default]#[range=right]")
    print("".join(parts))
    sys.exit(0)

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

print(json.dumps({
    "current_session": cur_session,
    "current_pane": cur_pane,
    "multi_session": multi_session,
    "adapters_configured": True,
    "agents": agents,
}))
EOF
)
    if [[ $mode == --refresh-chip ]]; then
        _push_chip_if_changed "$py_out" "$cur_chip"
    elif [[ -n $py_out ]]; then
        printf '%s\n' "$py_out"
    fi
    exit 0
    ;;
esac
exit 1
