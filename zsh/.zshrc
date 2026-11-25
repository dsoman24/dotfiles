# zsh entry point: loads the modules in ~/.config/zsh in a fixed order.

ZSH_CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/zsh"

for module in env omz vi theme; do
  source "$ZSH_CONFIG/$module.zsh"
done

# History and bell (after omz so these override its defaults and /etc/zshrc).
HISTSIZE=50000
SAVEHIST=50000
setopt HIST_IGNORE_ALL_DUPS
unsetopt BEEP

# Optional layers: ~/.config/zsh/<name>/layer.zsh, alphabetically. Names in
# $ZSH_DISABLE_LAYERS (space/comma separated; set it in ~/.zshenv) are
# skipped, e.g. to keep a personal layer off at work.
for layer in "$ZSH_CONFIG"/*/layer.zsh(N-.); do
  (( ${${=${ZSH_DISABLE_LAYERS//,/ }}[(Ie)${layer:h:t}]} )) && continue
  source "$layer"
done
unset module layer

# Untracked per-machine overrides (gitignored).
[[ -f $ZSH_CONFIG/local.zsh && -r $ZSH_CONFIG/local.zsh ]] && source "$ZSH_CONFIG/local.zsh"

# Last: attaching to tmux (opt-in) should see the finished environment.
source "$ZSH_CONFIG/tmux.zsh"
