# vlog-daily-index — 旅行记忆分析师

在 Codex 或 Claude Code 中，为一天旅行原片建立可恢复、可回到原文件与时码的每日事件、兴趣点、地点关联及完整转写索引。原素材只读，不剪辑或修改原片。

## 安装

此仓库沿用现有 marketplace 布局。技能源码位于 [`skills/vlog-daily-index/`](./skills/vlog-daily-index/)，版本为 `0.12.0`。两个宿主并列支持。

Codex：

```bash
npx skills add WooDragon/cc-plugins -g
```

在技能选择中选取 `vlog-daily-index`，并确认安装目标为 Codex；也可以将整个 `skills/vlog-daily-index` 目录复制到自己的 Codex skills 目录。

Claude Code：

```bash
claude plugin install vlog-daily-index@cc-plugins
```

三个子Agent（`vlog-daily-index:vlog-vision`、`vlog-daily-index:vlog-semantic`、`vlog-daily-index:vlog-geography`）随插件提供。宿主差异见[宿主说明](./skills/vlog-daily-index/references/hosts.md)。

子Agent 定义正文不携带读取纪律。该纪律统一放在用户全局 `~/.claude/CLAUDE.md`：每个子Agent 都会加载它，且自动压缩后会被重新注入；在 agent 正文再放一份会让每个请求的 system prompt 重复承载同一段文本。

使用时请求“用旅行记忆分析师为这一天的旅行原片建立每日索引”。

## 宿主与依赖

语义工作流需要宿主（Codex 或 Claude Code）提供真实原生子Agent工具和所需模型：视觉Agent读取视觉证据，语义Agent与地理Agent汇总语义与地理证据，ROOT 审查并验收；各角色的宿主绑定见[宿主说明](./skills/vlog-daily-index/references/hosts.md)；用户明确指定模型时按用户选择执行。纯视觉新领取必须提供当前 session 的原生工具与图像能力快照，路由由该快照和本 run 声明的视觉角色共同决定，不能静默改派 Sol/旗舰，也不按宿主名猜模型。详见[纯视觉路由](./skills/vlog-daily-index/references/vision-routing.md)；快照与请求不证明实际运行模型。Python 工具只处理确定性工作，不能替代或模拟这些 Agent。

需要用户配置 Python 3.12、FFmpeg/ffprobe、兼容的 ASR 服务和模型，以及运行所需的素材、行程和 GPS/地图证据。凭证、服务地址、本机工具路径和硬件配置由使用者在本地提供，不包含在发布源码中。实际依赖、安装和配置步骤见[安装说明](./skills/vlog-daily-index/references/setup.md)。

各宿主的验证边界：Windows 上的 Codex 已端到端验证；Claude Code 侧只核对了插件清单与 agent frontmatter 结构，插件加载、agent 解析与完整流水线均未实测。其他宿主未验证。

## 使用与验证

先让技能检查依赖、运行配置、行程证据和恢复状态，再按 [`SKILL.md`](./skills/vlog-daily-index/SKILL.md) 执行。输入和产物可能含精确位置、私人对话及旅行信息，应保存在使用者控制的位置；发给外部 ASR 或其他服务前遵从用户当前授权。

安装后可以在技能根目录使用本地 Python 运行：

```text
python -m unittest discover -s tests -v
python scripts/vlog_daily_index.py --help
```

测试使用合成数据和 mock。未配置 FFmpeg/ffprobe 时，真实合成媒体测试会明确跳过；测试成功不能替代新主机上的工具、ASR 协议与硬件小样验证。相关方法见[发布检验](./skills/vlog-daily-index/references/release-verification.md)。

## 0.12.0 亮点附近的中文句时码

新建有声日索引默认启用亮点定向对齐。`render --daily` 在日语义和地理证据校验后，复用高优先级事件和兴趣点直接引用的同源转写音频，为关键对白补齐中文句时码。已核实支持强制对齐的 ASR 服务才能提供精确时码。缺原上传音频或可靠时钟时仍可按原块定位。`init --align-asr` 可对齐所有适用转写，`init --no-align-asr` 关闭自动对齐。已有运行沿用原策略。见[句级对齐](./skills/vlog-daily-index/references/interfaces.md#中文句级对齐)。

## 0.11.0 画面筛查与局部复核

新画面包沿用现有抽帧，按实际源帧记录可读文字、前景人物、边缘入画、主体细节与脸部细节。发布同时提供可用的显示方向与播放帧率。对影响选片且缩略帧难判的位置，主控可用 `review-frames --frame-id FRAME_ID --roi X Y W H` 查看原尺寸显示像素裁片。旧日缺少筛查时保留未评估状态。见[视觉结果合同](./skills/vlog-daily-index/references/interfaces.md#视觉包与结果)和[局部复核](./skills/vlog-daily-index/references/roi-review.md)。

## 0.10.0 全天运动区间

先核实 VP 的采样输入契约，再选用 `init --motion-tool VP_BIN`，随现有 `continue-day` 的媒体解码测量运动，按源缓存。没有兼容 VP 时沿用原流程，运动覆盖保持未测。旧日可用 `measure-motion` 定向回填。事件索引保留技术候选、测量覆盖、缺口与末帧 PTS，便于按源时间和时长筛选并回看原片。见[全天运动区间](./skills/vlog-daily-index/references/motion.md)。

## 0.9.0 中文句级转写检索

使用支持中文强制对齐的 ASR 服务时，新建有声日索引可在 `init` 加 `--align-asr`。转写成功后可复用上传 WAV 和原始转写取得句首尾，检索结果给出原片路径和源播放秒。遇到缺失或无法可靠映射的时码，返回原转写块的范围。文本异文保留供复听，句时码与文本准确性分别处理。历史索引可继续按原转写块检索，也可以小批定向补齐。见[句级对齐](./skills/vlog-daily-index/references/interfaces.md#中文句级对齐)和[查询说明](./skills/vlog-daily-index/references/query.md)。

## 0.6.0 旗舰复核与结构纠偏

ROOT 先独立检查已有帧、转写和补看证据，再对照草稿查错漏、竞争解释及事件拆并。只有明确会改变检索结论的问题才按实际宿主能力读取最短相关原片；成功观察作为正式视频证据保存，图像/文本宿主及旧快照继续使用已有证据，不能虚构观看。

结构修订绑定基线，合并回流一轮，随后完整重建地理结果、重新审查和一致发布；原动态记录保留审计，当前处置决定有效事实。无改判与纯文字修正保留快速路径。接口与降级见[旗舰复核](./skills/vlog-daily-index/references/flagship-review.md)，验证范围见[发布检验](./skills/vlog-daily-index/references/release-verification.md)。真实宿主视频输入与同素材对照仍需验证，进度由 [#315](https://github.com/WooDragon/cc-plugins/issues/315) 跟踪。

在技能根目录，已有日级草稿和匹配地理结果后，先生成待审三成果；下列大写路径替换为本次实际文件。ROOT按[JSON接口](./skills/vlog-daily-index/references/flagship-review.md)填写请求、观察及修订，不手改manifest。未改判时跳过补证和日级回流，直接完成现有终审。

```text
python scripts/vlog_daily_index.py render --state STATE --daily CURRENT_DAILY_JSON
python scripts/vlog_daily_index.py final-review-package --state STATE
python scripts/vlog_daily_index.py attach-review-context --state STATE --context VIDEO_REQUEST_JSON
```

ROOT只在宿主实际支持时读取命令返回的`video_requests[].prepared_clip.path`（多个缺段见`parts`），已有`reused_evidence_ids`直接复用，按实际观看范围/模态填写观察；失败则记录原因并保留较窄结论。结构修订从复核包`revision_baseline`复制基线和原条目摘要，汇总后只应用一份：

```text
python scripts/vlog_daily_index.py attach-review-context --state STATE --context OBSERVATIONS_AND_REVISION_JSON
python scripts/vlog_daily_index.py daily-package --state STATE
```

语义Agent按返回包的`expected_daily`写完整`CORRECTED_DAILY_JSON`，再以新包重建全部地理关联，不能复用旧地理结果：

```text
python scripts/vlog_daily_index.py geography-package --state STATE --daily CORRECTED_DAILY_JSON
python scripts/vlog_daily_index.py import-geography --state STATE --result NEW_GEOGRAPHY_JSON
python scripts/vlog_daily_index.py render --state STATE --daily CORRECTED_DAILY_JSON
python scripts/vlog_daily_index.py final-review-package --state STATE
python scripts/vlog_daily_index.py approve-final --state STATE --reviewer ROOT --reason REVIEW_SUMMARY --review-result ROOT_REVIEW_JSON
python scripts/vlog_daily_index.py publish --state STATE
```

地理Agent填写新地理模板，ROOT填写新终审模板并消除blocking后才执行对应导入/批准。成功发布回读后再刷新查询缓存；新事实三成果使用schema 2，旧快照无需迁移。无实际视频能力时按帧/ASR降级，不能跳过既有硬门槛。

## 0.5.0 动态补采与镜头复看

初筛提出有具体帧证据和客观变化疑问的动态候选，在日语义前经批量规则接受，复用一轮补采并只派Luna max一次，同轮产生事实与变化。真实检索候选也可按源文件秒显式复看；精确缓存、2段/34图薄bundle、native未知状态和逐证据校验由程序处理。变化进入日索引JSON/Markdown和query的visual_change类型，事实与运镜推断分列，未知留给原片回看。旧run、静态路由/缓存、独立地理与ROOT审查保持；本新增max路由须宿主明确支持，不降档。见[镜头复看](./skills/vlog-daily-index/references/shot-review.md)。

新建镜头复看任务附固定网格显示灰度差与归一化内容残差两列线索，Luna仍逐对核图，不由数字推断光照原因、运镜方向或可用性。两段同图历史对照仅显示亮暗过程核查有所改善；历史候选仍偏宽，不能视为自动精准选段或一般质量/费用证明；新合同仅输出客观变化与证据，不承担剪辑选择。旧冻结任务与成功缓存继续复用。

## 0.4.0 视觉工作组

默认用 `vision-work` 获取下一步：按完整原包组成目标10图工作组，最多两组或换目录时换新native worker，ROOT照原样宿主合同真实新建/续派/等待。成功缓存、逐帧证据校验、独立语义与地理及ROOT审查继续保留；旧claim可完成，同run接入工作组后不混用旧入口新领取。调用与恢复见[工作组说明](./skills/vlog-daily-index/references/vision-work.md)。

## 0.3.0 查询与归档配合

可选 DuckDB 查询层读取明确指定的每日索引、转写和 [dit-media](https://github.com/WooDragon/cc-plugins/tree/main/plugins/dit-media) 十字段 CSV，支持按条件筛选并返回近源产物和原片相对路径/时码。按查询说明安装可选依赖，显式刷新后查询；不需要查询时可继续原有每日分析流程。

每日索引与 DIT CSV 仍由各自工具维护；改名、移除或修复后重新刷新查询库。查询操作不修改这些源产物，也不扫描整个媒体库。依赖与命令见[查询说明](./skills/vlog-daily-index/references/query.md)。
