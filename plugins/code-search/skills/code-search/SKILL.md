---
name: code-search
description: |
  当用户要在代码库中查找、定位或搜索代码时先用本 skill：找定义、找 caller/调用点、查引用、追调用链、定位实现、定位依赖影响面、在陌生仓库找相关代码、AST 结构匹配、复杂导航升级 LSP/SCIP。代码搜索与符号导航（code search/navigation）：未知文件找定义或定义消歧用 ctags，AST 结构匹配用 ast-grep，调用点／引用及文本搜索用 grep。会话已有 LSP 工具且语言为 Go/TS/TSX 时，定义、引用与调用点优先 LSP。先按模块/路径线索缩范围，必要时文本筛候选文件；已知文件和准确名称可直接局部文本定位，具体工具选择按正文决策表执行。
---

# 代码搜索

按已知信息与检索意图选择工具，先缩小范围，再读取必要源码。

## §1 决策表（意图 → 工具）

**LSP 优先**：会话工具列表中存在 `LSP` 工具且目标语言为 Go/TS/TSX 时，找定义、查引用或调用点先用 LSP（`workspaceSymbol` 定位符号，或 `documentSymbol` 后 `goToDefinition` / `findReferences`）；不要先用 `scripts/ctags-def` 或 `rg`/`grep`。LSP 的 `filePath`、`line`、`character` 是必填项：`workspaceSymbol` 用 `query` 配仓库内任一存在的文件（line 1, character 1），`goToDefinition`/`findReferences` 用 `workspaceSymbol`/`documentSymbol` 给出的位置。TypeScript/TSX 用 `workspaceSymbol` 前先对任一存在的 `.ts`/`.tsx` 文件（可直接用你想用的 filePath）执行一次 `documentSymbol` 预热（它可能返回 `No symbols found in document` 或只列出该文件符号、不含目标，均属正常，不要据此停止）；随后用同一 filePath（line 1, character 1）调用 `workspaceSymbol` 查询目标符号（`query` 必填）；冷启动首次 `workspaceSymbol` 仍可能返回 `No symbols found in workspace ... not finished indexing`，此时重试一次；不要因一次空结果放弃 LSP 改走 ctags-def/rg。LSP 语义查询（`workspaceSymbol`、`findReferences`、`goToDefinition`、`goToImplementation`）重试后仍为空，按 LSP 不可用处理（客户端会剔除被会话根 gitignore 的路径，空结果不证明符号不存在）。LSP 返回 "server is starting" 时稍等后重试一次。仅当会话没有 LSP 工具、语言不支持、LSP 不可用或 LSP 语义查询重试后仍为空时，才用下表的 `scripts/ctags-def` 与 grep 兜底：定义用 `scripts/ctags-def`，引用与调用点用以嵌套仓库根为路径的 `rg`（见 §4）。回退命中后可对命中文件执行 `documentSymbol` 核对位置（`documentSymbol` 不受该过滤），答复中说明结果来自 ctags/rg。

| 意图 | 工具 | 定位方式 |
|------|------|----------|
| 会话中有 `LSP` 工具且语言为 Go/TS/TSX，查定义、引用或调用点 | **LSP** | 优选 `workspaceSymbol` / `documentSymbol` / `goToDefinition` / `findReferences`；LSP 不可用时回退 `scripts/ctags-def` 与 grep |
| 已知文件和准确名称，只需定位 | **grep** | 在该文件搜索，再局部 Read；不要求先建索引 |
| 文件未知、符号名确定，查找一次定义 | **scripts/ctags-def** | `scripts/ctags-def <符号> [目录]`；目录默认当前目录，仅用于定位所属 git 仓库（在仓库内时扫描整个仓库，不收窄范围），每次现扫 |
| 定义消歧：区分类别、同名符号或跨行声明 | **scripts/ctags-def** | 返回 `路径:行号 kind 名字`，结合路径、kind 与源码消歧 |
| 反复跨文件导航 | **scripts/ctags-def** | 每次现扫（约 1–2 秒），不写 tags 或缓存文件 |
| 找符合 AST（抽象语法树）结构的代码，如 import、调用形态、JSX 节点、try/catch | **ast-grep** | `ast-grep run -p '<pattern>' --lang <lang> <path>` |
| 找 caller 调用点、引用候选或纯文本 | **grep** | 用名称和路径缩小候选范围，再核对源码 |

`scripts/ctags-def` 路径相对本 skill 目录。文本命中是定位线索，不等于语法结构或完整调用图。需要结构匹配时应使用 ast-grep；需要定义消歧时应使用 ctags。

## §2 ctags —— 符号定义定位（无 LSP 或语言不支持时的兜底）

会话没有 LSP 工具或语言不在 Go/TS/TSX 时，用本 skill 目录下的 `scripts/ctags-def` 定位符号定义：

```bash
scripts/ctags-def '<symbol>' '<dir>'
```

`<dir>` 可省略，默认当前目录。脚本要求带 **json** 输出特性的 **Universal Ctags** 与 **jq**（旧式 exuberant-ctags、未安装 ctags、缺少 json 特性或缺少 jq 时退出码 2）。每次调用现跑扫描（约 1–2 秒；标签经 JSON 输出由 jq 解析），不写 tags 或任何索引、缓存文件。

- 输出每行 `相对仓库根的路径:行号 kind 名字`，按 tag 名精确匹配。仓库根由 `git -C <dir> rev-parse --show-toplevel` 确定；`<dir>` 只用于定位所属仓库——在 git 仓库内时从仓库根扫描整个仓库，不按 `<dir>` 收窄；不在 git 仓库内时以 `<dir>` 的绝对路径为根扫描。
- 仓库内扫描范围：`git -C <root> ls-files -co --exclude-standard`（已跟踪与未被 `.gitignore` 忽略的未跟踪文件），由 git 忽略规则决定；不传额外排除表，被 git 忽略且不是仓库根的目录（如 `.venv/`）不会被搜到。被父仓库忽略或未跟踪的嵌套独立 git 仓库，按其自身的 git 文件列表纳入，路径带目录前缀；符号链接一律不纳入，仓库根不是自身的目录不纳入。
- 非仓库目录回退：`ctags -R .` 加回退模式专用的固定排除表 `.git`、`.claude`、`.agents`、`node_modules`、`dist`、`build`、`vendor`、`target`、`coverage` 与 `*.min.js`；这些目录和文件里的同名符号不会被搜到，需要时可回退 `grep -n`。
- 两种模式都关闭 Markdown、HTML、JSON、AsciiDoc、Make、Yaml、XML 解析。
- 两种模式都传 `--links=no`：不跟随符号链接，链接指向的目录外文件不会被索引。
- 两种模式都传 `--guess-language-eagerly`：文件名未映射到解析器（如无扩展名）且没有可执行位的脚本，也会按 shebang 等内容识别解析；不传时 Universal Ctags 只对可执行文件检查 shebang，这类脚本会被漏掉。
- 仓库内按 git 文件列表扫描：tracked 与未跟踪的新源码都会命中（未跟踪文件须未被忽略），已跟踪生成物也可能出现。
- 退出码：0 有命中；1 未命中（stderr 说明未命中并列出排除项，提示回退 `grep -n`）；2 用法、目录、ctags/jq 环境或执行错误（stderr 说明原因）。
- ctags 结果只是定位线索，应以 Read 核对当前源码为准。未命中时回退 `grep -n`。
- 同名符号结合路径、kind 与源码消歧；不同语言的 kind 含义可能不同。
- `.tsx` 已并入 TypeScript 映射，无需手动配置 langmap。

## §3 ast-grep —— AST 结构匹配

TypeScript 用 `typescript`，TSX 用 `tsx`，JS/JSX 用 `javascript`。示例统一使用 `ast-grep run`；命令别名为 `sg`。pattern 应是目标语言中合法的语法片段，元变量 `$VAR` 表示单节点，`$$$` 表示多节点序列。

```bash
# example: tsx-node
ast-grep run -p '<Panel $$$ />' --lang tsx '<file.tsx>'
# TypeScript 调用与类结构
ast-grep run -p 'await fetch($$$)' --lang typescript '<path>'
ast-grep run -p 'class $X extends $BASE { $$$ }' --lang typescript '<path>'
# JavaScript / JSX 的 try/catch
ast-grep run -p 'try { $$$ } catch ($E) { $$$ }' --lang javascript '<path>'
# Go 错误检查
ast-grep run -p 'if $ERR != nil { $$$ }' --lang go '<path>'
```

JSX 示例匹配真实节点，而非注释或字符串中的同形文本。其他语言值包括 `python`、`rust`、`bash`。批量规则扫描用 `ast-grep scan -r rule.yml <path>`。结构化改写用 `--rewrite '<new>'`；`-U` / `--update-all` 才写回文件，默认仅打印 diff。

## §4 grep —— 文本定位与调用点候选

已知文件和准确名称时，直接用 Bash `rg`/`grep` 局部定位，再用 Read 核对，不以没有 tags 为前提。用 `--glob`/`--include` 限路径、`-t` 限语言、`-A/-B/-C` 获取必要上下文。若会话确实提供原生 Grep 工具，可用其 `glob`/`type`/`-A/-B/-C`；终端环境默认没有 Grep 工具，Bash `rg`/`grep` 是常规路径。

命中规模未知时，先计数再决定展示方式：`rg -c <pattern>` 或 `grep -c` 给出每文件匹配行数，`rg -l <pattern> | wc -l` 给出文件数；会话有 Grep 工具时也可用 `output_mode: count`。总数超过一屏（约 50 行）时，按子目录或 `--glob` 分批查看，不一次拉取全部内容。限 `--glob` 前应先无过滤计数一次，避免漏掉非预期扩展名的文件（如 `.tsx` 与 `.ts`）。

caller、引用、字符串、配置值与日志可按文本搜索。文本结果不能证明类型、多态或动态调用关系。

**嵌套独立仓库（umbrella 根）**：目标文件被会话根 `.gitignore` 忽略、位于嵌套独立 git 仓库时，LSP 语义查询（`workspaceSymbol`/`findReferences`/`goToDefinition`/`goToImplementation`）重试后仍为空按 LSP 不可用处理（客户端会剔除被会话根 gitignore 的路径，空结果不证明不存在）。此时用以嵌套仓库根为路径参数的 `rg`：

1. 命中文件取自 `scripts/ctags-def` 的输出（路径相对其所属仓库根，需拼上该根的绝对路径）；`git -C <命中文件所在目录> rev-parse --show-toplevel` 取嵌套仓库根；
2. `rg -n -w '<符号>' '<嵌套仓库根>'`；命中规模未知时先用 `rg -c -w '<符号>' '<嵌套仓库根>'` 计数（沿用上文先计数规则）。

不加 `--no-ignore`：嵌套仓库自身的 ignore 规则已挡住 `node_modules` 等，加了反而引入噪声；不需要 `-g` 排除项。以 umbrella 根作为路径时仍会跳过被该根 `.gitignore` 忽略的子目录（例如 `personal-infra/`），须指向嵌套仓库根。边界：只覆盖该一个嵌套仓库，跨仓库需对每个根各跑一次；文本命中不等于语义引用，答复中需说明。

## §5 结果边界与升级

- 按问题返回路径、定位信息或必要正文，不强制固定阶段或输出格式。
- 结果过多应先缩范围。限制展示的参数（Grep 工具的 `head_limit`/`offset`，或 Bash 的 `| head`）只限制展示，不限制覆盖：总数大于已展示条数时，应分批遍历至覆盖完整。无法覆盖时，结论中写明"截断、覆盖不完整"并列出未覆盖的范围。不得仅凭已展示的前几条断言"不存在"或"只有这些"。
- 空结果不证明源码不存在。名称不确定时，应利用已知信息改用前缀或范围内文本查询，不应连续猜名称。
- AST 本应命中却为空时，应检查搜索范围、语言和 pattern，再改变查询。
- 会话已有 LSP 工具时，Go/TS/TSX 的定义、引用与调用点直接用 LSP，无需等到复杂分析；需要精确类型推断、多态调用关系或系统性影响分析时，也应升级到 LSP/SCIP（语言服务 / 静态代码索引），如 gopls、rust-analyzer；文本和 ctags 不提供这些语义保证。

## §6 上下文与环境

精确、单次即可完成的查询可直接执行。陌生大库、多轮探索或结果量不可预测时，若环境支持子任务隔离，应派子 agent 检索，只回收结论与必要定位，不向主上下文灌入大量匹配。

Bash 输出超过内联上限（约 30,000 字符）时，完整输出会落盘，上下文中只有头部预览；需要其余内容时读取落盘文件，不凭预览下结论。失败命令的输出可能只剩首尾摘录且无落盘路径，需要完整内容时应收窄命令后重跑。

禁 `cd`，应使用工具的路径参数；读文件用 Read，不用 `cat` / `head` / `tail`。

## §7 安装

本插件只提供方法，不分发二进制。macOS 可通过 `brew install universal-ctags ast-grep jq` 安装工具；Debian/Ubuntu 可通过 apt 安装 universal-ctags jq，ast-grep 可通过 `cargo install ast-grep` 或发行包安装。
