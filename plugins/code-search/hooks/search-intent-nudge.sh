#!/usr/bin/env bash
# UserPromptSubmit hook: when the user prompt looks like a code-search intent
# (find definition, callers, references, implementation, "which file", etc.),
# inject a short routing convention before the model chooses a tool.
#
# Advisory only: emits additionalContext and never blocks or alters input.
# Fail-open on ALL anomalies: missing jq, bad JSON, empty prompt, or any
# parse error exits 0 silently.
#
# Environment variables:
#   CODE_SEARCH_NUDGE=0  — kill switch
set -euo pipefail

_main() {
  [ "${CODE_SEARCH_NUDGE:-}" = "0" ] && return

  command -v jq >/dev/null 2>&1 || return

  local input prompt msg msg_json

  input=$(cat)

  prompt=$(jq -r '
    if (.prompt | type) == "string" then .prompt else "" end
  ' <<< "$input" 2>/dev/null) || return
  [ -n "$prompt" ] || return

  local pattern
  pattern='定义在哪|定义在哪个|在哪个文件.{0,12}定义|哪个文件.{0,12}定义|哪里定义|在哪.{0,12}定义|找.{0,8}定义|查找.{0,8}定义|定位.{0,8}定义|which file.{0,20}defin|where.{0,20}defined|definition of|find.{0,15}definition|调用点|调用方|调用链|callers?|call sites?|call chain|find references|references? of|usages? of|被.{0,12}调用|哪些地方.{0,12}调用|查.{0,4}引用|找.{0,4}引用|被.{0,12}引用|引用.{0,8}(在哪|位置|哪些|地方)|实现在哪|实现.{0,12}在哪|在哪.{0,12}实现|找.{0,8}实现|implementation of|find.{0,15}implementation|相关代码|代码.{0,12}在哪|代码.{0,12}位置|源码.{0,12}在哪|源代码.{0,12}在哪|在哪个文件|哪个文件里|哪一行|找一下.{0,20}(代码|函数|方法|组件|文件|符号)|搜一下.{0,20}(代码|函数|方法|组件|文件|符号)|查一下.{0,20}(代码|函数|方法|组件|文件|符号)|搜索.{0,12}(代码|函数|方法|组件|符号)|查找.{0,12}(代码|函数|方法|组件|符号)|定位.{0,12}(函数|方法|组件|符号|文件|代码)|符号名|符号.{0,6}(定义|在哪|位置)|ast-grep|find.{0,20}(code|symbol|function|method|component|file)|search.{0,20}(codebase|code|symbol|function|method)|locate.{0,15}(symbol|function|method|component|file)|where is'

  printf '%s\n' "$prompt" | grep -Eiq -- "$pattern" || return

  msg='代码检索强制约定：在执行任何搜索（grep/rg/find/ctags/LSP/Read）之前，必须先调用 Skill code-search:code-search 并按其决策表选工具。会话有 LSP 工具且目标为 Go/TS/TSX 时，定义/引用/调用点优先 LSP；否则定义用 code-search 的 scripts/ctags-def <符号> <仓库> 兜底；文本搜索用 Bash rg/grep，先计数再分批。'
  msg_json=$(printf '%s' "$msg" | jq -Rs .) || return
  printf '{"hookSpecificOutput":{"hookEventName":"UserPromptSubmit","additionalContext":%s}}' "$msg_json"
}

_main 2>/dev/null || true
