#!/usr/bin/env bash
# jj/git status and the last 10 commits for the current directory, in color,
# for the prefix g popup (no pager). jj wins over git; waits for a key.
# Usage: bash vcs_popup.sh

if command -v jj >/dev/null 2>&1 && jj root >/dev/null 2>&1; then
    echo "=== Jujutsu Status ==="
    jj --no-pager status --color always
    echo
    echo "=== Recent Commits ==="
    jj --no-pager log --color always --limit 10
elif command -v git >/dev/null 2>&1 && git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo "=== Git Status ==="
    git --no-pager -c color.status=always status
    echo
    echo "=== Recent Commits ==="
    git --no-pager log --color=always --graph --oneline --decorate -n 10
else
    echo "Not a jj or git repo: $PWD"
fi

echo
# -n1: any single key closes, Enter included.
read -rsn1 -p "Press any key to close..."
exit 0
