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
  pattern='定义在哪|定义在哪个|在哪个文件.{0,12}定义|哪个文件.{0,12}定义|哪里定义|在哪.{0,12}定义|在哪.{0,12}声明|(找|查|定位|看).{0,12}(函数|方法|组件|结构体|接口|符号|变量|常量|类型|hook).{0,8}定义|(找|查|定位).{0,12}(函数|方法|组件|结构体|接口|符号).{0,8}定义|在哪个文件|哪个文件里|哪(一)?行.{0,12}(代码|函数|方法|组件|符号|定义|实现)|(代码|函数|方法|组件|符号|定义|实现).{0,12}哪(一)?行|找一下.{0,30}(代码|函数|方法|组件|文件|符号)|搜一下.{0,30}(代码|函数|方法|组件|文件|符号)|查一下.{0,30}(代码|函数|方法|组件|文件|符号)|搜索.{0,12}(代码|函数|方法|组件|符号)|查找.{0,12}(代码|函数|方法|组件|符号)|定位.{0,12}(函数|方法|组件|符号|文件|代码)|(hook|函数|方法|组件|符号|代码|模块).{0,8}的.{0,2}实现|调用点|调用方|调用链|谁.{0,4}调用|被.{0,12}调用|哪些地方.{0,12}调用|(在哪|哪里).{0,8}(被)?(调用|用到|引用|声明)|(函数|方法|变量|组件|符号|接口|类型|字段|hook).{0,12}(在哪|哪里).{0,8}(被)?(使用|调用|引用|声明)|(查|找).{0,4}(代码|函数|方法|符号|组件).{0,4}引用|引用.{0,8}(在哪|位置|哪些|地方)|实现在哪|实现.{0,12}在哪|在哪.{0,12}实现|找.{0,8}实现|符号名|符号.{0,6}(定义|在哪|位置)|ast-grep|which file.{0,20}(defin|implement|declar)|where.{0,40}(defined|declared|implemented)|who calls?([[:space:]]|$)|find (references|usages|callers|definition|implementation)|callers? of|call sites?|call chain|references? to|usages? of|implementation of .{0,30}(function|method|class|symbol|component)|find.{0,20}(codebase|symbol|function|method|component)|search.{0,20}(codebase|code|symbol|function|method)|locate.{0,15}(symbol|function|method|component|file)'

  grep -Eiq -- "$pattern" <<< "$prompt" || return

  msg='代码检索强制约定：若本会话尚未加载 code-search skill，在执行任何搜索（grep/rg/find/ctags/LSP/Read）之前必须先调用 Skill code-search:code-search 并按其决策表选工具。会话有 LSP 工具且目标为 Go/TS/TSX 时，定义/引用/调用点先用 LSP 工具；TS/TSX 先用 documentSymbol 对任一已存在文件预热（结果为空或只列该文件符号都属正常，不要据此停止），再调用 workspaceSymbol（query 为符号名，filePath/line/character 必填，同一 filePath）；仍为空再重试一次，重试后仍为空按 LSP 不可用处理（客户端会剔除被会话根 gitignore 的路径，空结果不证明不存在）：定义回退 code-search 的 scripts/ctags-def <符号> <仓库>，引用与调用点用以嵌套仓库根为路径的 rg（见 SKILL §4）。没有 LSP 工具、语言不支持或 LSP 不可用时同样兜底。文本搜索用 Bash rg/grep，先计数再分批。'
  msg_json=$(printf '%s' "$msg" | jq -Rs .) || return
  printf '{"hookSpecificOutput":{"hookEventName":"UserPromptSubmit","additionalContext":%s}}' "$msg_json"
}

_main 2>/dev/null || true
