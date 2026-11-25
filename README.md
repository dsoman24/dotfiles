# dotfiles

Each directory is a [GNU Stow](https://www.gnu.org/software/stow/) package.

```bash
git clone https://github.com/dsoman24/dotfiles.git ~/dotfiles
brew install stow
cd ~/dotfiles
stow <package>      # link (into ~, set by .stowrc)
stow -D <package>   # unlink
stow -R <package>   # relink
```

## Testing & Development

Unit tests live in top-level `tests/` (outside Stow packages, so `stow <package>`
never links them into `~`), organized per package (`tests/tmux/`, `tests/nvim/`,
`tests/zsh/`, and `tests/alacritty/`). They use only Python 3's standard library
(`unittest`) — no `pip` installs needed, working identically on macOS and Linux.

```bash
./tests/run                                            # run all unit tests
./tests/run tmux                                       # run tmux tests only
./tests/run nvim                                       # run nvim tests only
./tests/run zsh                                        # run zsh tests only
./tests/run alacritty                                  # run alacritty tests only
python3 -m unittest discover -s tests -t . -v          # direct stdlib runner
python3 -m unittest discover -s tests/alacritty -t . -v
```

Live integration tests (such as isolated `tmux -S` servers or temporary `git`/`jj`
repos) run in isolated temp directories without touching your real `$HOME` or
active tmux server, and skip cleanly if a binary or Unix socket is unavailable.

**Development policy:** Every dotfile change, new feature, or bug fix must add
or update unit tests covering expected behavior and regressions, and the test
suite must pass before committing.
