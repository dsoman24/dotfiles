#!/usr/bin/env bash
# Theme hook for the Antigravity CLI (adapter agents/agy.sh): sets
# "colorScheme" to "solarized light" or "solarized dark" (matching
# Alacritty's themes) in its settings.json, keeping every other setting.
# Path: agents/agy_theme.sh
#
# agy reads the file only at startup (no live reload, and it ignores the
# terminal's background), so sessions started after a switch match it; a
# running one keeps its colors until restarted (agy -c resumes) or switched
# in its /config panel. Other schemes: light, dark, terminal (the default:
# no key), tokyo night, colorblind-friendly light|dark.
# Only where agy is set up (~/.gemini/antigravity-cli). Runs with its
# adapter: on theme switches and config loads (scripts/theme_listeners.sh);
# safe to run any number of times.
# Usage: bash agy_theme.sh light|dark

theme=$1
case $theme in light | dark) ;; *) exit 1 ;; esac

dir=${AGY_CONFIG_DIR:-$HOME/.gemini/antigravity-cli}
[[ -d $dir ]] || exit 0
settings=$dir/settings.json
command -v python3 >/dev/null 2>&1 || exit 1

# Rewrite through a temp file in the same directory, then rename over the
# original, so agy never reads a half-written file. An unreadable or
# non-object settings.json is left alone.
python3 - "$settings" "solarized $theme" <<'EOF'
import json, os, sys, tempfile
path, scheme = sys.argv[1], sys.argv[2]
try:
    with open(path) as f:
        settings = json.load(f)
except FileNotFoundError:
    settings = {}
except (OSError, ValueError):
    sys.exit(1)
if not isinstance(settings, dict):
    sys.exit(1)
if settings.get("colorScheme") == scheme:
    sys.exit(0)
settings["colorScheme"] = scheme
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".settings.")
try:
    with os.fdopen(fd, "w") as f:
        json.dump(settings, f, indent=2)
        f.write("\n")
    if os.path.exists(path):
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)
except BaseException:
    try:
        os.unlink(tmp)
    except OSError:
        pass
    raise
EOF
