#!/usr/bin/env bash
# VCS summary for the status bar, for the current directory: jj change and
# parents, else git branch and HEAD subject, else the given fallback text.
# Adapts detail to client width and optionally wraps output in a tmux style
# pill; prints nothing when the resolved text is empty. Runs every
# status-interval for every pane: stays fast, always exits 0.
# Usage: bash status_vcs.sh <fallback-text> [client-width] [style]

fallback=$1
width=$2
style=$3
[[ $width =~ ^[0-9]+$ ]] || width=150

# Cut to <max - 3> characters plus "..." when longer than <max> (default 25).
trunc() {
    local s=$1 max=${2:-25}
    if ((${#s} > max)); then
        if ((max > 3)); then
            s="${s:0:max-3}..."
        else
            s="${s:0:max}"
        fi
    fi
    printf '%s' "$s"
}

# Strip ASCII control characters and escape # so commit subjects, branch names,
# and directory paths cannot inject tmux style or format sequences.
emit() {
    local text=$1
    if [[ $text == *[[:cntrl:]]* ]]; then
        text=$(printf '%s' "$text" | LC_ALL=C tr -d '\000-\037\177')
    fi
    [[ -n $text ]] || exit 0
    text=${text//#/##}
    if [[ -n $style ]]; then
        printf '#[%s] %s #[default]\n' "$style" "$text"
    else
        printf '%s\n' "$text"
    fi
    exit 0
}

# Find the nearest repo marker by walking up; jj wins over git in the same dir.
# gitdir: the nearest .git, a directory or (worktrees, submodules) a file.
kind= gitdir=
dir=$PWD
while :; do
    if [[ -d $dir/.jj ]]; then kind=jj; fi
    if [[ -e $dir/.git ]]; then
        gitdir=$dir/.git
        [[ -n $kind ]] || kind=git
    fi
    [[ -n $kind ]] && break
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
        if [[ -n ${lines[0]} ]]; then
            if ((width >= 140)); then
                res="${lines[0]} ($(trunc "${lines[1]}" 25))"
                first_parent=
                parent_count=0
                for l in "${lines[@]:2}"; do
                    [[ $l == p* ]] || continue
                    if ((parent_count == 0)); then
                        d=$(trunc "${l#p}" 25)
                        first_parent=${d:-()}
                    fi
                    parent_count=$((parent_count + 1))
                done
                if ((parent_count == 1)); then
                    res+=" [p: $first_parent]"
                elif ((parent_count > 1)); then
                    res+=" [p: $first_parent +$((parent_count - 1))]"
                fi
            elif ((width >= 100)); then
                res="${lines[0]} ($(trunc "${lines[1]}" 16))"
            else
                res=${lines[0]}
            fi
            emit "$res"
        fi
    fi
fi

if [[ ( $kind == git || $kind == jj ) && -n $gitdir ]] && command -v git >/dev/null 2>&1; then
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
    info= hash= subject=
    if [[ -z $ref ]] || ((width >= 100)); then
        info=$(git --no-optional-locks log -1 --format='%h%n%s' 2>/dev/null)
        hash=${info%%$'\n'*}
        subject=${info#*$'\n'}
        [[ $info == *$'\n'* ]] || subject=
    fi
    head=${ref:-$hash}
    if [[ -n $head ]]; then
        if ((width >= 140)); then
            [[ -n $info ]] && res="$head ($(trunc "$subject" 25))" || res=$head
        elif ((width >= 100)); then
            [[ -n $info ]] && res="$head ($(trunc "$subject" 16))" || res=$head
        else
            res=$head
        fi
        emit "$res"
    fi
fi

if ((width >= 140)); then
    res=$fallback
elif ((width >= 100)); then
    if ((${#fallback} > 25)); then
        res="...${fallback: -22}"
    else
        res=$fallback
    fi
else
    if [[ $fallback == "~" || $fallback == / ]]; then
        res=$fallback
    else
        p=${fallback%/}
        res=${p##*/}
        [[ -n $res ]] || res=$fallback
    fi
fi
emit "$res"
