#!/usr/bin/env bash
# Quota hook for the Antigravity CLI (adapter agents/agy.sh).
# Path: agents/agy_quota.sh
#
# Subcommands:
#   setup   Configure agy's statusLine in ~/.gemini/antigravity-cli/settings.json
#           (when agy is set up and no other statusLine is configured) to pipe
#           session state into `record`, stacked below agy's default status line
#           with empty stdout so agy's own UI is unchanged.
#   record  Read agy's statusLine JSON from stdin and atomically write normalized
#           quota buckets to ~/.local/state/tmux-quota/agy.json. Prints nothing;
#           always exits 0 so agy never disables the statusLine on errors.
#   active  Read "pane_pid pane_tty" lines from stdin; exit 0 if any pane runs agy.
#   state   Print the path to agy's normalized quota state file.

cmd=$1
self=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")
state_dir=${XDG_STATE_HOME:-$HOME/.local/state}/tmux-quota
state_file=$state_dir/agy.json

case $cmd in
state)
    printf '%s\n' "$state_file"
    exit 0
    ;;

active)
    conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
    source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || exit 1
    re='^([^ ]*/)?agy( |$)'
    while read -r pane_pid tty; do
        [[ -n $pane_pid && -n $tty ]] || continue
        if proc_find "$pane_pid" "$tty" "$re" >/dev/null; then
            exit 0
        fi
    done
    exit 1
    ;;

setup)
    dir=${AGY_CONFIG_DIR:-$HOME/.gemini/antigravity-cli}
    [[ -d $dir ]] || exit 0
    settings=$dir/settings.json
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
    if not isinstance(existing, dict) or ("agy_quota.sh" not in ecmd and "agy_status.sh" not in ecmd):
        sys.exit(0)

desired = {
    "type": "command",
    "command": hook_cmd,
    "enabled": True,
    "stack_with_default": True,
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

# Forward statusLine payload to sibling agy_status.sh when running in tmux so
# quota and agent-status hooks share agy's single statusLine slot cleanly.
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

quota = payload.get("quota")
if not isinstance(quota, dict) or not quota:
    sys.exit(0)

SUFFIXES = (
    "-wtu-weekly",
    "-wtu-7d",
    "-wtu-5h",
    "-weekly",
    "-7d",
    "-5h",
    "-daily",
    "-24h",
    "-1h",
    "-session",
)
ALIASES = {
    "gemini": "GEM",
    "argon": "ARG",
    "3p": "3P",
    "third-party": "3P",
    "third_party": "3P",
    "claude": "CLAUDE",
    "flash": "FLASH",
    "pro": "PRO",
}


def group_name(bucket_id):
    s = str(bucket_id).strip().lower()
    for suf in SUFFIXES:
        if s.endswith(suf) and len(s) > len(suf):
            s = s[: -len(suf)]
            break
    if s.startswith("gemini-") and len(s) > len("gemini-"):
        s = s[len("gemini-") :]
    if s in ALIASES:
        return ALIASES[s]
    cleaned = "".join(ch for ch in s.upper() if ch.isalnum())
    return cleaned[:6] or "QUOTA"


def parse_reset(info, now):
    ris = info.get("reset_in_seconds")
    if isinstance(ris, (int, float)) and not isinstance(ris, bool) and ris >= 0:
        return int(now + float(ris))
    rt = info.get("reset_time")
    if isinstance(rt, str) and rt:
        try:
            s = rt[:-1] + "+00:00" if rt.endswith("Z") else rt
            return int(datetime.datetime.fromisoformat(s).timestamp())
        except ValueError:
            pass
    return None


now = time.time()
buckets = {}
for bid, info in quota.items():
    if not isinstance(info, dict):
        continue
    resets_at = parse_reset(info, now)
    frac = info.get("remaining_fraction")
    has_frac = isinstance(frac, (int, float)) and not isinstance(frac, bool)
    if info.get("disabled") is True:
        if not has_frac and resets_at is None:
            continue
        rem = 0.0
    elif has_frac:
        rem = max(0.0, min(100.0, float(frac) * 100.0))
    elif "remaining_amount" in info:
        continue
    elif resets_at is not None:
        # Proto3 JSON omits remaining_fraction when it hits 0.0.
        rem = 0.0
    else:
        continue
    buckets[str(bid)] = {
        "group": group_name(bid),
        "remaining": round(rem, 2),
        "resets_at": resets_at,
    }

if not buckets:
    sys.exit(0)

state_dir = os.path.dirname(state_file)
os.makedirs(state_dir, exist_ok=True)
data = {"label": "AGY", "updated_at": int(now), "buckets": buckets}
fd, tmp = tempfile.mkstemp(dir=state_dir, prefix=".agy.")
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
