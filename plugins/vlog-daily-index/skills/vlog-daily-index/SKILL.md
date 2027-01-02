---
name: vlog-daily-index
description: "旅行记忆分析师：读取一天旅行原视频，检索必需行程，结合拍摄时间、GPS与地图证据生成可回到原片的每日事件、兴趣点、地点关联和完整转写。也可只检索既有DIT素材与已发布事件/转写，不剪辑或修改原素材。"
---

先按用户意图选择模式：只查找素材、事件、兴趣点或转写时，读取[检索模式](references/query.md)，运行独立`scripts/query_index.py`；只需可选`requirements-query.txt`，不进入下方分析流程，也不要求行程、FFmpeg、ASR或派发分析Agent。读取明确库根、DIT索引与正式发布范围；DuckDB只作可重建本机缓存。检索候选需要判断运镜、动作、明暗或镜头过程时，按[镜头复看](references/shot-review.md)将真实query输出交程序计划，独立Luna max有界回看；普通检索不全量升级。需要新分析或更新近源成果时才按下方工作流执行。

在 Codex 或 Claude Code 宿主内运行，同一套规则；下表是角色到宿主的绑定，宿主差异见[宿主说明](references/hosts.md)。

| 角色 | 职责 | Codex 绑定 | Claude Code 绑定 |
|---|---|---|---|
| 视觉Agent | 逐帧读图，只记可见事实 | Luna | `vlog-daily-index:vlog-vision` |
| 语义Agent | 跨帧/跨文件/ASR/GPS 汇总（high） | GPT-6.1 Sol (high) | `vlog-daily-index:vlog-semantic` |
| 地理Agent | 专门的地点与主体身份核验（必须另派） | 专门 GPT-6.1 Sol (high) | `vlog-daily-index:vlog-geography` |
| ROOT | 最终实质审查与补采裁决 | 主控会话 | 主控会话 |

**本技能的分工优先于通用编排默认值。** 运行本技能时，遵循本节及[宿主说明](references/hosts.md)明确规定的角色、模型、推理档位、派发方式及主会话专属步骤。本技能未明确规定的环节继续遵循宿主的通用编排。所有步骤均遵循现有安全权限、数据访问与发布授权。

下列命令由主会话 `ROOT` 执行。

- `decide-supplement` 裁决补采候选。
- `approve-final` 审批与当前证据绑定的最终成果。
- `review-frames` 按需提取主会话复核用帧。
- `naming-review` 复核目录命名。

Python负责确定性媒体/GPS/转写/引用校验；视觉Agent记录逐帧可见内容与证据，事件和兴趣点仅为候选；语义Agent（high）负责跨帧、跨文件及ASR/GPS语义汇总；ROOT当前旗舰负责[旗舰复核](references/flagship-review.md)，动态候选由已授权批量规则接受，其余补采仍由ROOT按错漏证据裁决。复用已有有效结果，不全量重审。脚本不调用隐藏模型接口，也不另建调度服务。

纯视觉逐帧识图按模型名派发时只允许 Luna、Haiku、DeepSeek，路由由当前session的原生工具能力快照与本run声明的视觉角色共同决定：Codex按模型名派发并固定Luna medium，Claude Code按`subagent_type`派发并由agent frontmatter承载模型与档位，不受上述模型白名单约束。新claim必须传`--native-capabilities CURRENT_SESSION_CAPABILITIES_JSON`，ROOT按返回`dispatch_contract`真实派发；不静默改派Sol/旗舰、不按宿主名猜模型。这是静态初筛约定；独立动态复看另要求明确可请求Luna max且支持图像，不能静默降档或套用medium合同。领取前读[纯视觉路由](references/vision-routing.md)。

输入：素材目录（递归）、归档日期、FIT目录、必需行程，以及可选设备映射/时间校正/官方预览LUT映射。常规模式还需要 ASR 服务和模型；只有用户明确选择 `init --no-asr` 且完整 ffprobe 探测确认**每一个**来源可读且无音轨时，才允许不配置 ASR 服务或协议。不能猜测静音；任何有声、不可读或未完成探测的来源均停止该模式，原有 ASR 流程不变。先从本项目已有聊天与Notion检索行程并保留来源；确实找不到或有重要冲突才与用户讨论，不能静默省略。未确认设备角色不提交音频；无人机始终跳过音频，DJI运动相机仍转写。时间不明或慢放速率未核实只给文件内时间，精确位置必须满足[GPS约定](references/gps.md)；有依据的大概区域/景点推断另存[地点关联](references/geography.md)，区分相机/记录者与远景主体。

版本见`VERSION`，验收边界见[发布与验证记录](references/release-verification.md)。开始运行先读[固定工具与职责表](references/tooling.md)：每步使用已落地CLI或宿主/连接器工具，不临时手搓媒体、地图、状态或结果转换脚本；Agent填模板做语义判断。首次部署读[安装](references/setup.md)，维护/排错读[架构](references/architecture.md)、[恢复](references/recovery.md)。入口`scripts/vlog_daily_index.py`，各命令`--help`；固定依赖见`requirements.lock`，运行中不升级。显式传FFmpeg/ffprobe并记录来源/版本/hash。活跃state本地非同步，派生媒体本地temp；原片和既有SRT/XML/FIT只读。

工作流程：

选片需要裁剪前筛查时，新视觉包可按核心帧记录可见文字、人物和遮挡细节。旧包保留原记录。某个观测点的缩略帧难判且会影响区间采用时，主控可针对该帧做[原像素局部复核](references/roi-review.md)。

用户需要全天运动区间且已验证 VP 支持采样输入时，新日可在 `init` 指定 `--motion-tool`，在后续媒体解码时同时测量。工具不可用时沿用现有媒体和 ASR 流程，运动标为未测或失败。旧日按需用 `measure-motion` 定向测量，发布记录保留实际覆盖、缺测和源末帧时码。见[全天运动区间](references/motion.md)。

新建有声运行默认只对齐有亮点证据的中文转写。先按常规流程核实 ASR 及强制对齐能力。`render --daily` 校验日语义和地理结果后，定向复用高优先级事件与兴趣点直接引用的同源原上传音频。派发日语义时提醒语义Agent，确有关键对白或需要回查原话时，按实际重要性标注相应条目，并保留 `clips[].evidence_ids` 的同源原转写父证据。`init --align-asr` 选择全量，`init --no-align-asr` 关闭自动对齐。已有运行沿用原策略。旧日补齐、时码缺口及请求恢复见[中文句级对齐](references/interfaces.md#中文句级对齐)。

常规模式在协议已验证后以 `continue-day --protocol PROTOCOL_JSON --gps GPS_JSON` 从同一state自动续跑；显式全静音模式则以 `continue-day --gps GPS_JSON` 续跑，不创建 ASR client、协议或音频请求。两者每个≤5分钟源块直接NAS读取产生图片和块WAV；已有图片只补所需块WAV；常规 ASR 的30秒片段从本地块WAV切出且始终单请求。媒体多路只用已验证设备槽位，队列/临时磁盘背压不截断覆盖，只有协调器写SQLite/manifest。`pause-media.request`停止新块/新请求，已提交工作安全完成后保存退出。新运行`block_visual_v1`以稳定完整块先产纯视觉包，视觉Agent不等ASR；语义Agent随后仍汇总全部适用音频的完整转写。旧run保留legacy包/缓存，不自动换模式。固定命令、名额与恢复边界见[并发约定](references/concurrency.md)。

1. `init` 读取全目录来源并保存全部采样计划。常规沙箱不可见的 NAS 使用正常权限升级，不能据盘符不可见认定素材丢失。原视频直接交给 FFmpeg，不预拷整天或整个视频。Claude Code宿主须传`--host claude-code`，Codex宿主省略即可（默认codex）。
2. `hardware`实测“解码→下载/缩放→可读图片”，DXGI身份匹配Arc A380 QSV→该卡D3D11VA→核显→CPU；多路另需`hardware-benchmark`及`configure-concurrency`验证。正常抽取用`continue-day`按最多5分钟块调度，10秒采样并保首尾/短片首中尾，记录实际PTS；旧`prepare --blocks`仅有界诊断，不替代新流水线的背压。可信DIT规范文件名中的SLOG3CINE/DLOGM可确认模式，按设备+模式显式匹配官方LUT转Rec709预览；普通NO不套，缺匹配则标未归一化，禁止猜LUT或把HDR当Log。配置、LUT hash和滤镜参与预览证据/缓存身份，读[预览约定](references/preview.md)。无每日总帧数/时长/模型预算截断；批次边界后必须继续剩余计划。
3. 常规有声模式首次`asr-json-sample`验证非流式完整单JSON对象（JSON或单行NDJSON），再以`audio --discover --chunks 1`完整消费同短样本流；按Content-Type选择SSE/NDJSON解析器，不收到文字就中断。显式全静音模式跳过本步，`audio`与 ASR JSON 入口不可用。已验证一种NDJSON为增量`text/is_final=false`，末条空text且`is_final=true`；拼接终止前增量，读到终止及EOF才成功。真实终止语义核实后写protocol配置，`adopt-json-sample`导入成功样本缓存。旧版本误拒的非流式NDJSON可按[恢复约定](references/recovery.md#复用曾被旧解析器拒绝的非流式样本)复用已保存证据。增量start/end未证明是可靠词时码，当前保持30秒片段精度。无终止、断流、上传后超时/未知5xx均阻断新提交；`audio --acknowledge`只接受服务端旧任务已结束的明确证据，GET models或时间经过不算。ASR固定1请求，机器同服务锁防多chat叠加，不随媒体或Agent并发增加。详见[接口](references/interfaces.md)。
4. `gps-build`用官方Garmin SDK及MovingPandas生成JSON；用户为本行程提供GPS即确认随行，不再要求同行参数，仅明确冲突才澄清。可信时钟/倍率和缺口门槛仍在，无人机优先自身SRT，(0,0)占位无效。用`configure-source`显式配置角色/可信带时区时间，不手改state。`packages`生成约10图的小包及固定结构。
5. ROOT或其明确授权且宿主支持的独立协调者以 **视觉Agent** 消费ready队列：技术派发、回执、等待和导入可由该协调者执行，业务裁决和最终审查仍归ROOT；未启用嵌套时主会话继续协调。派发方自身按[等待与协调者交接](references/vision-work.md#等待与协调者交接)等待原生完成事件、处理通知并在安全边界交接。默认循环 `vision-work`，照返回的 `next_action` 和原样 `native_contract` 做真实原生新建/续派/等待，再记录实际Agent ID与完成回执，详见[工作组](references/vision-work.md)。首轮及续作时核对宿主主动提供的有效窗口、任务预算及硬总并发证据，可靠时写入当前能力快照的可选容量事实并读取非阻塞提示；不可得则省略，不把压缩阈值当窗口，详见[容量提示](references/vision-routing.md#可选宿主容量提示)。每组以10张实际呈现图为目标（含boundary），原包完整；下包会超10则本组结束，单个原包11图等超目标仍整包。相邻同source优先、同归档目录次之；同worker最多2组，换目录或错误/上下文告警提前换新，不推断同场景。真实空闲原生名额扣除Sol预留，视觉并发最多6；不按组员包数虚增worker、不用别名绕过名额。子Agent仅按组文件读取各原包全部图片，逐包写原 `result_path`、逐帧 `analysed_frame_ids` 与可见事实观察（无明显事件也记录）；正常一组只回报一次，异常立即报已完成/未开始清单并停止。不递归委派、不请求ASR、不改主状态。已有成功缓存及运行中的旧claim保留；旧队列保留，同run切换 `vision-work` 后不混用旧入口领取。未证实worker完成不因文件存在或等待时间重派。
6. `import-results`检查图片对账、来源/时间/证据/位置；invalid不后台无限重校验，协调器安全暂停或批次返回后用`retry-visual`归档并安排一次纠正，仍失败保存待ROOT处置。已有改写新结果用`import-results --refresh`，不删除新文件。视觉Agent标记主要视觉主体和事实证据；`supplemental_requests`中的动态补采提案必须有具体客观变化疑问和2+同source不同实际时间的帧锚点；原地理/遮挡补采仍可提出，不因有人/云/无人机/普通水纹全量触发。新run在日语义前一次`accept-dynamic --reviewer ROOT --reason ...`按已授权规则批量接受，再`supplement`、由ROOT或已授权协调者循环`shot-work`照短action真实派Luna max：完整区间分包，每worker最多2段/34图，同轮逐帧事实+变化，正常组末一次回报；新镜头输出不生成候选剪辑区间、剪点、转场或主观可用性建议。旧地理/遮挡候选继续ROOT裁决，旧run/成功缓存不迁移。详见[镜头复看](references/shot-review.md)。转写回述不冒充当时现场事件，30秒片精度不冒充词时码，GPS停留不自动等于活动。
7. 媒体、应转写音频、核心视觉及已选动态复看导入后，`daily-package`导出已校验记录与完整转写，由主控委派 **语义Agent（high）** 一次做事件/兴趣点、主要视觉主体及visual_changes语义汇总，区分可见变化与运镜推断，不由动态自动派生地理事件，写`daily.result.json`；保留独立来源片段和证据，不拼片段summary。然后必须另派专门的 **地理Agent（high）**，结合必需行程、时间对应GPS及高德或类似地图证据做地点关联。画面重心是地标/自然景观且GPS不能识别主体时，必须专项核验：查看已有关键帧，结合可用朝向、路线与地形/地图资料，给身份候选、依据、缺证据及必要补采候选。拍摄位置与远景主体独立，近似推断合法但不伪精确；按[地理接口](references/geography.md)导入并绑定当前输入摘要。
8. ROOT综合行程、GPS路线/全部停留、拍摄时间/倍率、视觉主体、原始语音及地图核查错漏、归属、时空矛盾和补采。逐区间`decide-supplement`采纳/拒绝；仅采纳后`supplement`，旧run扩前15/后30秒、合并1fps；新run复用同一队列，地理/遮挡仍扩范围，动态保持原请求完整范围，2fps加末帧后只派max一次，只一轮；剩余不确定性按[旗舰复核](references/flagship-review.md)由同一主会话用最小必要证据处理，不递归加密。先独立看已有证据，再对照草稿双向查错漏、竞争解释和事件拆并；能改变检索结论且宿主实际支持原生视频时才读取最短相关原片；仅图像时先复用原帧/成功补采；初筛补采仍沿原一轮合同。终审有具体结论差异时，同一ROOT可用`review-frames --request FILE --reviewer ROOT --reason ...`复用有界问题、按原片PTS少量补帧，逐图实看后沿原`import-results`导入；不先转出重复MP4、不派新模型，不重开初筛补采轮。`--frame-id`仍只取回已有ID，独立镜头复看或研究网格记录不自动成为日级证据。复用已有成功证据；仍无法判断时保留较窄结论并停止。视频观察不得冒充图帧或音频理解，密帧也不冒充连续视频；canonical反证门槛不因降级放宽。`needs_playback`或`resolved`不自动触发媒体读取。`attach-review-context`保存补充说明、合法视频证据及绑定基线的一份合并修订；结构变化只回流一次`daily-package`，保留未改事实，再对新daily完整重建地理包并导入，不重跑成功ASR或全量识图。无改判和纯reason修正保留原路径。`render --daily ...`生成完整待审三成果，再`final-review-package`提供综合证据及模板。ROOT记录六维审查与逐问题处置，有依据未知可留，未决实质blocking禁止批准；`approve-final --review-result ...`绑定当前证据/三成果hash，变化后定向重审，无额外用户确认。`publish`依次发原NAS并回读、Markdown最后；共享run_id/revision/摘要，不宣称整体原子。未知同名冲突或源变化停止发布。
9. 全部可读素材的提取、ASR、视觉、已采纳补抽、日汇总及专门地点关联完成，但存在明确不可读源损坏时，最终状态为`terminal_with_gaps`：保留`source_failures`，报告写“可读素材处理完成，N项源损坏未覆盖”，不能宣称全部来源均已观看。服务unknown、待包、缺抽或必需地理阶段未完成仍是partial。可终结状态且发布回读成功后才cleanup本run登记临时产物；阶段partial保留恢复资料。

恢复：使用原 `--state` 运行对应未完成命令；成功缓存不重复调用ASR/视觉Agent。不要重新 `init` 覆盖状态。`status`分别返回来源数/计划/提取/分析数量、失败及未完成项。改变抽帧策略时建立新运行；普通提示版本升级不自动重建成功包。明确要求更新旧提示时用`packages --refresh`重建受影响legacy包并使下游过期，block模式保留已派block身份，不混用新旧结果。

每日目录采用`YYYYMMDD_主行程区域_2到3个主要景物或活动`。区域前缀来自用户或当前已确认行程，保留大区域且不跨项目沿用；语义Agent从已审证据选每日主题，ROOT核验，不用未确认峰岛名、不堆全行程、不重跑已有分析。使用[naming固定入口](references/naming.md)先dry-run；实际迁移只在用户已授权范围内执行，已有自动改名授权不反复确认。迁移后保留源/帧/包/转写身份，重绑当前路径、使旧发布批准失效，再走受影响终审与发布链。

最终仅发布 `AI_每日索引.md`、`AI_事件与兴趣点.json`、`AI_音频转写.json`。报告写明均匀抽帧可能漏掉两次采样之间的短瞬间，地点依据是记录者/相机位置，不能当远处景物坐标。
