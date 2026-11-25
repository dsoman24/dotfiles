# Environment: PATH and editor.

# Unique entries only; (N-/) keeps a directory (or symlink to one) only if it exists.
typeset -gU path
path=(
  "$HOME"/.local/bin(N-/)
  "$HOME"/.cargo/bin(N-/)
  "${path[@]}"
)

export VISUAL=nvim
export EDITOR=$VISUAL
