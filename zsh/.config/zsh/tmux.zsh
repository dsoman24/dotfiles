# Every new terminal lands in the tmux session "session": create it if
# missing, then attach. Shells started inside tmux (new windows and panes)
# leave the client where it is.

[[ -n $TMUX ]] && return

session_name="session"

if ! tmux has-session -t="$session_name" 2>/dev/null; then
  tmux new-session -d -s "$session_name"
fi

tmux attach -t "$session_name"
