#!/usr/bin/env bash
# jj/git status and the last 10 commits for the current directory, in color,
# for the prefix g popup. jj wins over git; opens in a scrollable pager.
# Usage: bash vcs_popup.sh

render() {
    if command -v jj >/dev/null 2>&1 && jj root >/dev/null 2>&1; then
        echo "=== Jujutsu Status ==="
        jj --no-pager status --color always
        echo
        echo "=== Recent Commits ==="
        jj --no-pager log --color always --limit 10
    elif command -v git >/dev/null 2>&1 && [[ $(git rev-parse --is-inside-work-tree 2>/dev/null) == true ]]; then
        echo "=== Git Status ==="
        git --no-pager -c color.status=always status
        echo
        echo "=== Recent Commits ==="
        if git rev-parse --verify HEAD >/dev/null 2>&1; then
            git --no-pager log --color=always --graph --oneline --decorate -n 10
        else
            echo "(no commits yet)"
        fi
    else
        echo "Not a jj or git repo: $PWD"
    fi
}

if command -v less >/dev/null 2>&1; then
    less_opts=(-RX -P ' q\: close · j/k/arrows/wheel\: scroll ')
    if less --help 2>/dev/null | grep -q -- '--mouse'; then
        less_opts+=(--mouse --wheel-lines=3)
    fi
    render 2>&1 | less "${less_opts[@]}"
else
    render
    echo
    # -n1: any single key closes, Enter included.
    read -rsn1 -p "Press any key to close..."
fi
exit 0
