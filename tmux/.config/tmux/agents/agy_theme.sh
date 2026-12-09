#!/usr/bin/env bash
# Theme hook for the Antigravity CLI (adapter agents/agy.sh).
# Path: agents/agy_theme.sh
#
# On agy >= 1.5.23, configures "colorScheme": "adaptive" once with
# "lightColorScheme": "solarized light" and "darkColorScheme": "solarized dark"
# (migrating from legacy "solarized light|dark" and leaving any user-chosen
# scheme or light/dark override alone, like agents/claude_theme.sh).
# On older agy (< 1.5.23, where "adaptive" triggers a Settings Error screen)
# or when the agy binary isn't found, falls back to writing "solarized light"
# or "solarized dark" — while never clobbering an existing "adaptive" setting.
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

conf_dir=${TMUX_CONF_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}

# Detect agy >= 1.5.23 (adaptive colorScheme support). Also check ~/.local/bin
# directly because Dock-launched Alacritty runs `theme` with a minimal PATH.
agy_bin=$(command -v agy 2>/dev/null || true)
if [[ -z $agy_bin && -x $HOME/.local/bin/agy ]]; then
    agy_bin=$HOME/.local/bin/agy
fi
agy_ver=
if [[ -n $agy_bin ]]; then
    agy_ver=$("$agy_bin" --version 2>/dev/null || true)
fi

# Rewrite through a temp file in the same directory, then rename over the
# original, so agy never reads a half-written file. An unreadable or
# non-object settings.json is left alone.
python3 - "$conf_dir" "$settings" "$theme" "$agy_ver" <<'EOF'
import os, re, sys

conf_dir, path, theme, agy_ver = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
sys.path.insert(0, os.path.join(conf_dir, "scripts"))
from lib import agent_hook

LEGACY_SCHEMES = ("solarized light", "solarized dark")


def _supports_adaptive(ver):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", ver or "")
    if not m:
        return False
    return tuple(int(p) for p in m.groups()) >= (1, 5, 23)


supports_adaptive = _supports_adaptive(agy_ver)
legacy_scheme = "solarized " + theme


def _ensure_solarized_adaptive(data):
    changed = False
    if data.get("colorScheme") != "adaptive":
        data["colorScheme"] = "adaptive"
        changed = True
    if "lightColorScheme" not in data:
        data["lightColorScheme"] = "solarized light"
        changed = True
    if "darkColorScheme" not in data:
        data["darkColorScheme"] = "solarized dark"
        changed = True
    return changed


def _set_scheme(data):
    cur = data.get("colorScheme")
    # Never clobber an existing adaptive config (even under a bare PATH).
    if cur == "adaptive":
        return _ensure_solarized_adaptive(data)
    if supports_adaptive:
        # Auto-configure once (or migrate legacy solarized); respect custom /config choices.
        if cur is None or cur in LEGACY_SCHEMES:
            return _ensure_solarized_adaptive(data)
        return False
    if cur == legacy_scheme:
        return False
    data["colorScheme"] = legacy_scheme
    return True


sys.exit(agent_hook.update_json_file(path, _set_scheme))
EOF
