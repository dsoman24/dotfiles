#!/usr/bin/env bash
# Agent-agnostic status coordinator for the prefix a switcher popup and
# push-driven @agent_status_chip in status-right.
# Path: scripts/agent_status.sh
#
# Subcommands:
#   --setup                Idempotently run `setup` on every <name>_status.sh
#                          companion next to adapters in @agent_adapters.
#   --mark-seen <pane_id>  Clear unread waiting -> idle on <pane_id> (leaves
#                          needs_attention and working untouched).
#   --record-statusline <agent> [tag] [pane_id]
#                          Reusable adapter helper: read standard statusLine
#                          JSON from stdin (model + context_window) and merge
#                          optional model / ctx_pct into panes/<n>.json without
#                          overwriting hook-driven state. Always exits 0.
#   --list                 Discover live agents across all tmux panes in one
#                          batched snapshot, resolve status (push state ->
#                          adapter probe -> idle), prune stale pane files, and
#                          print sorted JSON for scripts/agent_switcher.py.
#   --chip                 Render a compact clickable status-bar chip of
#                          non-zero agent counts (empty when no agents run).
#   --refresh-chip         Recompute the chip and per-window @window_agent_state
#                          roll-up (needs_attention > waiting > working > idle;
#                          unset when no agents run in the window) and push
#                          changes into tmux (plus refresh-client -S on attached
#                          clients) only when something actually changed. Prints
#                          nothing to stdout.
#   --jump-next [pane] [client]
#                          Jump directly to the next urgent agent
#                          (needs_attention -> waiting), cycling across urgent
#                          panes when invoked repeatedly from an urgent pane,
#                          clearing waiting -> idle on arrival, or showing a
#                          brief tmux message when none need attention.

conf_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
export TMUX_CONF_DIR=${TMUX_CONF_DIR:-$conf_dir}
state_dir=${XDG_STATE_HOME:-$HOME/.local/state}/tmux-agent-status
mode=${1:-}

_resolve_adapter_src() {
    local a=$1
    if [[ -r $a ]]; then
        printf '%s\n' "$a"
        return 0
    fi
    case $a in
        */claude.sh|claude.sh)
            [[ -r $conf_dir/agents/claude.sh ]] && { printf '%s\n' "$conf_dir/agents/claude.sh"; return 0; }
            ;;
        */agy.sh|agy.sh)
            [[ -r $conf_dir/agents/agy.sh ]] && { printf '%s\n' "$conf_dir/agents/agy.sh"; return 0; }
            ;;
    esac
    return 1
}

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

--record-statusline)
    agent_arg=${2:-}
    tag_arg=${3:-}
    pane_arg=${4:-${TMUX_PANE:-}}
    [[ -n $agent_arg && -n $pane_arg ]] || exit 0
    command -v python3 >/dev/null 2>&1 || exit 0
    python3 - "$state_dir" "$pane_arg" "$agent_arg" "$tag_arg" 3<&0 2>/dev/null <<'EOF' || exit 0
import json, os, re, sys, tempfile

state_dir, pane_id, agent_name, tag_hint = sys.argv[1:5]
with os.fdopen(3, "rb") as stdin_f:
    raw = stdin_f.read()
if not raw:
    sys.exit(0)
try:
    payload = json.loads(raw)
except ValueError:
    sys.exit(0)
if not isinstance(payload, dict):
    sys.exit(0)


def safe_id(val):
    return re.sub(r"[^A-Za-z0-9._-]", "", str(val or ""))


def strip_ctrl(s):
    return "".join(ch for ch in str(s) if ch >= " ").strip()


def extract_model(p):
    m = p.get("model")
    if isinstance(m, dict):
        for k in ("display_name", "name", "id"):
            v = m.get(k)
            if isinstance(v, str) and strip_ctrl(v):
                return strip_ctrl(v)[:64]
    elif isinstance(m, str) and strip_ctrl(m):
        return strip_ctrl(m)[:64]
    for k in ("model_name", "model_id"):
        v = p.get(k)
        if isinstance(v, str) and strip_ctrl(v):
            return strip_ctrl(v)[:64]
    return ""


def extract_ctx_pct(p):
    cw = p.get("context_window")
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
        v = p.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return round(max(0.0, min(100.0, float(v))), 1)
    return None


model = extract_model(payload)
ctx_pct = extract_ctx_pct(payload)
if not model and ctx_pct is None:
    sys.exit(0)

pane_key = safe_id(pane_id.lstrip("%"))
if not pane_key:
    sys.exit(0)
pane_file = os.path.join(state_dir, "panes", f"{pane_key}.json")

prev = None
try:
    with open(pane_file, encoding="utf-8") as f:
        obj = json.load(f)
    if isinstance(obj, dict) and obj.get("agent") == agent_name:
        prev = obj
except (OSError, ValueError):
    prev = None

incoming_sid = safe_id(payload.get("session_id") or payload.get("conversation_id") or "")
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
        cleaned_tag = "".join(ch for ch in tag_hint.strip().upper() if ch.isalnum() or ch in ("-", "_"))[:8]
        if cleaned_tag:
            record["tag"] = cleaned_tag

if model:
    record["model"] = model
if ctx_pct is not None:
    record["ctx_pct"] = ctx_pct

if prev == record:
    sys.exit(0)

os.makedirs(os.path.dirname(pane_file), exist_ok=True)
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(pane_file), prefix=".meta.")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(record, f)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, pane_file)
except BaseException:
    try:
        os.unlink(tmp)
    except OSError:
        pass
EOF
    exit 0
    ;;

--list|--chip|--refresh-chip|--jump-next)
    arg_pane=${2:-}
    arg_client=${3:-}
    _display_msg() {
        local msg=$1 client=$2
        if [[ -n $client ]]; then
            tmux display-message -c "$client" "$msg" 2>/dev/null || true
        else
            tmux display-message "$msg" 2>/dev/null || true
        fi
    }
    command -v python3 >/dev/null 2>&1 || {
        if [[ $mode == --list ]]; then
            printf '{"current_session":"","current_pane":"","current_client":"","multi_session":false,"adapters_configured":false,"agents":[]}\n'
        elif [[ $mode == --jump-next ]]; then
            _display_msg "No urgent agents" "${arg_client:-${SWITCHER_CLIENT:-}}"
        fi
        exit 0
    }
    source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || exit 0

    meta=$(tmux display-message -p $'#{@agent_adapters}\x1f#{@agent_title_max}\x1f#{session_name}\x1f#{pane_id}\x1f#{@agent_status_chip}\x1f#{client_name}' 2>/dev/null)
    IFS=$'\x1f' read -r adapters max cur_session cur_pane cur_chip cur_client <<<"$meta"
    [[ $max =~ ^[0-9]+$ && $max -gt 0 ]] || max=50
    [[ ${SWITCHER_PANE:-} == %* ]] && cur_pane=$SWITCHER_PANE
    [[ -n ${SWITCHER_CLIENT:-} && ${SWITCHER_CLIENT} != *'#{'* ]] && cur_client=$SWITCHER_CLIENT
    [[ -n $arg_pane && $arg_pane != *'#{'* ]] && cur_pane=$arg_pane
    [[ -n $arg_client && $arg_client != *'#{'* ]] && cur_client=$arg_client

    _push_status_if_changed() {
        local new_chip=$1 old_chip=$2 win_diffs=${3:-} clients c wid wst
        local -a tmux_args=()
        if [[ $new_chip != "$old_chip" ]]; then
            if [[ -n $new_chip ]]; then
                tmux_args+=("set-option" "-g" "@agent_status_chip" "$new_chip")
            else
                tmux_args+=("set-option" "-gu" "@agent_status_chip")
            fi
        fi
        if [[ -n $win_diffs ]]; then
            while IFS=$'\x1f' read -r wid wst; do
                [[ -n $wid ]] || continue
                ((${#tmux_args[@]})) && tmux_args+=(";")
                if [[ -n $wst ]]; then
                    tmux_args+=("set-option" "-w" "-t" "$wid" "@window_agent_state" "$wst")
                else
                    tmux_args+=("set-option" "-wu" "-t" "$wid" "@window_agent_state")
                fi
            done <<<"$win_diffs"
        fi
        ((${#tmux_args[@]})) || return 0
        clients=$(tmux list-clients -F '#{client_name}' 2>/dev/null)
        while IFS= read -r c; do
            [[ -n $c ]] || continue
            tmux_args+=(";" "refresh-client" "-S" "-t" "$c")
        done <<<"$clients"
        tmux "${tmux_args[@]}" 2>/dev/null || true
    }

    if [[ -z $adapters ]]; then
        if [[ $mode == --list ]]; then
            python3 - "$cur_session" "$cur_pane" "$cur_client" <<'EOF'
import json, sys
print(json.dumps({
    "current_session": sys.argv[1],
    "current_pane": sys.argv[2],
    "current_client": sys.argv[3],
    "multi_session": False,
    "adapters_configured": False,
    "agents": [],
}))
EOF
        elif [[ $mode == --refresh-chip ]]; then
            win_diffs=
            wins_raw=$(tmux list-windows -a -F $'#{window_id}\x1f#{@window_agent_state}' 2>/dev/null)
            while IFS=$'\x1f' read -r wid wstate; do
                [[ -n $wid && -n $wstate ]] || continue
                win_diffs="${win_diffs}${wid}"$'\x1f'$'\n'
            done <<<"$wins_raw"
            _push_status_if_changed "" "$cur_chip" "$win_diffs"
        elif [[ $mode == --jump-next ]]; then
            _display_msg "No urgent agents" "$cur_client"
        fi
        exit 0
    fi

    panes_raw=$(tmux list-panes -a -F $'#{pane_id}\x1f#{session_name}\x1f#{window_index}\x1f#{pane_index}\x1f#{pane_pid}\x1f#{pane_tty}\x1f#{pane_current_path}\x1f#{pane_title}\x1f#{@agent_label}\x1f#{E:@window_name}\x1f#{window_id}\x1f#{@window_agent_state}' 2>/dev/null)
    if [[ -z $panes_raw ]]; then
        if [[ $mode == --list ]]; then
            python3 - "$cur_session" "$cur_pane" "$cur_client" <<'EOF'
import json, sys
print(json.dumps({
    "current_session": sys.argv[1],
    "current_pane": sys.argv[2],
    "current_client": sys.argv[3],
    "multi_session": False,
    "adapters_configured": True,
    "agents": [],
}))
EOF
        elif [[ $mode == --refresh-chip ]]; then
            _push_status_if_changed "" "$cur_chip" ""
        elif [[ $mode == --jump-next ]]; then
            _display_msg "No urgent agents" "$cur_client"
        fi
        exit 0
    fi

    tty_csv=
    seen_ttys=' '
    win_rows=
    seen_wids=' '
    declare -a p_ids p_sess p_win p_pidx p_pids p_ttys p_paths p_titles p_labels p_wnames p_wids
    declare -a p_agent p_tag p_out_label p_probe_st p_probe_rsn p_probe_model p_probe_ctx
    np=0
    while IFS=$'\x1f' read -r id sess widx pidx ppid ptty ppath ptitle plabel pwname wid wstate; do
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
        p_wnames[np]=$pwname
        p_wids[np]=$wid
        p_agent[np]=
        p_tag[np]=
        p_out_label[np]=
        p_probe_st[np]=
        p_probe_rsn[np]=
        p_probe_model[np]=
        p_probe_ctx[np]=
        if [[ $id == "$cur_pane" ]]; then
            cur_session=$sess
        fi
        np=$((np + 1))
        if [[ -n $ptty && $seen_ttys != *" $ptty "* ]]; then
            seen_ttys="$seen_ttys$ptty "
            tty_csv="${tty_csv:+$tty_csv,}$ptty"
        fi
        if [[ -n $wid && $seen_wids != *" $wid "* ]]; then
            seen_wids="$seen_wids$wid "
            win_rows="${win_rows}${wid}"$'\x1f'"${wstate}"$'\n'
        fi
    done <<<"$panes_raw"

    proc_snapshot_ttys "$tty_csv"
    export TMUX_PROC_SNAPSHOT

    # Outer loop over registered adapters (sourced once per native adapter ->
    # zero forks per pane and zero forks per probe for both built-in and layer
    # adapters); inner loop checks only unclaimed panes so first match wins.
    TMUX_AGENT_FAST_LABEL=1
    seen_adapters=' '
    for adapter in $adapters; do
        [[ $seen_adapters == *" $adapter "* ]] && continue
        seen_adapters="$seen_adapters$adapter "

        src=$(_resolve_adapter_src "$adapter") || continue
        base=${src##*/}
        default_name=${base%.sh}
        status_hook=${src%.sh}_status.sh

        _src_body=$(<"$src") 2>/dev/null || continue
        if [[ $_src_body == *"# tmux-agent-api: 1"* ]]; then
            AGENT_NAME=
            AGENT_TAG=
            AGENT_PROC_RE=
            unset -f agent_match agent_format_label agent_status_probe 2>/dev/null || true
            # shellcheck source=/dev/null
            source "$src" 2>/dev/null || continue
            aname=${AGENT_NAME:-$default_name}

            has_native_probe=
            if [[ -r $status_hook ]]; then
                _st_body=$(<"$status_hook") 2>/dev/null || _st_body=
                if [[ $_st_body == *"# tmux-agent-status-api: 1"* ]]; then
                    # shellcheck source=/dev/null
                    source "$status_hook" 2>/dev/null && has_native_probe=1
                fi
            fi
            atag=${AGENT_TAG:-}

            use_fn_match=
            declare -F agent_match >/dev/null 2>&1 && use_fn_match=1
            use_fn_label=
            declare -F agent_format_label >/dev/null 2>&1 && use_fn_label=1
            use_fn_probe=
            [[ -n $has_native_probe ]] && declare -F agent_status_probe >/dev/null 2>&1 && use_fn_probe=1

            for ((i = 0; i < np; i++)); do
                [[ -z ${p_agent[i]} ]] || continue
                ppid=${p_pids[i]}
                full_tty=${p_ttys[i]}
                if [[ -n $use_fn_match ]]; then
                    agent_match "$ppid" "$full_tty" || continue
                elif [[ -n $AGENT_PROC_RE ]]; then
                    proc_find_with_cmd "$ppid" "$full_tty" "$AGENT_PROC_RE" || continue
                else
                    continue
                fi
                apid=$_PROC_PID
                acmd=$_PROC_CMD
                id=${p_ids[i]}
                ptitle=${p_titles[i]}
                plabel=${p_labels[i]}

                p_agent[i]=$aname
                p_tag[i]=$atag
                if [[ -n $plabel ]]; then
                    p_out_label[i]=$plabel
                elif [[ -n $use_fn_label ]]; then
                    _AGENT_LABEL=
                    agent_format_label "$apid" "$acmd" "$ppid" "$full_tty" "$max" "$ptitle"
                    p_out_label[i]=${_AGENT_LABEL:-[$aname]}
                else
                    p_out_label[i]="[$aname]"
                fi

                # Probe only when no valid push state file exists for this pane+agent.
                # Metadata-only files (state="") written by --record-statusline still probe.
                pane_key=${id#%}
                pane_file=$state_dir/panes/${pane_key}.json
                need_probe=1
                if [[ -r $pane_file ]]; then
                    _pf_content=$(<"$pane_file") 2>/dev/null || _pf_content=
                    if [[ $_pf_content == *"\"agent\": \"$aname\""* || $_pf_content == *"\"agent\":\"$aname\""* ]]; then
                        case $_pf_content in
                            *'"state": "needs_attention"'*|*'"state":"needs_attention"'*|\
                            *'"state": "waiting"'*|*'"state":"waiting"'*|\
                            *'"state": "working"'*|*'"state":"working"'*|\
                            *'"state": "idle"'*|*'"state":"idle"'*)
                                need_probe=
                                ;;
                        esac
                    fi
                fi
                if [[ -n $need_probe ]]; then
                    if [[ -n $has_native_probe ]]; then
                        if [[ -n $use_fn_probe ]]; then
                            _AGENT_STATE=idle
                            _AGENT_REASON=
                            _AGENT_MODEL=
                            _AGENT_CTX_PCT=
                            agent_status_probe "$id" "$ppid" "$full_tty" "$ptitle" "$apid" "$acmd"
                            p_probe_st[i]=$_AGENT_STATE
                            p_probe_rsn[i]=$_AGENT_REASON
                            p_probe_model[i]=$_AGENT_MODEL
                            p_probe_ctx[i]=$_AGENT_CTX_PCT
                        else
                            p_probe_st[i]=idle
                            p_probe_rsn[i]=
                        fi
                    elif [[ -r $status_hook ]]; then
                        probe_out=$(TMUX_CONF_DIR=$conf_dir bash "$status_hook" probe "$id" "$ppid" "$full_tty" "$ptitle" 2>/dev/null)
                        read -r _pst _prsn _ <<<"$probe_out"
                        p_probe_st[i]=$_pst
                        p_probe_rsn[i]=$_prsn
                    fi
                fi
            done
        else
            # Legacy standalone adapter fallback (no `# tmux-agent-api: 1` header).
            has_native_probe=
            use_fn_probe=
            AGENT_TAG=
            unset -f agent_status_probe 2>/dev/null || true
            if [[ -r $status_hook ]]; then
                _st_body=$(<"$status_hook") 2>/dev/null || _st_body=
                if [[ $_st_body == *"# tmux-agent-status-api: 1"* ]]; then
                    # shellcheck source=/dev/null
                    source "$status_hook" 2>/dev/null && has_native_probe=1
                    declare -F agent_status_probe >/dev/null 2>&1 && use_fn_probe=1
                fi
            fi

            for ((i = 0; i < np; i++)); do
                [[ -z ${p_agent[i]} ]] || continue
                ppid=${p_pids[i]}
                full_tty=${p_ttys[i]}
                out=$(TMUX_CONF_DIR=$conf_dir bash "$src" "$ppid" "$full_tty" "$max" 2>/dev/null)
                [[ -n $out ]] || continue

                id=${p_ids[i]}
                ptitle=${p_titles[i]}
                plabel=${p_labels[i]}
                p_agent[i]=$default_name
                p_tag[i]=${AGENT_TAG:-}
                p_out_label[i]=${plabel:-$out}

                pane_key=${id#%}
                pane_file=$state_dir/panes/${pane_key}.json
                need_probe=1
                if [[ -r $pane_file ]]; then
                    _pf_content=$(<"$pane_file") 2>/dev/null || _pf_content=
                    if [[ $_pf_content == *"\"agent\": \"$default_name\""* || $_pf_content == *"\"agent\":\"$default_name\""* ]]; then
                        case $_pf_content in
                            *'"state": "needs_attention"'*|*'"state":"needs_attention"'*|\
                            *'"state": "waiting"'*|*'"state":"waiting"'*|\
                            *'"state": "working"'*|*'"state":"working"'*|\
                            *'"state": "idle"'*|*'"state":"idle"'*)
                                need_probe=
                                ;;
                        esac
                    fi
                fi
                if [[ -n $need_probe ]]; then
                    if [[ -n $has_native_probe ]]; then
                        if [[ -n $use_fn_probe ]]; then
                            _AGENT_STATE=idle
                            _AGENT_REASON=
                            _AGENT_MODEL=
                            _AGENT_CTX_PCT=
                            agent_status_probe "$id" "$ppid" "$full_tty" "$ptitle" "" ""
                            p_probe_st[i]=$_AGENT_STATE
                            p_probe_rsn[i]=$_AGENT_REASON
                            p_probe_model[i]=$_AGENT_MODEL
                            p_probe_ctx[i]=$_AGENT_CTX_PCT
                        else
                            p_probe_st[i]=idle
                            p_probe_rsn[i]=
                        fi
                    elif [[ -r $status_hook ]]; then
                        probe_out=$(TMUX_CONF_DIR=$conf_dir bash "$status_hook" probe "$id" "$ppid" "$full_tty" "$ptitle" 2>/dev/null)
                        read -r _pst _prsn _ <<<"$probe_out"
                        p_probe_st[i]=$_pst
                        p_probe_rsn[i]=$_prsn
                    fi
                fi
            done
        fi
    done

    rows=
    for ((i = 0; i < np; i++)); do
        [[ -n ${p_agent[i]} ]] || continue
        label=$(proc_strip_ctrl "${p_out_label[i]}")
        ppath=$(proc_strip_ctrl "${p_paths[i]}")
        sess=$(proc_strip_ctrl "${p_sess[i]}")
        wname=$(proc_strip_ctrl "${p_wnames[i]}")
        pmodel=$(proc_strip_ctrl "${p_probe_model[i]}")
        pctx=$(proc_strip_ctrl "${p_probe_ctx[i]}")
        rows="${rows}${p_ids[i]}"$'\x1f'"${sess}"$'\x1f'"${p_win[i]}"$'\x1f'"${p_pidx[i]}"$'\x1f'"${p_agent[i]}"$'\x1f'"${label}"$'\x1f'"${ppath}"$'\x1f'"${p_probe_st[i]}"$'\x1f'"${p_probe_rsn[i]}"$'\x1f'"${p_tag[i]}"$'\x1f'"${wname}"$'\x1f'"${pmodel}"$'\x1f'"${pctx}"$'\x1f'"${p_wids[i]}"$'\n'
    done

    py_out=$(python3 - "$state_dir" "$cur_session" "$cur_pane" "$max" "$mode" "$cur_client" 3<<<"$rows" 4<<<"$win_rows" <<'EOF'
import glob, json, os, re, sys, tempfile, time

state_dir, cur_session, cur_pane, max_len_raw, out_mode, cur_client = sys.argv[1:7]
with os.fdopen(3, "r", encoding="utf-8", errors="replace") as rows_f:
    rows_raw = rows_f.read()
with os.fdopen(4, "r", encoding="utf-8", errors="replace") as wins_f:
    win_rows_raw = wins_f.read()
try:
    max_len = max(4, int(max_len_raw))
except ValueError:
    max_len = 50

VALID_STATES = {"needs_attention", "waiting", "working", "idle"}
STATUS_RANK = {"needs_attention": 0, "waiting": 1, "working": 2, "idle": 3}
WINDOW_STATE_RANK = {"needs_attention": 0, "waiting": 1, "working": 2, "idle": 3}
DEFAULT_TAGS = {"claude": "CC", "agy": "AGY"}


def default_tag(agent, hint=""):
    cleaned_hint = "".join(ch for ch in str(hint).strip().upper() if ch.isalnum() or ch in ("-", "_"))
    if cleaned_hint:
        return cleaned_hint[:8]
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
agent_win_id = {}
live_pane_keys = set()

win_old = []
seen_win_ids = set()
for raw_w in win_rows_raw.splitlines():
    if not raw_w:
        continue
    wparts = raw_w.split("\x1f", 1)
    wid_tok = strip_ctrl(wparts[0]).strip()
    if not wid_tok or wid_tok in seen_win_ids:
        continue
    seen_win_ids.add(wid_tok)
    old_st = strip_ctrl(wparts[1]).strip() if len(wparts) > 1 else ""
    win_old.append((wid_tok, old_st))

for raw_line in rows_raw.splitlines():
    if not raw_line:
        continue
    parts = raw_line.split("\x1f")
    if len(parts) < 9:
        continue
    pane_id, sess, widx_s, pidx_s, agent, label, ppath, probe_state, probe_reason = parts[:9]
    tag_hint = parts[9] if len(parts) >= 10 else ""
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
    st_match = st_obj if (st_obj and st_obj.get("agent") == agent) else None
    if st_match and st_match.get("state") in VALID_STATES:
        state = st_match["state"]
        reason = strip_ctrl(st_match.get("reason") or "")
        raw_ts = st_match.get("updated_at")
        updated_at = float(raw_ts) if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) else 0.0
        tag = strip_ctrl(st_match.get("tag") or "").strip().upper()[:8] or default_tag(agent, tag_hint)
        # If @agent_label hasn't caught up yet for agy (still "[Antigravity]"), prefer statusLine title.
        st_title = strip_ctrl(st_match.get("title") or "").strip()
        if st_title and title in ("[Antigravity]", "(YOLO) [Antigravity]"):
            prefix = "(YOLO) " if title.startswith("(YOLO) ") else ""
            title = f"{prefix}[{truncate(st_title, max_len)}]"
    else:
        state = probe_state if probe_state in VALID_STATES else "idle"
        reason = strip_ctrl(probe_reason)
        updated_at = 0.0
        st_tag = strip_ctrl(st_match.get("tag") or "").strip().upper()[:8] if st_match else ""
        tag = st_tag or default_tag(agent, tag_hint)

    probe_model = strip_ctrl(parts[11]).strip() if len(parts) >= 12 else ""
    probe_ctx_raw = strip_ctrl(parts[12]).strip() if len(parts) >= 13 else ""

    raw_model = st_match.get("model") if st_match else None
    if isinstance(raw_model, dict):
        raw_model = raw_model.get("display_name") or raw_model.get("name") or raw_model.get("id") or ""
    model = strip_ctrl(raw_model).strip()[:64] if isinstance(raw_model, str) and raw_model.strip() else probe_model[:64]

    ctx_pct = None
    raw_ctx = st_match.get("ctx_pct") if st_match else None
    if isinstance(raw_ctx, (int, float)) and not isinstance(raw_ctx, bool):
        ctx_pct = round(max(0.0, min(100.0, float(raw_ctx))), 1)
    elif probe_ctx_raw:
        try:
            ctx_pct = round(max(0.0, min(100.0, float(probe_ctx_raw))), 1)
        except ValueError:
            ctx_pct = None

    wname = strip_ctrl(parts[10]).strip() if len(parts) >= 11 else ""
    if wname:
        dir_name = wname
    elif ppath == "/":
        dir_name = "/"
    else:
        dir_name = os.path.basename(ppath.rstrip("/")) if ppath else ""

    wid = strip_ctrl(parts[13]).strip() if len(parts) >= 14 else ""
    if wid:
        agent_win_id[pane_id] = wid

    agents.append({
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

def render_chip(agent_list):
    if not agent_list:
        return ""
    counts = {"needs_attention": 0, "waiting": 0, "working": 0, "idle": 0}
    for a in agent_list:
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
    return "".join(parts)


def mark_pane_seen_file(pane_id):
    pkey = re.sub(r"[^A-Za-z0-9._-]", "", pane_id.lstrip("%"))
    if not pkey:
        return
    pane_file = os.path.join(state_dir, "panes", f"{pkey}.json")
    try:
        with open(pane_file, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return
    if not isinstance(data, dict) or data.get("state") != "waiting":
        return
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


def compute_window_diffs(agent_list, win_old_list):
    best = {}
    for a in agent_list:
        wid = agent_win_id.get(a["pane_id"], "")
        st = a.get("state") or ""
        if not wid or st not in WINDOW_STATE_RANK:
            continue
        prev_st = best.get(wid)
        if prev_st is None or WINDOW_STATE_RANK[st] < WINDOW_STATE_RANK[prev_st]:
            best[wid] = st
    diffs = []
    for wid, old_st in win_old_list:
        new_st = best.get(wid, "")
        if new_st != old_st:
            diffs.append((wid, new_st))
    return diffs


if out_mode == "--chip":
    chip = render_chip(agents)
    if chip:
        print(chip)
    sys.exit(0)

if out_mode == "--refresh-chip":
    chip = render_chip(agents)
    win_diffs = compute_window_diffs(agents, win_old)
    print(chip)
    for wid, wst in win_diffs:
        print(f"{wid}\x1f{wst}")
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

if out_mode == "--jump-next":
    urgent = [a for a in agents if a["state"] in ("needs_attention", "waiting")]
    if not urgent:
        print("msg\x1fNo urgent agents\x1f0\x1f")
        sys.exit(0)
    cur_idx = next((idx for idx, a in enumerate(urgent) if a["pane_id"] == cur_pane), -1)
    if len(urgent) == 1 and cur_idx == 0:
        only = urgent[0]
        if only["state"] == "waiting":
            mark_pane_seen_file(only["pane_id"])
            only["state"] = "idle"
            only["reason"] = ""
            print(f"msg\x1fNo urgent agents\x1f1\x1f{render_chip(agents)}")
            for wid, wst in compute_window_diffs(agents, win_old):
                print(f"{wid}\x1f{wst}")
        else:
            print("msg\x1fAlready on only urgent agent\x1f0\x1f")
        sys.exit(0)
    target = urgent[(cur_idx + 1) % len(urgent)] if cur_idx >= 0 else urgent[0]
    was_waiting = 0
    new_chip = ""
    if target["state"] == "waiting":
        mark_pane_seen_file(target["pane_id"])
        target["state"] = "idle"
        target["reason"] = ""
        was_waiting = 1
        new_chip = render_chip(agents)
    print(f"jump\x1f{target['pane_id']}\x1f{target['session_name']}\x1f{was_waiting}\x1f{new_chip}")
    if was_waiting:
        for wid, wst in compute_window_diffs(agents, win_old):
            print(f"{wid}\x1f{wst}")
    sys.exit(0)

print(json.dumps({
    "current_session": cur_session,
    "current_pane": cur_pane,
    "current_client": cur_client,
    "multi_session": multi_session,
    "adapters_configured": True,
    "agents": agents,
}))
EOF
)
    if [[ $mode == --refresh-chip ]]; then
        if [[ $py_out == *$'\n'* ]]; then
            new_chip=${py_out%%$'\n'*}
            win_diffs=${py_out#*$'\n'}
        else
            new_chip=$py_out
            win_diffs=
        fi
        _push_status_if_changed "$new_chip" "$cur_chip" "$win_diffs"
    elif [[ $mode == --jump-next ]]; then
        if [[ $py_out == *$'\n'* ]]; then
            j_head=${py_out%%$'\n'*}
            j_win_diffs=${py_out#*$'\n'}
        else
            j_head=$py_out
            j_win_diffs=
        fi
        IFS=$'\x1f' read -r j_act j_f1 j_f2 j_f3 j_f4 <<<"$j_head"
        if [[ $j_act == jump && -n $j_f1 ]]; then
            declare -a jcmd=()
            if [[ $j_f3 == 1 ]]; then
                jcmd+=("set-option" "-puq" "-t" "$j_f1" "@agent_unread" ";")
            fi
            if [[ -n $j_f2 && -n $cur_session && $j_f2 != "$cur_session" ]]; then
                jcmd+=("switch-client")
                [[ -n $cur_client ]] && jcmd+=("-c" "$cur_client")
                jcmd+=("-t" "$j_f1" ";")
            fi
            jcmd+=("select-window" "-t" "$j_f1" ";" "select-pane" "-t" "$j_f1")
            tmux "${jcmd[@]}" 2>/dev/null || true
            if [[ $j_f3 == 1 ]]; then
                _push_status_if_changed "$j_f4" "$cur_chip" "$j_win_diffs"
            fi
        elif [[ $j_act == msg ]]; then
            if [[ $j_f2 == 1 && -n $cur_pane ]]; then
                tmux set-option -puq -t "$cur_pane" @agent_unread 2>/dev/null || true
                _push_status_if_changed "$j_f3" "$cur_chip" "$j_win_diffs"
            fi
            _display_msg "${j_f1:-No urgent agents}" "$cur_client"
        fi
    elif [[ -n $py_out ]]; then
        printf '%s\n' "$py_out"
    fi
    exit 0
    ;;
esac
exit 1
