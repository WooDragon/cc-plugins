# code-search

Code search & symbol navigation skill for Claude Code — teaches Claude to pick the right tool by search intent instead of reflexively running `grep -r`.

A skill plugin with a small helper script (`skills/code-search/scripts/ctags-def`) and two non-blocking advisory hooks: a UserPromptSubmit search-intent nudge (`hooks/search-intent-nudge.sh`) and a PostToolUse grep-head nudge (`hooks/grep-head-nudge.sh`); set `CODE_SEARCH_NUDGE=0` to disable both. It injects a code-search methodology so any "find this in the codebase" task routes to the right tool with the right strategy.

## Installation

```bash
# From marketplace
claude plugin marketplace add WooDragon/cc-plugins
claude plugin install code-search@cc-plugins
```

## What it does

| Symptom | Tool |
|---------|------|
| Locate an exact name in a known file | **grep**, then read the relevant source; no index required |
| Find a definition once when the symbol name is known but the file is unknown | **scripts/ctags-def**: scans the git file list inside a repository (the working tree outside git) on each call (about 1–2 seconds) and matches the tag name exactly |
| Disambiguate symbol definitions, kinds, or multiline declarations | **scripts/ctags-def**, then verify the source; output is `path:line kind name` |
| Navigate repeatedly across files | **scripts/ctags-def**; no persistent index, tags file, or cache is written |
| Existing LSP tools with Go/TS/TSX files: definitions, references, and call sites | **LSP** preferred first (`workspaceSymbol` / `documentSymbol` / `goToDefinition` / `findReferences`); when a semantic query stays empty after one retry, fall back to **scripts/ctags-def** (definitions) and `rg` rooted at the nested repository root (references and call sites), and fall back the same way when LSP is unavailable |
| Find code matching an **AST structure shape** (imports, calls, JSX nodes, try/catch) | **ast-grep** (`ast-grep run -p`) |
| Find **callers** / reference candidates / plain text | **grep**, then verify the source |
| Resolve precise type-dependent relationships | **LSP/SCIP** (gopls, rust-analyzer, SCIP) |

The skill includes a source example for TSX structure matching with ast-grep and a `scripts/ctags-def` helper for exact tag-name definition lookup. It distinguishes TypeScript, TSX, and JavaScript/JSX parsers. The helper exits 1 on a miss (telling you to fall back to `grep -n`) and 2 on a usage, directory, or ctags environment or execution error (stderr states the cause). Inside a git repository the scan scope is `git ls-files -co --exclude-standard` (tracked plus untracked files not ignored by `.gitignore`), so git ignore rules govern exclusions, and ignored directories that are not themselves git repository roots (for example `.venv/`) are not searched; outside git it falls back to `ctags -R .` with the fixed exclude list `.git`, `.claude`, `.agents`, `node_modules`, `dist`, `build`, `vendor`, `target`, `coverage`, and `*.min.js` (non-git mode only), so those directories such as `.claude` and `.agents` are not searched there. Nested independent git repositories (ignored or untracked by the parent) are scanned through their own git file lists, and their paths carry the directory prefix.

Terminal environments do not provide the native Grep tool by default; use Bash `rg`/`grep` for text search (the native Grep tool also works when a session provides it).

Ctags results provide navigation hints; current source is authoritative. Inside a git repository the helper scans the git file list: tracked and untracked non-ignored files are both searched, and tracked generated files may still appear, while ignored directories such as `.venv/` are excluded by git unless they are themselves git repository roots. Nested independent git repositories (ignored or untracked by the parent) are scanned through their own git file lists, and their paths carry the directory prefix. Outside a git repository the fixed excludes skip `.git`, `.claude`, `.agents`, `node_modules`, `dist`, `build`, `vendor`, `target`, `coverage`, and `*.min.js` (non-git mode only). `DIR` only locates the enclosing git repository: when `DIR` is inside a repository, the whole repository is scanned and `DIR` does not narrow the scope; outside git the scan root is `DIR`'s absolute path. Empty results do not prove absence, and local, filtered, or truncated results do not prove completeness. Return only the paths, types, or source needed for the question. Narrow excessive results before expanding output. Offload unpredictable, broad exploration to a sub-agent when the environment supports isolation; this is not evidence of measured net token savings.

## Triggering

Activation has two layers: the skill's `description` covers code-search and symbol-navigation tasks, and a conditional UserPromptSubmit hook (`hooks/search-intent-nudge.sh`) fires when the prompt matches a code-search intent (definition lookup, callers, references, implementation, "which file", and similar). The hook injects routing advice as `additionalContext` before the model picks a tool; it never blocks a call or changes its input, and it fails open (missing `jq`, malformed payload, or empty prompt exits silently). Set `CODE_SEARCH_NUDGE=0` to disable it. The bundled PostToolUse hook (`hooks/grep-head-nudge.sh`) is also advisory only: it adds a note when a grep-family Bash pipeline ending in `head -N` returns exactly N lines, and it never blocks a call or changes its result.

**Why triggering and blocking do not use blocking hooks.** There is no decidable signal for "this tool call is a code search" — searches run through Grep, Glob, Bash (`grep`/`rg`/`ast-grep`/`find`), and Read interchangeably, and a PreToolUse matcher only sees the tool name, not intent. Gating a high-frequency action would also wreck the workflow. Both hooks therefore only emit `additionalContext`; semantic matching plus the conditional prompt-time nudge leave the judgment to the model that already reads the description every turn.

## Skill: code-search

The plugin bundles one skill (`skills/code-search/SKILL.md`) covering the tool decision tree, intent-based strategy, combination techniques, context economy, and anti-patterns.

## Environment Variables

- `CODE_SEARCH_NUDGE=0` disables both non-blocking hints: the UserPromptSubmit search-intent nudge and the PostToolUse grep-head nudge.

`scripts/ctags-def` requires Universal Ctags with the `json` output feature and `jq`; it exits 2 when either is missing or the feature is unavailable. Both scan modes pass `--links=no`, so symbolic links are not followed and nothing outside the scan root is indexed through a link. Both scan modes also pass `--guess-language-eagerly`, so scripts whose file name maps to no parser (such as extensionless scripts) are identified by content such as the shebang even without the executable bit; without it, Universal Ctags reads the shebang of executable files only.

## Testing

Run the bats suites:

```bash
bats plugins/code-search/tests/
```

Pre-release headless e2e (loads this worktree's plugin via `--plugin-dir`, no cached-plugin change and no release; default model `claude-sonnet-5-5`, override with `--model`):

```bash
python3 plugins/code-search/tests/headless_e2e.py --repo /path/to/repo --symbol GetChannel --file controller/channel.go
```

It checks skill routing, `scripts/ctags-def` usage, the grep-head hint hook, and LSP checks when `--file` is given (`--require-lsp` turns a missing LSP tool into failure). When `--file` is ignored by the `--repo` git root (umbrella layout with a nested repository), the umbrella routing check replaces the LSP routing check and passes when the Skill is invoked and a successful `scripts/ctags-def` result names both the symbol and the `--file` path relative to `--repo`. LSP results are not used there, because the client drops results for paths ignored by the session root.
