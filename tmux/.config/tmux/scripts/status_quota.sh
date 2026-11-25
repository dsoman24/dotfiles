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

adapters=$(tmux show -gv @agent_adapters 2>/dev/null)
[[ -n $adapters ]] || exit 0

hooks=()
hook_adapters=()
seen=' '
for adapter in $adapters; do
    hook=${adapter%.sh}_quota.sh
    [[ -r $hook && $seen != *" $hook "* ]] || continue
    seen="$seen$hook "
    hooks+=("$hook")
    hook_adapters+=("$adapter")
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

source "$conf_dir/scripts/lib/proc.sh" 2>/dev/null || exit 0
source "$conf_dir/scripts/lib/lock.sh" 2>/dev/null || true

tty_csv=
seen_ttys=' '
declare -a pane_pids pane_ttys
np=0
while read -r pane_pid tty; do
    [[ -n $pane_pid && -n $tty ]] || continue
    pane_pids[np]=$pane_pid
    pane_ttys[np]=$tty
    np=$((np + 1))
    if [[ $seen_ttys != *" $tty "* ]]; then
        seen_ttys="$seen_ttys$tty "
        tty_csv="${tty_csv:+$tty_csv,}$tty"
    fi
done <<<"$panes"
((np)) || exit 0

proc_snapshot_ttys "$tty_csv"
export TMUX_PROC_SNAPSHOT

state_dir=${XDG_STATE_HOME:-$HOME/.local/state}/tmux-quota
cache_dir=${XDG_CACHE_HOME:-$HOME/.cache}/tmux-quota
cache_file=$cache_dir/chip.cache

claude_re='^([^ ]*/)?(node )?([^ ]*/)?claude( |$)|^[^ ]*/claude/versions/[^/ ]+( |$)|@anthropic-ai/claude-code/'
agy_re='^([^ ]*/)?agy( |$)'

_file_sig() {
    if [[ -n $_proc_linux ]]; then
        stat -c '%Y:%s' "$1" 2>/dev/null || echo 0
    else
        stat -f '%m:%z' "$1" 2>/dev/null || echo 0
    fi
}

_any_pane_matches() {
    local re=$1 i
    for ((i = 0; i < np; i++)); do
        if proc_find_with_cmd "${pane_pids[i]}" "${pane_ttys[i]}" "$re"; then
            return 0
        fi
    done
    return 1
}

_any_pane_matches_fn() {
    local i
    for ((i = 0; i < np; i++)); do
        if agent_match "${pane_pids[i]}" "${pane_ttys[i]}"; then
            return 0
        fi
    done
    return 1
}

active_files=()
key_parts=()
for ((idx = 0; idx < ${#hooks[@]}; idx++)); do
    hook=${hooks[idx]}
    adapter=${hook_adapters[idx]}
    base=${hook##*/}
    sf=
    case $base in
        claude_quota.sh)
            _any_pane_matches "$claude_re" || continue
            sf=$state_dir/claude.json
            ;;
        agy_quota.sh)
            _any_pane_matches "$agy_re" || continue
            sf=$state_dir/agy.json
            ;;
        *)
            matched_fast=
            if [[ -r $adapter ]]; then
                _ab=$(<"$adapter") 2>/dev/null || _ab=
                if [[ $_ab == *"# tmux-agent-api: 1"* ]]; then
                    AGENT_PROC_RE=
                    unset -f agent_match 2>/dev/null || true
                    # shellcheck source=/dev/null
                    if source "$adapter" 2>/dev/null; then
                        if declare -F agent_match >/dev/null 2>&1; then
                            matched_fast=1
                            _any_pane_matches_fn || continue
                        elif [[ -n $AGENT_PROC_RE ]]; then
                            matched_fast=1
                            _any_pane_matches "$AGENT_PROC_RE" || continue
                        fi
                    fi
                fi
            fi
            if [[ -z $matched_fast ]]; then
                bash "$hook" active <<<"$panes" 2>/dev/null || continue
            fi
            sf=$(bash "$hook" state 2>/dev/null)
            ;;
    esac
    [[ -n $sf && -r $sf ]] || continue
    active_files+=("$sf")
    sig=$(_file_sig "$sf")
    key_parts+=("${sf}=${sig}")
done
((${#active_files[@]})) || exit 0

cache_key=$(printf '%s|' "${key_parts[@]}")
now=$(date +%s)
if [[ -r $cache_file ]]; then
    {
        IFS= read -r cached_key
        IFS= read -r next_reset
        IFS= read -r cached_chip
    } <"$cache_file"
    if [[ $cached_key == "$cache_key" && $next_reset =~ ^[0-9]+$ ]] && ((next_reset == 0 || now < next_reset)); then
        [[ -n $cached_chip ]] && printf '%s\n' "$cached_chip"
        exit 0
    fi
fi

command -v python3 >/dev/null 2>&1 || exit 0

out=$(python3 - "${active_files[@]}" 2>/dev/null <<'EOF'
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
next_reset = 0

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
            rt = float(resets_at)
            if now >= rt:
                rem = 100.0
            elif next_reset == 0 or int(rt) < next_reset:
                next_reset = int(rt)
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

chip_str = "".join(chips) + "#[default]" if chips else ""
print(next_reset)
print(chip_str)
EOF
)
[[ -n $out ]] || exit 0
if [[ $out == *$'\n'* ]]; then
    next_reset=${out%%$'\n'*}
    chip_str=${out#*$'\n'}
else
    next_reset=$out
    chip_str=
fi
[[ $next_reset =~ ^[0-9]+$ ]] || next_reset=0

cache_payload=$(printf '%s\n%s\n%s' "$cache_key" "$next_reset" "$chip_str")
if declare -F tmux_atomic_write >/dev/null 2>&1; then
    tmux_atomic_write "$cache_file" "$cache_payload" 2>/dev/null || true
else
    mkdir -p "$cache_dir" 2>/dev/null
    tmp=$(mktemp "$cache_dir/.chip.cache.XXXXXX" 2>/dev/null) &&
        printf '%s\n' "$cache_payload" >"$tmp" &&
        mv -f "$tmp" "$cache_file" || rm -f "$tmp" 2>/dev/null
fi

[[ -n $chip_str ]] && printf '%s\n' "$chip_str"
exit 0
