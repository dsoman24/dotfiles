#!/usr/bin/env bash
# Source every site layer (<dir>/init.conf) alphabetically, skipping layers
# named in $TMUX_DISABLE_LAYERS (space or comma separated). Runs once per
# config load, from tmux.conf.
# Usage: bash layers.sh <config-dir>

dir=$1
[[ -n $dir && -d $dir ]] || exit 0
disabled=${TMUX_DISABLE_LAYERS//[$',\t\n']/ }
disabled=" $disabled "

for init in "$dir"/*/init.conf; do
    [[ -f $init ]] || continue
    name=${init%/init.conf}
    name=${name##*/}
    [[ $disabled == *" $name "* ]] && continue
    tmux source-file "$init"
done
exit 0
