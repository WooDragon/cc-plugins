# 宿主说明

本技能是同一套规则、两个宿主绑定：Codex（既有、已验证的工作流）与 Claude Code。九步工作流程的规则、判据与门槛对两个宿主完全一致；本文只记录角色如何绑定到宿主，以及能力边界。

## 角色绑定

| 角色 | 职责 | Codex 绑定 | Claude Code 绑定 |
|---|---|---|---|
| 视觉Agent | 逐帧读图，只记可见事实 | Luna | `vlog-daily-index:vlog-vision` |
| 语义Agent | 跨帧/跨文件/ASR/GPS 汇总（high） | GPT-6.1 Sol (high) | `vlog-daily-index:vlog-semantic` |
| 地理Agent | 专门的地点与主体身份核验（必须另派） | 专门 GPT-6.1 Sol (high) | `vlog-daily-index:vlog-geography` |
| ROOT | 最终实质审查与补采裁决 | 主控会话 | 主控会话 |

`ROOT`保持字面量：它是`--reviewer`的argparse choices与多处断言的锚点，不随宿主改名。

## 宿主差异

1. **并发名额来源**：Codex使用会话实际空闲的子Agent名额，改上限须重启Codex并新建聊天；Claude Code默认同时20个，可由`CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS`调整。两边`vision-queue --available-workers`都必须传**当前真实空闲数**，不得传配置目标值。
2. **视觉派发参数来源**：Codex按模型名派发，合同输出`model`与`reasoning_effort`；Claude Code按`subagent_type`派发，合同只输出`subagent_type`，模型与档位由agent frontmatter承载。例外：Claude Code快照同时声明`Agent`的`model`参数与Haiku条目、且用户显式`--model`选中它时，合同只输出`model`，派发的是通用agent，第4条的frontmatter工具白名单不适用，ROOT须在派发prompt中限定只读图片、只写包内`result_path`。两条路由共用同一套能力快照校验，由本run的`config.model_roles.vision`与本快照内容决定，代码不按宿主名分支，详见[纯视觉路由](vision-routing.md)。
3. **ROOT的执行位置**：只有主会话能执行`decide-supplement`、`approve-final`、`review-frames`、`naming-review`。子Agent不得代跑这四个命令。
4. **Agent 写入边界**：Claude Code侧用agent frontmatter的`tools: Read, Write`做工具级白名单，路径级限制由用户/项目权限规则承担；Codex侧由派发prompt与包内`result_path`约束写入边界。两侧子Agent都只写包内`result_path`。
5. ROOT 在两端都取主会话当前模型；Codex 侧的 'ROOT_current_flagship' 是记录约定，不是独立进程。

## 旗舰复核能力

终审仍由当前主会话承担，按逻辑模型名选择（例如 astra），不绑定版本、不新派视频 Agent，也不静默换模型。`ROOT_current_flagship`只记录该约定。视频能力依据宿主运行时可用输入及实际读取结果，不从模型名、版本号或白名单推测；信号不可靠时保守降级，不逐个尝试模型。

先检查宿主实际输入接口，再决定补证方式，不新增能力开关或视频模型配置。逻辑名由当前宿主可用模型目录解析；目录或请求回执只能证明本次路由，不能当作视频能力。仅有图片附件入口时，不把MP4塞入图片入口试探私人原片；必要能力探针只用无隐私合成素材。提供`frames/audio`的媒体工具可以给当前模型采样图像或音频，不等于原生连续视频输入；本地能解码、已提取短片、进程退出成功也不等于模型已观看。

| 实际可用输入 | 复核方式与边界 |
|---|---|
| 视频及音频 | 最短相关原片核实视觉时序及实际可听内容，复用 ASR |
| 视频但无音频 | 原片只确认视觉时序，语音事实由 ASR 支撑 |
| 仅图像 | 先复用已登记帧及成功补采；存在本run合法待处理请求时才走既有一轮补采。密帧仍是图像采样，连续动作无法区分时保留未确认 |
| 仅文本 | 核查转写、结构、一致性和覆盖，不声称视觉确认，不跳过既有硬门槛 |
| 离线、解码或能力失败 | 记录原因并保留已有合法证据，不生成成功观察 |

读取成功不证明整段覆盖或逐帧精度。不能核实实际观察范围时，不据此生成区间事实。补证条件、时间映射和一次纠偏流程见[旗舰复核](flagship-review.md)。

`review-frames --frame-id`只取回已有ID；终审可由同一ROOT用`--request FILE --reviewer ROOT --reason ...`复用有界问题、原片PTS帧及既有Result/import-results回流，不先转重复MP4，不重开初筛补采轮或新增模型。独立`shot_review.py prepare/validate/report`及工具网格记录不会自动加入日级证据。原初筛待请求仍经原`supplement/shot-work/import-results`合同；终审新包须同一旗舰实际逐图查看后成功导入。补帧仍不能区分解释时就停止，保留已有支持的较窄结论和限制。不要重读同一已成功窗口，不为满足`needs_playback`自动另开补采；未决实质问题继续阻止批准。

## 安装与调用

Claude Code：

```bash
claude plugin install vlog-daily-index@cc-plugins
```

三个agent随插件提供，派发时用`subagent_type`调用`vlog-daily-index:vlog-vision`、`vlog-daily-index:vlog-semantic`、`vlog-daily-index:vlog-geography`。

首次 `init` 须显式传 `--host claude-code`；省略则 manifest 记录 `host: codex` 与 Codex 侧模型名，与实际执行的子 Agent 不一致。

Codex：

```bash
npx skills add WooDragon/cc-plugins -g
```

在技能选择中选取`vlog-daily-index`并确认安装目标为Codex；按上表模型名派发。`agents/openai.yaml`只提供展示元数据，不承载派发逻辑。

其余安装依赖（Python、FFmpeg、ASR服务）见[安装](setup.md)，验证范围见[发布与验证记录](release-verification.md)，并发细节见[并发约定](concurrency.md)。
