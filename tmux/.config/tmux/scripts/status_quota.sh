#!/usr/bin/env bash
# Per-model-bucket quota chips for the status bar, for every active agent in
# @agent_adapters that has an agents/<name>_quota.sh companion.
# Path: scripts/status_quota.sh
#
# Each active agent renders as its own side-by-side chip on the right of the
# bar: ` AGY: 3P 42%  GEM 84% `. Buckets within a chip take the effective min
# across windows in the same model group and sort left-to-right in increasing
# % remaining. Colors (with white text): green >=50%, yellow <50%, red <25%;
# the agent prefix takes its worst bucket's color and each bucket takes its
# own. Runs every status-interval: exits fast when no agent is active.
#
# Usage:
#   bash status_quota.sh           # print styled tmux status segment
#   bash status_quota.sh --setup   # idempotently configure agent statusLine hooks

conf_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
export TMUX_CONF_DIR=${TMUX_CONF_DIR:-$conf_dir}

hooks=()
seen=' '
for adapter in $(tmux show -gv @agent_adapters 2>/dev/null); do
    hook=${adapter%.sh}_quota.sh
    [[ -r $hook && $seen != *" $hook "* ]] || continue
    seen="$seen$hook "
    hooks+=("$hook")
done
((${#hooks[@]})) || exit 0

if [[ $1 == --setup ]]; then
    for hook in "${hooks[@]}"; do
        bash "$hook" setup >/dev/null 2>&1
    done
    exit 0
fi

# Keep only hooks that already have a state file on disk before listing panes.
candidates=()
state_files=()
for hook in "${hooks[@]}"; do
    sf=$(bash "$hook" state 2>/dev/null)
    if [[ -n $sf && -r $sf ]]; then
        candidates+=("$hook")
        state_files+=("$sf")
    fi
done
((${#candidates[@]})) || exit 0

panes=$(tmux list-panes -a -F '#{pane_pid} #{pane_tty}' 2>/dev/null)
[[ -n $panes ]] || exit 0

active_files=()
for ((i = 0; i < ${#candidates[@]}; i++)); do
    if bash "${candidates[i]}" active <<<"$panes" 2>/dev/null; then
        active_files+=("${state_files[i]}")
    fi
done
((${#active_files[@]})) || exit 0

command -v python3 >/dev/null 2>&1 || exit 0

python3 - "${active_files[@]}" 2>/dev/null <<'EOF'
import json, sys, time


def color_for(pct):
    if pct < 25:
        return "red"
    if pct < 50:
        return "yellow"
    return "green"


def safe_tmux(s):
    return "".join(ch for ch in str(s) if ch >= " ").replace("#", "##")


now = time.time()
chips = []

for path in sys.argv[1:]:
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        continue
    if not isinstance(data, dict):
        continue
    label = safe_tmux(data.get("label") or "").strip()
    buckets = data.get("buckets")
    if not label or not isinstance(buckets, dict) or not buckets:
        continue

    groups = {}
    for info in buckets.values():
        if not isinstance(info, dict):
            continue
        grp = safe_tmux(info.get("group") or "").strip()
        rem = info.get("remaining")
        if not grp or not isinstance(rem, (int, float)) or isinstance(rem, bool):
            continue
        resets_at = info.get("resets_at")
        if isinstance(resets_at, (int, float)) and not isinstance(resets_at, bool):
            if now >= float(resets_at):
                rem = 100.0
        rem = max(0.0, min(100.0, float(rem)))
        if grp not in groups or rem < groups[grp]:
            groups[grp] = rem

    if not groups:
        continue

    items = [
        (grp, max(0, min(100, int(round(val)))))
        for grp, val in groups.items()
    ]
    # Increasing % quota remaining left-to-right (tie-break by category name).
    items.sort(key=lambda kv: (kv[1], kv[0]))

    worst = color_for(items[0][1])
    parts = ["#[default] #[bg=%s,fg=white] %s:" % (worst, label)]
    for grp, pct in items:
        c = color_for(pct)
        parts.append("#[bg=%s,fg=white] %s %d%% " % (c, grp, pct))
    chips.append("".join(parts))

if chips:
    print("".join(chips) + "#[default]")
EOF
exit 0
