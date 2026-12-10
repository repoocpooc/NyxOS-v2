# nyx guard: checks each line you type in Termux before bash runs it.
# Loaded from your shell startup file; turn on/off with: nyx guard on|off
# Fixed rules decide what is risky. Nothing is ever run, changed or cleared
# on its own: a flagged line waits for your y, and Enter alone cancels.

_nyx_guard_rules() {   # prints "risk|safer" for the first rule the line matches
  local l=" $1 " s='[[:space:]]'
  local b='(^|[;&|(]|\$\()[[:space:]]*((sudo|xargs|exec|time|command|nohup|env)[[:space:]]+)*'   # command position
  if [[ $l =~ ${b}rm${s}+([^;&|]*${s})?(-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)($s|$) ]]; then
    echo "deletes folders and everything inside them; there is no undo|list it first (ls -R <path>), or move it into ~/nyx_gpu/archive instead"
  elif [[ $l =~ ${b}dd${s}.*of= ]]; then
    echo "dd writes raw bytes over the target file or device|double-check of= points where you mean"
  elif [[ $l =~ ${b}mkfs ]]; then
    echo "formats a disk, erasing it|make sure this is the right device"
  elif [[ $l =~ ${b}(chmod|chown)${s}+([^;&|]*${s})?(-[a-zA-Z]*R[a-zA-Z]*|--recursive)($s|$) ]]; then
    echo "changes permissions on every file below the path|run it on a single file first"
  elif [[ $l =~ ${b}(curl|wget)${s}[^|]*\|${s}*(sudo${s}+)?(ba|z|da)?sh($s|$) ]]; then
    echo "runs code from the internet without letting you read it first|save it to a file, read it, then run it"
  elif [[ $l =~ ${b}git${s}+push${s}([^;&|]*${s})?(--force|--force-with-lease|-f)($s|$) ]]; then
    echo "force-push rewrites the history on GitHub|git pull --rebase, then a normal git push"
  elif [[ $l =~ ${b}git${s}+reset${s}([^;&|]*${s})?--hard ]]; then
    echo "throws away all uncommitted changes|git stash keeps them so you can get them back"
  elif [[ $l =~ ${b}git${s}+clean${s}+-[a-zA-Z]*f ]]; then
    echo "deletes untracked files, including recordings and models git ignores|git clean -n shows what would go"
  elif [[ $l =~ ${b}kill${s}+-(9|KILL)${s}+-1($s|$) || $l =~ ${b}killall${s} ]]; then
    echo "kills every process you own, including Termux itself|nyx coop stops just Nyx"
  elif [[ $l =~ (^|[^>])\>${s}*(~/|\$HOME/)?\.(bashrc|bash_profile|profile)($s|$) ]]; then
    echo "> replaces your shell startup file instead of adding to it|use >> to add a line"
  fi
}

_nyx_guard_ap() {   # the approval queue decides: yes (fingerprint) | hold | no; never logs the command
  printf '%s' "$3" | python "$HOME/nyx_gpu/lib/nyx_approve.py" guard "$1" --what "${2%%|*}"
}
_nyx_guard_drop() { [ -n "$1" ] && history -s "$1"; READLINE_LINE=""; READLINE_POINT=0; _nyx_hd=""; }

_nyx_guard() {
  local line="$READLINE_LINE" hit out="" here=""
  [ -f "$HOME/nyx_gpu/logs/guard.off" ] && return
  local logas=""
  if [ -z "$_nyx_hd" ]; then           # syntax check: bash parses the line without running it
    local text="${_nyx_cont:+$_nyx_cont$'\n'}$line" err o=""
    shopt -q extglob && o="-O extglob"   # parse with the same options as this shell
    err=$(bash $o -n 2>&1 <<< "$text" | grep -m1 -e "syntax error" -e "unexpected EOF")
    case "$err" in
      "") _nyx_cont="" ;;
      *"unexpected end of file"*|*"unexpected EOF"*) _nyx_cont="$text" ;;   # not finished: bash will ask for the rest
      *) _nyx_cont=""; logas="syntax error"
         out="bash cannot run this: ${err#bash: }|nothing has run; fix the typo (press Up after cancelling)" ;;
    esac
  fi
  # Check each line; skip here-document bodies (text being written into a file).
  while IFS= read -r l; do
    if [ -n "$_nyx_hd" ]; then [ "$l" = "$_nyx_hd" ] && _nyx_hd=""; continue; fi
    if [[ $l =~ \<\<-?[[:space:]]*[\'\"]?([A-Za-z_][A-Za-z0-9_]*)[\'\"]? ]]; then here="${BASH_REMATCH[1]}"; fi
    if [ -z "$out" ]; then hit=$(_nyx_guard_rules "$l"); [ -n "$hit" ] && out="$hit"; fi
    [ -n "$here" ] && { _nyx_hd="$here"; here=""; }
  done <<< "$line"
  [ -z "$out" ] && return
  # the animated box (full the first time in a session, quick after that);
  # plain text if it cannot be drawn
  if ! python "$HOME/nyx_gpu/lib/nyx_guard_box.py" ${_nyx_guard_seen:+--fast} "$line" "${out%%|*}" "${out#*|}" 2>/dev/null; then
    local nl=$'\n'
    printf '\r\n\033[1;33mnyx guard\033[0m\n  received: %s\n  risk:     %s\n  safer:    %s\n' "${line//$nl/$nl            }" "${out%%|*}" "${out#*|}"
  fi
  _nyx_guard_seen=1
  local ans; printf '  [y]es (fingerprint) / [h]old / [N]o: '
  read -r -s -n 1 ans </dev/tty            # one key: y asks for your fingerprint, h holds it, anything else refuses
  case "$ans" in
    y|Y) echo "y"
         if _nyx_guard_ap yes "${logas:-$out}" "$line"; then echo "  approved - running it"
         else _nyx_guard_drop "$line"; echo "  not approved - press Up to edit it"; fi ;;
    h|H) echo "h"
         if _nyx_guard_ap hold "${logas:-$out}" "$line"; then _nyx_guard_drop ""; echo "  on hold, encrypted - see: nyx approvals"
         else _nyx_guard_drop "$line"; echo "  not held - press Up to edit it"; fi ;;
    *) _nyx_guard_drop "$line"; echo "n"; echo "  not approved - press Up to edit it"
       ( _nyx_guard_ap no "${logas:-$out}" "$line" >/dev/null 2>&1 & ) ;;
  esac
}

_nyx_guard_reset() { _nyx_cont=""; _nyx_hd=""; }   # each new prompt starts clean (also after Ctrl-C)

if [[ $- == *i* ]]; then
  [[ $PROMPT_COMMAND == *_nyx_guard_reset* ]] || PROMPT_COMMAND="_nyx_guard_reset${PROMPT_COMMAND:+; $PROMPT_COMMAND}"
  bind -x '"\C-x\C-g": _nyx_guard'
  bind '"\C-m": "\C-x\C-g\C-j"'
fi
