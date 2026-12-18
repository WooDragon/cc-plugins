#!/usr/bin/env bats

SKILL_PATH="$BATS_TEST_DIRNAME/../skills/github-collab/SKILL.md"
REFERENCE_DIR="$BATS_TEST_DIRNAME/../skills/github-collab/references"
PLUGIN_PATH="$BATS_TEST_DIRNAME/../.claude-plugin/plugin.json"
PLUGIN_NAME="github-collab"
SKILL_NAME="github-collab"
BASELINE_DESCRIPTION_BYTES=1498
REFERENCE_MODULES=(
  maintainer-workflow.md
  collaborator-workflow.md
  friction-lookup.md
  repo-setup.md
  issue-governance.md
)

read_frontmatter() {
  python3 - "$SKILL_PATH" <<'PY'
from pathlib import Path
import sys

text = Path(sys.argv[1]).read_text(encoding="utf-8")
if not text.startswith("---\n"):
    raise SystemExit("missing frontmatter opener")
frontmatter, separator, _ = text[4:].partition("\n---\n")
if not separator:
    raise SystemExit("missing frontmatter closer")
sys.stdout.write(frontmatter + "\n")
PY
}

metadata() {
  local expression="$1" frontmatter
  frontmatter="$(read_frontmatter)" || return
  printf '%s\n' "$frontmatter" | yq -r "$expression" -
}

description_bytes() {
  python3 -c 'import sys; print(len(sys.stdin.read().strip().encode("utf-8")))' <<<"$1"
}

assert_contains_all() {
  local description="$1" phrase
  shift
  for phrase in "$@"; do
    if [[ "$description" != *"$phrase"* ]]; then
      printf 'description is missing required route category: %s\n' "$phrase" >&2
      return 1
    fi
  done
}

@test "description metadata stays registered and shorter than its baseline" {
  local name description bytes
  name="$(metadata '.name')"
  description="$(metadata '.description')"
  [ "$name" = "$PLUGIN_NAME" ]
  [ "$(metadata '.name | tag')" = "!!str" ]
  [ "$(metadata '.description | tag')" = "!!str" ]
  [ -n "$description" ]

  run jq -e --arg name "$PLUGIN_NAME" --arg skill "./skills/$SKILL_NAME" \
    '.name == $name and .skills == [$skill]' "$PLUGIN_PATH"
  [ "$status" -eq 0 ]

  bytes="$(description_bytes "$description")"
  [ "$bytes" -lt "$BASELINE_DESCRIPTION_BYTES" ]
}

@test "description preserves maintainer and collaborator route categories" {
  local description
  description="$(metadata '.description')"
  assert_contains_all "$description" \
    "管理者" "协作者" "issue" "响应" "合并" "同仓分支" "fork" \
    "权限" "分支保护" "CI" "AI 评审" "pr-review"
  [[ "$description" == *"AI 评审调用使用 pr-review"* ]]
  [[ "$description" == *"approve"* || "$description" == *"审批"* ]]
  [[ "$description" == *"BLOCKED/REVIEW_REQUIRED"* || "$description" == *"卡住"* ]]
}

@test "every reference module exists and is non-empty" {
  local name
  for name in "${REFERENCE_MODULES[@]}"; do
    [ -s "$REFERENCE_DIR/$name" ]
  done
}

@test "SKILL.md routes to every reference module" {
  local name
  for name in "${REFERENCE_MODULES[@]}"; do
    grep -Fq "references/$name" "$SKILL_PATH"
  done
}

@test "issue governance module keeps the verdict contract and stays free of private markers" {
  local module="$REFERENCE_DIR/issue-governance.md" term
  for term in FIXED PARTIAL OPEN STALE completed "not planned" "gh issue close"; do
    grep -Fq -- "$term" "$module"
  done
  run grep -Eiq '/Users/|claude-config|woodragon' "$module"
  [ "$status" -eq 1 ]
}

@test "description advertises issue governance triggers within the byte baseline" {
  local description bytes
  description="$(metadata '.description')"
  assert_contains_all "$description" "issue 治理" "批量清理" "核验关闭"
  bytes="$(description_bytes "$description")"
  [ "$bytes" -lt "$BASELINE_DESCRIPTION_BYTES" ]
}
