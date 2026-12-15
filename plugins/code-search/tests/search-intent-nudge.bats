#!/usr/bin/env bats
# BDD tests for search-intent-nudge.sh (UserPromptSubmit hook)
#
# Covers: code-search intent prompts (Chinese/English) inject additionalContext
# naming the skill and LSP priority; non-code prompts and definition-of-concept
# wording stay silent; kill switch; fail-open on malformed JSON / empty prompt;
# hooks.json declares both advisory hooks.

bats_require_minimum_version 1.5.0

HOOK="$BATS_TEST_DIRNAME/../hooks/search-intent-nudge.sh"
HOOKS_JSON="$BATS_TEST_DIRNAME/../hooks/hooks.json"

make_payload() {
  local prompt="$1"
  jq -n --arg p "$prompt" '{hook_event_name:"UserPromptSubmit", prompt:$p}'
}

assert_hit() {
  local prompt="$1" payload ctx
  payload=$(make_payload "$prompt")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  [ "$status" -eq 0 ] || {
    echo "Expected exit 0, got $status"
    echo "stderr: $stderr"
    return 1
  }
  echo "$output" | jq -e '.hookSpecificOutput.hookEventName == "UserPromptSubmit"' >/dev/null
  ctx=$(echo "$output" | jq -r '.hookSpecificOutput.additionalContext')
  [[ "$ctx" == *"code-search:code-search"* ]]
  [[ "$ctx" == *"LSP"* ]]
}

assert_silent() {
  [ "$status" -eq 0 ] || {
    echo "Expected exit 0, got $status"
    echo "stderr: $stderr"
    return 1
  }
  [ -z "$output" ] || {
    echo "Expected empty stdout, got: $output"
    return 1
  }
}

# ============================================================
# Positive: code-search intent prompts
# ============================================================

@test "positive: Chinese definition lookup prompt → nudge JSON" {
  assert_hit "帮我定位这个 Go 仓库里 GetChannel 函数定义在哪个文件哪一行。只查定义位置，不用改代码。"
}

@test "positive: Chinese call-site prompt → nudge JSON" {
  assert_hit "GetChannel 在仓库里有哪些调用点？帮我找一下主要位置。"
}

@test "positive: Chinese component definition prompt → nudge JSON" {
  assert_hit "这个前端仓库里 AboutSettings 组件是在哪个文件里定义的？"
}

@test "positive: Chinese config logic location prompt → nudge JSON" {
  assert_hit "这个项目里配置加载的逻辑在哪个文件？帮我找一下相关代码。"
}

@test "positive: Chinese settings component code prompt → nudge JSON" {
  assert_hit "找一下设置页面相关的组件代码在哪里。"
}

@test "positive: English where-is-defined prompt → nudge JSON" {
  assert_hit "Where is GetChannel defined?"
}

@test "positive: who-calls phrasing with a symbol name → nudge JSON" {
  assert_hit "谁调用了 GetChannel？"
}

@test "positive: where-used phrasing with a symbol name → nudge JSON" {
  assert_hit "GetChannel 在哪里被用到？"
}

@test "positive: English who-calls prompt → nudge JSON" {
  assert_hit "who calls GetChannel"
}

@test "positive: where-declared phrasing with a symbol name → nudge JSON" {
  assert_hit "GetChannel 是在哪里声明的？"
}

@test "positive: implementation lookup for a hook → nudge JSON" {
  assert_hit "帮我查一下 usePermission hook 的实现"
}

@test "positive: bare method-implementation request → nudge JSON" {
  assert_hit "看一下这个方法的实现"
}

@test "positive: 1MB prompt with keyword at the front still nudges → nudge JSON" {
  local payload big_file="$BATS_TEST_TMPDIR/big-prompt.txt"
  # Keyword on line one, then ~1MB of multi-line text: grep -q exits early and the
  # old printf-pipe form hits SIGPIPE. --arg would exceed ARG_MAX here, so use a file.
  { printf '定义在哪\n'; head -c 1048576 /dev/zero | tr '\0' 'a' | fold -w 200; printf '\n'; } > "$big_file"
  payload=$(jq -n --rawfile p "$big_file" '{hook_event_name:"UserPromptSubmit", prompt:$p}')
  run --separate-stderr bash "$HOOK" <<< "$payload"
  [ "$status" -eq 0 ] || { printf 'stderr: %s\n' "$stderr" >&2; return 1; }
  [ -n "$output" ]
  local ctx
  ctx=$(echo "$output" | jq -r '.hookSpecificOutput.additionalContext')
  [[ "$ctx" == *"code-search:code-search"* ]]
}

@test "positive: prompt with quotes, backslash and newline → valid nudge JSON" {
  assert_hit $'定位 "GetChannel" 定义在哪个文件\\哪一行\n第二行'
}

@test "positive: Chinese kind-word where-used question → nudge JSON" {
  assert_hit "这个函数在哪里使用"
}

@test "positive: Chinese 找一下 with kind word, symbol and 定义 → nudge JSON" {
  assert_hit "帮我找一下函数 GetChannel 的定义"
}

@test "positive: empty LSP semantic result routes to ctags-def and nested-repo-root rg" {
  local payload ctx
  payload=$(make_payload "帮我定位这个 Go 仓库里 GetChannel 函数定义在哪个文件哪一行。")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  [ "$status" -eq 0 ] || {
    printf 'Expected exit 0, got %s\nstderr: %s\n' "$status" "$stderr" >&2
    return 1
  }
  ctx=$(echo "$output" | jq -r '.hookSpecificOutput.additionalContext')
  [[ "$ctx" == *"code-search:code-search"* ]]
  [[ "$ctx" == *"LSP"* ]]
  [[ "$ctx" == *"重试后仍为空"* ]] || {
    printf 'missing 重试后仍为空 in injected context: %s\n' "$ctx" >&2
    return 1
  }
  [[ "$ctx" == *"嵌套仓库根"* ]] || {
    printf 'missing 嵌套仓库根 in injected context: %s\n' "$ctx" >&2
    return 1
  }
  [[ "$ctx" != *"不要因一次空结果改用 rg"* ]] || {
    printf 'stale phrase 不要因一次空结果改用 rg still present\n' >&2
    return 1
  }
  [[ "$ctx" != *"未成功前不要用"* ]] || {
    printf 'stale phrase 未成功前不要用 still present: %s\n' "$ctx" >&2
    return 1
  }
  [[ "$ctx" == *"ctags-def"* ]] || {
    printf 'missing ctags-def fallback in injected context: %s\n' "$ctx" >&2
    return 1
  }
}

# ============================================================
# Negative: non-code and definition-of-concept prompts
# ============================================================

@test "negative: greeting → silent" {
  local payload
  payload=$(make_payload "你好")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: translation request → silent" {
  local payload
  payload=$(make_payload "把这段文字翻译成英文。")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: definition-of-concept prompt → silent" {
  local payload
  payload=$(make_payload "解释一下这个概念的定义。")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: concept-definition search phrasing → silent" {
  local payload
  payload=$(make_payload "帮我找一下这个概念的定义")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: English definition-of-done question → silent" {
  local payload
  payload=$(make_payload "What's the definition of done?")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: English nearest-office question → silent" {
  local payload
  payload=$(make_payload "where is the nearest office")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: paper citation lookup → silent" {
  local payload
  payload=$(make_payload "查一下这篇论文的引用")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: poem line question → silent" {
  local payload
  payload=$(make_payload "这首诗哪一行最好")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: code writing request without search intent → silent" {
  local payload
  payload=$(make_payload "帮我写段相关代码")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: restaurant search → silent" {
  local payload
  payload=$(make_payload "找一下附近的餐厅")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: coupon where-used question → silent" {
  local payload
  payload=$(make_payload "这个优惠券在哪里使用")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: card usability question → silent" {
  local payload
  payload=$(make_payload "这张卡在哪里可以使用")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: formula usage-time question → silent" {
  local payload
  payload=$(make_payload "这个公式什么时候被用到")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: non-code search phrasing → silent" {
  local payload
  payload=$(make_payload "搜一下如何实现财务自由")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: generic method-achievement phrasing (financial) → silent" {
  local payload
  payload=$(make_payload "有什么方法实现财务自由")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: generic method-achievement phrasing (diet) → silent" {
  local payload
  payload=$(make_payload "通过什么方法实现减肥目标")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: generic method-achievement phrasing (sleep) → silent" {
  local payload
  payload=$(make_payload "用什么方法实现睡眠改善")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: English who-called non-match → silent" {
  local payload
  payload=$(make_payload "Who called me yesterday?")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: function definition writing request → silent" {
  local payload
  payload=$(make_payload "帮我写一个函数定义")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: human definition question → silent" {
  local payload
  payload=$(make_payload "人类的定义是什么")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: concept-definition lookup phrasing → silent" {
  local payload
  payload=$(make_payload "帮我找一下这类概念的定义")
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

# ============================================================
# Kill switch & fail-open
# ============================================================

@test "kill switch: CODE_SEARCH_NUDGE=0 → silent even on positive prompt" {
  local payload
  payload=$(make_payload "帮我定位这个 Go 仓库里 GetChannel 函数定义在哪个文件哪一行。")
  run --separate-stderr env CODE_SEARCH_NUDGE=0 bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "fail-open: malformed JSON on stdin → exit 0 and silent" {
  run --separate-stderr bash "$HOOK" <<< "not-json{{"
  assert_silent
}

@test "fail-open: empty prompt → exit 0 and silent" {
  local payload
  payload=$(jq -n '{hook_event_name:"UserPromptSubmit", prompt:""}')
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "fail-open: jq missing from PATH → exit 0 and silent" {
  local empty_dir="$BATS_TEST_TMPDIR/empty-bin" payload
  mkdir -p "$empty_dir"
  payload=$(make_payload "帮我定位这个 Go 仓库里 GetChannel 函数定义在哪个文件哪一行。")
  run --separate-stderr env PATH="$empty_dir" "$BASH" "$HOOK" <<< "$payload"
  assert_silent
}

# ============================================================
# hooks.json assembly
# ============================================================

@test "hooks.json declares UserPromptSubmit search-intent nudge and PostToolUse grep-head nudge" {
  run jq -e '
    any(.hooks.UserPromptSubmit[]; any(.hooks[]; .command | contains("search-intent-nudge.sh")))
    and any(.hooks.PostToolUse[]; .matcher == "Bash" and any(.hooks[]; .command | contains("grep-head-nudge.sh")))
  ' "$HOOKS_JSON"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
}
