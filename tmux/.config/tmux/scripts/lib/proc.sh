#!/usr/bin/env bash
# Process helpers shared by agent adapters. Where /proc exists (Linux) they
# read it with shell builtins: no process is spawned per lookup, which
# matters on busy machines, where every ps walks the whole process table.
# Elsewhere (macOS, BSD) they use ps/pgrep, or reuse $TMUX_PROC_SNAPSHOT
# when provided by a batched caller (status_agents.sh, status_quota.sh,
# theme_osc11.sh) for zero-fork lookups. Bash 3.2 safe.
# Usage: source "$TMUX_CONF_DIR/scripts/lib/proc.sh"

_proc_has_ps() { command -v ps >/dev/null 2>&1; }

# Linux-style /proc (per-pid stat and cmdline files)?
# Override TMUX_PROC_ROOT in tests to exercise Linux procfs or force ps fallback.
_proc_root=${TMUX_PROC_ROOT:-/proc}
if [[ -r $_proc_root/self/stat && -r $_proc_root/self/cmdline ]]; then
    _proc_linux=1
else
    _proc_linux=
fi

# The fields of /proc/<pid>/stat after the command name, into _proc_fields:
# state ppid pgrp session tty_nr tpgid ... The name may hold spaces and
# parens, so cut after its last ") ".
_proc_stat() {
    local line
    { IFS= read -r line <"$_proc_root/$1/stat"; } 2>/dev/null || return 1
    _proc_fields=${line##*) }
}

_proc_linux_cmdline() {
    local pid=$1 arg out=
    while IFS= read -r -d '' arg || [[ -n $arg ]]; do
        out="$out$arg "
    done 2>/dev/null <"$_proc_root/$pid/cmdline"
    [[ -n $out ]] && printf '%s\n' "${out% }"
}

# Build a snapshot (lines: "pid ppid pgid tpgid tty command") for the given
# comma-separated tty list (e.g. "ttys001,ttys002" or "/dev/pts/1,...").
# Sets TMUX_PROC_SNAPSHOT in the current shell.
proc_snapshot_ttys() {
    local tty_csv=$1
    TMUX_PROC_SNAPSHOT=
    if [[ -z $_proc_linux ]] && _proc_has_ps; then
        local clean_csv= part
        local IFS=,
        for part in $tty_csv; do
            [[ -n $part ]] || continue
            part=${part#/dev/}
            clean_csv="${clean_csv:+$clean_csv,}$part"
        done
        [[ -n $clean_csv ]] || return 0
        TMUX_PROC_SNAPSHOT=$(ps -o pid=,ppid=,pgid=,tpgid=,tty=,command= -t "$clean_csv" 2>/dev/null)
        return 0
    fi
    if [[ -n $_proc_linux ]]; then
        # Map tty_nr -> short tty name via stat for only the requested ttys.
        local part p nr mm maj min tty_nrs=' ' tty_names=' '
        local -a nr_list name_list
        local k=0 i pid fields ppid pgrp tpgid p_nr p_tty cmd out=
        local IFS=,
        for part in $tty_csv; do
            [[ -n $part ]] || continue
            [[ $part == /* ]] || part=/dev/$part
            nr=$(_proc_tty_nr "$part") || continue
            nr_list[k]=$nr
            name_list[k]=${part#/dev/}
            k=$((k + 1))
        done
        IFS=$' \t\n'
        ((k)) || return 0
        for p in "$_proc_root"/[0-9]*; do
            [[ -d $p ]] || continue
            pid=${p#"$_proc_root"/}
            _proc_stat "$pid" || continue
            set -- $_proc_fields
            p_nr=$5
            p_tty=
            for ((i = 0; i < k; i++)); do
                if [[ ${nr_list[i]} == "$p_nr" ]]; then
                    p_tty=${name_list[i]}
                    break
                fi
            done
            [[ -n $p_tty ]] || continue
            cmd=$(_proc_linux_cmdline "$pid")
            [[ -n $cmd ]] || continue
            cmd=${cmd//$'\n'/ }
            out="${out}${pid} $2 $3 $6 ${p_tty} ${cmd}"$'\n'
        done
        TMUX_PROC_SNAPSHOT=${out%$'\n'}
    fi
}

# Full command line of a pid, arguments separated by spaces.
proc_cmdline() {
    local pid=$1 spid _pp _pg _tp _tty scmd
    if [[ -n ${TMUX_PROC_SNAPSHOT:-} ]]; then
        while read -r spid _pp _pg _tp _tty scmd; do
            if [[ $spid == "$pid" ]]; then
                printf '%s\n' "$scmd"
                return 0
            fi
        done <<<"$TMUX_PROC_SNAPSHOT"
    fi
    if [[ -n $_proc_linux ]]; then
        _proc_linux_cmdline "$pid"
    elif _proc_has_ps; then
        ps -o command= -p "$pid" 2>/dev/null
    fi
}

# Direct children of a pid, one per line.
proc_children() {
    local pid=$1 kids= found= t p fields
    if [[ -n $_proc_linux ]]; then
        # Linux 3.5+: each thread lists the children it started.
        for t in "$_proc_root"/"$pid"/task/*/children; do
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
        for p in "$_proc_root"/[0-9]*; do
            [[ -d $p ]] || continue
            _proc_stat "${p#"$_proc_root"/}" || continue
            set -- $_proc_fields
            [[ $2 == "$pid" ]] && echo "${p#"$_proc_root"/}"
        done
    fi
}

# Linux tty_nr (as in /proc/<pid>/stat) of a tty device path.
_proc_tty_nr() {
    local IFS=$' \t\n' mm maj min
    mm=$(stat -L -c '%t %T' "$1" 2>/dev/null) || return 1
    set -- $mm
    maj=$((16#$1)) min=$((16#$2))
    echo $(((min & 0xff) | (maj << 8) | ((min & ~0xff) << 12)))
}

# Pids of every process attached to a tty (e.g. /dev/ttys003, /dev/pts/3, pts/3).
proc_tty_pids() {
    local tty=$1 dev nr p
    dev=$tty
    [[ $dev == /* ]] || dev=/dev/$dev
    if [[ -n $_proc_linux ]] && nr=$(_proc_tty_nr "$dev"); then
        for p in "$_proc_root"/[0-9]*; do
            [[ -d $p ]] || continue
            _proc_stat "${p#"$_proc_root"/}" || continue
            set -- $_proc_fields
            [[ $5 == "$nr" ]] && echo "${p#"$_proc_root"/}"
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

# Rank candidates from a process table stream ("pid ppid pgid tpgid [tty] cmd")
# and set _PROC_PID and _PROC_CMD.
_proc_find_from_snapshot() {
    local pane_pid=$1 tty=$2 re=$3
    local short_tty=${tty#/dev/}
    local pid ppid pgid tpgid ptty cmd fg= pane_cmd=
    local -a pids ppids pgids cmds ranks
    local n=0 i best=
    _PROC_PID= _PROC_CMD=

    while read -r pid ppid pgid tpgid ptty cmd; do
        [[ -n $pid ]] || continue
        if [[ $pid == "$pane_pid" ]]; then
            pane_cmd=$cmd fg=$tpgid
        fi
        [[ ${ptty#/dev/} == "$short_tty" ]] || continue
        pids[n]=$pid ppids[n]=$ppid pgids[n]=$pgid cmds[n]=$cmd
        n=$((n + 1))
    done <<<"$TMUX_PROC_SNAPSHOT"

    [[ -n $pane_cmd ]] || pane_cmd=$(proc_cmdline "$pane_pid")
    if proc_match "$pane_cmd" "$re"; then
        _PROC_PID=$pane_pid _PROC_CMD=$pane_cmd
        return 0
    fi
    for ((i = 0; i < n; i++)); do
        if [[ ${pids[i]} == "$pane_pid" ]]; then
            ranks[i]=0
        elif [[ -n $fg && ${pids[i]} == "$fg" ]]; then
            ranks[i]=1
        elif [[ ${ppids[i]} == "$pane_pid" ]]; then
            ranks[i]=2
        elif [[ -n $fg && ${pgids[i]} == "$fg" ]]; then
            ranks[i]=3
        else
            ranks[i]=4
        fi
    done
    for best in 1 2 3 4; do
        for ((i = 0; i < n; i++)); do
            [[ ${ranks[i]} == "$best" ]] || continue
            if proc_match "${cmds[i]}" "$re"; then
                _PROC_PID=${pids[i]} _PROC_CMD=${cmds[i]}
                return 0
            fi
        done
    done
    return 1
}

# Find the agent's process in a pane, cheapest candidates first: the pane
# process, the foreground job on its tty, its children, and only then every
# process on the pane's tty. Sets _PROC_PID and _PROC_CMD in-shell with no
# subshell or second ps lookup.
# Usage: proc_find_with_cmd <pane_pid> <pane_tty> <regex>
proc_find_with_cmd() {
    local pane_pid=$1 tty=$2 re=$3 pid cmd seen=' '
    _PROC_PID= _PROC_CMD=

    if [[ -n ${TMUX_PROC_SNAPSHOT:-} ]]; then
        _proc_find_from_snapshot "$pane_pid" "$tty" "$re"
        return
    fi

    if [[ -z $_proc_linux ]] && _proc_has_ps; then
        _proc_find_ps "$@"
        return
    fi

    for pid in "$pane_pid" $(_proc_fg "$pane_pid") $(proc_children "$pane_pid"); do
        [[ $pid -gt 0 && $seen != *" $pid "* ]] 2>/dev/null || continue
        seen="$seen$pid "
        cmd=$(proc_cmdline "$pid")
        if proc_match "$cmd" "$re"; then
            _PROC_PID=$pid _PROC_CMD=$cmd
            return 0
        fi
    done
    for pid in $(proc_tty_pids "$tty"); do
        [[ $seen == *" $pid "* ]] && continue
        cmd=$(proc_cmdline "$pid")
        if proc_match "$cmd" "$re"; then
            _PROC_PID=$pid _PROC_CMD=$cmd
            return 0
        fi
    done
    return 1
}

# Backward-compatible wrapper printing the matching pid.
# Usage: proc_find <pane_pid> <pane_tty> <regex>
proc_find() {
    proc_find_with_cmd "$@" || return 1
    printf '%s\n' "$_PROC_PID"
}

# proc_find_with_cmd without /proc: one ps lists every process on the tty with
# its parent, process group, foreground group, and command line.
_proc_find_ps() {
    local pane_pid=$1 tty=$2 re=$3 pid ppid pgid tpgid cmd fg= pane_cmd=
    local -a pids ppids pgids cmds ranks
    local n=0 i best=
    _PROC_PID= _PROC_CMD=
    while read -r pid ppid pgid tpgid cmd; do
        [[ -n $pid ]] || continue
        if [[ $pid == "$pane_pid" ]]; then
            pane_cmd=$cmd fg=$tpgid
        fi
        pids[n]=$pid ppids[n]=$ppid pgids[n]=$pgid cmds[n]=$cmd
        n=$((n + 1))
    done < <(ps -o pid=,ppid=,pgid=,tpgid=,command= -t "$tty" 2>/dev/null)
    [[ -n $pane_cmd ]] || pane_cmd=$(proc_cmdline "$pane_pid")
    if proc_match "$pane_cmd" "$re"; then
        _PROC_PID=$pane_pid _PROC_CMD=$pane_cmd
        return 0
    fi
    # Rank the rest: fg leader 1, direct children 2, fg group members 3, other 4.
    for ((i = 0; i < n; i++)); do
        if [[ ${pids[i]} == "$pane_pid" ]]; then
            ranks[i]=0
        elif [[ -n $fg && ${pids[i]} == "$fg" ]]; then
            ranks[i]=1
        elif [[ ${ppids[i]} == "$pane_pid" ]]; then
            ranks[i]=2
        elif [[ -n $fg && ${pgids[i]} == "$fg" ]]; then
            ranks[i]=3
        else
            ranks[i]=4
        fi
    done
    for best in 1 2 3 4; do
        for ((i = 0; i < n; i++)); do
            [[ ${ranks[i]} == "$best" ]] || continue
            if proc_match "${cmds[i]}" "$re"; then
                _PROC_PID=${pids[i]} _PROC_CMD=${cmds[i]}
                return 0
            fi
        done
    done
    return 1
}

# Strip ASCII control characters (< 0x20 and 0x7f) without spawning tr on clean strings.
proc_strip_ctrl() {
    local s=$1
    if [[ $s == *[[:cntrl:]]* ]]; then
        s=$(printf '%s' "$s" | LC_ALL=C tr -d '\000-\037\177')
    fi
    printf '%s' "$s"
}

# Cut text to at most <max> characters, ending in "..." when cut.
proc_truncate() {
    local s=$1 max=$2
    if ((max > 3 && ${#s} > max)); then s="${s:0:max-3}..."; fi
    printf '%s' "$s"
}
