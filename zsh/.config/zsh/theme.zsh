# Completion for `theme` (alacritty/.local/bin/theme, a plain sh script so
# it also works where zsh isn't the shell)
# Path: .config/zsh/theme.zsh

_theme() {
  (( CURRENT == 2 )) || return 0
  local themes="${XDG_CONFIG_HOME:-$HOME/.config}/alacritty/themes"
  compadd -- toggle list "$themes"/*.toml(N-.r:t:r)
}
if (( $+functions[compdef] )); then
  compdef _theme theme
fi
