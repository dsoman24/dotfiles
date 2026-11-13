# Opt-in (a layer or local.zsh sets ZSH_TMUX_ATTACH=1): every new terminal
# lands in the tmux session "session": create it if missing, then attach.
# Shells started inside tmux (new windows and panes) leave the client where
# it is.

(( ZSH_TMUX_ATTACH )) || return
[[ -n $TMUX ]] && return

# -A: attach when the session exists, else create it. One tmux call.
tmux new-session -A -s session
