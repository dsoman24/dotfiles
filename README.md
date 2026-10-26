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
