# cc-plugins

WooDragon 的 Claude Code 插件 + 技能包 marketplace。

## 插件清单

| 类型 | 名称 | 说明 |
|------|------|------|
| Plugin | plan-review | 对抗性审阅（Gemini/Claude/Codex）+ `second-opinion.sh` 通用第二意见驱动（插件外可调用） |
| Plugin | ppt-press（4 skills） | PPT 全生命周期（init/create/deploy/manage） |
| Plugin | doc-gate（2 skills + 2 hooks + 4 tools） | 文档入口判据注入 + 出口工作树一致性检查 |
| Plugin | code-search（1 skill + 2 hooks） | 代码搜索与符号导航方法论；触发靠 description 语义匹配 + UserPromptSubmit 检索意图非阻断提示 hook + PostToolUse grep-head 提示 hook（CODE_SEARCH_NUDGE=0 关闭） |
| Plugin | github-collab（1 skill） | 管理者 / 协作者两条 GitHub 协作工作流；纯 skill，零 hook |
| Plugin | deep-research（1 skill + 4 agents + 1 hook） | 7-Stage 深度研究管线 + 多模型采集引擎 + 引用验证门禁 |
| Plugin | guardrails（2 hooks） | 代码规模提示（信息性）+ git push 防手滑（拦截误推 main/master，非防绕过安全边界） |
| Plugin | pr-review（1 skill + 5 scripts） | 已开 PR 的 AI 评审：grok/claude/codex 本地同步评审（`pr-review.sh` 统一入口，默认 claude、可显式指定后端，均含多轮对抗复评的 session 状态管理）+ Copilot bot 异步评审（可选） |
| Plugin | dispatch-contract（1 skill + 5 hooks） | 子 agent 派发契约：四条派发铁律 + `%%DONE%%` 定稿门禁（SubagentStop）（判据按正文体量分档）+ background-dispatch 同步守卫 + 派发能力匹配守卫 + 派发通道守卫（均 PreToolUse）+ 派发规则注入（SubagentStart） |
| Plugin | brain-route（2 skills + 1 hook） | second-brain 跨项目记忆路由：`brain-recall` 召回与写入规约 + `brain-curate` 复核去重流程 + 写本地 memory 条目文件时的路由提醒 hook（软提醒，重试即放行） |
| Plugin | vlog-daily-index（1 skill + 3 agents + Python tools） | 旅行记忆分析师：Codex / Claude Code 双宿主原生 Agent 工作流，结合原片、行程、语音与 GPS/地图证据建立每日索引 |
| Plugin | dit-media（1 skill + Python tools） | 素材归档与 DIT：复制校验回执、同卷归位、十字段近源 CSV 与按需修复 |

## 版本变更铁律

插件代码（scripts/、skills/、hooks/）发生功能性变更（bug fix、feature、breaking change）时，必须同步更新两处版本号：

1. `plugins/<name>/.claude-plugin/plugin.json` → `"version"`
2. `.claude-plugin/marketplace.json` → 对应插件条目的 `"version"`

两处不一致视为提交不完整，禁止 push。纯文档、纯测试、纯 refactor（不改外部行为）的变更不要求 bump。

## 项目结构

```
.claude-plugin/marketplace.json   # marketplace 元数据（插件注册、版本）
plugins/
  plan-review/                    # 对抗性审阅插件
    .claude-plugin/plugin.json    # 插件元数据
    hooks/hooks.json              # PreToolUse + PreCompact hook 声明
    scripts/
      plan-review.sh             # 编排器（hook）：守卫→计数→双安全阀→预检→prompt 组装→重试驱动→verdict 分支
      second-opinion.sh          # 通用第二意见驱动：插件外调用方直接拿评审正文，fail loud，不做 verdict 解析
      lib/
        common.sh                # 日志三件套 + backfill_engine_err + allow_with_reason + plan_hash + DELTA_REVIEW_RULES（delta 审阅规则单一来源）+ clamp_head_bytes / clamp_tail_bytes（UTF-8 安全字节截断）
        consult.sh                # 引擎调用状态机 run_consultation()：超时解析/降级检查/重试循环/REST fallback，hook 与驱动共用
        plan-source.sh           # transcript 反查三重安全门 + 提取链 + RESOLVE_REASON 三态文案
        verdict.sh               # verdict 提取 + APPROVE/CONCERNS/REJECT 三种反馈渲染
        manifest.sh              # Manifest 检测三函数 + MANIFEST_EXAMPLE + JSON 序列化
        engines/                 # 引擎三钩子接口（engine_probe/engine_invoke/engine_extract）
          agy.sh                 # gemini 引擎（默认，agy CLI，含 JSON 文本切片 + conversation 复用）
          claude.sh              # REVIEW_ENGINE=claude
          codex.sh               # REVIEW_ENGINE=codex（含 engine_err_filter 隐私过滤钩子）
          rest.sh                # REST SSE 降级通道（rest_ 前缀独立函数，不实现三钩子）
      assets/
        review-common.md         # 通用评审规范层（ground truth / Review Discipline / Finding Quality Gate / Severity / Verdict Rules / Output Format），供 hook 与驱动共用
        review-plan.md           # plan 专有层（框架语 / Scope Boundary / 9 条 Review Criteria / 输出长度上限），hook 拼接在 review-common.md 之前
      dispatch-check.sh          # Layer 2 hook（Agent/Task 调度参数强制）
      precompact-review.sh       # PreCompact hook（compaction 恢复）
    tests/                        # BDD 测试套件（bats-core；用例计数属动态指标，权威版本见 MEMORY.md 层）
      plan-review.bats            # 主测试套件（含 Dispatch Manifest、codex 引擎、轮间记忆）
      dispatch-check.bats         # Layer 2 hook 测试
      second-opinion.bats         # second-opinion.sh 驱动测试
      test_helper/
        common-setup.bash         # 测试基础设施（mock、断言）
  doc-gate/                       # 文档入口判据注入 + 出口工作树一致性检查插件
    .claude-plugin/plugin.json   # 插件元数据（声明 skills + hooks）
    hooks/hooks.json             # PostToolUse: Edit|Write(doc-entry), Stop(doc-exit)
    scripts/
      doc-entry.sh               # 入口层（零 deny、零状态）：每次 .md 编辑后注入表述规范判据
      doc-exit.sh                # 出口层：回合结束时从 git status 推导脏文件，跑一次链接图谱，报四类 finding
      _doc_gate_exclude.sh       # 两个 hook 共用的排除名单谓词单一来源
    tools/
      _doc_gate_common.py        # 共享模块：排除名单 + 链接图谱原语单一来源（recall-gate/docs-graph/doc-exit-report 共用）
      recall-gate.py             # BM25 + 链接图谱合并引擎（独立 CLI，`gate` 子命令，不再被任何 hook 调用）
      doc-exit-report.py         # doc-exit.sh 的出口判定引擎：stale_inlinks/dangling_refs/recall/broken_outlinks
      docs-graph.py              # 链接图谱独立 CLI（7 子命令：check/backlinks/links/orphans/hubs/related/export）
    skills/
      doc-maintenance/SKILL.md   # 文档维护工作流
      memory-cleanup/SKILL.md    # 项目 auto-memory 清理方法
    tests/                       # BDD 测试套件：入口、出口、排除、BM25 与 auto-memory 行为
      doc-entry.bats             # 入口过滤、注入载荷、全局配置、开关与 fail-open
      memory-cleanup.bats        # Memory 清理内容与打包合同
      doc-exit.bats              # git 状态传输、生命周期门控、finding、排除与鲁棒性
      exclude.bats               # 共享 Shell 排除谓词与受治理路径覆盖
      test_bm25.py               # 正文/标题索引评分、排序、阈值与兼容性
      test_doc_exit_report.py    # 批量 finding、删除处理、预算降级与 NUL 路径传输
      test_exclude.py            # Shell/Python 排除规则一致性
      test_auto_memory.py        # 根路径感知排除、memory 读取隔离、链接豁免、standalone 空结果与零预算
      auto-memory-paths.sh       # Shell/Python 共享 auto-memory 路径矩阵运行器
      fixtures/
        auto-memory-paths.json   # 共享 auto-memory 路径矩阵
      test_helper/
        common-setup.bash        # 测试基础设施
  ppt-press/                     # PPT 发布系统插件（skills-only，预留 hooks）
    .claude-plugin/plugin.json   # 插件元数据（声明 skills 路径）
    skills/
      ppt-init/                  # 从零 scaffold 完整框架
        SKILL.md
      ppt-create/                # 内容生产（~85KB，含 references + assets）
        SKILL.md                 # 工作流：需求澄清 → 创建 → 填充 → 自检 → 预览
        references/              # 5 个参考文档
        assets/template.astro    # 新 Deck Astro 模板
      ppt-deploy/                # 构建+测试+部署
        SKILL.md
      ppt-manage/                # 检索管理
        SKILL.md
  code-search/                   # 代码搜索方法论插件（skill + 两个非阻断提示 hook：UserPromptSubmit 检索意图 + PostToolUse grep-head，CODE_SEARCH_NUDGE=0 关闭）
    .claude-plugin/plugin.json   # 插件元数据（skill 为主，附 UserPromptSubmit 检索意图 + PostToolUse grep-head 两个非阻断提示 hook）
    hooks/                       # hooks.json + search-intent-nudge.sh（UserPromptSubmit 检索意图）+ grep-head-nudge.sh（PostToolUse grep-head）
    skills/
      code-search/SKILL.md       # 工具决策树 + 按意图策略 + 组合技巧 + 上下文经济
      code-search/scripts/ctags-def  # 符号定义定位（Universal Ctags JSON + jq；仓库内按 git 文件列表，不跟随符号链接）
    tests/                       # bats 测试 + headless_e2e.py（claude -p 预发布 e2e，由主会话运行）
    README.md                    # 面向安装者说明
  github-collab/                 # GitHub 协作工作流插件（纯 skill，零 hook）
    .claude-plugin/plugin.json   # 插件元数据（纯 skill）
    skills/
      github-collab/SKILL.md     # 路由核心：角色边界 + 模块索引（按需加载 references/）
      github-collab/references/  # maintainer-workflow / collaborator-workflow / friction-lookup / repo-setup / issue-governance
    README.md                    # 面向安装者说明
  deep-research/                 # 深度研究管线插件
    .claude-plugin/plugin.json   # 插件元数据（声明 skill + 4 个 native subagent）
    agents/                      # 4 个原生 subagent 角色定义
      research-harvester.md      # Stage 2-3：采集 + 净化
      research-analyst.md        # Stage 4-5：分解 + 综合
      research-reviewer.md       # G1/G2/G3 充分性 + Validation 评审
      research-publisher.md      # Stage 7：定稿渲染为自包含 HTML
    scripts/
      harvest.py                 # 多模型采集编排 + 确定性引用验证（+ harvest_safety/harvest_search/harvest_fetch/harvest_clients 子包）
      create-research-project.sh # 研究项目 scaffold 脚本
    hooks/hooks.json             # SubagentStop → gate_check.py（G1 引用验证机械门禁，fail-open）
    docs/
      main-session-isolation-contracts.md # 主 session 隔离契约（read_guard 判定规格 + receipt/manifest/delta schema，运行时唯一事实源）
    skills/deep-research/        # SKILL.md 路由器 + references/（框架文档）+ assets/（模板）
    tests/                       # pytest 套件（harvest + gate_check）
  pr-review/                     # 已开 PR 的 AI 评审插件（纯 skill，零 hook）
    .claude-plugin/plugin.json   # 插件元数据（纯 skill）
    skills/pr-review/
      SKILL.md                   # 默认 claude + 显式后端选择 + 执行分工 + 多轮复评流程
      scripts/pr-review.sh       # 统一入口：调 resolve-backend.sh 解析后端，exec 路由到 grok/claude-review.sh
      scripts/resolve-backend.sh # 机械化后端解析（PR_REVIEW_BACKEND 显式覆盖 > 默认 claude）
      scripts/grok-review.sh     # grok CLI 本地同步评审（session 落盘 + 增量 diff + 工作区身份钉死）
      scripts/claude-review.sh   # claude CLI（claude -p）本地同步评审，与 grok-review.sh 同构、CLI 参数形态一致
      scripts/copilot-review.sh  # gh 触发 Copilot bot（request / rerequest / status）
      scripts/lib/pr-review-common.sh # grok/claude 两后端共享的纯逻辑（state CRUD、diff 组装、敏感文件启发式等）
      references/grok-review.md  # grok 后端参数、机制、故障排查
      references/claude-review.md # claude 后端特有部分：隔离旗标原理、会话续接、state 文件后缀
      references/copilot-review.md # Copilot 后端三条路径（REST 首触 / GraphQL 重触 / 状态查询）
    tests/grok-review.bats       # 测试用例（stub grok/gh/uuidgen，git 用真实临时仓库）
    tests/claude-review.bats     # 测试用例（stub claude，覆盖隔离旗标/会话续接/state 文件隔离，隔离旗标含 --safe-mode/--strict-mcp-config，在首轮与 --resume 复核轮两条路径均有断言）
    tests/resolve-backend.bats   # 测试用例（后端解析优先级 + pr-review.sh 路由）
    tests/skill-contract.bats    # 测试用例（修复子任务与主线复核生命周期的 Markdown 所有权合同）
    README.md                    # 面向安装者说明
  dispatch-contract/             # 子 agent 派发契约插件（1 skill + 5 hooks）
    .claude-plugin/plugin.json   # 插件元数据（声明 skill + 5 个 hook）
    hooks/hooks.json             # PreToolUse(Agent,Task) → dispatch-sync-guard.sh + dispatch-capability-guard.sh + pre-dispatch-channel-guard.sh；SubagentStart → dispatch-rules-inject.sh；SubagentStop → subagent-done-gate.sh（均 fail-open）
    hooks/subagent-done-gate.sh  # 门禁脚本：末行精确匹配 %%DONE%%，不匹配则 deny 并回灌纠正指令
    hooks/dispatch-sync-guard.sh # PreToolUse 门禁：拦截省略 run_in_background:false 的派发调用
    hooks/dispatch-rules-inject.sh # SubagentStart 门禁：向每个 spawn 的 subagent 注入派发三铁律
    hooks/dispatch-capability-guard.sh # PreToolUse 门禁：拦截 subagent_type/model 与任务能力需求不匹配的派发（判据 A/B/C）
    hooks/pre-dispatch-channel-guard.sh # PreToolUse 门禁：拦截 name 携带派发中 subagent_type 未在 agents/ 名册解析的调用（团队协作通道匹配）
    hooks/lib/gate.sh            # 门禁公共前导逻辑（gate_preamble：GATE-DEGRADE/GATE-BYPASS 统一日志）
    skills/subagent-dispatch/
      SKILL.md                   # 四铁律速查 + %%DONE%% 契约 + 己方端 / 派发端补充纪律
      references/dispatch-contract.md   # 四铁律正反例、persona 规避发作区/安全区展开
      references/offload-scenarios.md   # 卸载场景判断 + 模型档位选择
      references/mailbox-liveness.md    # background subagent 产物回传 + 活性判定 + TaskStop 时机
      references/workflow-schema.md     # Workflow agent() 强结构化产物 + JSON schema 用法
    tests/
      subagent-done-gate.bats    # 26 个测试用例（门禁行为全覆盖）
      dispatch-sync-guard.bats   # 同步守卫 + 规则注入器测试
      dispatch-capability-guard.bats # 40 个测试用例（判据 A/B/C + fail-open + 逃生舱）
      dispatch-channel-guard.bats # 派发通道守卫测试（名册祖先链解析 + 两域划分 + fail-open + 逃生舱）
      gate-composition.bats      # 门禁组合测试：从 hooks.json 动态发现同 matcher 下全部门禁并逐一验证
      test_helper/
        common-setup.bash        # 测试基础设施
  vlog-daily-index/              # 旅行记忆分析师（Codex / Claude Code 双宿主原生 Agent）
    .claude-plugin/plugin.json   # 插件元数据（版本与 marketplace 同步）
    skills/vlog-daily-index/     # 自包含技能、Python 工具、通用引用、合成测试与依赖说明
    agents/                      # Claude Code 原生 subagent（vision / semantic / geography）
    README.md                    # 安装者说明、依赖与宿主限制
  dit-media/                     # 相机素材归档与 DIT
    .claude-plugin/plugin.json   # 插件元数据（版本与 marketplace 同步）
    skills/dit-media/            # 归档技能、标准库工具、合成测试、通用参考与 FastCopy 配置
    README.md                    # 安装者说明与索引兼容边界
  brain-route/                   # second-brain 跨项目记忆路由插件（2 skills + 1 hook）
    .claude-plugin/plugin.json   # 插件元数据（声明 2 个 skill + 1 个 hook）
    hooks/hooks.json             # 本地 memory 写入时的路由提醒 hook 声明
    scripts/
      brain-route-gate.sh        # 路由提醒脚本：写 */memory/*.md 条目文件（排除 MEMORY.md 索引本身）时提示跨项目教训应走 second-brain
    skills/
      brain-recall/SKILL.md      # 召回规约：查询构造、结果解读、写入去重、边界
      brain-curate/SKILL.md      # 复核规约：两层触发时机、去重/陈旧清单、合并决策
    tests/
      brain-route-gate.bats      # 路由提醒 hook 测试
      skills-packaging.bats      # skill 打包与内容断言（含 fail-loud 机制锁定）
      test_helper/
        common-setup.bash        # 测试基础设施
```

## 环境变量

详细变量表（默认值、用途、生效条件）下沉到各插件自己的 README，此处只做路由，避免与下游权威版本重复漂移：

| 插件 | 变量前缀/名称 | 权威文档 |
|------|--------------|----------|
| plan-review | `REVIEW_*`、`AGY_MODEL`、`CLAUDE_MODEL`、`GEMINI_MODEL`、`CODEX_BIN`、`CODEX_MODEL`、`DISPATCH_CHECK_DISABLED` | [plugins/plan-review/README.md](plugins/plan-review/README.md#environment-variables) |
| doc-gate | `DOC_ENTRY_GATE_*`、`DOC_EXIT_GATE_*` | [plugins/doc-gate/README.md](plugins/doc-gate/README.md#environment-variables) |
| deep-research | `GATEWAY_API_KEY`、`TAVILY_API_KEY`、`JINA_API_KEY`（可选凭证） | [plugins/deep-research/README.md](plugins/deep-research/README.md#prerequisites) |
| pr-review | `GROK_MODEL`、`GROK_EFFORT`、`CLAUDE_REVIEW_MODEL`、`CLAUDE_REVIEW_EFFORT`、`CLAUDE_REVIEW_BASE_URL`、`CLAUDE_REVIEW_API_KEY_FILE`、`PR_REVIEW_BACKEND`、`XDG_STATE_HOME`（session 落盘根） | [plugins/pr-review/README.md](plugins/pr-review/README.md#environment-variables) |
| dispatch-contract | `ALLOW_UNMARKED_FINAL`、`ALLOW_BACKGROUND_DISPATCH`、`ALLOW_NO_RULES_INJECT`、`CLAUDE_CODE_FORK_SUBAGENT`、`ALLOW_DISPATCH_CAPABILITY_MISMATCH`、`ALLOW_UNMANAGED_TEAMMATE`、`CLAUDE_AUTO_BACKGROUND_TASKS` | [plugins/dispatch-contract/README.md](plugins/dispatch-contract/README.md#environment-variables) |
| brain-route | `BRAIN_ROUTE_*`、`SECOND_BRAIN_URL`、`SECOND_BRAIN_TOKEN` | [plugins/brain-route/README.md](plugins/brain-route/README.md#environment-variables) |
| code-search | `CODE_SEARCH_NUDGE` | [plugins/code-search/README.md](plugins/code-search/README.md#environment-variables) |

敏感变量（如 `REVIEW_API_KEY`）配置在 `~/.claude/settings.json` 的 `"env"` 字段中。Claude Code 启动时自动注入到所有 hook 进程环境，无需污染 shell profile。`~/.claude/settings.local.json` 不是合法的用户级配置路径，env 字段在此处不生效。

## Dispatch Manifest 格式（v1.0.34）

含 Agent/Task 调度关键词的 plan 必须包含 `## Dispatch Manifest` 表格：

```markdown
## Dispatch Manifest
| step | agent_type | model | depends_on | parallel_with |
|------|-----------|-------|------------|---------------|
| 1    | -         | -     | -          | -             |
| 2    | worker    | sonnet| 1          | -             |
```

主上下文执行的 step：`agent_type` / `model` 填 `-`。Agent step 两列都必须填。

## Doc-Gate 文档编辑门禁

零持久状态的两层：入口注入（entry） + 出口判定（exit），两者管辖对象不同——入口管"写的时候有没有判据在场"，出口管"改完之后工作树整体是否自洽"。

Claude Code auto-memory 子树使用根路径上下文精确排除；行为边界见 [doc-gate README](plugins/doc-gate/README.md#exclusions)。

**入口层（`doc-entry.sh`，`PostToolUse: Edit|Write`）**：每次 `.md` 编辑后触发，零 deny、零状态，把表述规范判据（writing-standards §A 的 A1-A13 条目陈述 + 判定要点）注入模型上下文。目标是全局 `~/.claude/CLAUDE.md` 时额外追加通用化四判据段落。

**出口层（`doc-exit.sh`，`Stop`）**：回合结束时从 `git status --porcelain=v1 -z` 推导当前脏 `.md` 文件集合，跑一趟全库链接图谱，产出四类 finding，发现问题时 `exit 2` 拦一次：
- `stale_inlinks`：链向某脏文件、但自身未被改动的文档（描述可能已陈旧）——核心 finding，且自终止（改了之后就退出下次报告）
- `dangling_refs`：链向已不存在路径的文档（覆盖 RENAME/ARCHIVE 场景）
- `recall`：BM25 词法查重，查询用脏文件的最终态全文
- `broken_outlinks`：脏文件自身的出链目标验证

`orphan`（无入链）也报，但对已删除的文件不报——它需要的是别人停止链它，那是 `dangling_refs` 的职责。带 `name` 的 teammate 拓扑下 `Stop` 会触发两次，`background_tasks` 仍有 `running` 项时判定为中间态并跳过。非 git 仓库下直接静默放行。

**独立工具**：`tools/docs-graph.py` 提供链接图谱查询（断链检测、反向引用、孤儿文档、枢纽文档、2 跳邻域、JSON 导出）；`tools/recall-gate.py` 的 `gate` 子命令仍可独立调用做一次性查重，但不再被任何 hook 消费。

## Skills

### PPT 技能包

四个 skill 覆盖 PPT 全生命周期：

| Skill | 职责 | 大小 |
|-------|------|------|
| `ppt-init` | 从零 scaffold 完整 Astro 框架项目 | ~4KB |
| `ppt-create` | 内容生产：需求澄清 → 大纲 → Astro 页面 → 自检 | ~85KB（含 5 references + 1 asset） |
| `ppt-deploy` | 构建验证 → 批量 Playwright 测试 → Amplify 部署 | ~4KB |
| `ppt-manage` | deck 列表检索 / 搜索 / URL 复制 | ~2KB |

### 代码搜索技能

`code-search` skill 按已知信息与检索意图选择工具：

会话有 LSP 工具且语言为 Go/TS/TSX 时，定义、引用与调用点优先 LSP；不满足该前提时，按下表用 ctags/grep 兜底。LSP 语义查询（`workspaceSymbol`/`findReferences`/`goToDefinition`/`goToImplementation`）重试后仍为空时，按 LSP 不可用处理，回退规则见下表（客户端会剔除被会话根 gitignore 的路径，空结果不证明不存在）。

| 意图 | 工具 |
|------|------|
| 会话有 LSP 工具且语言为 Go/TS/TSX，查定义、引用或调用点 | **LSP** 优先（`workspaceSymbol` / `documentSymbol` / `goToDefinition` / `findReferences`）；语义查询重试后仍为空或 LSP 不可用时回退 **scripts/ctags-def**（定义）与以嵌套仓库根为路径的 rg（引用、调用点） |
| 已知文件和准确名称的局部定位 | **grep**，再局部 Read；无需先建索引 |
| 文件未知、符号名确定的一次定义查询 | **scripts/ctags-def**（每次现扫：仓库内按 git 文件列表，非仓库回退固定排除表；精确匹配 tag 名） |
| 定义消歧 / 反复跨文件导航 | **scripts/ctags-def**，不写 tags 或缓存文件 |
| AST 结构匹配（import / 调用形态 / JSX 节点 / try-catch） | **ast-grep** |
| caller / 引用候选 / 纯文本 | **grep**，再核对源码 |
| 精确类型与多态关系 | **LSP/SCIP** |

`scripts/ctags-def` 依赖 Universal Ctags 与 `jq`，两种模式均传 `--links=no`，不跟随符号链接，并传 `--guess-language-eagerly`，使文件名未映射到解析器且无可执行位的脚本（如无扩展名脚本）也能按 shebang 等内容识别解析。工具示例、文件范围与结果边界由 skill 正文定义。ctags 结果只是定位线索，当前源码是真源；未命中回退 grep；仓库内扫描范围为 git 文件列表（tracked 与未被 .gitignore 忽略的未跟踪文件，由 git 忽略规则决定范围；被忽略且不是仓库根的目录（如 .venv/）不会被搜到；被父仓库忽略或未跟踪的嵌套独立 git 仓库按自身 git 文件列表纳入，路径带目录前缀），非仓库目录回退使用固定排除表（.git、.claude、.agents、node_modules、dist、build、vendor、target、coverage、*.min.js），排除目录（.claude、.agents 等）在回退模式下不会被搜到；目录参数只用于定位所属 git 仓库，不收窄扫描范围；局部或截断结果不代表完整清单。触发靠 description 语义匹配 + UserPromptSubmit 检索意图非阻断提示 hook（条件触发，仅在模型选工具前注入提示）+ PostToolUse grep-head 提示 hook，均可由 CODE_SEARCH_NUDGE=0 关闭。LSP 语义查询重试后仍为空时，定义回退 ctags-def，引用与调用点回退以嵌套仓库根为路径的 rg。

### Plugin vs Skill

| 维度 | Plugin | Skill |
|------|--------|-------|
| 机制 | Hook 拦截（`hooks.json` + 脚本） | 知识注入（`SKILL.md` + references） |
| 发现 | `.claude-plugin/` 目录 | `skills/<name>/SKILL.md` 目录 |
| 执行 | 脚本自动执行 | AI 读取并遵循 |
| 安装 | `claude plugin install` | `npx skills add` |

### 素材归档与查询

`dit-media` 沿用使用者已有归档规范，以成熟复制工具完成传输和校验，维护十字段近源 CSV；不自动清卡或迁移索引。`vlog-daily-index` 可选 DuckDB 查询读取明确指定的每日索引、转写及 DIT CSV，刷新后提供可回到源产物、原片路径与时码的检索。安装与命令分别见两个插件 README。

## 历史记录

开发踩坑记录已归档至 GitHub Issues：

- [#275 原生视觉宿主角色兼容修复](https://github.com/WooDragon/cc-plugins/issues/275)
- [#276 可选 DuckDB 查询与 DIT 配合](https://github.com/WooDragon/cc-plugins/issues/276)

- [#8 初期插件开发陷阱](https://github.com/WooDragon/cc-plugins/issues/8) — Marketplace 命名、hooks 重复加载、版本双写、KV Cache 原则
- [#9 Hook 可靠性与诊断改进 (v1.0.12~v1.0.15)](https://github.com/WooDragon/cc-plugins/issues/9) — Compaction 绕过、入口诊断日志、set-e 静默退出、进程残留
- [#10 Gemini Capacity & REST 降级体系演进 (v1.0.16~v1.0.27)](https://github.com/WooDragon/cc-plugins/issues/10) — Skills 注入、REST 降级、capacity fast-break、降级持久化
- [#11 审阅质量增强 & Hook Timeout 修正 (v1.0.28~v1.0.32)](https://github.com/WooDragon/cc-plugins/issues/11) — Execution topology、造轮子检测、hook timeout 认知修正
- [#12 Dispatch Manifest 双层防御 (v1.0.34)](https://github.com/WooDragon/cc-plugins/issues/12) — Layer 1 manifest 表格强制 + dispatch JSON 落地、Layer 2 Agent/Task 参数校验
- [#18 CC 2.1.x 契约变更 & transcript 反查恢复 (v1.0.37~v1.0.40)](https://github.com/WooDragon/cc-plugins/issues/18) — fail-closed hookEventName 修复、payload 诊断 dump、plan 移至 out-of-band 文件、transcript_path 反查 + 三重安全门（FIFO/软链接/路径遍历）
- [#19 CLAUDE.md 强制门禁 & 全局/项目级分级 (v1.0.3)](https://github.com/WooDragon/cc-plugins/issues/19) — basename 豁免收缩（CLAUDE/README/CONTRIBUTING 纳入门禁）、全局 `~/.claude/CLAUDE.md` 大小写不敏感识别 + 无条件门禁（绕过位置排除）、deny 消息分级 + `skill-not-invoked-global` 日志、doc-maintenance 通用化原则章节、放弃 `DOC_GATE_FORCE_INCLUDE` 改用零配置内建规则
- [#24 去重维护规范 & dedup 工具 YAGNI 决策 (v1.4.0)](https://github.com/WooDragon/cc-plugins/issues/24) — 实证研判（两库 103 篇 md 双轮扫描，真债仅 0.4%）毙掉 dedup 工具伪需求降级 backlog，doc-maintenance 补「去重维护」规范（单一来源 / 跨项目共享 / 定期 DEDUP 处置流程），复用现有 orphans/backlinks/check

## 内部设计文档（how/why 去哪找）

各插件的实现细节、设计决策与审阅记录（how/why）**不入本公共仓库**——按上文「公共 vs 私有归属规范」归私有侧。本仓库只含运行时文件（`plugin.json`/`hooks.json`/`scripts`/`skills`/`tests`）与面向安装者的 README（what）。

how/why 文档由维护者保存在私有 docs 层，每插件一份 `<plugin>-internals.md`（plan-review、doc-gate、guardrails 等，含设计理据、迁移史、审阅记录）。**完整清单与索引以下方 `@` 引用展开的私有 CLAUDE.md「文档索引」表为权威单一来源**（此处不复制清单，避免两处漂移）。

> 下方 `@` 路径为维护者机器本地——clone 本公共仓库者不含此私有层，属预期设计（归属规范的私有侧本就不发布）。

@~/.claude/projects/-Users-woodragon-Work-github-cc-plugins/CLAUDE.md
