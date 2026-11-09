# `theme`: switch the color theme of Alacritty and nvim
# Path: .config/zsh/theme.zsh
#
#   theme                     print the current theme
#   theme solarized-light     switch (names: alacritty/themes/*.toml)
#
# Copies the theme to ~/.config/alacritty/theme.toml (untracked; Alacritty
# reloads it) and records its name in ~/.local/state/theme, which local nvims
# watch (nvim/.config/nvim/lua/core/theme.lua) and tmux reads on load
# (tmux/.config/tmux/core/theme.conf). Over ssh, nvim and tmux ask the
# terminal for its background color instead, so run `theme` on the machine
# running Alacritty.

theme() {
  local themes="${XDG_CONFIG_HOME:-$HOME/.config}/alacritty/themes"
  local state="${XDG_STATE_HOME:-$HOME/.local/state}/theme"

  if [[ -z $1 ]]; then
    if [[ -r $state ]]; then cat "$state"; else echo "solarized-dark"; fi
    return
  fi
  if [[ ! -d $themes ]]; then
    echo "theme: no $themes here; run theme on the machine running Alacritty" >&2
    return 1
  fi
  if [[ ! -r $themes/$1.toml ]]; then
    local names=($themes/*.toml(N:t:r))
    echo "theme: unknown theme '$1'; one of: ${(j:, :)names}" >&2
    return 1
  fi

  cp "$themes/$1.toml" "${themes:h}/theme.toml" || return
  mkdir -p "${state:h}" && print -r -- "$1" > "$state" || return
  # A running local tmux (3.8+) switches its theme colours now; it also reads
  # the state file on load (tmux/.config/tmux/core/theme.conf).
  local bg=dark; [[ $1 == *light ]] && bg=light
  tmux set -s theme $bg 2>/dev/null
  return 0
}

_theme() {
  local themes="${XDG_CONFIG_HOME:-$HOME/.config}/alacritty/themes"
  compadd -- $themes/*.toml(N:t:r)
}
(( $+functions[compdef] )) && compdef _theme theme
