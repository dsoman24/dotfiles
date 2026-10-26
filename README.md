# dotfiles

Each top-level directory is a [GNU Stow](https://www.gnu.org/software/stow/)
package whose contents mirror `$HOME`. `.stowrc` sets the target to `~`, so
packages are linked from the repo root with a plain `stow <package>`.

## Quickstart

```bash
git clone https://github.com/dsoman24/dotfiles.git ~/dotfiles
brew install stow            # or your distro's package
cd ~/dotfiles
stow tmux                    # link one package (stow */ links them all)
```

The links point back into this repo, so keep the clone in place: edits here
are live. To move it, `stow -D <package>` first, move, then `stow <package>`.

| Command              | Effect                     |
| -------------------- | -------------------------- |
| `stow <package>`     | link                       |
| `stow -D <package>`  | unlink                     |
| `stow -R <package>`  | relink after adding files  |

If stow reports a conflict, an existing real file is in the way; move it
aside and run it again.

## tmux

Modular config linked to `~/.config/tmux`. Needs tmux 3.5+ and bash; no
plugins.

```bash
stow tmux
tmux source-file ~/.config/tmux/tmux.conf   # or restart tmux
```

Prefix is `C-a`; `prefix r` reloads.

- **Per-machine tweaks:** put them in `~/.config/tmux/local.conf`
  (gitignored, loaded last).
- **Site layers:** add a directory with an `init.conf`; it is picked up on the
  next reload and overrides the knobs declared in `core/defaults.conf`. Never
  edit `core/`.
- **Agent titles in pane borders:** register an adapter, e.g. in `local.conf`:
  ```tmux
  set -agF @agent_adapters ' #{@tmux_dir}/agents/claude.sh'
  ```
