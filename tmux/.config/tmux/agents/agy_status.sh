#!/usr/bin/env bash
# tmux-agent-status-api: 1
# Status hook for the Antigravity CLI (adapter agents/agy.sh).
# Path: agents/agy_status.sh
#
# Subcommands:
#   setup              Idempotently configure agy's lifecycle hooks in
#                      ~/.gemini/config/hooks.json (SessionStart, PreInvocation,
#                      PreToolUse/PostToolUse for ask_question, Stop) and ensure
#                      settings.json's statusLine feeds status updates
#                      (cooperating with agents/agy_quota.sh without clobbering
#                      foreign statusLine configs).
#   record-statusline  Read agy's statusLine JSON from stdin and atomically
#                      update ~/.local/state/tmux-agent-status/panes/<n>.json.
#                      Prints nothing; always exits 0.
#   record-hook <ev>   Read agy's lifecycle hook JSON from stdin, update
#                      agy-conv/<conversation_id>.json (and mapped pane state),
#                      print "{}" (required by agy hooks), and always exit 0.
#   probe <pane_id> <pane_pid> <pane_tty> <pane_title>
#                      Fallback status check when no pane state file exists yet;
#                      prints "<state> [reason]".

# In-process probe (tmux-agent-status-api: 1, zero forks on fast path).
# Args: $1=pane_id $2=pane_pid $3=pane_tty $4=pane_title [$5=agent_pid $6=agent_cmd]
agent_status_probe() {
    local pane_pid=$2 tty=$3 apid=${5:-}
    local st_dir=${XDG_STATE_HOME:-$HOME/.local/state}/tmux-agent-status
    _AGENT_STATE=idle
    _AGENT_REASON=

    [[ -d $st_dir/agy-conv ]] || return 0
    if [[ -z $apid ]]; then
        proc_find_with_cmd "$pane_pid" "$tty" '^([^ ]*/)?agy( |$)' || return 0
        apid=$_PROC_PID
    fi

    local conv_id= fd
    if [[ -d ${_proc_root:-/proc}/$apid/fd ]]; then
        for fd in "${_proc_root:-/proc}/$apid"/fd/*; do
            local target
            target=$(readlink "$fd" 2>/dev/null) || continue
            if [[ $target == */presence/*.lock ]]; then
                target=${target##*/presence/}
                target=${target%.lock}
                if [[ $target =~ ^[0-9a-f-]+$ ]]; then
                    conv_id=$target
                    break
                fi
            fi
        done
    elif command -v lsof >/dev/null 2>&1; then
        conv_id=$(lsof -a -p "$apid" -d ^txt -Fn 2>/dev/null |
            sed -n 's|^n.*/presence/\([0-9a-f-]*\)\.lock$|\1|p' | head -n 1)
    fi

    local conv_file=$st_dir/agy-conv/${conv_id}.json
    [[ -n $conv_id && -r $conv_file ]] || return 0
    local raw
    raw=$(<"$conv_file") 2>/dev/null || return 0
    if [[ $raw == *'"event": "PreToolUse"'* || $raw == *'"event":"PreToolUse"'* ]]; then
        if [[ $raw == *'"tool_name": "ask_question"'* || $raw == *'"tool_name":"ask_question"'* ]]; then
            _AGENT_STATE=needs_attention
            _AGENT_REASON=question
        else
            _AGENT_STATE=working
            _AGENT_REASON=tool
        fi
    elif [[ $raw == *'"event": "PostToolUse"'* || $raw == *'"event":"PostToolUse"'* ]]; then
        _AGENT_STATE=working
        _AGENT_REASON=tool
    elif [[ $raw == *'"event": "PreInvocation"'* || $raw == *'"event":"PreInvocation"'* ]]; then
        _AGENT_STATE=working
        _AGENT_REASON=invocation
    elif [[ $raw == *'"event": "Stop"'* || $raw == *'"event":"Stop"'* ]]; then
        case $raw in
            *'"ERROR"'*|*'"MAX_INVOCATIONS"'*|*'"MAX_FORCED_INVOCATIONS"'*|*'"MAX_TOKEN_BUDGET_EXCEEDED"'*)
                _AGENT_STATE=needs_attention
                _AGENT_REASON=error
                ;;
            *'"fully_idle": false'*|*'"fully_idle":false'*)
                _AGENT_STATE=working
                _AGENT_REASON=background
                ;;
        esac
    fi
}

[[ ${BASH_SOURCE[0]} == "$0" ]] || return 0

cmd=$1
shift 2>/dev/null || true
self=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")
state_dir=${XDG_STATE_HOME:-$HOME/.local/state}/tmux-agent-status

case $cmd in
setup)
    agy_dir=${AGY_CONFIG_DIR:-$HOME/.gemini/antigravity-cli}
    [[ -d $agy_dir ]] || exit 0
    hooks_dir=${AGY_HOOKS_DIR:-$HOME/.gemini/config}
    settings=$agy_dir/settings.json
    hooks_file=$hooks_dir/hooks.json
    command -v python3 >/dev/null 2>&1 || exit 0

    python3 - "$settings" "$hooks_file" "$self" <<'EOF'
import json, os, shlex, sys, tempfile

settings_path, hooks_path, script = sys.argv[1], sys.argv[2], sys.argv[3]


def atomic_write_json(path, data):
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=parent, prefix="." + os.path.basename(path) + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass


# 1. Merge named hook "tmux-agent-status" into ~/.gemini/config/hooks.json.
try:
    with open(hooks_path, encoding="utf-8") as f:
        hooks_cfg = json.load(f)
except FileNotFoundError:
    hooks_cfg = {}
except (OSError, ValueError):
    hooks_cfg = None

if isinstance(hooks_cfg, dict):
    quoted = shlex.quote(script)
    desired_hook = {
        "SessionStart": [
            {"type": "command", "command": f"bash {quoted} record-hook SessionStart", "timeout": 5},
        ],
        "PreInvocation": [
            {"type": "command", "command": f"bash {quoted} record-hook PreInvocation", "timeout": 5},
        ],
        "PreToolUse": [
            {
                "matcher": "ask_question",
                "hooks": [
                    {"type": "command", "command": f"bash {quoted} record-hook PreToolUse", "timeout": 5},
                ],
            },
        ],
        "PostToolUse": [
            {
                "matcher": "ask_question",
                "hooks": [
                    {"type": "command", "command": f"bash {quoted} record-hook PostToolUse", "timeout": 5},
                ],
            },
        ],
        "Stop": [
            {"type": "command", "command": f"bash {quoted} record-hook Stop", "timeout": 5},
        ],
    }
    if hooks_cfg.get("tmux-agent-status") != desired_hook:
        hooks_cfg["tmux-agent-status"] = desired_hook
        atomic_write_json(hooks_path, hooks_cfg)

# 2. Configure settings.json statusLine if unset or already owned by agy_status.sh.
#    If agy_quota.sh owns statusLine, leave it in place (it forwards to us).
#    Never clobber a foreign user statusLine.
try:
    with open(settings_path, encoding="utf-8") as f:
        settings = json.load(f)
except FileNotFoundError:
    settings = {}
except (OSError, ValueError):
    sys.exit(0)

if not isinstance(settings, dict):
    sys.exit(0)

existing = settings.get("statusLine")
if existing is not None:
    if not isinstance(existing, dict):
        sys.exit(0)
    ecmd = str(existing.get("command", ""))
    if "agy_quota.sh" in ecmd:
        sys.exit(0)
    if "agy_status.sh" not in ecmd:
        sys.exit(0)

desired_sl = {
    "type": "command",
    "command": f"bash {shlex.quote(script)} record-statusline",
    "enabled": True,
    "stack_with_default": True,
    "padding": 0,
}
if existing != desired_sl:
    settings["statusLine"] = desired_sl
    atomic_write_json(settings_path, settings)
EOF
    exit 0
    ;;

record-statusline)
    [[ -n ${TMUX_PANE:-} ]] || exit 0
    command -v python3 >/dev/null 2>&1 || exit 0
    conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
    python3 - "$state_dir" "$TMUX_PANE" "$conf_dir/scripts/agent_status.sh" 3<&0 2>/dev/null <<'EOF' || exit 0
import json, os, re, subprocess, sys, tempfile, time

state_dir, pane_id, status_script = sys.argv[1], sys.argv[2], sys.argv[3]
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


def atomic_write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".agy.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def pane_is_focused(pid):
    try:
        res = subprocess.run(
            ["tmux", "display-message", "-p", "-t", pid, "#{pane_active}:#{window_active}:#{session_attached}"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        parts = res.stdout.strip().split(":")
        if len(parts) == 3 and parts[0] == "1" and parts[1] == "1":
            return int(parts[2]) > 0
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return False


def set_unread(pid, flag):
    try:
        if flag:
            cmd = ["tmux", "set-option", "-p", "-t", pid, "@agent_unread", "1"]
        else:
            cmd = ["tmux", "set-option", "-pu", "-t", pid, "@agent_unread"]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
    except (OSError, subprocess.SubprocessError):
        pass


pane_key = safe_id(pane_id.lstrip("%"))
if not pane_key:
    sys.exit(0)

pane_file = os.path.join(state_dir, "panes", f"{pane_key}.json")
prev = read_json(pane_file)
if prev and prev.get("agent") != "agy":
    prev = None
prev_state = prev.get("state") if prev else None
prev_reason = prev.get("reason", "") if prev else ""
prev_ts = prev.get("updated_at") if prev else None

conv_id = safe_id(payload.get("conversation_id") or payload.get("session_id") or (prev.get("session_id") if prev else ""))
conv = read_json(os.path.join(state_dir, "agy-conv", f"{conv_id}.json")) if conv_id else None

raw_state = str(payload.get("agent_state") or "").strip().lower()
if not raw_state:
    sys.exit(0)

bg_active = False
tc = payload.get("task_count")
if isinstance(tc, int) and not isinstance(tc, bool) and tc > 0:
    bg_active = True
bt = payload.get("background_tasks")
if isinstance(bt, list) and len(bt) > 0:
    bg_active = True
if isinstance(bt, int) and not isinstance(bt, bool) and bt > 0:
    bg_active = True

ATTN_STATES = {"reviewing", "authenticating", "error", "waiting_for_input", "waiting_for_user", "asking"}
WORK_STATES = {"working", "tool_use", "initializing", "thinking", "running"}
ERR_REASONS = {"ERROR", "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED"}

if raw_state in ATTN_STATES:
    new_state, new_reason = "needs_attention", raw_state
elif raw_state in WORK_STATES:
    # Preserve needs_attention while an ask_question tool prompt is open;
    # agy's statusLine keeps emitting "working" until the user answers.
    if conv and conv.get("event") == "PreToolUse" and conv.get("tool_name") == "ask_question":
        new_state, new_reason = "needs_attention", "question"
    else:
        new_state, new_reason = "working", raw_state
elif raw_state == "idle":
    conv_event = conv.get("event") if conv else None
    conv_term = str(conv.get("termination_reason") or "") if conv else ""
    conv_fully_idle = conv.get("fully_idle") if conv else True
    conv_ts = conv.get("updated_at") if conv else 0
    seen_at = prev.get("seen_at", 0) if prev else 0

    if conv_event == "Stop" and conv_term in ERR_REASONS and conv_ts > seen_at:
        new_state, new_reason = "needs_attention", "error"
    elif bg_active or (conv_event == "Stop" and conv_fully_idle is False):
        new_state, new_reason = "working", "background"
    elif prev_state in ("working", "needs_attention"):
        if pane_is_focused(pane_id):
            new_state, new_reason = "idle", ""
        else:
            new_state, new_reason = "waiting", "done"
    elif prev_state == "waiting":
        new_state, new_reason = "waiting", prev_reason or "done"
    else:
        new_state, new_reason = "idle", ""
else:
    sys.exit(0)

now = round(time.time(), 3)
state_changed = (new_state != prev_state) or (
    new_state == "needs_attention" and new_reason != prev_reason
)
updated_at = now if (state_changed or prev_ts is None) else prev_ts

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
    return None


conv_switched = bool(prev and conv_id and prev.get("session_id") and prev.get("session_id") != conv_id)
model = extract_model(payload)
if not model and prev and not conv_switched and isinstance(prev.get("model"), str):
    model = prev["model"]

ctx_pct = extract_ctx_pct(payload)
if ctx_pct is None and prev and not conv_switched:
    pc = prev.get("ctx_pct")
    if isinstance(pc, (int, float)) and not isinstance(pc, bool):
        ctx_pct = pc

title = payload.get("conversation_title")
if not isinstance(title, str) or not title.strip():
    title = prev.get("title", "") if (prev and not conv_switched) else ""

record = {
    "agent": "agy",
    "tag": "AGY",
    "pane_id": pane_id,
    "session_id": conv_id,
    "state": new_state,
    "reason": new_reason,
    "updated_at": updated_at,
    "title": title,
}
if model:
    record["model"] = model
if ctx_pct is not None:
    record["ctx_pct"] = ctx_pct
if prev and "seen_at" in prev:
    record["seen_at"] = prev["seen_at"]

if prev != record:
    atomic_write(pane_file, record)

if new_state == "waiting" and prev_state != "waiting":
    set_unread(pane_id, True)
elif new_state != "waiting" and prev_state == "waiting":
    set_unread(pane_id, False)

if state_changed and os.access(status_script, os.R_OK):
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

record-hook)
    event=${1:-}
    conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
    if command -v python3 >/dev/null 2>&1; then
        python3 - "$state_dir" "$event" "${TMUX_PANE:-}" "$conf_dir/scripts/agent_status.sh" 3<&0 2>/dev/null <<'EOF' || true
import glob, json, os, re, subprocess, sys, tempfile, time

state_dir, event, env_pane, status_script = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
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


def atomic_write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".agy.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def pane_is_focused(pid):
    try:
        res = subprocess.run(
            ["tmux", "display-message", "-p", "-t", pid, "#{pane_active}:#{window_active}:#{session_attached}"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        parts = res.stdout.strip().split(":")
        if len(parts) == 3 and parts[0] == "1" and parts[1] == "1":
            return int(parts[2]) > 0
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return False


def set_unread(pid, flag):
    try:
        if flag:
            cmd = ["tmux", "set-option", "-p", "-t", pid, "@agent_unread", "1"]
        else:
            cmd = ["tmux", "set-option", "-pu", "-t", pid, "@agent_unread"]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
    except (OSError, subprocess.SubprocessError):
        pass


ev = event or str(payload.get("hookEventName") or "")
conv_id = safe_id(payload.get("conversationId") or payload.get("conversation_id") or "")
if not conv_id or not ev:
    sys.exit(0)

now = round(time.time(), 3)
fully_idle = payload.get("fullyIdle")
if not isinstance(fully_idle, bool):
    fully_idle = True
term_reason = str(payload.get("terminationReason") or "")
tool_call = payload.get("toolCall")
tool_name = ""
if isinstance(tool_call, dict):
    tool_name = str(tool_call.get("name") or "").strip()
if not tool_name:
    tool_name = str(payload.get("tool_name") or "").strip()

conv_file = os.path.join(state_dir, "agy-conv", f"{conv_id}.json")
conv_data = {
    "conversation_id": conv_id,
    "event": ev,
    "fully_idle": fully_idle,
    "termination_reason": term_reason,
    "updated_at": now,
}
if ev in ("PreToolUse", "PostToolUse"):
    conv_data["tool_name"] = tool_name or "ask_question"
atomic_write(conv_file, conv_data)

# Find matching pane state file by conversation_id, else fall back to TMUX_PANE.
panes_dir = os.path.join(state_dir, "panes")
target_path = None
prev = None
if os.path.isdir(panes_dir):
    for cand in sorted(glob.glob(os.path.join(panes_dir, "*.json"))):
        obj = read_json(cand)
        if obj and obj.get("agent") == "agy" and obj.get("session_id") == conv_id:
            target_path = cand
            prev = obj
            break

if target_path is None and env_pane:
    pkey = safe_id(env_pane.lstrip("%"))
    if pkey:
        cand = os.path.join(panes_dir, f"{pkey}.json")
        obj = read_json(cand)
        if obj is None or obj.get("agent") == "agy":
            target_path = cand
            prev = obj

if target_path is None:
    sys.exit(0)

pane_id = (prev.get("pane_id") if prev else None) or env_pane
if not pane_id:
    sys.exit(0)

prev_state = prev.get("state") if prev else None
prev_reason = prev.get("reason", "") if prev else ""
prev_ts = prev.get("updated_at") if prev else None

ERR_REASONS = {"ERROR", "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED"}

if ev == "SessionStart":
    new_state, new_reason = "idle", ""
elif ev == "PreInvocation":
    new_state, new_reason = "working", "invocation"
elif ev == "PreToolUse":
    if tool_name in ("ask_question", ""):
        new_state, new_reason = "needs_attention", "question"
    else:
        new_state, new_reason = "working", "tool"
elif ev == "PostToolUse":
    new_state, new_reason = "working", "tool"
elif ev == "Stop":
    if term_reason in ERR_REASONS:
        new_state, new_reason = "needs_attention", "error"
    elif not fully_idle:
        new_state, new_reason = "working", "background"
    elif term_reason == "USER_CANCELED":
        new_state, new_reason = "idle", ""
    else:
        if pane_is_focused(pane_id):
            new_state, new_reason = "idle", ""
        else:
            new_state, new_reason = "waiting", "done"
else:
    sys.exit(0)

state_changed = (new_state != prev_state) or (
    new_state == "needs_attention" and new_reason != prev_reason
)
updated_at = now if (state_changed or prev_ts is None) else prev_ts

conv_switched = bool(prev and conv_id and prev.get("session_id") and prev.get("session_id") != conv_id)
record = {
    "agent": "agy",
    "tag": "AGY",
    "pane_id": pane_id,
    "session_id": conv_id,
    "state": new_state,
    "reason": new_reason,
    "updated_at": updated_at,
    "title": (prev.get("title", "") if (prev and not conv_switched) else ""),
}
if prev and not conv_switched:
    if isinstance(prev.get("model"), str) and prev["model"]:
        record["model"] = prev["model"]
    pc = prev.get("ctx_pct")
    if ev != "SessionStart" and isinstance(pc, (int, float)) and not isinstance(pc, bool):
        record["ctx_pct"] = pc
if prev and "seen_at" in prev:
    record["seen_at"] = prev["seen_at"]

if prev != record:
    atomic_write(target_path, record)

if new_state == "waiting" and prev_state != "waiting":
    set_unread(pane_id, True)
elif new_state != "waiting" and prev_state == "waiting":
    set_unread(pane_id, False)

if state_changed and os.access(status_script, os.R_OK):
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
    fi
    printf '{}\n'
    exit 0
    ;;

probe)
    conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
    source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || { printf 'idle\n'; exit 0; }
    _AGENT_STATE=idle _AGENT_REASON=
    agent_status_probe "$@"
    if [[ -n $_AGENT_REASON ]]; then
        printf '%s %s\n' "$_AGENT_STATE" "$_AGENT_REASON"
    else
        printf '%s\n' "$_AGENT_STATE"
    fi
    exit 0
    ;;
esac
exit 1
