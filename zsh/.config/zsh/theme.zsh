# Completion for `theme` (alacritty/.local/bin/theme, a plain sh script so
# it also works where zsh isn't the shell)
# Path: .config/zsh/theme.zsh

_theme() {
  local themes="${XDG_CONFIG_HOME:-$HOME/.config}/alacritty/themes"
  compadd -- toggle list $themes/*.toml(N:t:r)
}
(( $+functions[compdef] )) && compdef _theme theme
