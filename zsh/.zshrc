# zsh entry point: loads the modules in ~/.config/zsh in a fixed order.

ZSH_CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/zsh"

for module in env omz vi aliases theme; do
  source "$ZSH_CONFIG/$module.zsh"
done

# Untracked per-machine overrides (gitignored).
[[ -r $ZSH_CONFIG/local.zsh ]] && source "$ZSH_CONFIG/local.zsh"

# Last: attaching to tmux should see the finished environment.
source "$ZSH_CONFIG/tmux.zsh"
