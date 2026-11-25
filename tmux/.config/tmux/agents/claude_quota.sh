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
    status_hook=${self%_quota.sh}_status.sh
    python3 - "$state_file" "$status_hook" 3<&0 2>/dev/null <<'EOF' || exit 0
import datetime, json, os, subprocess, sys, tempfile, time

state_file, status_hook = sys.argv[1], sys.argv[2]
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

# Forward statusLine payload to sibling claude_status.sh when running in tmux
# so quota and agent-status hooks share Claude's single statusLine slot cleanly.
if os.environ.get("TMUX_PANE") and os.access(status_hook, os.R_OK):
    try:
        subprocess.run(
            ["bash", status_hook, "record-statusline"],
            input=raw,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        pass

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
    cleaned = "".join(ch for ch in s.upper() if ch.isalnum())
    return cleaned[:6] or "QUOTA"


def parse_reset(val):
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


buckets = {}
try:
    with open(state_file) as f:
        prev = json.load(f)
    if isinstance(prev, dict) and isinstance(prev.get("buckets"), dict):
        buckets.update(prev["buckets"])
except (OSError, ValueError):
    pass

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
        "resets_at": parse_reset(info.get("resets_at")),
    }
    updated = True

if not updated or not buckets:
    sys.exit(0)

now = int(time.time())
state_dir = os.path.dirname(state_file)
os.makedirs(state_dir, exist_ok=True)
data = {"label": "CC", "updated_at": now, "buckets": buckets}
fd, tmp = tempfile.mkstemp(dir=state_dir, prefix=".claude.")
try:
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, state_file)
except BaseException:
    try:
        os.unlink(tmp)
    except OSError:
        pass
EOF
    exit 0
    ;;
esac
exit 1
