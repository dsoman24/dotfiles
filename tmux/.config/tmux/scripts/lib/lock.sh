#!/usr/bin/env bash
# Kernel-backed advisory file locking and canonical lock keys shared by
# theme_listeners.sh and status_quota.sh. Bash 3.2 safe.
# Usage: source "$TMUX_CONF_DIR/scripts/lib/lock.sh"

tmux_lock_dir() {
    local dir=${XDG_STATE_HOME:-$HOME/.local/state}/tmux-locks
    mkdir -p "$dir" 2>/dev/null || [[ -d $dir ]] || return 1
    printf '%s\n' "$dir"
}

# Atomically write a single line to <path> using a temp file in the same dir.
tmux_atomic_write() {
    local path=$1 content=$2 dir tmp
    dir=$(dirname -- "$path")
    mkdir -p "$dir" 2>/dev/null || [[ -d $dir ]] || return 1
    tmp=$(mktemp "$dir/.${path##*/}.XXXXXX") || return 1
    if printf '%s\n' "$content" >"$tmp" && chmod 644 "$tmp" && mv -f "$tmp" "$path"; then
        return 0
    fi
    rm -f "$tmp"
    return 1
}

# Resolve symlinks on <path> and normalize its parent directory with pwd -P.
_tmux_lock_resolve() {
    local p=$1 dir base target steps=0
    while [[ -L $p && $steps -lt 16 ]]; do
        dir=$(cd -P -- "$(dirname -- "$p")" 2>/dev/null && pwd -P) || break
        target=$(readlink -- "$p" 2>/dev/null) || break
        [[ $target == /* ]] && p=$target || p=$dir/$target
        steps=$((steps + 1))
    done
    dir=$(cd -P -- "$(dirname -- "$p")" 2>/dev/null && pwd -P) || dir=$(dirname -- "$p")
    base=${p##*/}
    printf '%s/%s\n' "$dir" "$base"
}

# Canonicalize an adapter/hook/listener path to a lock filename stem so
# <dir>/<agent>_theme.sh and <dir>/<agent>_quota.sh share the exact same lock.
tmux_lock_name() {
    local resolved stem base safe hash
    resolved=$(_tmux_lock_resolve "$1")
    if [[ $resolved == *_theme.sh ]]; then
        stem=${resolved%_theme.sh}
    elif [[ $resolved == *_quota.sh ]]; then
        stem=${resolved%_quota.sh}
    else
        stem=${resolved%.sh}
    fi
    base=${stem##*/}
    safe=${base//[^a-zA-Z0-9._-]/_}
    if command -v shasum >/dev/null 2>&1; then
        hash=$(printf '%s' "$stem" | shasum -a 256)
        hash=${hash%% *}
        hash=${hash:0:12}
    elif command -v sha256sum >/dev/null 2>&1; then
        hash=$(printf '%s' "$stem" | sha256sum)
        hash=${hash%% *}
        hash=${hash:0:12}
    else
        hash=$(printf '%s' "$stem" | cksum | tr -cs '0-9' '-')
        hash=${hash%-}
    fi
    printf '%s-%s\n' "${safe:-listener}" "$hash"
}

# Run <cmd> [args...] under an exclusive advisory lock keyed by <key-path>.
# Locks auto-release if the holder exits or is SIGKILLed.
# Prefer lockf -k -s for external executables on macOS so contended waiters
# wake immediately instead of polling every 1s under lockf -s 9.
tmux_with_lock() {
    local key=$1 lock_dir lock_file
    shift
    lock_dir=$(tmux_lock_dir) || return 1
    lock_file=$lock_dir/$(tmux_lock_name "$key").lock

    if command -v lockf >/dev/null 2>&1; then
        if [[ $(type -t "$1" 2>/dev/null) == file ]]; then
            lockf -k -s "$lock_file" "$@"
            return
        fi
        if command -v python3 >/dev/null 2>&1 && [[ $(type -t "$1" 2>/dev/null) == file ]]; then
            python3 - "$lock_file" "$@" <<'EOF'
import fcntl, os, subprocess, sys
lock_file, cmd = sys.argv[1], sys.argv[2:]
fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
try:
    fcntl.flock(fd, fcntl.LOCK_EX)
    sys.exit(subprocess.call(cmd))
finally:
    os.close(fd)
EOF
            return
        fi
        (
            lockf -s 9 || exit 1
            "$@" 9>&-
        ) 9>>"$lock_file"
    elif command -v flock >/dev/null 2>&1; then
        (
            flock -x 9 || exit 1
            "$@" 9>&-
        ) 9>>"$lock_file"
    elif command -v python3 >/dev/null 2>&1; then
        python3 - "$lock_file" "$@" <<'EOF'
import fcntl, os, subprocess, sys
lock_file, cmd = sys.argv[1], sys.argv[2:]
fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
try:
    fcntl.flock(fd, fcntl.LOCK_EX)
    sys.exit(subprocess.call(cmd))
finally:
    os.close(fd)
EOF
    else
        "$@"
    fi
}
