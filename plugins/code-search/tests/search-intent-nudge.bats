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
