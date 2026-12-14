# 旗舰复核与一次结构纠偏

ROOT 是当前主会话的旗舰模型，不新增终审或视频 Agent。原阶段、模型角色、必经帧流程、六维审查、`blocking_remaining=0`和摘要绑定门槛保持。先复用已有分析帧与ASR，再复用已完成补帧；仍有具体问题且宿主实际支持原生视频时，才读取最短相关原片。只有图像时使用下述已有图文路径；终审局部PTS补证不重开初筛冻结轮，也不要求视频后强制补一套帧。能力与降级见[宿主说明](hosts.md)。

## 判断规范

1. 先读已有帧、转写和补看结果，对事件、时序和不确定性形成独立判断，再对照日级草稿；不重做全量初筛。
2. 双向查错漏：静态画面是否误写为动作、推断是否写成事实、地点/主体是否混淆；证据中影响未来检索的事件是否遗漏。
3. 对关键结论考虑竞争解释。亮度下降可能来自落日、曝光或镜头转向；只有证据能区分时才提高确定性。
4. 核查拆并：连续动作不重复收录，不同主体、时段或地点不能无依据合并。
5. 检查未来能否准确找到素材，保留必要对象、动作、地点、时间和不确定性，删除无检索价值的修辞。
6. 直接观察与推断分开。看见太阳不等于日落，听见词语不等于画面人物说出该词；证据不足时保留较窄结论。

每个补证请求先写将改变哪个检索结论、需要区分哪些解释，再指定最短相关时间段。不能说明结论差异就不读取视频。时序、动作是否完成、镜头是否平移及采样间隙短事件可成为问题；`needs_playback`恒真或补看包`resolved`都不是读取条件。同源重叠窗口复用成功观察，证据足够即止。

例如，草稿“海边日落”可能实际只是镜头转向阴影。短片若证实转向，应修订为“海边镜头转向阴影区域”，保留原帧并引用视频观察；无法区分时只保留帧足以支持的傍晚画面。ASR喊“出来了”只能证明有人喊该词；视频确认太阳短暂露出才可新增该事件，仍不等于日出。检索“太阳从云后露出”应命中已证实事件，“日出”不能因此误命中。

## 只有图像时复用已有合同

不支持原生视频不是停止全部复核，也不触发提取私人短片再试错。先写明具体检索结论差异和最短同源区间；按source ID、已登记frame ID/实际PTS与已有成功记录检查是否已覆盖。`final-review-package`已带`evidence_frames/validated_records/transcriptions`，优先使用；帧文件被清理时由ROOT用`review-frames`取回原ID/时码，不能把它说成新增密帧。

只有尚缺的证据能改变结论，且本run已有合法待处理补采请求时，才沿用`decide-supplement → supplement → shot-work → import-results`的一轮合同。保留原角色路由、原请求与同源锚点，不新加宿主能力参数，不把终审疑点伪装成原初筛提案。复用成功补采，不因同一区间另有措辞相近的问题重复抽取或重跑ASR；原轮已冻结时只能继续其中原请求，不能递归扩大窗口或补一轮更密的图。

正式导入后，补帧属于已有`supplemental_frames`及成功package，日级直接引用其frame ID，用`decoded_frame_pts`或既有变化合同的`sampled_frames`；不写`video_interval`、成功`video_observations`或已连续观看。独立`shot_review.py prepare/validate/report`虽可做局部图文复看，其accepted记录不会自动注册为run日级证据；只有提取文件、报告或`evidence_files`不能替代正式导入。

已有帧足够、读取失败或新增图仍无法区分解释时就停止。把缺口及较窄结论记入既有`public_notes`/终审问题处置；不提交视频请求来制造失败回执，不遍历模型或增加专用模型配置。普通条目可按合法帧纠偏，但原canonical变化的`superseded`仍要求成功同源视频反证；图文降级不能越过该门槛，未处置的实质矛盾仍为blocking。

### 终审有界问题的正式PTS回流

原初筛没有pending请求时，不伪造初筛结果或恢复队列。复用相同视频请求结构，由同一ROOT明确问题及原因，直接执行：

```sh
python scripts/vlog_daily_index.py review-frames --state STATE --request request.json --reviewer ROOT --reason "为何已有证据不能区分且会改变检索结论"
```

request.json只含`id/source_id/start/end/conclusion/alternatives`，与下述video_requests对象相同；相同ID不得更换内容。命令只登记问题并复用现有2fps采样规则、本地原片解码和showinfo实际PTS，不先提取MP4。按问题最短半开源秒区间[start,end)取证，未知延时倍率不换算。多个计划阈值若由同次解码证明落在同一实际PTS，只保留一帧并记录planned_times；真缺帧或向上落到end/区间外仍拒绝，不按平均fps造帧。成功帧/包复用，同一请求幂等；重叠只补缺少的采样点，待观察包仍须完成。原`--frame-id`方式不变，二者互斥。没有新增模型、宿主开关或审批层。

返回标准package/result_path。同一旗舰实际打开全部新包frames，以同序analysed_frame_ids及每核心帧可见事实填写既有Result；不能填递归supplemental_requests、video_interval或假观察。只有原`import-results`成功才成为日级帧证据；研究网格、工具返回图及独立accepted文件不自动导入。纯prepare无观察效力。包、图片、结果SHA及请求/源身份会在导入、日级验证和终审绑定复核；绑定基线变化、缺片、图片变更、混源、越界或未观察均阻断。

新包准备会使旧geo/批准失效，但不更改coarse计划、来源统计或初筛补采轮；未决包继续阻断完整输出。新事实使用实际frame ID及其自身PTS包络、保留采样限制，走既有一份review_revision、完整新地理和六维终审；不绕过canonical视频反证门槛。该入口不重置已存在的合并修订，也没有撤销/重签旧批准的快捷方式。

审计从事件JSON的`video_requests[].conclusion/alternatives/prepared_frames`追溯ROOT理由、基线、package_ids和frame_ids；按frame ID在`evidence_frames`找source_id、实际time/pts/precision，在`validated_records`找已导入可见事实。state保留包/图片/结果的SHA和原始文件；三成果及终审继续由原hash链绑定。发布仍须原批准门槛，不新增发布入口。

## 证据与时间

请求范围是执行记录，事件范围是事实结构，实际观察范围是证据，分别校验。只记录实际读取的视觉/音频模态及可核实区间，不把请求范围写成已观察范围。宿主不能证明覆盖时，不假定整段已读；不能核实区间的观察不能生成区间事实。

视频证据使用已登记`source_id`解析允许的原片，不接收任意路径、URL或模型生成的文件名。程序核对素材归属、文件存在、源身份及非空未越界范围；离线、损坏、能力或解码失败保留原因，不生成成功证据。临时片段沿用本run缓存与清理边界，不修改原片。

区分解码`time_base`、原始PTS、片段内秒与文件内`0..duration`秒。片段观察先用提取偏移及源时钟映射换算为文件内秒，再用于事件；禁止直接写原始PTS或用帧号除名义帧率处理VFR。只登记能够核实的范围。`precision=video_interval`表示视频证据支持该观察区间，不保证事件边界已精确定位；旧精度含义不变。

视频观察是正式证据，与图帧和转写共同进入日级验证及三成果。不能只写进复核说明或`evidence_files`。日级验证显式核对证据成功状态、引用、来源、区间与模态。合同8的镜头复看change clip仍要求至少两张同源实际帧的PTS包络，不能推广到所有`sampled_frames`，视频也不能伪装成帧证据。

## `attach-review-context`输入

现有context字段继续可用；新增字段均可选。先提交具体请求，使用返回`video_requests[].prepared_clip`中的登记短片路径读取，再提交实际观察；`status=prepared`只表示已提取，`failed`含失败原因，不能当成模型已观看。成功观察的源秒、精度及源身份由程序归一化登记。通用context字段增量保留，显式传空列表可清除旧notes/corrections。以下为合成结构示例，时间是文件内秒：

只有本次显式传入的`video_requests`才准备或重试视频；仅改说明、结构修订或补交观察不会重新执行旧失败请求，不新增retry参数。只传`video_observations`可以关联上次已准备的登记请求。重复提交相同观察幂等，改用同一ID覆盖内容会拒绝；传空请求/观察列表不会撤销manifest中已登记的请求或原观察审计。

```json
{
  "video_requests": [{
    "id": "vr-1", "source_id": "SOURCE_ID", "start": 12, "end": 18,
    "conclusion": "是否应把日落改为镜头转向阴影",
    "alternatives": ["太阳下降", "镜头转向阴影"]
  }]
}
```

`video_observations`每项包含`id/request_id/source_id/status/reviewer/description/modalities`；`reviewer`为`ROOT`，`modalities`只填实际使用的`video`或`audio`。成功项必须有`observed_range`，失败项保留`error`，例如：

```json
{
  "video_observations": [{
    "id": "vo-1", "request_id": "vr-1", "source_id": "SOURCE_ID",
    "status": "success", "reviewer": "ROOT",
    "description": "镜头从太阳方向转向阴影区域", "modalities": ["video"],
    "observed_range": {"start": 13, "end": 17, "domain": "source_seconds"}
  }]
}
```

同源重叠请求返回`reused_evidence_ids`并只提取未覆盖区间；若全部已有成功观察覆盖，`prepared_clip.status=reused_observation`，直接引用既有证据，不再读取。缺段只有一个时由`prepared_clip.path/clip_offset/start/end`描述，多个时用`prepared_clip.parts`列出各片段。

仅在原生视频实际可用时填写这套观察字段；通常用已核实的文件内`source_seconds`，不要让每次复核都自行选择一套时钟。已有`clip_seconds`/`pts`调用继续兼容：单片段秒使用实际`clip_offset`，不能假定等于原请求start；多片段须用`observed_range.clip_offset`明确所读part，不能跨未读间隙或超过实际`video_start/video_duration`。PTS须有可验证的`time_base/first_pts`映射。程序归一化并校验；不能核实范围就不提交成功观察。

`review_revision`包含`id/reviewer/base_revision/base_daily_sha256/operations/unresolved`，可附`summary/summary_evidence_ids/visual_change_dispositions`。基线字段直接复制`final-review-package`的`revision_baseline`：`base_revision/base_daily_sha256`以及`targets`中的`category/number/expected_sha256`，不自行猜写或计算。每个operation含`category`（`events`或`interest_points`）、`number`（基线列表从1起）、`expected_sha256`及`replacements`（完整Finding列表，沿用日级schema）。空列表删除，多项替换拆分；合并时保留一个替换并删除其余目标。新增用`number: 0, expected_sha256: null`。summary改变时同时给合法证据引用；未解决项不能借修订获得批准。

`visual_change_dispositions`逐项记录`review_id/change_sha256/status/evidence_ids/reason`；`status`为`superseded`或`retained`。`review_id/change_sha256`直接复制复核包`revision_baseline.visual_changes`。处置针对原canonical记录摘要，证据必须合法；反证视频须同源且覆盖相关时段，不能以新文字覆盖原动态审计。

## 一次合并修订

`final-review-package`提供草稿基线与原条目摘要。ROOT汇总一份修订，明确必要增删、拆并、字段/证据修改、冲突处置及未解决项；绑定原revision和旧条目摘要，不能仅靠可漂移finding编号。`attach-review-context --context FILE`验证并保存修订及新增观察。快照变化时拒绝过期输入，重新准备复核上下文，不覆盖后来结果。

未改判无需日级回流；纯`reason`修改仍用`finding_text_corrections`原路径。结构、证据或当前事实处置变化时，`daily-package`显式带入`prior_daily`、`revision_scope`与`expected_daily`，语义Agent按`expected_daily`填写完整纠偏日级结果，严格保留未改事实，复用严格验证；同基线同修订重放返回`replayed=true`，不得重复事件或证据。

已接受canonical `visual_changes`保留原审计，不覆盖删除。视频反证通过当前日级事件和处置关联冲突及替代结论。渲染及查询仅把当前处置认定的结论作为有效事实，避免把原结论和反证同时用于检索。

纠偏后执行完整下游链：

```text
attach-review-context --state STATE --context REVIEW_CONTEXT_JSON
daily-package --state STATE
# 语义Agent按包写完整纠偏daily结果
geography-package --state STATE --daily CORRECTED_DAILY_JSON
# 地理Agent按新包重建全部finding键及摘要
import-geography --state STATE --result NEW_GEOGRAPHY_JSON
render --state STATE --daily CORRECTED_DAILY_JSON
final-review-package --state STATE
# ROOT填写新模板，blocking_remaining必须为0
approve-final --state STATE --reviewer ROOT --reason REVIEW_SUMMARY --review-result ROOT_REVIEW_JSON
publish --state STATE
```

以上命令均由`scripts/vlog_daily_index.py`提供。daily摘要变化使全部旧地理结果失效，不能只补改动项。新审批绑定纠偏后的全部输入及三成果；输入改变即失效。同一基线只接受一份合并结构修订；后续GPS修订开启新revision时，旧修订归档至history，不锁死新基线。一次修订应用后只做必要验证，剩余问题明确保留或交回ROOT，不自动递归初筛。中断先核revision并复用成功证据和操作记录，不重复读取相同片段。

三成果仍逐文件发布、Markdown最后，不具有整体事务。失败保留`state/publication-recovery/摘要/`中的journal及旧可用三成果，不能标`published_verified`；读端检查run/revision/hash，不一致则拒收或stale。DuckDB只接受完整一致的一组。

## 启用与回滚

先在隔离输出生成候选，不自动回写旧正式成果，不批量补看历史原片。按[验证方法](release-verification.md)完成兼容回归与同素材对照后，走现有审批/发布路径。包含新视频观察或结构修订的三成果使用`schema_version="2"`，旧快照继续为`"1"`；旧程序不能忽略未知合同后继续批准。

回滚时恢复旧程序及最后一套旧合同正式成果，隔离新候选与索引，保留素材标识和修订审计；不能用旧验证器批准新版事实。
