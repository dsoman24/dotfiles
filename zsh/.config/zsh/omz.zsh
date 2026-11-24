# oh-my-zsh with the prompt theme kept in this package.

export ZSH="$HOME/.oh-my-zsh"
# Custom themes come from here. A subdirectory, because oh-my-zsh sources
# every *.zsh at the top of ZSH_CUSTOM, which would load these modules twice.
ZSH_CUSTOM="$ZSH_CONFIG/omz"
ZSH_THEME="dsoman24"
plugins=(git)
zstyle ':omz:update' mode reminder

source "$ZSH/oh-my-zsh.sh"
