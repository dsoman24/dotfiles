# dsoman24's dotfiles

Welcome to my massively overengineered dotfiles. My goal for this project is
to create a lightweight (and minimal on dependencies) development environment
that is extensible and customizable on different machines.

These have become my daily driver and they have effectively replaced any IDE.

Each directory is a [GNU Stow](https://www.gnu.org/software/stow/) package.

```bash
git clone https://github.com/dsoman24/dotfiles.git ~/dotfiles
brew install stow
cd ~/dotfiles
stow <package>      # link (into ~, set by .stowrc)
stow -D <package>   # unlink
stow -R <package>   # relink
```

## Testing

Unit tests live in `tests/<package>/` (outside Stow's scope) using Python 3's
standard library and run in isolated temp directories without touching
`$HOME` or your active tmux server.

```bash
./tests/run              # run all tests
./tests/run <package>    # run one package (e.g. tmux, nvim, zsh, alacritty)
```

Every change, feature, or bug fix should add or update unit tests to prevent
regressions, and `./tests/run` must pass before committing.
