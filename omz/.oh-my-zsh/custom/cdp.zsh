cdp() {
  local root=${WORKSPACE_ROOT:-$HOME/Workspace}
  if [[ -z $1 || $1 == */* || $1 == . || $1 == .. ]]; then
    print -u2 "Usage: cdp <project>"
    return 2
  fi
  local -a dirs=($root/*/$1(N/))
  case $#dirs in
    1) cd -- $dirs[1] ;;
    0) print -u2 "cdp: no project named $1 under $root"; return 1 ;;
    *) print -u2 "cdp: $1 matches several projects:"; print -u2 -l -- $dirs; return 1 ;;
  esac
}
