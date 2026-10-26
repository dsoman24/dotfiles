#!/usr/bin/env bash
# Process helpers shared by agent adapters. Uses ps/pgrep (macOS, BSD, most
# Linux); falls back to reading /proc when those are missing. Bash 3.2 safe.
# Usage: source "$TMUX_CONF_DIR/scripts/lib/proc.sh"

_proc_has_ps() { command -v ps >/dev/null 2>&1; }

# Full command line of a pid, arguments separated by spaces.
proc_cmdline() {
    local pid=$1
    if _proc_has_ps; then
        ps -o command= -p "$pid" 2>/dev/null
    elif [[ -r /proc/$pid/cmdline ]]; then
        tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null | sed 's/ $//'
        echo
    fi
}

# Direct children of a pid, one per line.
proc_children() {
    local pid=$1 p stat
    if command -v pgrep >/dev/null 2>&1; then
        pgrep -P "$pid" 2>/dev/null
    elif [[ -d /proc ]]; then
        for p in /proc/[0-9]*; do
            stat=$(cat "$p/stat" 2>/dev/null) || continue
            # Field 4 is the ppid; the comm field may hold spaces, so cut
            # after its closing paren.
            stat=${stat##*) }
            set -- $stat
            [[ $2 == "$pid" ]] && echo "${p#/proc/}"
        done
    fi
}

# Pids of every process attached to a tty (e.g. /dev/ttys003, /dev/pts/3).
proc_tty_pids() {
    local tty=$1 p
    if _proc_has_ps; then
        ps -o pid= -t "$tty" 2>/dev/null | tr -d ' '
    elif [[ -d /proc ]]; then
        for p in /proc/[0-9]*; do
            [[ $(readlink "$p/fd/0" 2>/dev/null) == "$tty" ]] && echo "${p#/proc/}"
        done
    fi
}

# True when a command line matches an extended regex.
proc_match() {
    [[ $1 =~ $2 ]]
}

# Find the agent's process in a pane: the pane process, then its children,
# then every process on the pane's tty. Prints the first matching pid.
# Usage: proc_find <pane_pid> <pane_tty> <regex>
proc_find() {
    local pane_pid=$1 tty=$2 re=$3 pid
    for pid in "$pane_pid" $(proc_children "$pane_pid") $(proc_tty_pids "$tty"); do
        if proc_match "$(proc_cmdline "$pid")" "$re"; then
            echo "$pid"
            return 0
        fi
    done
    return 1
}

# Cut text to at most <max> characters, ending in "..." when cut.
proc_truncate() {
    local s=$1 max=$2
    if ((max > 3 && ${#s} > max)); then s="${s:0:max-3}..."; fi
    printf '%s' "$s"
}
