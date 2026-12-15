#!/usr/bin/env bash
# PostToolUse hook (Bash): when a grep-family pipeline ends in `head -N` /
# `head -n N` and the command's stdout has exactly N lines, inject a note that
# the output may have been cut by head and the total match count is unknown.
#
# Triggers only when ALL hold:
#   (a) tool_input.command, after leading env assignments, starts with
#       grep / rg / ugrep / egrep / fgrep (so a leading ssh stays silent)
#   (b) the last pipe segment is `head -N` or `head -n N` with positive N
#   (c) tool_response stdout (string, or object with string `stdout`) has
#       exactly N lines
#
# Environment variables:
#   CODE_SEARCH_NUDGE=0  — kill switch
#
# Fail-open on ALL anomalies: this hook only ever emits additionalContext,
# never blocks or alters the tool result; any parse error exits 0 silently.
set -euo pipefail

_main() {
  [ "${CODE_SEARCH_NUDGE:-}" = "0" ] && return

  command -v jq >/dev/null 2>&1 || return

  local input command rest first prefix last raw n lines msg msg_json

  input=$(cat)

  command=$(jq -r '
    if (.tool_input | type) == "object" and (.tool_input.command | type) == "string"
    then .tool_input.command else "" end
  ' <<< "$input" 2>/dev/null) || return
  [ -n "$command" ] || return

  # Strip leading env assignments (e.g. `FOO=1 BAR="x y" grep ...`).
  rest="$command"
  local assign_re="^[[:space:]]*[A-Za-z_][A-Za-z0-9_]*=(\"[^\"]*\"|'[^']*'|[^[:space:]]*)[[:space:]]+"
  while [[ "$rest" =~ $assign_re ]]; do
    rest="${rest:${#BASH_REMATCH[0]}}"
  done
  rest="${rest#"${rest%%[![:space:]]*}"}"
  first="${rest%%[[:space:]]*}"
  case "$first" in
    grep|rg|ugrep|egrep|fgrep) ;;
    *) return ;;
  esac

  # Last pipe segment must be `head -N` or `head -n N`.
  prefix="${command%|*}"
  last="${command##*|}"
  case "$prefix" in *"|") return ;; esac
  last="${last#"${last%%[![:space:]]*}"}"
  last="${last%"${last##*[![:space:]]}"}"
  if [[ "$last" =~ ^head[[:space:]]+-n[[:space:]]+([0-9]+)$ ]]; then
    raw="${BASH_REMATCH[1]}"
  elif [[ "$last" =~ ^head[[:space:]]+-([0-9]+)$ ]]; then
    raw="${BASH_REMATCH[1]}"
  else
    return
  fi
  n=$((10#$raw)) || return
  [ "$n" -gt 0 ] || return

  # Line count of tool_response stdout. Unknown response shapes pass through.
  lines=$(jq -r '
    if (.tool_response | type) == "string" then .tool_response
    elif (.tool_response | type) == "object" then
      if (.tool_response.stdout | type) == "string" then .tool_response.stdout
      else null end
    else null end
    | if . == null then ""
      else (split("\n") | if (length > 0 and .[length - 1] == "") then length - 1 else length end) | tostring
      end
  ' <<< "$input" 2>/dev/null) || return
  [ -n "$lines" ] || return
  [ "$lines" = "$n" ] || return

  msg="本次输出恰为 ${n} 行，可能已被 head -${n} 截断；匹配总数未知；若需判断是否覆盖全部匹配，可先用 rg -c、rg -l | wc -l 或 grep -c 统计匹配总数，再分批查看。"
  msg_json=$(printf '%s' "$msg" | jq -Rs .) || return
  printf '{"hookSpecificOutput":{"hookEventName":"PostToolUse","additionalContext":%s}}' "$msg_json"
}

_main 2>/dev/null || true
