#!/usr/bin/env bats

SKILL_PATH="$BATS_TEST_DIRNAME/../skills/code-search/SKILL.md"
PLUGIN_PATH="$BATS_TEST_DIRNAME/../.claude-plugin/plugin.json"
PLUGIN_NAME="code-search"
SKILL_NAME="code-search"
BASELINE_DESCRIPTION_BYTES=1125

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

search_mapping_contract() {
  python3 - "$1" <<'PY'
import re
import sys

text = sys.argv[1]
separator = re.compile(r"([，,。；;\n])")
parts = separator.split(text)
segments = [part.strip() for part in parts[::2] if part.strip()]

def has_tool(segment, tool):
    pattern = rf"(?<![A-Za-z0-9_-]){re.escape(tool)}(?![A-Za-z0-9_-])"
    return re.search(pattern, segment, re.IGNORECASE) is not None

def has_definition(segment):
    return re.search(r"定义|找定义|符号定义", segment) is not None

def has_ast_structure(segment):
    return re.search(r"AST.{0,12}(?:结构|语法树)|(?:结构|语法树).{0,12}AST", segment, re.IGNORECASE) is not None

def has_caller_reference_text(segment):
    has_caller = re.search(r"调用点|caller|谁调用|调用", segment, re.IGNORECASE)
    has_reference_or_text = re.search(r"引用|纯文本|文本|字符串", segment)
    return has_caller is not None and has_reference_or_text is not None

def mapped(predicate, tool, candidates=segments):
    return any(predicate(segment) and has_tool(segment, tool) for segment in candidates)

def valid(description):
    clauses = [part.strip() for part in separator.split(description)[::2] if part.strip()]
    return (
        mapped(has_definition, "ctags", clauses)
        and mapped(has_ast_structure, "ast-grep", clauses)
        and mapped(has_caller_reference_text, "grep", clauses)
    )

def token_pattern(tool):
    return re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(tool)}(?![A-Za-z0-9_-])", re.IGNORECASE)

def matching_index(predicate, tool):
    for index in range(0, len(parts), 2):
        if predicate(parts[index]) and has_tool(parts[index], tool):
            return index
    raise SystemExit(f"cannot form mutation for {tool} mapping")

if not valid(text):
    raise SystemExit("description does not bind each search intent to its required tool")
definition_index = matching_index(has_definition, "ctags")
ast_index = matching_index(has_ast_structure, "ast-grep")
swapped_parts = parts.copy()
swapped_parts[definition_index], count = token_pattern("ctags").subn("ast-grep", swapped_parts[definition_index], count=1)
if count != 1:
    raise SystemExit("could not swap definition mapping")
swapped_parts[ast_index], count = token_pattern("ast-grep").subn("ctags", swapped_parts[ast_index], count=1)
if count != 1:
    raise SystemExit("could not swap AST mapping")
if valid("".join(swapped_parts)):
    raise SystemExit("swapped definition/AST mappings were accepted")

caller_index = matching_index(has_caller_reference_text, "grep")
removed_parts = parts.copy()
removed_parts[caller_index], count = token_pattern("grep").subn("", removed_parts[caller_index], count=1)
if count != 1:
    raise SystemExit("could not remove independent grep mapping")
if valid("".join(removed_parts)):
    raise SystemExit("missing independent grep mapping was accepted")
print("correct mappings accepted; swapped and unmapped in-memory copies rejected")
PY
}

# Execute only marked, single-line source examples, never shell text.
source_example_scenario() {
  python3 - "$SKILL_PATH" "$BATS_TEST_TMPDIR" <<'PY'
import json
from pathlib import Path
import shlex
import subprocess
import sys

source = Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()
root = Path(sys.argv[2])
fixture = root / "Component.tsx"
fixture.write_text('''export function SearchPanel() {
  return <Panel active={true} />;
}
// <Panel active={true} />
const text = "<Panel active={true} />";
''', encoding="utf-8")
replacements = {"<file.tsx>": str(fixture)}

def example(marker):
    anchor = "# example: " + marker
    assert source.count(anchor) == 1, f"missing or duplicate source marker: {anchor}"
    command = shlex.split(source[source.index(anchor) + 1])
    return [replacements.get(arg, arg) for arg in command]

def execute(command, expected):
    result = subprocess.run(command, cwd=root, text=True, capture_output=True)
    assert result.returncode == expected, (command, result.returncode, result.stdout, result.stderr)
    return result.stdout

def assert_jsx_match(output):
    matches = json.loads(output)
    assert len(matches) == 1, matches
    match = matches[0]
    assert Path(match["file"]) == fixture, match
    assert match["range"]["start"]["line"] == 1, match
    assert match["text"] == "<Panel active={true} />", match

command = example("tsx-node")
assert command[:2] == ["ast-grep", "run"], command
command += ["--json=compact"]
assert_jsx_match(execute(command, 0))
language = command.index("--lang") + 1
assert command[language] == "tsx", command
mutated = command.copy()
mutated[language] = "typescript"
result = subprocess.run(mutated, cwd=root, text=True, capture_output=True)
assert result.returncode in (0, 1), (mutated, result.stderr)
try:
    assert_jsx_match(result.stdout)
except (AssertionError, json.JSONDecodeError):
    print("source TSX matches only the real node; tsx→typescript mutation rejected")
else:
    raise AssertionError("known wrong TypeScript parser escaped the JSX oracle")
PY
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

@test "description maps definition, AST, and caller/text intents to their tools" {
  local description
  description="$(metadata '.description')"
  assert_contains_all "$description" "调用链" "影响面" "定位实现" "LSP/SCIP"
  run search_mapping_contract "$description"
  if [ "$status" -ne 0 ]; then
    printf '%s\n' "$output" >&2
    return 1
  fi
}

@test "Given a known file and exact name, local text lookup needs no index" {
  run python3 - "$SKILL_PATH" <<'PY'
from pathlib import Path
import sys
text = Path(sys.argv[1]).read_text()
rows = [line for line in text.splitlines() if line.startswith("|")]
assert any("已知文件" in row and "准确名称" in row and "grep" in row for row in rows)
assert any("消歧" in row and "ctags" in row for row in rows)
assert "不要求先建索引" in text
assert "O(1)" not in text
assert "旧式裸 `sg -p` 不对" not in text
PY
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
}

@test "Given an unknown file and exact symbol, scripts/ctags-def looks up the definition" {
  run python3 - "$SKILL_PATH" <<'PY'
from pathlib import Path
import sys
text = Path(sys.argv[1]).read_text()
rows = [line for line in text.splitlines() if line.startswith("|")]
assert any("文件未知" in row and "符号名确定" in row and "scripts/ctags-def" in row
           for row in rows), "missing unknown-file definition route"
assert any("定义消歧" in row and "scripts/ctags-def" in row for row in rows)
assert any("反复跨文件导航" in row and "scripts/ctags-def" in row for row in rows)
assert any("LSP" in row and "Go/TS/TSX" in row and "ctags-def" in row for row in rows), "missing LSP-first route"
assert "未知文件" in text.split("---", 2)[1], "missing description entry"
assert "scripts/ctags-def" in text
assert "tags-build" not in text and "readtags" not in text
assert "先缩范围再建索引" not in text
assert "grep -n" in text
assert ".claude" in text and ".agents" in text
PY
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
}

@test "Given incomplete searches, scope and empty results do not prove absence or completeness" {
  run python3 - "$SKILL_PATH" <<'PY'
from pathlib import Path
import sys
text = Path(sys.argv[1]).read_text()
for boundary in ("tracked", "未跟踪", "已跟踪生成物", "当前源码", "空结果不证明", "截断", "不完整"):
    assert boundary in text, f"missing search boundary: {boundary}"
assert "天然避开" not in text
assert "typescript`，TSX 用 `tsx`，JS/JSX 用 `javascript`" in text
PY
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
}

@test "Given real JSX and lookalike text, the source TSX command matches only the node" {
  command -v ast-grep >/dev/null || skip "ast-grep missing; required acceptance incomplete"
  run source_example_scenario
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [[ "$output" == *"tsx→typescript mutation rejected"* ]]
}

@test "Given empty LSP semantic results, skill falls back to ctags-def and nested-repo-root rg" {
  run python3 - "$SKILL_PATH" <<'PY'
from pathlib import Path
import sys

text = Path(sys.argv[1]).read_text(encoding="utf-8")
section1 = text.split("## §1", 1)[1].split("\n## §2", 1)[0]
assert "重试后仍为空" in section1, "§1 missing retry-then-empty LSP fallback rule"
section4 = text.split("## §4", 1)[1].split("\n## §5", 1)[0]
assert "嵌套仓库根" in section4, "§4 missing nested repository root rg template"
assert "不加 `--no-ignore`：嵌套仓库自身的 ignore 规则已挡住 `node_modules` 等，加了反而引入噪声；不需要 `-g` 排除项。" in section4, "§4 missing --no-ignore rationale sentence"
PY
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
}

@test "Given packaged guidance, versions and short-path descriptions stay synchronized" {
  local marketplace="$BATS_TEST_DIRNAME/../../../.claude-plugin/marketplace.json"
  [ "$(jq -r '.version' "$PLUGIN_PATH")" = "1.2.3" ]
  [ "$(jq -r '.plugins[] | select(.name == "code-search") | .version' "$marketplace")" = "1.2.3" ]
  [ "$(jq -r '.description' "$PLUGIN_PATH")" = "$(jq -r '.plugins[] | select(.name == "code-search") | .description' "$marketplace")" ]
  [[ "$(jq -r '.description' "$PLUGIN_PATH")" == *"ctags definition lookup"* ]]
  run python3 - "$BATS_TEST_DIRNAME/../README.md" "$BATS_TEST_DIRNAME/../../../CLAUDE.md" <<'PY'
from pathlib import Path
import sys
readme = Path(sys.argv[1]).read_text()
overview = Path(sys.argv[2]).read_text().split("### 代码搜索技能\n", 1)[1].split("\n### ", 1)[0]
assert "never grep for definitions" not in readme
assert "known file" in readme and "exact name" in readme
assert any("file is unknown" in row and "scripts/ctags-def" in row for row in readme.splitlines())
assert "readtags" not in readme
assert "tracked" in readme and "untracked" in readme
assert "禁 grep 找定义" not in overview
assert "已知文件" in overview and "grep" in overview
assert any("文件未知" in row and "符号名确定" in row and "scripts/ctags-def" in row
           for row in overview.splitlines())
assert "readtags" not in overview
assert "排除目录" in overview and ".claude" in overview and ".agents" in overview
PY
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
}

@test "Given the bundled hint hook, README and code-search rows of CLAUDE.md do not claim no hooks" {
  run python3 - "$BATS_TEST_DIRNAME/../README.md" "$BATS_TEST_DIRNAME/../../../CLAUDE.md" <<'PY'
from pathlib import Path
import sys

readme = Path(sys.argv[1]).read_text(encoding="utf-8")
ngdtsu = Path(sys.argv[2]).read_text(encoding="utf-8")
forbidden = ("零 hook", "no hooks", "no hook")
code_search_rows = [line for line in ngdtsu.splitlines() if "code-search" in line]
assert "CODE_SEARCH_NUDGE" in readme, "README is missing the hook kill switch"
assert "CODE_SEARCH_NUDGE" in ngdtsu, "CLAUDE.md is missing the hook kill switch"
assert "UserPromptSubmit" in readme, "README is missing the prompt-time nudge hook"
assert "UserPromptSubmit" in ngdtsu, "CLAUDE.md is missing the prompt-time nudge hook"
assert code_search_rows, "CLAUDE.md has no code-search rows"
checks = [("README.md", readme)] + [("CLAUDE.md", row) for row in code_search_rows]
for name, text in checks:
    for phrase in forbidden:
        assert phrase not in text.lower(), f"{name} still claims no hook: {phrase}"
PY
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
}

@test "Given LSP tools, skill routes definitions first to LSP and hooks declare the prompt nudge" {
  run python3 - "$SKILL_PATH" "$BATS_TEST_DIRNAME/../hooks/hooks.json" <<'PY'
from pathlib import Path
import json
import sys

text = Path(sys.argv[1]).read_text(encoding="utf-8")
rows = [line for line in text.splitlines() if line.startswith("|")]
data_rows = [row for row in rows if "---" not in row and not row.startswith("| 意图")]
assert data_rows, "missing decision table rows"
assert "LSP" in data_rows[0] and "Go/TS/TSX" in data_rows[0] and "ctags-def" in data_rows[0], "LSP row is not first"
assert "LSP 优先" in text and "workspaceSymbol" in text and "filePath" in text
assert "server is starting" in text
assert "Bash `rg`/`grep`" in text and "终端环境默认没有 Grep 工具" in text

hooks = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
assert any(
    "search-intent-nudge.sh" in hook.get("command", "")
    for entry in hooks["hooks"]["UserPromptSubmit"]
    for hook in entry["hooks"]
), "missing UserPromptSubmit nudge hook"
assert any(
    entry.get("matcher") == "Bash" and "grep-head-nudge.sh" in hook.get("command", "")
    for entry in hooks["hooks"]["PostToolUse"]
    for hook in entry["hooks"]
), "missing PostToolUse grep-head nudge hook"
PY
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
}
