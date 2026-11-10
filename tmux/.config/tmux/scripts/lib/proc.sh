#!/usr/bin/env bash
# Process helpers shared by agent adapters. Where /proc exists (Linux) they
# read it with shell builtins: no process is spawned per lookup, which
# matters on busy machines, where every ps walks the whole process table.
# Elsewhere (macOS, BSD) they use ps/pgrep. Bash 3.2 safe.
# Usage: source "$TMUX_CONF_DIR/scripts/lib/proc.sh"

_proc_has_ps() { command -v ps >/dev/null 2>&1; }

# Linux-style /proc (per-pid stat and cmdline files)?
if [[ -r /proc/self/stat && -r /proc/self/cmdline ]]; then
    _proc_linux=1
else
    _proc_linux=
fi

# The fields of /proc/<pid>/stat after the command name, into _proc_fields:
# state ppid pgrp session tty_nr tpgid ... The name may hold spaces and
# parens, so cut after its last ") ".
_proc_stat() {
    local line
    { IFS= read -r line <"/proc/$1/stat"; } 2>/dev/null || return 1
    _proc_fields=${line##*) }
}

# Full command line of a pid, arguments separated by spaces.
proc_cmdline() {
    local pid=$1 arg out=
    if [[ -n $_proc_linux ]]; then
        # NUL-separated arguments; the last may lack its NUL.
        while IFS= read -r -d '' arg || [[ -n $arg ]]; do
            out="$out$arg "
        done 2>/dev/null <"/proc/$pid/cmdline"
        [[ -n $out ]] && printf '%s\n' "${out% }"
    elif _proc_has_ps; then
        ps -o command= -p "$pid" 2>/dev/null
    fi
}

# Direct children of a pid, one per line.
proc_children() {
    local pid=$1 kids= found= t p fields
    if [[ -n $_proc_linux ]]; then
        # Linux 3.5+: each thread lists the children it started.
        for t in /proc/"$pid"/task/*/children; do
            [[ -r $t ]] || continue
            found=1
            p=
            { IFS= read -r p <"$t"; } 2>/dev/null
            kids="$kids $p"
        done
        if [[ -n $found ]]; then
            for p in $kids; do echo "$p"; done
            return 0
        fi
    fi
    if command -v pgrep >/dev/null 2>&1; then
        pgrep -P "$pid" 2>/dev/null
    elif [[ -n $_proc_linux ]]; then
        for p in /proc/[0-9]*; do
            _proc_stat "${p#/proc/}" || continue
            set -- $_proc_fields
            [[ $2 == "$pid" ]] && echo "${p#/proc/}"
        done
    fi
}

# Linux tty_nr (as in /proc/<pid>/stat) of a tty device path.
_proc_tty_nr() {
    local mm maj min
    mm=$(stat -L -c '%t %T' "$1" 2>/dev/null) || return 1
    set -- $mm
    maj=$((16#$1)) min=$((16#$2))
    echo $(((min & 0xff) | (maj << 8) | ((min & ~0xff) << 12)))
}

# Pids of every process attached to a tty (e.g. /dev/ttys003, /dev/pts/3).
proc_tty_pids() {
    local tty=$1 nr p
    if [[ -n $_proc_linux ]] && nr=$(_proc_tty_nr "$tty"); then
        for p in /proc/[0-9]*; do
            _proc_stat "${p#/proc/}" || continue
            set -- $_proc_fields
            [[ $5 == "$nr" ]] && echo "${p#/proc/}"
        done
    elif _proc_has_ps; then
        ps -o pid= -t "$tty" 2>/dev/null | tr -d ' '
    fi
}

# Leader of the foreground process group on a pid's tty: the job a shell
# runs in the foreground (e.g. an agent started from the pane's shell).
_proc_fg() {
    local pid=$1
    if [[ -n $_proc_linux ]]; then
        _proc_stat "$pid" || return 1
        set -- $_proc_fields
        echo "$6"
    elif _proc_has_ps; then
        ps -o tpgid= -p "$pid" 2>/dev/null | tr -d ' '
    fi
}

# True when a command line matches an extended regex.
proc_match() {
    [[ $1 =~ $2 ]]
}

# Find the agent's process in a pane, cheapest candidates first: the pane
# process, the foreground job on its tty, its children, and only then every
# process on the pane's tty. Prints the first matching pid.
# Usage: proc_find <pane_pid> <pane_tty> <regex>
proc_find() {
    local pane_pid=$1 tty=$2 re=$3 pid cmd seen=' '
    if [[ -z $_proc_linux ]] && _proc_has_ps; then
        _proc_find_ps "$@"
        return
    fi
    for pid in "$pane_pid" $(_proc_fg "$pane_pid") $(proc_children "$pane_pid"); do
        [[ $pid -gt 0 && $seen != *" $pid "* ]] 2>/dev/null || continue
        seen="$seen$pid "
        if proc_match "$(proc_cmdline "$pid")" "$re"; then
            echo "$pid"
            return 0
        fi
    done
    for pid in $(proc_tty_pids "$tty"); do
        [[ $seen == *" $pid "* ]] && continue
        if proc_match "$(proc_cmdline "$pid")" "$re"; then
            echo "$pid"
            return 0
        fi
    done
    return 1
}

# proc_find without /proc: one ps lists every process on the tty with its
# parent, foreground group and command line (pgrep alone costs more than that
# on macOS), checked in the same order. An agent is interactive, so on the
# pane's tty; the pane process is checked by pid if it isn't listed.
_proc_find_ps() {
    local pane_pid=$1 tty=$2 re=$3 pid ppid tpgid cmd fg= pane_cmd=
    local -a pids cmds ranks
    local n=0 i best=
    while read -r pid ppid tpgid cmd; do
        if [[ $pid == "$pane_pid" ]]; then
            pane_cmd=$cmd fg=$tpgid
        fi
        pids[n]=$pid ranks[n]=$ppid cmds[n]=$cmd
        n=$((n + 1))
    done < <(ps -o pid=,ppid=,tpgid=,command= -t "$tty" 2>/dev/null)
    [[ -n $pane_cmd ]] || pane_cmd=$(proc_cmdline "$pane_pid")
    if proc_match "$pane_cmd" "$re"; then
        echo "$pane_pid"
        return 0
    fi
    # Rank the rest: foreground job leader 1, children 2, anything else 3.
    for ((i = 0; i < n; i++)); do
        if [[ ${pids[i]} == "$pane_pid" ]]; then
            ranks[i]=0
        elif [[ ${pids[i]} == "$fg" ]]; then
            ranks[i]=1
        elif [[ ${ranks[i]} == "$pane_pid" ]]; then
            ranks[i]=2
        else
            ranks[i]=3
        fi
    done
    for best in 1 2 3; do
        for ((i = 0; i < n; i++)); do
            [[ ${ranks[i]} == "$best" ]] || continue
            if proc_match "${cmds[i]}" "$re"; then
                echo "${pids[i]}"
                return 0
            fi
        done
    done
    return 1
}

# Cut text to at most <max> characters, ending in "..." when cut.
proc_truncate() {
    local s=$1 max=$2
    if ((max > 3 && ${#s} > max)); then s="${s:0:max-3}..."; fi
    printf '%s' "$s"
}
