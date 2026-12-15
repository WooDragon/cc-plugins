#!/usr/bin/env bats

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
