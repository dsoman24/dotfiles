# Opt-in (a layer or local.zsh sets ZSH_TMUX_ATTACH=1): every new terminal
# lands in the tmux session "session": create it if missing, then attach.
# Shells started inside tmux, Neovim/IDE terminals, or without a TTY stay put.

[[ ${ZSH_TMUX_ATTACH:-0} == (1|true|yes) ]] || return 0
[[ -z $TMUX && -z $NVIM && -z $VSCODE_INJECTION && $TERM_PROGRAM != vscode && $TERM != dumb ]] || return 0
[[ -t 0 && -t 1 ]] || return 0
(( $+commands[tmux] )) || return 0

# -A: attach when the session exists, else create it. One tmux call.
tmux new-session -A -s session
