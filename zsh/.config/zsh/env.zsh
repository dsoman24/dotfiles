# Environment: PATH and editor.

# Unique entries only; (N-/) keeps a directory (or symlink to one) only if it exists.
typeset -U path
path=(
  $HOME/.local/bin(N-/)
  $HOME/.cargo/bin(N-/)
  $HOME/.gem/bin(N-/)
  $HOME/development/flutter/bin(N-/)
  $path
)

export VISUAL=nvim
export EDITOR=$VISUAL
