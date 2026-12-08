#!/usr/bin/env bash
# Theme hook for Claude Code (adapter agents/claude.sh): a custom theme
# "Terminal" that follows the terminal's light/dark switches.
# Path: agents/claude_theme.sh
#
# Writes ~/.claude/themes/terminal.json ({"name": "Terminal", "base": ...}),
# which Claude Code reloads live, and makes "Terminal" the theme in
# ~/.claude/settings.json when no theme is set there (another theme picked in
# /theme is left alone). Only where Claude Code is set up (~/.claude).
# Runs with its adapter: on theme switches and config loads
# (scripts/theme_listeners.sh); safe to run any number of times.
# Usage: bash claude_theme.sh light|dark

theme=$1
case $theme in light | dark) ;; *) exit 1 ;; esac

claude_dir=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
[[ -d $claude_dir ]] || exit 0
themes=$claude_dir/themes
mkdir -p "$themes" || exit 1

# The theme file, only when it changes. Temp name doesn't end in .json, so
# Claude never reads it half-written.
# Base theme: light/dark use Claude Code's own colors; append "-ansi" for 16-color.
json=$(printf '{"name": "Terminal", "base": "%s"}' "$theme")
cur=
[[ -r $themes/terminal.json ]] && IFS= read -r cur <"$themes/terminal.json"
if [[ $cur != "$json" ]]; then
    tmp=$(mktemp "$themes/.terminal.XXXXXX") || exit 1
    printf '%s\n' "$json" >"$tmp" &&
        chmod 644 "$tmp" && mv -f "$tmp" "$themes/terminal.json" || rm -f "$tmp"
fi

# Select it, once: only when settings.json has no theme. Rewritten through a
# temp file, keeping every other setting; an unreadable file is left alone.
command -v python3 >/dev/null 2>&1 || exit 0
conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
python3 - "$conf_dir" "$claude_dir/settings.json" <<'EOF'
import os, sys

conf_dir, path = sys.argv[1], sys.argv[2]
sys.path.insert(0, os.path.join(conf_dir, "scripts"))
from lib import agent_hook


def _set_theme(data):
    if "theme" in data:
        return False
    data["theme"] = "custom:terminal"
    return True


agent_hook.update_json_file(path, _set_theme)
EOF
exit 0
