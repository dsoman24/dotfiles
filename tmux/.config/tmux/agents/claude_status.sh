#!/usr/bin/env bash
# tmux-agent-status-api: 1
# Status hook for Claude Code (adapter agents/claude.sh).
# Path: agents/claude_status.sh
#
# Subcommands:
#   setup              Idempotently merge Claude Code lifecycle hooks into
#                      ~/.claude/settings.json["hooks"] and ensure statusLine
#                      feeds model/context metadata (cooperating with
#                      agents/claude_quota.sh without clobbering foreign
#                      statusLine configs or user-defined hooks).
#   record <event>     Read Claude Code hook JSON from stdin and atomically
#                      update ~/.local/state/tmux-agent-status/panes/<n>.json.
#                      Prints nothing; always exits 0.
#   record-statusline  Read Claude Code statusLine JSON from stdin and merge
#                      model + context % into panes/<n>.json without changing
#                      hook-driven state. Prints nothing; always exits 0.
#   probe <pane_id> <pane_pid> <pane_tty> <pane_title>
#                      Fallback check for sessions started before setup: detects
#                      Claude's leading Braille spinner glyph in pane_title ->
#                      "working", else "idle".

# In-process probe (tmux-agent-status-api: 1, zero forks).
# Args: $1=pane_id $2=pane_pid $3=pane_tty $4=pane_title [$5=agent_pid $6=agent_cmd]
agent_status_probe() {
    local title=${4:-}
    while [[ $title == ' '* || $title == $'\t'* ]]; do
        title=${title#?}
    done
    case $title in
        ⠐*|⠂*|⠄*|⠁*|⠈*|⠠*|⡀*|⢀*|⠋*|⠙*|⠹*|⠸*|⠼*|⠴*|⠦*|⠧*|⠇*|⠏*|⣾*|⣽*|⣻*|⢿*|⡿*|⣟*|⣯*|⣷*|⠉*|⠒*|⠤*)
            _AGENT_STATE=working
            _AGENT_REASON=
            ;;
        *)
            _AGENT_STATE=idle
            _AGENT_REASON=
            ;;
    esac
}

[[ ${BASH_SOURCE[0]} == "$0" ]] || return 0

cmd=$1
shift 2>/dev/null || true
self=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")
state_dir=${XDG_STATE_HOME:-$HOME/.local/state}/tmux-agent-status

case $cmd in
setup)
    claude_dir=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
    [[ -d $claude_dir ]] || exit 0
    settings=$claude_dir/settings.json
    command -v python3 >/dev/null 2>&1 || exit 0

    python3 - "$settings" "$self" <<'EOF'
import copy, json, os, shlex, sys, tempfile

path, script = sys.argv[1], sys.argv[2]
try:
    with open(path, encoding="utf-8") as f:
        settings = json.load(f)
except FileNotFoundError:
    settings = {}
except (OSError, ValueError):
    sys.exit(0)
if not isinstance(settings, dict):
    sys.exit(0)

quoted = shlex.quote(script)
EVENTS = [
    ("SessionStart", None),
    ("UserPromptSubmit", None),
    ("PreToolUse", "AskUserQuestion"),
    ("PermissionRequest", None),
    ("Notification", "permission_prompt|elicitation_dialog|idle_prompt"),
    ("Elicitation", None),
    ("PostToolUse", None),
    ("PostToolUseFailure", None),
    ("ElicitationResult", None),
    ("SubagentStart", None),
    ("SubagentStop", None),
    ("Stop", None),
    ("StopFailure", None),
    ("SessionEnd", None),
]


def is_managed_group(entry):
    if not isinstance(entry, dict):
        return False
    hl = entry.get("hooks")
    if not isinstance(hl, list) or len(hl) != 1:
        return False
    h = hl[0]
    return isinstance(h, dict) and "claude_status.sh" in str(h.get("command", ""))


updated = copy.deepcopy(settings)
hooks = updated.get("hooks")
if hooks is None:
    hooks = {}
    updated["hooks"] = hooks
elif not isinstance(hooks, dict):
    sys.exit(0)

for event, matcher in EVENTS:
    existing_list = hooks.get(event)
    if existing_list is None:
        kept = []
    elif isinstance(existing_list, list):
        kept = [g for g in existing_list if not is_managed_group(g)]
    else:
        continue
    group = {
        "hooks": [
            {
                "type": "command",
                "command": f"bash {quoted} record {event}",
            }
        ]
    }
    if matcher is not None:
        group["matcher"] = matcher
    kept.append(group)
    hooks[event] = kept

# Configure statusLine if unset or already owned by claude_status.sh.
# If claude_quota.sh owns statusLine, leave it in place (it forwards to us).
# Never clobber a foreign user statusLine.
existing_sl = updated.get("statusLine")
ecmd = str(existing_sl.get("command", "")) if isinstance(existing_sl, dict) else ""
if existing_sl is None or (isinstance(existing_sl, dict) and "claude_status.sh" in ecmd and "claude_quota.sh" not in ecmd):
    updated["statusLine"] = {"type": "command", "command": f"bash {quoted} record-statusline", "padding": 0}

if updated == settings:
    sys.exit(0)

parent = os.path.dirname(path)
os.makedirs(parent, exist_ok=True)
fd, tmp = tempfile.mkstemp(dir=parent, prefix=".settings.")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(updated, f, indent=2)
        f.write("\n")
    mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644
    os.chmod(tmp, mode)
    os.replace(tmp, path)
except BaseException:
    try:
        os.unlink(tmp)
    except OSError:
        pass
EOF
    exit 0
    ;;

record)
    event=${1:-}
    [[ -n ${TMUX_PANE:-} ]] || exit 0
    command -v python3 >/dev/null 2>&1 || exit 0
    conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
    python3 - "$conf_dir" "$state_dir" "$TMUX_PANE" "$event" "$conf_dir/scripts/agent_status.sh" 3<&0 2>/dev/null <<'EOF' || exit 0
import os, sys, time

conf_dir, state_dir, pane_id, event_arg, status_script = sys.argv[1:6]
sys.path.insert(0, os.path.join(conf_dir, "scripts"))
from lib import agent_hook

payload, _ = agent_hook.read_stdin_json(3, allow_empty=True)
if payload is None:
    sys.exit(0)

pane_file = agent_hook.pane_file_path(state_dir, pane_id)
if not pane_file:
    sys.exit(0)

ev = event_arg or str(payload.get("hook_event_name") or "")
if not ev:
    sys.exit(0)

if ev == "SessionEnd":
    try:
        os.unlink(pane_file)
    except OSError:
        pass
    agent_hook.set_unread(pane_id, False)
    agent_hook.trigger_refresh_chip(status_script)
    sys.exit(0)

prev = agent_hook.read_json(pane_file)
if prev and prev.get("agent") != "claude":
    prev = None
prev_state = prev.get("state") if prev else None
prev_reason = prev.get("reason", "") if prev else ""
prev_ts = prev.get("updated_at") if prev else None
bg_subagents = list(prev.get("bg_subagents") or []) if prev and isinstance(prev.get("bg_subagents"), list) else []

session_id = agent_hook.safe_id(payload.get("session_id") or (prev.get("session_id") if prev else ""))
session_switched = bool(prev and session_id and prev.get("session_id") and prev.get("session_id") != session_id)
if session_switched:
    bg_subagents = []

new_state = prev_state or "idle"
new_reason = prev_reason

if ev == "SessionStart":
    bg_subagents = []
    new_state, new_reason = "idle", ""
elif ev == "UserPromptSubmit":
    new_state, new_reason = "working", "prompt"
elif ev == "PreToolUse":
    tool_name = str(payload.get("tool_name") or "")
    if tool_name == "AskUserQuestion":
        new_state, new_reason = "needs_attention", "question"
    else:
        new_state, new_reason = "working", "tool"
elif ev == "PermissionRequest":
    new_state, new_reason = "needs_attention", "permission"
elif ev == "Elicitation":
    new_state, new_reason = "needs_attention", "question"
elif ev == "Notification":
    ntype = str(payload.get("notification_type") or payload.get("type") or "").strip().lower()
    if ntype == "permission_prompt":
        new_state, new_reason = "needs_attention", "permission"
    elif ntype == "elicitation_dialog":
        new_state, new_reason = "needs_attention", "question"
    elif ntype == "idle_prompt":
        if prev_state == "waiting":
            new_state, new_reason = "idle", ""
        else:
            sys.exit(0)
    else:
        sys.exit(0)
elif ev in ("PostToolUse", "PostToolUseFailure", "ElicitationResult"):
    new_state, new_reason = "working", "tool"
elif ev == "SubagentStart":
    aid = agent_hook.safe_id(payload.get("agent_id") or "")
    if aid and aid not in bg_subagents:
        bg_subagents.append(aid)
    new_state, new_reason = "working", "subagent"
elif ev == "SubagentStop":
    aid = agent_hook.safe_id(payload.get("agent_id") or "")
    if aid and aid in bg_subagents:
        bg_subagents.remove(aid)
    if prev_state == "working" and prev_reason == "background" and not bg_subagents:
        if agent_hook.pane_is_focused(pane_id):
            new_state, new_reason = "idle", ""
        else:
            new_state, new_reason = "waiting", "done"
    else:
        # Preserve current state (update bg_subagents only).
        new_state, new_reason = prev_state or "working", prev_reason
elif ev == "Stop":
    bg_tasks = payload.get("background_tasks")
    has_bg = (isinstance(bg_tasks, list) and len(bg_tasks) > 0) or len(bg_subagents) > 0
    if has_bg:
        new_state, new_reason = "working", "background"
    elif agent_hook.pane_is_focused(pane_id):
        new_state, new_reason = "idle", ""
    else:
        new_state, new_reason = "waiting", "done"
elif ev == "StopFailure":
    new_state, new_reason = "needs_attention", "error"
else:
    sys.exit(0)

now = round(time.time(), 3)
state_changed = (new_state != prev_state) or (
    new_state == "needs_attention" and new_reason != prev_reason
)
updated_at = now if (state_changed or prev_ts is None) else prev_ts

model = agent_hook.extract_model(payload)
if not model and prev and not session_switched and ev != "SessionStart" and isinstance(prev.get("model"), str):
    model = prev["model"]

ctx_pct = None
if prev and not session_switched and ev != "SessionStart":
    pc = prev.get("ctx_pct")
    if isinstance(pc, (int, float)) and not isinstance(pc, bool):
        ctx_pct = pc

record = {
    "agent": "claude",
    "tag": "CC",
    "pane_id": pane_id,
    "session_id": session_id,
    "state": new_state,
    "reason": new_reason,
    "updated_at": updated_at,
    "bg_subagents": bg_subagents,
}
if model:
    record["model"] = model
if ctx_pct is not None:
    record["ctx_pct"] = ctx_pct
if prev and not session_switched and "seen_at" in prev:
    record["seen_at"] = prev["seen_at"]

agent_hook.commit_pane_state(pane_file, pane_id, prev, record, state_changed, status_script, prefix=".claude.")
EOF
    exit 0
    ;;

record-statusline)
    [[ -n ${TMUX_PANE:-} ]] || exit 0
    conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
    [[ -r $conf_dir/scripts/agent_status.sh ]] || exit 0
    exec bash "$conf_dir/scripts/agent_status.sh" --record-statusline claude CC "$TMUX_PANE"
    ;;

probe)
    agent_status_probe "$@"
    printf '%s\n' "$_AGENT_STATE"
    exit 0
    ;;
esac
exit 1
