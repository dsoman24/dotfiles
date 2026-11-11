#!/usr/bin/env bash
# VCS summary for the status bar, for the current directory: jj change and
# parents, else git branch and HEAD subject, else the given fallback text.
# Runs every status-interval for every pane: stays fast, always exits 0.
# Usage: bash status_vcs.sh <fallback-text>

fallback=$1

# Cut to 22 characters plus "..." when longer than 25.
trunc() {
    local s=$1
    if ((${#s} > 25)); then s="${s:0:22}..."; fi
    printf '%s' "$s"
}

# Find the nearest repo marker by walking up; jj wins over git when both apply.
# gitdir: the nearest .git, a directory or (worktrees, submodules) a file.
kind= gitdir=
dir=$PWD
while :; do
    if [[ -z $gitdir && -e $dir/.git ]]; then gitdir=$dir/.git; fi
    if [[ -d $dir/.jj ]]; then kind=jj; break; fi
    if [[ -z $kind && -n $gitdir ]]; then kind=git; fi
    [[ $dir == / || -z $dir ]] && break
    dir=${dir%/*}
    [[ -z $dir ]] && dir=/
done

if [[ $kind == jj ]] && command -v jj >/dev/null 2>&1; then
    # One line per field (first_line() never contains a newline): change id,
    # description, then one "p"-prefixed line per parent. --ignore-working-copy
    # skips the snapshot so this stays cheap and never takes the lock.
    out=$(jj log --ignore-working-copy --no-graph --no-pager --color never -r @ -T '
        change_id.short(8) ++ "\n" ++ description.first_line() ++ "\n" ++
        parents.map(|p| "p" ++ p.description().first_line() ++ "\n").join("")
    ' 2>/dev/null)
    if [[ -n $out ]]; then
        lines=()
        while IFS= read -r l; do lines+=("$l"); done <<<"$out"
        res="${lines[0]} ($(trunc "${lines[1]}"))"
        parents=()
        for l in "${lines[@]:2}"; do
            [[ $l == p* ]] || continue
            d=$(trunc "${l#p}")
            parents+=("${d:-()}")
        done
        if ((${#parents[@]})); then
            joined=$(printf '%s, ' "${parents[@]}")
            res+=" [p: ${joined%, }]"
        fi
        printf '%s\n' "$res"
        exit 0
    fi
fi

if [[ $kind == git || $kind == jj ]] && command -v git >/dev/null 2>&1; then
    # Branch, or the short hash when HEAD is detached. The branch is read
    # from HEAD directly, saving a git call; a .git file points to the real
    # git dir ("gitdir: <path>", relative to the file's directory).
    ref=
    if [[ -f $gitdir ]] && IFS= read -r line <"$gitdir" && [[ $line == "gitdir: "* ]]; then
        line=${line#gitdir: }
        [[ $line == /* ]] || line=${gitdir%/.git}/$line
        gitdir=$line
    fi
    if { IFS= read -r line <"$gitdir/HEAD"; } 2>/dev/null && [[ $line == "ref: "* ]]; then
        ref=${line#ref: }
        ref=${ref#refs/heads/}
    fi
    info=$(git --no-optional-locks log -1 --format='%h%n%s' 2>/dev/null)
    hash=${info%%$'\n'*}
    subject=${info#*$'\n'}
    [[ $info == *$'\n'* ]] || subject=
    head=${ref:-$hash}
    if [[ -n $head ]]; then
        printf '%s (%s)\n' "$head" "$(trunc "$subject")"
        exit 0
    fi
fi

printf '%s\n' "$fallback"
exit 0
