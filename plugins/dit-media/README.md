# dit-media — 素材归档与 DIT

按使用者现有规范归档相机视频和照片，核对复制结果、统一同卷归位、维护近源 CSV，并按需分析或修复损坏视频。照片归档读取 PhotoPicker 和 Lightroom Classic 的同名 XMP 旗标。

## 安装

此插件版本为 `0.4.3`，技能位于 [`skills/dit-media/`](./skills/dit-media/)。

Claude Code：

```text
claude plugin install dit-media@cc-plugins
```

Codex：

```text
npx skills add WooDragon/cc-plugins -g
```

选择 `dit-media` 和 Codex 安装目标，或将整个 `skills/dit-media` 目录复制到自己的技能目录。使用时请求“按现有规范归档这张卡的视频并校验索引”，并指定本次源目录、素材根和任务范围。

## 依赖与配置

归档工具使用 Python 3.10+ 标准库。Windows 优先 FastCopy，Linux/macOS 优先 rsync；媒体判读使用 FFmpeg/ffprobe、ExifTool，修复按需使用 untrunc。第三方工具由使用者从官方来源安装，源码不携带工具二进制。

每次提供实际的源根、素材根及工具位置；盘符、UNC、挂载点和工具目录均无固定默认值。先读取目标库现有规范，不自动创建或迁移索引，也不自动清卡或删除媒体。工作流与命令见 [`SKILL.md`](./skills/dit-media/SKILL.md) 和[工具说明](./skills/dit-media/references/tools.md)。

目标库允许时，依次优先使用可用的移动硬盘、本机磁盘和 NAS 同卷临时目录。归档校验及相应下游处理完成后，按记录清理本次临时副本。详见[传输路径与清理](./skills/dit-media/references/transfer.md#选择传输路径)。

归档素材默认只读（文件 644、目录 755）。归位后检查权限位，可见性以共享端另一只读账号确认为准，详见[权限与可见性](./skills/dit-media/references/transfer.md#权限与可见性)。

新批次可使用[传输清单和单遍回执](./skills/dit-media/references/tools.md#传输清单与单遍回执)生成复制白名单、查询落盘进度、校验并衔接归位与清理。复制仍由 rsync 或 FastCopy 执行。

## 照片选片

归档照片时以全卡快照读取同名 XMP。打叉照片始终跳过。有勾时归档勾选组并请用户确认未标记组，无勾时默认归档所有非叉照片。每次清卡需用户核对实际卡根、设备、删除范围和正式归档路径，再在终端确认准确卡根。当前明确打叉的照片组可免核对备份，其他素材仍遵守正式归档与备份要求。见[选片清单与清卡用法](./skills/dit-media/references/tools.md#另行授权清卡)。

## 索引与查询配合

索引继续使用 UTF-8 BOM CSV 十列：`路径,原名,来源,大小,SHA256,校验,状态,配套,关联,备注`。当前路径、配套和关联相对于素材根；来源保留历史位置。CSV 与库内说明由原归档流程维护，格式见[索引说明](./skills/dit-media/references/index.md)。

需要跨日或跨库检索时，可另用 [vlog-daily-index](https://github.com/WooDragon/cc-plugins/tree/main/plugins/vlog-daily-index) 的可选 DuckDB 查询层读取明确指定的 DIT CSV 和每日索引产物。查询不改变 CSV 格式，也不代替归档校验；归档完成后按需刷新查询库。

## 验证

在技能目录运行：

```text
python -m unittest discover -s scripts -p "test_*.py" -v
python scripts/dit_tools.py --help
```

测试使用独立临时目录与合成数据，不访问真实媒体库。FastCopy 日志解析当前支持 4.2.1 英文 UTF-8 格式；工具版本、日志格式或平台变化时，先用小样验证。
