# 运行与任务包接口

本地状态manifest.json + state.sqlite3由协调器单写，不要同时运行两个修改同一主状态的命令。媒体多路仅使用已验证设备槽位，ASR固定1请求；视觉Agent可与本地处理并行，但不得改manifest/SQLite。独立视觉领取小状态允许与长媒体命令并行，详见[并发约定](concurrency.md)。

默认视觉调度入口为[vision-work](vision-work.md)，按原包组成有界工作组；各成员原schema/result_path和本文件以下校验保持。`vision-queue`继续作为逐包兼容入口，旧claim不自动迁移。

`config.vision_concurrency`是视觉Agent上限，最高6；由主控结合ready积压与当前真实空闲名额消费，不建立额外后台调度器。少包少开，实际为`min(配置上限, 真实空闲名额扣除所需语义Agent名额, ready包数)`；已有claim计入正在运行数量，不能重复领取或保持6空转。它独立于媒体槽位与`asr_concurrency=1`。本地配置的8子Agent目标不等于当前会话可用8槽。同包只分派一个worker，每包写自己的result_path，主控统一导入；排队背压不减少采样/视觉覆盖，视觉Agent不得调用ASR。

角色派发由主控执行：视觉Agent仅负责逐帧可见内容及证据记录，其events/interest_points是候选；语义Agent以high推理汇总跨帧、跨文件、ASR与GPS；ROOT当前旗舰做最终质量审查，且仅ROOT依据较强错漏证据决定定向补采。`config.model_roles` 记录这项约定。复用已有结果，不全量重审；模型补抽请求不自动触发提取。最终审查通过后才能发布和清理。

Python 3.12；`requirements.lock` 是固定版本依赖。FFmpeg 记录真实来源/版本/哈希，路径通过 init 参数提供，运行中不下载更新。全部 paths 可含中文与空格，调用进程使用参数数组。

先检索必需行程并确认素材/GPS/可信DIT，随后按依赖调用；有已采纳补采时局部回流，不重新init：

```text
vlog_daily_index.py init --source SOURCE --state LOCAL_STATE --temp LOCAL_TEMP --date YYYY-MM-DD --ffmpeg FFMPEG --ffprobe FFPROBE --service URL --asr-model MODEL_ID
vlog_daily_index.py attach-itinerary --state LOCAL_STATE --itinerary ITINERARY_JSON --map-evidence MAP_CACHE_JSON
vlog_daily_index.py hardware --state LOCAL_STATE --source-id SOURCE_ID
vlog_daily_index.py prepare --state LOCAL_STATE
vlog_daily_index.py asr-json-sample --state LOCAL_STATE --source-id CAMERA_ID
vlog_daily_index.py audio --state LOCAL_STATE --discover --chunks 1 --source-id CAMERA_ID
vlog_daily_index.py audio --state LOCAL_STATE --acknowledge VERIFIED_TERMINAL_EVIDENCE
vlog_daily_index.py audio --state LOCAL_STATE --protocol VERIFIED_PROTOCOL_JSON
vlog_daily_index.py continue-day --state LOCAL_STATE --protocol VERIFIED_PROTOCOL_JSON --gps GPS_JSON
vlog_daily_index.py packages --state LOCAL_STATE --gps GPS_JSON
vlog_daily_index.py import-results --state LOCAL_STATE
vlog_daily_index.py daily-package --state LOCAL_STATE
语义Agent事件/兴趣点结果后：
vlog_daily_index.py geography-package --state LOCAL_STATE --daily DAILY_JSON
地理Agent完成地点及主要地标/自然景观身份核验后：
vlog_daily_index.py import-geography --state LOCAL_STATE --result GEOGRAPHY_JSON
ROOT逐区间决定补采候选，有采纳时仅补局部并回流受影响依赖：
vlog_daily_index.py supplement --state LOCAL_STATE --list-requests
vlog_daily_index.py decide-supplement --state LOCAL_STATE --request-id REQUEST_HASH --decision accept --reviewer ROOT --reason EVIDENCE_BASED_REASON
vlog_daily_index.py supplement --state LOCAL_STATE
vlog_daily_index.py render --state LOCAL_STATE --daily DAILY_JSON
vlog_daily_index.py final-review-package --state LOCAL_STATE
ROOT填写自动生成的final-review.template.json后：
vlog_daily_index.py approve-final --state LOCAL_STATE --reviewer ROOT --reason REVIEW_SUMMARY --review-result ROOT_REVIEW_JSON
vlog_daily_index.py publish --state LOCAL_STATE
vlog_daily_index.py cleanup --state LOCAL_STATE
```

仅当用户明确要求且 `init` 已完整探测所有来源均可读、`audio is false` 时，才可改用全静音入口；它不接受 service 或 protocol，且任何未完成探测、有声或不可读来源都不能恢复：

```text
vlog_daily_index.py init --source SOURCE --state LOCAL_STATE --temp LOCAL_TEMP --date YYYY-MM-DD --ffmpeg FFMPEG --ffprobe FFPROBE --no-asr
vlog_daily_index.py continue-day --state LOCAL_STATE --gps GPS_JSON
```

`--blocks`/`--chunks` 是有界批次，用完当前批次继续同一state，不能当总预算。`--source-id` 可重复给来源id或相对文件名，适合3类小样；整日运行省略该筛选。

`continue-day`是单协调器的自动续跑入口：每个≤5分钟源块只有一个在途任务，已验证媒体槽位可并行；未有图片时同时出图/WAV，已提取的块只补WAV。本地PCM块再切30秒ASR片，单ASR worker完整消费流；worker只返回结果，协调器写SQLite/manifest。新run的`block_visual_v1`仅按完整稳定块生成纯视觉包，ASR随后到达不改变其包身份，语义Agent的日汇总仍带全程适用音频转写；旧run缺省legacy保留既有包和缓存。ready/在途/派生空间阈值产生背压并保存原因，暂停后同state继续，不重抽成功块。显式纠正已有结果可用`import-results --refresh --source-id SOURCE_ID`重新校验，不触发模型或改原始转写。

常规有声模式的 ASR 协议JSON终止条件必须来自真实完整响应：可以是`terminal_field/terminal_value`或明确的`final_event`，`text_field`必须存在于终止负载，`precision`为`chunk`或验证过的服务片段精度。支持`text/event-stream`（httpx-sse）和`application/x-ndjson`（HTTPX逐行+标准JSON解码）；完整响应不以EOF单独判成功。发现样本保存流事件与终止证据。配置错误不重试；未知状态全局gate持久阻断。显式恢复必须有旧任务已结束/服务恢复证据。全静音模式不创建或解释此协议。

`asr-json-sample`显式发送`stream=false`，按来源身份和片段保存本地WAV。它读取完整HTTP 200响应，支持单对象`application/json`，以及恰好一行完整结果对象的`application/x-ndjson`或`application/ndjson`。非流式NDJSON须提供`text`、`segments`、`language`、`generation_tokens`及`total_time`；流式增量、流式终止记录或多条对象均不能作为完整结果。`stream=true`仍按验证过的流式协议从首条记录读到明确终止和EOF。

已实测一种非diarize流式协议：`terminal_field=is_final`、`terminal_value=true`、`text_field=text`、`text_mode=deltas_before_final`、`precision=chunk`。末条text为空但is_final=true，全文来自此前增量，完整读至结束再提交；增量start/end未表现为可靠音频词时码。核实终止后用`adopt-json-sample --protocol FILE --reason EVIDENCE`导入成功缓存。此前误将完整非流式NDJSON交给流式解析器的旧运行，按[恢复](recovery.md#复用曾被旧解析器拒绝的非流式样本)处理。

## 中文句级对齐

新建有声运行默认使用亮点定向对齐。`render --daily` 校验日语义和地理结果后，在生成待审三成果前处理选中的中文转写。优先级为 `high` 的 `events` 或 `interest_points`，只选择其 `clips[].evidence_ids` 直接引用、同源且与该片段重叠的原转写父块。粗时码只选所引父块。已读取且源时码可核验的相机亮点，在源内前后各取最多 5 秒，用最少的原上传父窗口覆盖。缺少目标证据、原上传音频或可靠时钟时保留原转写，自动流程不重新读取原片。

相机亮点支持可识别 DJI MP4 的 `hglg` 记录和已登记 Sony XML 的 `ShotMark1`、`ShotMark2`。Sony 帧号需与 MP4 的恒定播放帧率及帧数对得上。登记阶段只读取有界标记元数据，无法核实来源或映射的标记不触发对齐。

`init --align-asr` 选择全量对齐，`continue-day` 完成转写后处理所有适用且成功的中文转写。`init --no-align-asr` 关闭自动对齐。已有运行保持其创建时的策略，明确全静音的运行不启用对齐。对齐与转写使用同一服务及单请求队列，能力核验以该部署是否支持 [stt_proxy 强制对齐协议](https://github.com/WooDragon/stt_proxy/blob/476cad286d8e8ddc636cca63689bb38897377f70/docs/operations.md#L201-L253) 为准。发送音频需有当前授权。

请求用原上传 WAV 和对应完整原文，设置 `model=mlx-community/Qwen3-ForcedAligner-0.6B-8bit`、`language=Chinese`、`stream=false` 和 `diarize=false`。响应为完整的单行 NDJSON，`items` 附相对 WAV 零点的起止。对齐结果按音频与原文身份缓存，从 WAV 样本时钟映射到源播放秒。缺时码、回指歧义或跨块冲突按受影响的句标记复核。文本内容可另行复听核验。传输状态未知时使用与普通 ASR 相同的全局 gate 和恢复入口。

`status` 显示最近批次的模式、选中窗口、实际请求、复用和降级数。`render` 报告本次执行，缺口可在降级或部分完成的状态下按原块复核。如需重试有明确范围的父块，使用下列手动入口。

手动对齐或有界补齐旧运行时，在已确认的状态副本中指定批次和目标。优先用可核验的原 WAV，下列第二个命令仅用于授权重新从原片提取同段的情况。

```text
vlog_daily_index.py align-audio --state LOCAL_STATE --source-id SOURCE_ID --chunks 1
vlog_daily_index.py align-audio --state LOCAL_STATE --parent-id PARENT_ID --reacquire
```

`AI_音频转写.json` 可选的 `utterances` 以 `source_id` 分组。每句保留独立 ID 和对应的父转写证据 ID。`precision=service_segment` 为已映射句时码，`precision=chunk` 使用整父块范围。粗句可能附有 `anchors`，保存可定位的部分原文和对应源秒，供复听。字符区间是原句的 Unicode 代码点半开区间。`review_reasons` 和 `text_status` 提供时码或文本复核线索。源历史转写和证据 ID 保留。对正式三成果的改动仍走渲染、终审、发布和回读，再刷新 DuckDB。见[恢复](recovery.md#定向补齐旧转写的句时码)和[检索](query.md)。

## 视觉包与结果

视觉包：`package_id`、`source`、`core_frame_ids`、`frames`（含必要边界上下文）、`transcripts`、`gps`、`interval`、`result_schema`、`result_path`。新模式另有`visual_package_mode/transcript_policy`且transcripts为空；完整独立ASR仍交语义Agent。帧ID和时间不可改写；所有图片实际读取后回传，GPS只允许引用提供的记录。

结果遵循包内 JSON Schema。顶层：`package_id, analysed_frame_ids, observations, events, interest_points, supplemental_requests, summary`。每个 observation 用合法来源/开始/结束/description/evidence_ids 覆盖全部核心帧；每个 finding 包含 title/type/reason/confidence/priority/needs_review/clips/location。clip含 source_id/start/end/precision/evidence_ids。事实引用必须可核验；priority与confidence分开；无明显事件可写明确观察并给空events/interest_points。

含 `screening_contract=display_frame_v1` 的视觉包可附 `screening`。每条含 `frame_id`、`kind`、`status`、`description`，按需附 `roi` 或 `visible_text`。仅引用实际观察的核心帧。`kind` 支持 `readable_text`（招牌或品牌字）、`foreground_person`（前景人物）、`edge_intrusion`（手、支架等入画）、`subject_detail`（主体清晰度）和 `face_detail`（脸部清晰度）。`status` 为 `not_detected`（该帧该项已查未见）、`unknown`（可疑目标无法辨清）、`observed`（已看清对象或所查细节清楚）、`issue`（观察到具体遮挡或清晰度问题）。文字可读时逐字填写 `visible_text`，部分可读时只保留可见字符并标为未知。缺条目表示未评估。同帧可有不同对象的同类观察，已查未见与同帧同类的其他状态互斥。

`roi` 是所看预览左上原点、显示方向的归一化 `[x,y,w,h]`。事件 JSON 的可选 `screening` 由已校验结果投影，追加从原帧派生的 `source_id`、`time`（实际源播放秒）和 `precision`。一条记录对应一个采样时点。来源的可选 `display` 由已有 ffprobe 视频流生成，`width`、`height` 是正交旋转后的栅格像素尺寸，`rotation` 保留探测角度，`playback_fps` 和 `playback_fps_basis` 依探测结果提供。帧率用于展示和筛选，源时码仍用实际帧证据。筛查沿用现有读图和审批流程，最终选片按实际窗口、取景及原片回看。

补抽候选`{source_id,start,end,reason}`。`supplement --list-requests`给出`request_id`（原请求字典稳定摘要）；ROOT用`decide-supplement --decision accept|reject --reviewer ROOT --reason ...`逐项记录。拒绝仅移除该pending并保留审计，采纳仍保留pending直至对应包全部验证；未决定不执行。首轮开始后不能采纳新的第二轮区间；首轮包仍可指出不确定性，保留复核说明而不递归自动补抽。reviewer字段是宿主侧约定和审计，不是身份认证系统。

旗舰的最小补证、可选视频证据和绑定基线的一次结构修订见[旗舰复核](flagship-review.md)。`attach-review-context`保存正式证据与修订，`daily-package`导出回流材料；纯`finding_text_corrections`只改reason，不能表达拆并、时间或证据修正。

`final-review-package`生成综合证据JSON/preview/模板；ROOT完成行程与实际、GPS路线/全部停留、时间地点、视觉/转写、主体地标、补采六维审查，逐问题写处置，有依据未知可作为限制。`approve-final --review-result FILE`要求ROOT结论、全维度覆盖、每问题disposition与blocking_remaining=0，绑定输入及三SHA256。`publish`复核完整覆盖/终态/组摘要/审查与未变依赖；证据或成果变化须定向重审，不新增用户确认。程序只检查记录和绑定，不替代语义审查或提供身份认证。

日汇总JSON最小结构：`summary`、`summary_evidence_ids`、`events`、`interest_points`。finding结构与视觉包相同，clip可跨合法source。语义Agent（high）读取已校验记录与完整转写做语义合并；程序检查来源、时间、证据及原精确位置。未完成音频/核心视觉不生成日汇总；未决定补采候选可供后续专门地理分析，已采纳未完成补采不能当作最终完成。v0.1.1最终render还要求必需行程与专门地理阶段；缺阶段只保留state/status，不把不传daily的旧用法当完整报告。

## 每日目录命名

已审过的语义/地理证据之后，用`naming-plan --config FILE --library-root ROOT --index CSV`保存dry-run计划；配置含`date/main_region/themes/reviewer/reason`，主题2–3个，区域为当前用户/行程确认的固定前缀。`naming-review --plan FILE --reviewer ROOT --reason ...`绑定计划；用户已授权实际改名时才`naming-apply --plan FILE`。不新增逐次用户确认。支持边界、当前路径与历史证据区别、迁移后重渲染/终审及原计划恢复见[命名约定](naming.md)。本轮仅更新规则时不调用apply。

原`location`字段只能逐字引用提供的精确GPS记录或null；不要把有依据的近似地区/景点推断塞入该字段。v0.1.1另有必需的[行程与专门地点关联](geography.md)阶段，用独立`geography`表达有来源的近似判断、置信度与替代候选。无证据不猜具体山名；原始转写保留原话与重叠边界，禁止视觉Agent改写转写JSON。

只有ASR证据的clip不能使用视频帧精度，粗chunk必须保留所引转写的完整起止范围与chunk精度；服务端确实验证过的service_segment按其原小区间引用。混合真实画面证据不因此禁用已观测的帧时间。正常首次`geography-package`会从当前GPS/已验证帧位置构建关联与停留覆盖，不开启新revision；`gps-review-package`仅用于已完成后的定向修订。

## 已完成索引的GPS定向修订

用户为本次行程提供GPS即确认随行；仍保留可信时钟/播放倍率/120秒缺口门槛。对已完成可读覆盖的run，可运行：

```text
vlog_daily_index.py gps-review-package --state LOCAL_STATE --gps GPS_JSON --reason USER_SUPPLIED_TRIP_GPS_EVIDENCE
```

该入口只关联现有frame_id、源时钟、GPS窗口与停留，不读媒体、不调用ASR、不重建视觉包。它在state写`gps-association.json`和`gps-review.package.json`，包含此前daily、原已校验观察/完整转写、新关联和结果schema。旧包ID/视觉结果保留；已发布版本的本地三成果先备份到state内revision目录，并保存publication_history，当前published_verified失效。每次调用开启一次新revision；中断后复用已有`gps-review.package.json`和指定结果路径继续，不能反复调用该入口当作恢复。

主控让语义Agent（high）仅分析受影响的时间/GPS/停留关联，写指定`gps-review.result.json`完整DailyResult；停留相交只代表空间时间重叠，不自动变活动或触发补采。v0.1.1随后按必需行程重新生成受影响geography并完成专门地点/主体分析，再render、final-review-package、ROOT实质审查、approve-final/publish及回读；成功视觉/转写不重跑。新增精确location逐字引用`gps_association.frame_locations`完整记录且clip含其帧/来源，旧location由证据帧确定归属。
