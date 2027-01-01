# 全天运动区间

可从已登记的素材清单测量静稳、横移、俯仰和其他运动候选。命令读取原片并将近源数据和状态分开保存。测量只需要本机状态目录、注册的原片以及支持 `motion --scan` 协议的 VP 工具，可在语义和地理结果完成前运行。

## 运行与续作

新日给现有 `init` 命令加 `--motion-tool VP_BIN`，之后按正常流程运行 `continue-day`。VP 工具应支持 `motion --scan --sampled-version` 声明的采样输入契约。帧和音频的现有解码分支可以同时提供运动灰帧。每源完成后生成摘要，短暂保留的灰帧用于有界续作。旧日可独立回填。从 Skill 目录执行以下命令。

```text
python scripts/vlog_daily_index.py measure-motion --state LOCAL_STATE --motion-tool VP_BIN --source-id SOURCE_ID
```

从 Node 源码入口运行时，使用 `--motion-tool NODE_BIN --motion-tool-arg=PATH_TO_VP_CLI`。省略 `--source-id` 测全日，也可重复指定来源 ID 或已登记相对路径。默认使用该运行登记的 FFmpeg 和 ffprobe，可用同名参数显式覆盖。能够从登记信息核对源时钟时复用原 probe。结果包含逐源状态、缓存命中数和工具错误。

缓存放在 `LOCAL_STATE/motion`，用源指纹、工具版本与测量参数识别。每源记录独立核对，已完成证据重跑可复用，失败源可按状态重试。源改动时要先重新核对来源登记。普通查询直接读取已发布的摘要。

## 发布与检索

`AI_事件与兴趣点.json` 可包含 `technical_intervals` 和 `coverage.motion`。前者保留运动段、原 PTS 及可用的残差和方向一致性，后者记录逐源有效窗口、缺测区间及原因。所有秒数都在源文件播放时间轴上。`last_observed_pts` 是闭端的末帧观测。已知帧呈现结束时，`end` 使用可信的右开界。只知道末帧本身时，`end` 为空并保留观测点。区间查询使用同一发布范围和同一 `source_id`，并核对有效覆盖。旧日无运动字段时按未测处理。

运动摘要变化会使旧终审批准失效。日语义与地理证据仍相符时继续使用，重渲染完整三成果并走终审、发布和回读流程。检索按[查询说明](query.md)刷新本机 DuckDB 缓存。
