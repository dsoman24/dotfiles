#!/usr/bin/env bash
# Theme listener for Claude Code: a custom theme "Terminal" that follows the
# terminal's light/dark switches.
# Path: agents/claude_theme.sh
#
# Writes ~/.claude/themes/terminal.json ({"name": "Terminal", "base": ...}),
# atomically (temp file, then mv), and Claude Code reloads it live. Pick
# "Terminal" in /theme once. Only where Claude Code is set up (~/.claude).
# Run by scripts/theme_ping.sh. Disabled until registered, e.g. in a layer's
# init.conf:
#   set -agF @theme_listeners ' #{@tmux_dir}/agents/claude_theme.sh'
# Usage: bash claude_theme.sh light|dark

theme=$1
case $theme in light | dark) ;; *) exit 1 ;; esac

# Base theme: light/dark use Claude Code's own colors; append "-ansi"
# (light-ansi/dark-ansi) to use the terminal's 16 colors instead.
base=$theme

claude_dir=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
[[ -d $claude_dir ]] || exit 0
themes=$claude_dir/themes
mkdir -p "$themes" || exit 1

# Temp name doesn't end in .json, so Claude never reads it half-written.
tmp=$(mktemp "$themes/.terminal.XXXXXX") || exit 1
printf '{"name": "Terminal", "base": "%s"}\n' "$base" >"$tmp" &&
    chmod 644 "$tmp" && mv -f "$tmp" "$themes/terminal.json" || rm -f "$tmp"
exit 0
