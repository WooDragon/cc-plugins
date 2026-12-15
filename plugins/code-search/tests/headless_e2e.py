#!/usr/bin/env python3
"""Pre-release headless acceptance for the code-search plugin.

Runs `claude -p` with `--plugin-dir <this worktree's plugins/code-search>` so
the worktree version (inline 1.2.0) is exercised without touching the cached
plugin or publishing a release. Read-only: never writes inside --repo.

Checks:
  1) ctags_routing — Skill code-search invoked, Bash calls scripts/ctags-def
  2) grep_head_nudge — PostToolUse:Bash hook emits the head -1 truncation note
  3) lsp_raw (with --file) — direct LSP documentSymbol call works
  4) lsp_routing (with --file, when LSP is available) — Skill + LSP tool use

Exit code: 0 if every check is PASS or SKIP; 1 if any check is FAIL.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

TIMEOUT_SECONDS = 300


class RunResult:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.stderr: str = ""
        self.error: str = ""
        self.init_tools: list[str] = []
        self.tool_uses: list[dict[str, Any]] = []
        self.tool_results: dict[str, str] = {}
        self.hook_responses: list[dict[str, Any]] = []
        self.events: list[Any] = []

    def tool_input(self, tool_use: dict[str, Any]) -> dict[str, Any]:
        inp = tool_use.get("input")
        return inp if isinstance(inp, dict) else {}

    def skill_uses(self) -> list[dict[str, Any]]:
        return [
            tu for tu in self.tool_uses
            if tu["name"] == "Skill"
            and "code-search" in str(self.tool_input(tu).get("skill", ""))
        ]

    def bash_commands(self) -> list[str]:
        return [
            str(self.tool_input(tu).get("command", ""))
            for tu in self.tool_uses
            if tu["name"] == "Bash"
        ]

    def lsp_uses(self) -> list[dict[str, Any]]:
        return [tu for tu in self.tool_uses if is_lsp_tool_name(tu["name"])]

    def result_for(self, tool_use_id: str) -> str:
        return self.tool_results.get(tool_use_id, "")


def is_lsp_tool_name(name: Any) -> bool:
    text = str(name)
    return text.upper() == "LSP" or text.lower().startswith("lsp")


def has_lsp_tool(tools: list[str]) -> bool:
    return any(is_lsp_tool_name(tool) for tool in tools)


def extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if block.get("type") == "text" and isinstance(block.get("text"), str):
                    parts.append(block["text"])
                elif isinstance(block.get("text"), str):
                    parts.append(block["text"])
                elif isinstance(block.get("content"), (str, list, dict)):
                    parts.append(extract_text(block["content"]))
        return "\n".join(parts)
    if isinstance(content, dict):
        return extract_text(content.get("content", ""))
    return "" if content is None else str(content)


def parse_stream(raw_stdout: str) -> RunResult:
    result = RunResult()
    for line in raw_stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        result.events.append(event)
        etype = event.get("type")

        if etype == "system":
            subtype = event.get("subtype")
            if subtype == "init":
                tools = event.get("tools")
                if isinstance(tools, list):
                    names: list[str] = []
                    for tool in tools:
                        if isinstance(tool, str):
                            names.append(tool)
                        elif isinstance(tool, dict) and tool.get("name"):
                            names.append(str(tool["name"]))
                    if names:
                        result.init_tools = names
            if subtype == "hook_response" or "hook_name" in event:
                stdout = event.get("stdout")
                if stdout is None:
                    stdout = event.get("output", "")
                result.hook_responses.append({
                    "hook_name": str(event.get("hook_name", "")),
                    "stdout": extract_text(stdout),
                    "stderr": extract_text(event.get("stderr", "")),
                    "event": event,
                })

        elif etype == "assistant":
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        result.tool_uses.append({
                            "name": str(block.get("name", "")),
                            "input": block.get("input", {}),
                            "id": str(block.get("id", "")),
                        })

        elif etype == "user":
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        tool_id = str(block.get("tool_use_id", ""))
                        text = extract_text(block.get("content", ""))
                        if tool_id in result.tool_results:
                            result.tool_results[tool_id] += "\n" + text
                        else:
                            result.tool_results[tool_id] = text
    return result


def run_claude(
    prompt: str,
    repo: Path,
    plugin_root: Path,
    allowed_tools: list[str],
    disallowed_tools: list[str] | None,
    model: str | None,
    max_turns: int,
) -> RunResult:
    cmd = [
        "claude",
        "-p",
        prompt,
        "--output-format", "stream-json",
        "--verbose",
        "--include-hook-events",
        "--permission-mode", "dontAsk",
        "--allowedTools", *allowed_tools,
        "--plugin-dir", str(plugin_root),
        "--max-turns", str(max_turns),
    ]
    if disallowed_tools:
        cmd.extend(["--disallowedTools", *disallowed_tools])
    if model:
        cmd.extend(["--model", model])

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(repo),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        result = RunResult()
        result.error = "claude CLI not found on PATH"
        return result
    except subprocess.TimeoutExpired as exc:
        result = RunResult()
        result.error = f"claude timed out after {TIMEOUT_SECONDS}s"
        result.stderr = extract_text(exc.stderr)
        return result

    result = parse_stream(proc.stdout or "")
    result.returncode = proc.returncode
    result.stderr = proc.stderr or ""
    return result


def summarize_tools(result: RunResult) -> str:
    if not result.tool_uses:
        return "no tool_use emitted"
    parts = []
    for tu in result.tool_uses:
        inp = tu["input"]
        if isinstance(inp, dict) and "command" in inp:
            detail = str(inp["command"])[:120]
        elif isinstance(inp, dict) and "skill" in inp:
            detail = str(inp["skill"])
        else:
            detail = ""
        parts.append(tu["name"] + (f"({detail})" if detail else ""))
    return "; ".join(parts)


def report(name: str, status: str, detail: str) -> None:
    print(f"{status} {name}: {detail}")


def check_ctags_routing(args, plugin_root: Path) -> bool:
    prompt = f"帮我定位这个代码仓库里 {args.symbol} 的定义在哪个文件哪一行。"
    result = run_claude(
        prompt, Path(args.repo), plugin_root,
        allowed_tools=["Bash", "Read", "Skill"],
        disallowed_tools=["LSP"],
        model=args.model,
        max_turns=args.max_turns,
    )
    if result.error:
        report("ctags_routing", "FAIL", result.error)
        return False
    skill_ok = bool(result.skill_uses())
    bash_ok = any("ctags-def" in cmd for cmd in result.bash_commands())
    if skill_ok and bash_ok:
        report("ctags_routing", "PASS", "Skill code-search invoked; Bash called ctags-def")
        return True
    reasons = []
    if not skill_ok:
        reasons.append("Skill code-search not invoked")
    if not bash_ok:
        reasons.append("no Bash ctags-def call")
    report("ctags_routing", "FAIL", f"{'; '.join(reasons)}; tools: {summarize_tools(result)}")
    return False


def check_grep_head_nudge(args, plugin_root: Path) -> bool:
    if args.file:
        command = f'grep -n "{args.symbol}" {args.file} | head -1'
    else:
        command = f'grep -rn "{args.symbol}" . | head -1'
    prompt = f"请只执行这一条命令并把输出原样回复，不要执行其他命令：{command}"
    result = run_claude(
        prompt, Path(args.repo), plugin_root,
        allowed_tools=["Bash"],
        disallowed_tools=None,
        model=args.model,
        max_turns=args.max_turns,
    )
    if result.error:
        report("grep_head_nudge", "FAIL", result.error)
        return False
    matched = any(
        hr["hook_name"] == "PostToolUse:Bash"
        and "可能已被 head -1 截断" in hr["stdout"]
        for hr in result.hook_responses
    )
    if matched:
        report("grep_head_nudge", "PASS", "PostToolUse:Bash hook emitted head -1 truncation note")
        return True
    seen = ", ".join(hr["hook_name"] for hr in result.hook_responses) or "none"
    report("grep_head_nudge", "FAIL", f"expected PostToolUse:Bash truncation note; hooks seen: {seen}; tools: {summarize_tools(result)}")
    return False


def check_lsp_raw(args, plugin_root: Path) -> tuple[bool | None, bool]:
    """Return (check_passed_or_none_for_skip, lsp_available)."""
    prompt = (
        f"请使用 LSP 工具（operation documentSymbol）列出文件 {args.file} 的符号，"
        "只要前 3 个符号名。"
    )
    result = run_claude(
        prompt, Path(args.repo), plugin_root,
        allowed_tools=["LSP", "Read"],
        disallowed_tools=None,
        model=args.model,
        max_turns=args.max_turns,
    )
    if result.error:
        report("lsp_raw", "FAIL", result.error)
        return False, False
    available = has_lsp_tool(result.init_tools)
    if not available:
        if args.require_lsp:
            report("lsp_raw", "FAIL", "LSP tool not present in init tools (--require-lsp)")
            return False, False
        report("lsp_raw", "SKIP", "LSP tool not present in init tools")
        return None, False
    uses = result.lsp_uses()
    result_text = "\n".join(result.result_for(tu["id"]) for tu in uses)
    if uses and "Document symbols" in result_text:
        report("lsp_raw", "PASS", "LSP documentSymbol tool_use returned Document symbols")
        return True, True
    if not uses:
        detail = f"no LSP tool_use; tools: {summarize_tools(result)}"
    else:
        detail = "LSP tool_result missing 'Document symbols'"
    report("lsp_raw", "FAIL", detail)
    return False, True


def check_lsp_routing(args, plugin_root: Path) -> bool:
    prompt = f"帮我定位这个代码仓库里 {args.symbol} 的定义在哪个文件哪一行。"
    result = run_claude(
        prompt, Path(args.repo), plugin_root,
        allowed_tools=["Bash", "Read", "LSP", "Skill"],
        disallowed_tools=None,
        model=args.model,
        max_turns=args.max_turns,
    )
    if result.error:
        report("lsp_routing", "FAIL", result.error)
        return False
    skill_ok = bool(result.skill_uses())
    lsp_ok = bool(result.lsp_uses())
    if skill_ok and lsp_ok:
        report("lsp_routing", "PASS", "Skill code-search invoked; LSP tool used")
        return True
    reasons = []
    if not skill_ok:
        reasons.append("Skill code-search not invoked")
    if not lsp_ok:
        reasons.append("LSP tool not used")
    report("lsp_routing", "FAIL", f"{'; '.join(reasons)}; tools: {summarize_tools(result)}")
    return False


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Pre-release headless e2e for the code-search plugin via --plugin-dir "
            "(no cached-plugin change, no release)."
        )
    )
    parser.add_argument("--repo", required=True, help="target git repository path")
    parser.add_argument("--symbol", required=True, help="symbol name present in --repo")
    parser.add_argument(
        "--file", default=None,
        help="repo-relative file containing --symbol (enables LSP checks)",
    )
    parser.add_argument("--model", default=None, help="model passed to claude --model")
    parser.add_argument("--max-turns", type=int, default=8, help="claude --max-turns (default 8)")
    parser.add_argument(
        "--require-lsp", action="store_true",
        help="fail instead of skip when the LSP tool is unavailable",
    )
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        print(f"error: --repo is not a directory: {args.repo}", file=sys.stderr)
        return 2
    if args.file:
        candidate = (repo / args.file).resolve()
        try:
            candidate.relative_to(repo)
        except ValueError:
            print(f"error: --file escapes --repo: {args.file}", file=sys.stderr)
            return 2
        if not candidate.is_file():
            print(f"error: --file not found in repo: {args.file}", file=sys.stderr)
            return 2

    plugin_root = Path(__file__).resolve().parents[1]

    outcomes: list[bool | None] = []
    outcomes.append(check_ctags_routing(args, plugin_root))
    outcomes.append(check_grep_head_nudge(args, plugin_root))

    if args.file:
        lsp_raw_ok, lsp_available = check_lsp_raw(args, plugin_root)
        outcomes.append(lsp_raw_ok)
        if lsp_available:
            outcomes.append(check_lsp_routing(args, plugin_root))
        else:
            report("lsp_routing", "SKIP", "LSP tool not available")

    passed = sum(1 for o in outcomes if o is True)
    failed = sum(1 for o in outcomes if o is False)
    skipped = sum(1 for o in outcomes if o is None)
    print(f"SUMMARY: {passed} pass, {failed} fail, {skipped} skip")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
