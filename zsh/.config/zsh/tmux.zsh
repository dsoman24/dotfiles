# Every new terminal lands in the tmux session "session": create it if
# missing, then attach. Shells started inside tmux (new windows and panes)
# leave the client where it is.

[[ -n $TMUX ]] && return

# -A: attach when the session exists, else create it. One tmux call.
tmux new-session -A -s session
