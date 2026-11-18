#!/usr/bin/env bash
# Per-model-bucket quota chips for the status bar, for every active agent in
# @agent_adapters that has an agents/<name>_quota.sh companion.
# Path: scripts/status_quota.sh
#
# Each active agent renders as its own side-by-side chip on the right of the
# bar: ` AGY: 3P 42%  GEM 84% `. Buckets within a chip take the effective min
# across windows in the same model group and show up to the 3 lowest categories,
# sorted left-to-right in increasing % remaining. Each agent's whole chip
# background reflects its worst bucket (emerald #1f7455 >=50%, amber #805314
# <50%, ruby #751f2b <25%), while individual bucket text colors reflect each
# bucket's own state (warm ivory #f5f2eb >=50%, honey-gold #ffd66b <50%,
# coral-rose #ffa39e <25%). Runs every status-interval.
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
    source "$conf_dir/scripts/lib/lock.sh" 2>/dev/null || true
    for hook in "${hooks[@]}"; do
        if declare -F tmux_with_lock >/dev/null 2>&1; then
            tmux_with_lock "$hook" bash "$hook" setup >/dev/null 2>&1
        else
            bash "$hook" setup >/dev/null 2>&1
        fi
    done
    exit 0
fi

panes=$(tmux list-panes -a -F '#{pane_pid} #{pane_tty}' 2>/dev/null)
[[ -n $panes ]] || exit 0

active_files=()
for hook in "${hooks[@]}"; do
    bash "$hook" active <<<"$panes" 2>/dev/null || continue
    sf=$(bash "$hook" state 2>/dev/null)
    [[ -n $sf && -r $sf ]] && active_files+=("$sf")
done
((${#active_files[@]})) || exit 0

command -v python3 >/dev/null 2>&1 || exit 0

python3 - "${active_files[@]}" 2>/dev/null <<'EOF'
import json, sys, time


BASE_FG = "#f5f2eb"


def bg_for(pct):
    if pct < 25:
        return "#751f2b"
    if pct < 50:
        return "#805314"
    return "#1f7455"


def fg_for(pct):
    if pct < 25:
        return "#ffa39e"
    if pct < 50:
        return "#ffd66b"
    return BASE_FG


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
        (max(0, min(100, int(round(val)))), val, grp)
        for grp, val in groups.items()
    ]
    # Up to the 3 lowest categories, left-to-right in increasing % remaining.
    items.sort(key=lambda t: (t[0], t[1], t[2]))
    items = items[:3]

    chip_bg = bg_for(items[0][0])
    parts = ["#[default]#[bg=%s,fg=%s] %s:" % (chip_bg, BASE_FG, label)]
    for pct, _, grp in items:
        parts.append("#[fg=%s] %s %d%% " % (fg_for(pct), grp, pct))
    chips.append("".join(parts))

if chips:
    print("".join(chips) + "#[default]")
EOF
exit 0
