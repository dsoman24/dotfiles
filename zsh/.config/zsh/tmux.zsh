# Every shell lands in the tmux session "session": create it if missing,
# then attach (outside tmux) or switch to it (inside tmux).

session_name="session"

if ! tmux has-session -t="$session_name" 2>/dev/null; then
  TMUX='' tmux new-session -d -s "$session_name"
fi

if [[ -z $TMUX ]]; then
  tmux attach -t "$session_name"
else
  tmux switch-client -t "$session_name"
fi
