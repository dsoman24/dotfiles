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

# Base theme: light/dark use Claude Code's own colors; append "-ansi"
# (light-ansi/dark-ansi) to use the terminal's 16 colors instead.
base=$theme

claude_dir=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
[[ -d $claude_dir ]] || exit 0
themes=$claude_dir/themes
mkdir -p "$themes" || exit 1

# The theme file, only when it changes. Temp name doesn't end in .json, so
# Claude never reads it half-written.
json=$(printf '{"name": "Terminal", "base": "%s"}' "$base")
if [[ $(cat "$themes/terminal.json" 2>/dev/null) != "$json" ]]; then
    tmp=$(mktemp "$themes/.terminal.XXXXXX") || exit 1
    printf '%s\n' "$json" >"$tmp" &&
        chmod 644 "$tmp" && mv -f "$tmp" "$themes/terminal.json" || rm -f "$tmp"
fi

# Select it, once: only when settings.json has no theme. Rewritten through a
# temp file, keeping every other setting; an unreadable file is left alone.
command -v python3 >/dev/null 2>&1 || exit 0
python3 - "$claude_dir/settings.json" <<'EOF'
import json, os, sys, tempfile
path = sys.argv[1]
try:
    with open(path) as f:
        settings = json.load(f)
except FileNotFoundError:
    settings = {}
except (OSError, ValueError):
    sys.exit(0)
if not isinstance(settings, dict) or "theme" in settings:
    sys.exit(0)
settings["theme"] = "custom:terminal"
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".settings.")
try:
    with os.fdopen(fd, "w") as f:
        json.dump(settings, f, indent=2)
        f.write("\n")
    os.chmod(tmp, os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644)
    os.replace(tmp, path)
except BaseException:
    try:
        os.unlink(tmp)
    except OSError:
        pass
    raise
EOF
exit 0
