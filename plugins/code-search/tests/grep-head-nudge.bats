#!/usr/bin/env bats
# BDD tests for grep-head-nudge.sh (PostToolUse:Bash hook)
#
# Covers: positive nudge injection (both response shapes, and a grep pattern
# containing "ssh" which must not be excluded), output shorter than N, leading
# ssh command, non-grep leading command, non-head last segment, kill switch,
# malformed JSON, and fail-open anomalies.

bats_require_minimum_version 1.5.0

HOOK="$BATS_TEST_DIRNAME/../hooks/grep-head-nudge.sh"

# make_payload <command> <stdout> [object|string] — construct a PostToolUse
# Bash payload. The real host tool_response is an object carrying stdout, stderr,
# interrupted, isImage and noOutputExpected; the hook also accepts a bare string
# and an object with only stdout, which the default shape below uses.
make_payload() {
  local command="$1" stdout="$2" shape="${3:-object}"
  if [ "$shape" = "string" ]; then
    jq -n --arg cmd "$command" --arg out "$stdout" \
      '{hook_event_name:"PostToolUse", tool_name:"Bash", tool_input:{command:$cmd}, tool_response:$out}'
  else
    jq -n --arg cmd "$command" --arg out "$stdout" \
      '{hook_event_name:"PostToolUse", tool_name:"Bash", tool_input:{command:$cmd}, tool_response:{stdout:$out}}'
  fi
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
# Positive
# ============================================================

@test "positive: grep output exactly N lines with last segment head -N → nudge JSON" {
  local payload
  payload=$(make_payload "grep -rn foo . | head -3" $'a\nb\nc\n')
  run --separate-stderr bash "$HOOK" <<< "$payload"
  [ "$status" -eq 0 ]
  [ -z "$stderr" ]
  echo "$output" | jq -e '.hookSpecificOutput.hookEventName == "PostToolUse"' >/dev/null
  local ctx
  ctx=$(echo "$output" | jq -r '.hookSpecificOutput.additionalContext')
  [[ "$ctx" == *"匹配总数未知"* ]]
  [[ "$ctx" == *"head -3"* ]]
  [[ "$ctx" == *"恰为 3 行"* ]]
  [[ "$ctx" == *"可能已被 head -3 截断"* ]]
  [[ "$ctx" != *"其后的匹配未显示"* ]]
}

@test "positive: leading env assignment stripped, head -n N form, string tool_response" {
  local payload
  payload=$(make_payload "FOO=1 BAR=2 rg -n foo . | head -n 2" $'a\nb\n' string)
  run --separate-stderr bash "$HOOK" <<< "$payload"
  [ "$status" -eq 0 ]
  [ -z "$stderr" ]
  local ctx
  ctx=$(echo "$output" | jq -r '.hookSpecificOutput.additionalContext')
  [[ "$ctx" == *"匹配总数未知"* ]]
  [[ "$ctx" == *"head -2"* ]]
}

@test "positive: real host tool_response shape with extra fields → nudge JSON" {
  local payload
  payload=$(jq -n '{hook_event_name:"PostToolUse", tool_name:"Bash", tool_input:{command:"grep -rn foo . | head -3"}, tool_response:{stdout:"a\nb\nc\n", stderr:"", interrupted:false, isImage:false, noOutputExpected:false}}')
  run --separate-stderr bash "$HOOK" <<< "$payload"
  [ "$status" -eq 0 ]
  [ -z "$stderr" ]
  local ctx
  ctx=$(echo "$output" | jq -r '.hookSpecificOutput.additionalContext')
  [[ "$ctx" == *"恰为 3 行"* ]]
}

@test "positive: grep pattern containing ssh (sshd_config) is not excluded → nudge JSON" {
  local payload
  payload=$(make_payload "grep -rn sshd_config . | head -3" $'a\nb\nc\n')
  run --separate-stderr bash "$HOOK" <<< "$payload"
  [ "$status" -eq 0 ]
  [ -z "$stderr" ]
  local ctx
  ctx=$(echo "$output" | jq -r '.hookSpecificOutput.additionalContext')
  [[ "$ctx" == *"head -3"* ]]
  [[ "$ctx" == *"恰为 3 行"* ]]
}

# ============================================================
# Negative
# ============================================================

@test "negative: stdout fewer than N lines → silent" {
  local payload
  payload=$(make_payload "grep -rn foo . | head -3" $'a\nb\n')
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: leading command is ssh with head -N tail, output N lines → silent" {
  local payload
  payload=$(make_payload "ssh host grep -rn foo /srv | head -3" $'a\nb\nc\n')
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: leading command is not grep-family → silent" {
  local payload
  payload=$(make_payload "find . -name foo | head -3" $'a\nb\nc\n')
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "negative: last segment is not head → silent" {
  local payload
  payload=$(make_payload "grep -rn foo . | wc -l" $'3\n')
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}

# ============================================================
# Kill switch & fail-open
# ============================================================

@test "kill switch: CODE_SEARCH_NUDGE=0 → silent even on positive payload" {
  local payload
  payload=$(make_payload "grep -rn foo . | head -3" $'a\nb\nc\n')
  run --separate-stderr env CODE_SEARCH_NUDGE=0 bash "$HOOK" <<< "$payload"
  assert_silent
}

@test "fail-open: malformed JSON on stdin → exit 0 and silent" {
  run --separate-stderr bash "$HOOK" <<< "not-json{{"
  assert_silent
}

@test "fail-open: jq missing from PATH → exit 0 and silent" {
  local empty_dir="$BATS_TEST_TMPDIR/empty-bin" payload
  mkdir -p "$empty_dir"
  payload=$(make_payload "grep -rn foo . | head -3" $'a\nb\nc\n')
  run --separate-stderr env PATH="$empty_dir" "$BASH" "$HOOK" <<< "$payload"
  assert_silent
}

@test "fail-open: unknown tool_response shape → silent" {
  local payload
  payload=$(jq -n '{hook_event_name:"PostToolUse", tool_name:"Bash", tool_input:{command:"grep -rn foo . | head -3"}, tool_response:{other:1}}')
  run --separate-stderr bash "$HOOK" <<< "$payload"
  assert_silent
}
