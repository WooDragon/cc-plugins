#!/usr/bin/env bats

bats_require_minimum_version 1.5.0

HELPER_PATH="$BATS_TEST_DIRNAME/../skills/code-search/scripts/ctags-def"

require_universal_ctags() {
  command -v ctags >/dev/null || skip "ctags missing; required acceptance incomplete"
  ctags --version 2>/dev/null | head -n 1 | grep -q '^Universal Ctags' \
    || skip "Universal Ctags missing; required acceptance incomplete"
}

setup() {
  REPO="$BATS_TEST_TMPDIR/repo"
  mkdir -p "$REPO/src" "$REPO/.claude/worktrees/x/src" "$REPO/.agents/h"
  printf 'func FindThing() {}\n' > "$REPO/src/a.go"
  printf 'func FindThing() {}\n' > "$REPO/.claude/worktrees/x/src/a.go"
  printf '#!/bin/sh\nFindThing() { :; }\n' > "$REPO/.agents/h/probe.sh"
  printf '## FindThing\n' > "$REPO/README.md"
  printf '.claude/\n.agents/\n' > "$REPO/.gitignore"
  git -C "$REPO" init -q
  git -C "$REPO" add -A
  git -C "$REPO" -c user.name=test -c user.email=test@example.com commit -qm init
}

@test "ctags-def is executable and ships inside the skill directory" {
  [ -f "$HELPER_PATH" ]
  [ -x "$HELPER_PATH" ]
}

@test "Given a git repo with decoys, ctags-def returns only the real definition" {
  require_universal_ctags
  run "$HELPER_PATH" FindThing "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
}

@test "Given an absent symbol, ctags-def exits 1 and reports a miss" {
  require_universal_ctags
  run "$HELPER_PATH" NotDefinedAnywhere "$REPO"
  [ "$status" -eq 1 ]
  [[ "$output" == *"未命中"* ]]
  [[ "$output" == *"仓库内扫描范围：git 文件列表（含嵌套独立仓库，各按其自身的忽略规则）"* ]]
  [[ "$output" == *".claude"* && "$output" == *".agents"* ]]
  [[ "$output" == *"grep -n"* ]]
}

@test "Given a subdirectory argument, ctags-def still locates the repository root" {
  require_universal_ctags
  run "$HELPER_PATH" FindThing "$REPO/src"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
}

@test "Running ctags-def from a subdirectory still locates the repository root" {
  require_universal_ctags
  cd "$REPO/src"
  run "$HELPER_PATH" FindThing
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
}

@test "Running ctags-def leaves no new files in the repository" {
  require_universal_ctags
  run "$HELPER_PATH" FindThing "$REPO"
  [ "$status" -eq 0 ]
  run git -C "$REPO" status --porcelain
  [ "$status" -eq 0 ]
  [ -z "$output" ]
  [ ! -e "$REPO/tags" ]
}

@test "Given a non-git directory, ctags-def falls back to its absolute path as root" {
  require_universal_ctags
  local plain="$BATS_TEST_TMPDIR/plain"
  mkdir -p "$plain/src"
  printf 'func FindThing() {}\n' > "$plain/src/a.go"
  run "$HELPER_PATH" FindThing "$plain"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
}

@test "Given a non-git directory with decoys under .claude, ctags-def excludes them" {
  require_universal_ctags
  local plain="$BATS_TEST_TMPDIR/plain-decoy"
  mkdir -p "$plain/src" "$plain/.claude/worktrees/x/src" "$plain/.agents/h"
  printf 'func FindThing() {}\n' > "$plain/src/a.go"
  printf 'func FindThing() {}\n' > "$plain/.claude/worktrees/x/src/a.go"
  printf '#!/bin/sh\nFindThing() { :; }\n' > "$plain/.agents/h/probe.sh"
  run "$HELPER_PATH" FindThing "$plain"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
}

@test "Given only a non-Universal ctags on PATH, ctags-def exits 2" {
  local fake="$BATS_TEST_TMPDIR/fake-bin"
  mkdir -p "$fake"
  cat > "$fake/ctags" <<'EOF'
#!/bin/sh
if [ "$1" = "--version" ]; then
  echo "Exuberant Ctags 5.8"
  exit 0
fi
exit 1
EOF
  chmod +x "$fake/ctags"

  local safe_path="" tool dir
  for tool in bash awk git env head grep; do
    dir="$(command -v "$tool" 2>/dev/null)" || continue
    safe_path="${safe_path:+$safe_path:}$(dirname "$dir")"
  done
  run env PATH="$fake:$safe_path" "$HELPER_PATH" FindThing "$REPO"
  [ "$status" -eq 2 ]
  [[ "$output" == *"Universal Ctags"* ]]
}

@test "Given TSX source, ctags-def finds the function through the TypeScript mapping" {
  require_universal_ctags
  printf 'export function PanelThing() {\n  return 1;\n}\n' > "$REPO/src/b.tsx"
  run "$HELPER_PATH" PanelThing "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/b.tsx:1 function PanelThing" ]
}

@test "Given a repository subdirectory argument, DIR only locates the repository" {
  require_universal_ctags
  mkdir -p "$REPO/other"
  run "$HELPER_PATH" FindThing "$REPO/other"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
}

@test "Given an untracked but non-ignored file in a git repo, ctags-def finds its symbol" {
  require_universal_ctags
  printf 'func UntrackedThing() {}\n' > "$REPO/src/untracked.go"
  run "$HELPER_PATH" UntrackedThing "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/untracked.go:1 func UntrackedThing" ]
}

@test "Given a gitignored .venv directory, ctags-def does not return its same-name symbol" {
  require_universal_ctags
  printf '.venv/\n' >> "$REPO/.gitignore"
  mkdir -p "$REPO/.venv/lib"
  printf 'func FindThing() {}\n' > "$REPO/.venv/lib/a.go"
  run "$HELPER_PATH" FindThing "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
}

@test "Given a repository root named .claude, ctags-def still finds the real definition" {
  require_universal_ctags
  local root="$BATS_TEST_TMPDIR/.claude"
  mkdir -p "$root/src"
  printf 'func FindThing() {}\n' > "$root/src/a.go"
  git -C "$root" init -q
  run "$HELPER_PATH" FindThing "$root"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
}

@test "Given a repository root named build, ctags-def still finds the real definition" {
  require_universal_ctags
  local root="$BATS_TEST_TMPDIR/build"
  mkdir -p "$root/src"
  printf 'func FindThing() {}\n' > "$root/src/a.go"
  git -C "$root" init -q
  run "$HELPER_PATH" FindThing "$root"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
}

@test "Given a path with spaces, ctags-def prints the complete relative path" {
  require_universal_ctags
  local root="$BATS_TEST_TMPDIR/my repo"
  mkdir -p "$root/src"
  printf 'func FindThing() {}\n' > "$root/src/my file.go"
  git -C "$root" init -q
  run "$HELPER_PATH" FindThing "$root"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/my file.go:1 func FindThing" ]
}

@test "Given a non-ASCII file name in a git repo, ctags-def still finds the symbol" {
  require_universal_ctags
  printf 'func UnicodeThing() {}\n' > "$REPO/src/中文.go"
  run "$HELPER_PATH" UnicodeThing "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/中文.go:1 func UnicodeThing" ]
}

@test "Given a tab-indented Go interface method and struct field, ctags-def reports methodSpec and member" {
  require_universal_ctags
  printf 'package main\n\ntype I interface {\n\tFoo(x int) error\n}\n\ntype S struct {\n\tBar int\n}\n' > "$REPO/src/i.go"
  run "$HELPER_PATH" Foo "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/i.go:4 methodSpec Foo" ]
  run "$HELPER_PATH" Bar "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/i.go:8 member Bar" ]
}

@test "Given an extensionless non-executable shebang bash script in a git repo, ctags-def finds its function" {
  require_universal_ctags
  mkdir -p "$REPO/ops/bin"
  printf '#!/usr/bin/env bash\ncheck_port() {\n  :\n}\n' > "$REPO/ops/bin/healthcheck"
  chmod 644 "$REPO/ops/bin/healthcheck"
  run "$HELPER_PATH" check_port "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "ops/bin/healthcheck:2 function check_port" ]
}

@test "Given an extensionless non-executable shebang bash script in a non-git directory, ctags-def finds its function" {
  require_universal_ctags
  local plain="$BATS_TEST_TMPDIR/plain-shebang"
  mkdir -p "$plain/bin"
  printf '#!/usr/bin/env bash\ncheck_port() {\n  :\n}\n' > "$plain/bin/healthcheck"
  chmod 644 "$plain/bin/healthcheck"
  run "$HELPER_PATH" check_port "$plain"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "bin/healthcheck:2 function check_port" ]
}

@test "Given a symlink to a directory outside a non-git root, ctags-def ignores the target" {
  require_universal_ctags
  local plain="$BATS_TEST_TMPDIR/plain-link"
  mkdir -p "$plain/src" "$BATS_TEST_TMPDIR/ext"
  printf 'func FindThing() {}\n' > "$plain/src/a.go"
  printf 'func FindThing() {}\n' > "$BATS_TEST_TMPDIR/ext/decoy.go"
  ln -s "$BATS_TEST_TMPDIR/ext" "$plain/src/linked"
  run "$HELPER_PATH" FindThing "$plain"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
}

@test "Given a symlink to a directory outside a git repo, ctags-def ignores the target in git mode" {
  require_universal_ctags
  mkdir -p "$BATS_TEST_TMPDIR/ext-git"
  printf 'func FindThing() {}\n' > "$BATS_TEST_TMPDIR/ext-git/decoy.go"
  ln -s "$BATS_TEST_TMPDIR/ext-git" "$REPO/src/linked"
  run "$HELPER_PATH" FindThing "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
}

@test "Given a symlink to a file outside a git repo, ctags-def ignores the target in git mode" {
  require_universal_ctags
  printf 'package y\nfunc OutsideThing() {}\n' > "$BATS_TEST_TMPDIR/outside.go"
  ln -s "$BATS_TEST_TMPDIR/outside.go" "$REPO/src/linked.go"
  git -C "$REPO" add -A
  git -C "$REPO" -c user.name=test -c user.email=test@example.com commit -qm link
  run "$HELPER_PATH" OutsideThing "$REPO"
  [ "$status" -eq 1 ]
}

@test "Given jq missing from PATH, ctags-def exits 2 and names jq" {
  local fake="$BATS_TEST_TMPDIR/no-jq-bin"
  mkdir -p "$fake"
  printf '#!/bin/sh\necho "Universal Ctags fake"\n' > "$fake/ctags"
  chmod +x "$fake/ctags"
  ln -s "$(command -v head)" "$fake/head"
  ln -s "$(command -v grep)" "$fake/grep"
  run env PATH="$fake" "$BASH" "$HELPER_PATH" FindThing "$REPO"
  [ "$status" -eq 2 ]
  [[ "$output" == *"jq"* ]]
}

@test "Given a parent repo ignoring an independent nested repo, ctags-def scans the nested repo" {
  require_universal_ctags
  printf 'child/\n' >> "$REPO/.gitignore"
  mkdir -p "$REPO/child/src"
  printf 'export function zzNested() {}\n' > "$REPO/child/src/a.ts"
  git -C "$REPO/child" init -q
  run "$HELPER_PATH" zzNested "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "child/src/a.ts:1 function zzNested" ]
}

@test "Given an untracked independent nested repo, ctags-def scans the nested repo" {
  require_universal_ctags
  mkdir -p "$REPO/child/src"
  printf 'export function zzNested() {}\n' > "$REPO/child/src/a.ts"
  git -C "$REPO/child" init -q
  run "$HELPER_PATH" zzNested "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "child/src/a.ts:1 function zzNested" ]
}

@test "Given an ignored .venv containing an independent repo below it, ctags-def does not scan it" {
  require_universal_ctags
  printf '.venv/\n' >> "$REPO/.gitignore"
  mkdir -p "$REPO/.venv/lib/pkg"
  printf 'export function zzVenv() {}\n' > "$REPO/.venv/lib/pkg/a.ts"
  git -C "$REPO/.venv/lib/pkg" init -q
  run "$HELPER_PATH" zzVenv "$REPO"
  [ "$status" -eq 1 ]
  [[ "$output" == *"未命中"* ]]
}

@test "Given two-level nested independent repos, ctags-def returns the prefixed path" {
  require_universal_ctags
  printf 'a/\n' >> "$REPO/.gitignore"
  mkdir -p "$REPO/a/b"
  printf 'b/\n' > "$REPO/a/.gitignore"
  git -C "$REPO/a" init -q
  printf 'func zzDeep() {}\n' > "$REPO/a/b/x.go"
  git -C "$REPO/a/b" init -q
  run "$HELPER_PATH" zzDeep "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "a/b/x.go:1 func zzDeep" ]
}

@test "Given a nested repo whose own .gitignore ignores a directory, ctags-def respects it" {
  require_universal_ctags
  printf 'child/\n' >> "$REPO/.gitignore"
  mkdir -p "$REPO/child/src" "$REPO/child/build"
  printf 'build/\n' > "$REPO/child/.gitignore"
  printf 'export function zzBuild() {}\n' > "$REPO/child/build/x.ts"
  printf 'export function zzKept() {}\n' > "$REPO/child/src/a.ts"
  git -C "$REPO/child" init -q
  run "$HELPER_PATH" zzBuild "$REPO"
  [ "$status" -eq 1 ]
  [[ "$output" == *"未命中"* ]]
  run "$HELPER_PATH" zzKept "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "child/src/a.ts:1 function zzKept" ]
}

@test "Given a git worktree inside the parent repo, ctags-def scans the symbol once" {
  require_universal_ctags
  printf 'export function zzWorktree() {}\n' > "$REPO/src/wt.ts"
  git -C "$REPO" add -A
  git -C "$REPO" -c user.name=test -c user.email=test@example.com commit -qm wt
  git -C "$REPO" worktree add -q "$REPO/wt" HEAD
  run "$HELPER_PATH" zzWorktree "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/wt.ts:1 function zzWorktree" ]
}

@test "Given a symlink to an outside independent repo, ctags-def does not scan it" {
  require_universal_ctags
  local ext="$BATS_TEST_TMPDIR/ext-nested"
  mkdir -p "$ext/src"
  printf 'export function zzLinked() {}\n' > "$ext/src/a.ts"
  git -C "$ext" init -q
  ln -s "$ext" "$REPO/linked"
  run "$HELPER_PATH" zzLinked "$REPO"
  [ "$status" -eq 1 ]
  [[ "$output" == *"未命中"* ]]
}

@test "Given a nested repo with a broken .git file, ctags-def warns and returns parent results" {
  require_universal_ctags
  # Git lists broken/src/a.go as a parent file unless broken/ is ignored as a candidate directory.
  printf 'broken/\n' >> "$REPO/.gitignore"
  mkdir -p "$REPO/broken/src"
  printf 'gitdir: %s\n' "$BATS_TEST_TMPDIR/nonexistent" > "$REPO/broken/.git"
  printf 'func FindThing() {}\n' > "$REPO/broken/src/a.go"
  run --separate-stderr "$HELPER_PATH" FindThing "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
  [[ "$stderr" == *"跳过无法读取的嵌套仓库: broken"* ]]
}

@test "Given nested repos with spaces and non-ASCII names, ctags-def keeps prefixed paths" {
  require_universal_ctags
  mkdir -p "$REPO/my child/src" "$REPO/子仓/src"
  printf 'export function zzPfx() {}\n' > "$REPO/my child/src/a.ts"
  printf 'export function zzPfx() {}\n' > "$REPO/子仓/src/a.ts"
  git -C "$REPO/my child" init -q
  git -C "$REPO/子仓" init -q
  run "$HELPER_PATH" zzPfx "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = $'my child/src/a.ts:1 function zzPfx\n子仓/src/a.ts:1 function zzPfx' ]
}

@test "Given DIR inside a nested repo, ctags-def scans only that nested repo" {
  require_universal_ctags
  printf 'child/\n' >> "$REPO/.gitignore"
  mkdir -p "$REPO/child/src"
  printf 'func FindThing() {}\n' > "$REPO/child/src/a.go"
  git -C "$REPO/child" init -q
  run "$HELPER_PATH" FindThing "$REPO/child/src"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
}

@test "Given a gitlink entry in the parent index, ctags-def still returns matches" {
  require_universal_ctags
  git -C "$REPO" update-index --add --cacheinfo 160000,0123456789abcdef0123456789abcdef01234567,sub
  run "$HELPER_PATH" FindThing "$REPO"
  [ "$status" -ne 2 ]
  [ "$output" = "src/a.go:1 func FindThing" ]
}

@test "Given a nested repo with a corrupt index, ctags-def warns and returns parent results" {
  require_universal_ctags
  printf 'child/\n' >> "$REPO/.gitignore"
  mkdir -p "$REPO/child/src"
  printf 'export function zzCorruptIndex() {}\n' > "$REPO/child/src/a.ts"
  git -C "$REPO/child" init -q
  git -C "$REPO/child" add -A
  git -C "$REPO/child" -c user.name=test -c user.email=test@example.com commit -qm init
  printf 'garbage\n' > "$REPO/child/.git/index"
  run --separate-stderr "$HELPER_PATH" FindThing "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "src/a.go:1 func FindThing" ]
  [[ "$stderr" == *"跳过无法读取的嵌套仓库: child"* ]]
}

@test "Given a linked worktree inside a nested repo, ctags-def scans its files once" {
  require_universal_ctags
  printf 'child/\n' >> "$REPO/.gitignore"
  mkdir -p "$REPO/child/src"
  printf 'export function zzChildWt() {}\n' > "$REPO/child/src/wt.ts"
  git -C "$REPO/child" init -q
  git -C "$REPO/child" add -A
  git -C "$REPO/child" -c user.name=test -c user.email=test@example.com commit -qm init
  git -C "$REPO/child" worktree add -q "$REPO/child/wt" HEAD
  run "$HELPER_PATH" zzChildWt "$REPO"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output" >&2; return 1; }
  [ "$output" = "child/src/wt.ts:1 function zzChildWt" ] || { printf '%s\n' "$output" >&2; return 1; }
}
