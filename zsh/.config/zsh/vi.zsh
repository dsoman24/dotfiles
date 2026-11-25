# Vi mode line editing, with the mode shown in the prompt: [I] insert, [N]
# normal, [V] charwise visual (v), [V-L] linewise visual (V).
# Colors follow lualine's solarized theme in nvim: insert green, normal blue,
# visual magenta. The prompt theme reads $vi_mode_indicator.

bindkey -v
KEYTIMEOUT=10 # 100ms: snappy Esc without splitting escape sequences over SSH

# Backspace and ^W in insert mode delete past where insert mode began, as in
# nvim, rather than stopping there (vi's default).
bindkey -M viins '^?' backward-delete-char
bindkey -M viins '^H' backward-delete-char
bindkey -M viins '^W' backward-kill-word

# Restore common editing/history keys wiped by `bindkey -v`.
bindkey -M viins '^R' history-incremental-search-backward
bindkey -M viins '^[[3~' delete-char
bindkey -M vicmd '^[[3~' delete-char
if [[ -n ${terminfo[kdch1]:-} ]]; then
  bindkey -M viins "${terminfo[kdch1]}" delete-char
  bindkey -M vicmd "${terminfo[kdch1]}" delete-char
fi

autoload -Uz up-line-or-beginning-search down-line-or-beginning-search
zle -N up-line-or-beginning-search
zle -N down-line-or-beginning-search
bindkey -M viins '^[[A' up-line-or-beginning-search
bindkey -M viins '^[[B' down-line-or-beginning-search
bindkey -M viins '^[OA' up-line-or-beginning-search
bindkey -M viins '^[OB' down-line-or-beginning-search

typeset -g vi_mode_indicator='%F{green}[I]%f'

_vi_set_cursor() {
  [[ -z ${TERM:-} || $TERM == dumb ]] && return
  print -n -- "$1"
}

# Visual mode keeps the vicmd keymap and only sets REGION_ACTIVE, so
# zle-keymap-select alone never sees it. Checking before every redraw does.
_vi_mode_update() {
  local ind cursor
  if [[ $KEYMAP == vicmd ]]; then
    cursor='\e[2 q' # steady block
    # REGION_ACTIVE: 1 after v (charwise), 2 after V (linewise).
    case $REGION_ACTIVE in
      1) ind='%F{magenta}[V]%f' ;;
      2) ind='%F{magenta}[V-L]%f' ;;
      *) ind='%F{blue}[N]%f' ;;
    esac
  else
    cursor='\e[6 q' # steady beam
    ind='%F{green}[I]%f'
  fi
  [[ $ind == $vi_mode_indicator ]] && return
  vi_mode_indicator=$ind
  _vi_set_cursor "$cursor"
  zle reset-prompt
}

# Each new line starts in insert mode, even if the last ended in normal mode.
_vi_mode_line_init() {
  _vi_set_cursor '\e[6 q'
  [[ $vi_mode_indicator == '%F{green}[I]%f' ]] && return
  vi_mode_indicator='%F{green}[I]%f'
  zle reset-prompt
}

# Reset cursor to block before running commands so TUI/CLI tools start cleanly.
_vi_mode_preexec() {
  _vi_set_cursor '\e[2 q'
}

autoload -Uz add-zle-hook-widget add-zsh-hook
add-zle-hook-widget keymap-select _vi_mode_update
add-zle-hook-widget line-pre-redraw _vi_mode_update
add-zle-hook-widget line-init _vi_mode_line_init
add-zsh-hook preexec _vi_mode_preexec
