#!/usr/bin/env bash
# Quota hook for Claude Code (adapter agents/claude.sh).
# Path: agents/claude_quota.sh
#
# Subcommands:
#   setup   Configure Claude Code's statusLine in ~/.claude/settings.json
#           (when ~/.claude exists and no other statusLine is configured) to
#           pipe session state into `record` with empty stdout so Claude Code
#           renders no extra status line.
#   record  Read Claude Code's statusLine JSON from stdin and atomically write
#           normalized quota buckets to ~/.local/state/tmux-quota/claude.json.
#           Prints nothing; always exits 0.
#   active  Read "pane_pid pane_tty" lines from stdin; exit 0 if any pane runs claude.
#   state   Print the path to Claude Code's normalized quota state file.

cmd=$1
self=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")
state_dir=${XDG_STATE_HOME:-$HOME/.local/state}/tmux-quota
state_file=$state_dir/claude.json

case $cmd in
state)
    printf '%s\n' "$state_file"
    exit 0
    ;;

active)
    conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
    source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || exit 1
    re='^([^ ]*/)?(node )?([^ ]*/)?claude( |$)|^[^ ]*/claude/versions/[^/ ]+( |$)|@anthropic-ai/claude-code/'
    while read -r pane_pid tty; do
        [[ -n $pane_pid && -n $tty ]] || continue
        if proc_find "$pane_pid" "$tty" "$re" >/dev/null; then
            exit 0
        fi
    done
    exit 1
    ;;

setup)
    claude_dir=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
    [[ -d $claude_dir ]] || exit 0
    settings=$claude_dir/settings.json
    command -v python3 >/dev/null 2>&1 || exit 0

    python3 - "$settings" "$self" <<'EOF'
import json, os, shlex, sys, tempfile

path, script = sys.argv[1], sys.argv[2]
try:
    with open(path) as f:
        settings = json.load(f)
except FileNotFoundError:
    settings = {}
except (OSError, ValueError):
    sys.exit(0)
if not isinstance(settings, dict):
    sys.exit(0)

hook_cmd = "bash %s record" % shlex.quote(script)
existing = settings.get("statusLine")
if existing is not None:
    ecmd = str(existing.get("command", "")) if isinstance(existing, dict) else ""
    if not isinstance(existing, dict) or ("claude_quota.sh" not in ecmd and "claude_status.sh" not in ecmd):
        sys.exit(0)

desired = {
    "type": "command",
    "command": hook_cmd,
    "padding": 0,
}
if existing == desired:
    sys.exit(0)

settings["statusLine"] = desired
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".settings.")
try:
    with os.fdopen(fd, "w") as f:
        json.dump(settings, f, indent=2)
        f.write("\n")
    os.chmod(tmp, os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644)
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
    command -v python3 >/dev/null 2>&1 || exit 0
    conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
    status_hook=${self%_quota.sh}_status.sh
    python3 - "$conf_dir" "$state_file" "$status_hook" 3<&0 2>/dev/null <<'EOF' || exit 0
import os, sys, time

conf_dir, state_file, status_hook = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, os.path.join(conf_dir, "scripts"))
from lib import agent_hook

payload, raw = agent_hook.read_stdin_json(3)
if payload is None:
    sys.exit(0)

# Forward statusLine payload to sibling claude_status.sh when running in tmux
# so quota and agent-status hooks share Claude's single statusLine slot cleanly.
agent_hook.forward_statusline(status_hook, raw)

rl = payload.get("rate_limits")
if not isinstance(rl, dict) or not rl:
    sys.exit(0)

ALIASES = {
    "five_hour": "5H",
    "seven_day": "7D",
    "seven_day_sonnet": "SON",
    "seven_day_opus": "OPUS",
    "seven_day_haiku": "HAIKU",
}
SKIP = {"extra_usage", "seven_day_oauth_apps"}


def group_name(key):
    s = str(key).strip().lower()
    if s in ALIASES:
        return ALIASES[s]
    for pref in ("seven_day_", "five_hour_"):
        if s.startswith(pref) and len(s) > len(pref):
            s = s[len(pref) :]
            break
    return agent_hook.clean_quota_group(s)


buckets = {}
prev = agent_hook.read_json(state_file)
if prev and isinstance(prev.get("buckets"), dict):
    buckets.update(prev["buckets"])

updated = False
for key, info in rl.items():
    if key in SKIP or not isinstance(info, dict):
        continue
    rem_pct = info.get("remaining_percentage")
    used_pct = info.get("used_percentage")
    util_pct = info.get("utilization")
    if isinstance(rem_pct, (int, float)) and not isinstance(rem_pct, bool):
        rem = float(rem_pct)
    elif isinstance(used_pct, (int, float)) and not isinstance(used_pct, bool):
        rem = 100.0 - float(used_pct)
    elif isinstance(util_pct, (int, float)) and not isinstance(util_pct, bool):
        rem = 100.0 - float(util_pct)
    else:
        continue
    rem = max(0.0, min(100.0, rem))
    buckets[str(key)] = {
        "group": group_name(key),
        "remaining": round(rem, 2),
        "resets_at": agent_hook.parse_iso_ts(info.get("resets_at")),
    }
    updated = True

if not updated or not buckets:
    sys.exit(0)

agent_hook.write_quota_state(state_file, "CC", buckets, int(time.time()), prefix=".claude.")
EOF
    exit 0
    ;;
esac
exit 1
