# 标准化归档工具

入口：[scripts/dit_tools.py](../scripts/dit_tools.py)。Python 3.10+，仅用标准库；用本机实际 Python 路径运行，不写死盘符、设备、日期或运行时位置。`--help` 查看参数。

成熟工具负责复制、媒体哈希与元数据读取：FastCopy/rsync、标准哈希工具、ffprobe、ExifTool（大文件加 `-api LargeFileSupport=1`）。本工具负责盘点、校验记录核对、同卷归位、索引发布和明确授权后的清卡；不转码、不猜测拍摄参数、不跨卷搬运。新增能力应扩展本工具并补测试，不再为同一流程手写临时执行脚本。

所有 JSON 使用 UTF-8；输出文件必须不存在。清单、计划和回执放在同一个任务临时目录，不能放进被盘点的源目录。以下 `python` 指已确认的解释器，路径参数按实际环境填写并加引号。

## 1. 源清单

```text
python dit_tools.py snapshot --root <本次源目录> --out <source.json>
python dit_tools.py check-source --snapshot <source.json>
```

记录完整文件集合、大小和纳秒修改时间；第二条在复制结束后检查源是否变化。它不计算媒体哈希，不把大小/时间一致冒充内容校验。拒绝链接或越界目录。

### 照片选片清单

归档照片时，使用整张卡的快照，以全卡照片组判断是否存在勾选。使用备份盘时，`snapshot --root` 应指向这一张卡的完整副本。命令使用快照的根作为整个选片范围，归档范围须在选片后落实到映射。

```text
python dit_tools.py photo-selection --snapshot <source.json> --out <selection.json>
```

同目录、同主文件名的照片及 XMP 属于一个组。如 `DCIM/100MSDCF/DSC00001.ARW`、`DSC00001.JPG`、`DSC00001.xmp`。支持 PhotoPicker `xmpDM:good` 的 `true`、`false` 和空值，以及 Lightroom Classic `xmpDM:pick` 和 Nitro `Flag` 的 `1`、`-1`、`0`。按命名空间读取属性或元素。星级、颜色、Photo Mechanic `Tagged`、隐藏文件和 Sony `PRIVATE/M4ROOT` 视频目录中的相机附属文件不参与照片选片。

- `rule: picked` 表示卡上有勾选。勾选组进入归档，打叉组跳过。无旗标及无侧车的组为未标记，请将报告中 `action: confirm` 的组列给用户。
- `rule: non_rejected` 表示确认全卡无勾。未标记及无旗标照片默认归档，打叉仍跳过。整卡全叉时 `status` 为 `ready`、`archive_files` 为 `[]`；跳过照片传输，视频仍按各自清单处理。
- `rule: review` 表示有证据待复核，例如 XMP 损坏、旗标冲突、孤立勾选 XMP、同名分组歧义，以及仍有照片或 XMP 的 PhotoPicker 数据库记录缺少匹配证据。数据库以只读方式核对，空库和照片、XMP 均已不存在的历史记录忽略。CLI 写出 `issues` 并退出 1，`archive_files` 为空。保留报告，复核后用全卡快照重新规划。

确认后在同一快照上另写报告。`--include-unmarked` 可逐组重复，参数取报告中的 `group` 相对路径。用户确认跳过剩余组时，加 `--skip-remaining-unmarked`。

```text
python dit_tools.py photo-selection --snapshot <source.json> --out <confirmed.json> --include-unmarked 'DCIM/100MSDCF/DSC00002' --skip-remaining-unmarked
```

报告含 `root`、`status`、`counts`、`groups` 和 `archive_files`。根据 `root` 解析 `archive_files` 的相对路径，逐文件形成照片的源→目标映射和复制清单。升级后重新生成选片报告，旧版候选可能包含打叉组。在确认待定组后固定完整映射，或根据用户明确的部分归档范围采用已确认文件。视频分支按原有流程形成映射。

开始复制前，按同样的确认参数另写一份最新选片报告，核对 `rule`、`status`、`groups` 和 `archive_files` 与建映射时一致。有变化时重新确认受影响组。复制前后用同一快照运行 `check-source`，检查文件集合、大小和时间。复制回执只对应本次实际归档文件，整卡完整性与清卡另行判断。

## 2. 复制结果回执

### 传输清单与单遍回执

确认介质和目录后，给 `--paths` 一份已批准的源相对路径 JSON 数组，例如 `["DCIM/A.JPG", "DCIM/A.xmp"]`。也可直接使用 `status` 为 `ready` 的照片选片报告。每一段复制保留原相对路径，归位时再改名。全卡快照和前后 `check-source` 继续用于检查集外素材及元数据变化。

```text
python dit_tools.py transfer-plan --source-root <本段源根> --target-root <目标上尚不存在的本批临时目录> --paths <approved.json> --out <transfer.json> --files-from <copy.txt>
python dit_tools.py transfer-check --plan <transfer.json>
python dit_tools.py verify-transfer --plan <transfer.json> --out <receipt.json> --progress
```

`transfer-plan` 预检并独占打开两个任务输出，随后在已确认的目标父目录下独占创建本批目录，冻结源文件身份、大小和目标根身份，并在目录内写入所有权标记。任务记录与复制白名单放在源、暂存根之外。默认生成 rsync 相对路径白名单，`--list-format fastcopy` 生成 FastCopy `/srcfile` 的绝对路径列表。FastCopy 若不能保留同样的目标相对目录，按不会混名的同级子批分开传输并核对实际映射。计划写入失败时按确证身份回收本次新建的输出和空暂存。复制重试沿用同一计划，不重新认领目录。工具遇到卷身份改变（包括 NFS 重新挂载）会停止；确认真实设备或共享后再复核，在活动计划上不得静默忽略原身份。

`transfer-check` 报白名单总量和实际可见的文件大小，复制进度不构成校验结果。`verify-transfer --progress` 在 stderr 报本次读回字节及已核对文件数，stdout 返回最终结构化摘要。它从文件流直接产生兼容既有 `sha256-manifest` 的回执，每个需要验证的端点最多读一遍，不预先另跑哈希文本。读取前、打开后及读取后核对文件身份并在整批结束再次核对。该回执供 `relocate-plan --receipt` 使用。

经中转时，第一段完成后先校验中转。第二段可从同一个中转根拆成多个 NAS 子批。对每一个子批传 `verify-transfer --source-receipt <第一段回执>`，沿用精确对应的已验路径和身份，拒绝新增或改变的条目。在可检测文件变化的介质上只读回本段目标。Windows 或无法可靠区分修改时间与文件变化的介质会单遍重读本段源，并对照上一段的摘要。只使用本次任务工具生成的可信回执，操作期间保证批次单一写者。

```text
python dit_tools.py relocate-plan --root <素材库> --mapping <最终归位映射.json> --receipt <receipt.json> --out <move.json>
python dit_tools.py relocate-apply --plan <move.json> --out <archive.json>
```

`relocate-apply --out` 对此类回执记录归位后的精确文件身份，供索引和清理使用。正式路径须在回执链登记的全部暂存根之外，也须在其他可识别的 DIT 暂存根之外。恢复已部分归位的旧执行时，补读先前移动的文件以建立新证据。需要额外读回时仍以原回执摘要核对。索引中的 `evidence.receipt` 指向 `archive.json`，`evidence.path` 填回执中的确切 `archive_path`。索引预检及发布各自复核正式文件身份，介质无法提供可靠变化时间时读实际文件验证摘要。发布并回读需要的索引后，再进入清理预演。

### 安全清理预演

`archives.json` 是最终归位证据数组。例 `[{"receipt":"<archive.json 绝对路径>","index":"<对应索引绝对路径>"}]`。归档视频须提供已发布索引，并以每个视频的确切路径、大小和 SHA-256 对账。随视频入库的配套文件可通过同一归档证据中已核实的索引行的 `配套` 精确路径对应，目录引用或无关索引行不能提供清理依据。无需索引的照片库用 `"index":null`。按多个目标归档时全部列出，覆盖该中转批次的每个已校验文件。库有既有多配套分隔符时给对应条目增加 `separator`。

清理会沿回执的来源和暂存路径复核视频扩展名。若已有正式文件未保留原视频扩展名，先修正归位映射并重建回执和索引证据。

```text
python dit_tools.py cleanup-plan --transfer-plan <transfer.json> --receipt <receipt.json> --archives <archives.json> --out <cleanup.json>
python dit_tools.py cleanup-apply --plan <cleanup.json> --confirm
```

第一条只生成预演。核对预演后，确认上面[临时副本清理](transfer.md#清理本次临时副本)的下游条件已经满足，才用 `--confirm` 删除。工具只处理由 `transfer-plan` 创建并仍可验证所有权的临时目录，再核对当前正式归档及所配置索引。匹配本批媒体或目录并通过签名检查的 AppleDouble、符合本批路径结构的 Synology `@eaDir` 预览与元数据列入预演，其他未知文件与链接、挂载或身份变化会阻断。预演到执行之间出现变化时重新复核，不能绕过保护直接删除。工具在移除所有权标记前，把收尾记录保存在清理计划旁。最后移除空目录若中断，修复权限等原因后以同一计划续跑。任务记录保留到收尾回查完成。

### 另行授权清卡

清卡始终由用户另行授权。先关闭 PhotoPicker 等可能写卡的程序，确认实际相机卡与拟删范围。诊断和预演只读取卡，预演记录保存在卡外。macOS 可识别原生 SD 和经验证的 USB 读卡器（Lexar RW310 的设备 VID/PID 与物理整盘 IOKit 归属须吻合），USB 还须是具有卷 UUID 和同卷 `DCIM` 的可卸载 FAT/exFAT 分区。Linux 仅接受能取得 SD CID 的原生 MMC/SD 挂载。其他设备及 Windows 保留原片。普通可移动盘、镜像、网络共享和挂载目录下的任意子目录都不符合条件。

```text
python dit_tools.py card-clear-check --card-root "<实际卡的完整挂载根>"
python dit_tools.py snapshot --root "<实际卡的完整挂载根>" --out "<source.json>"
python dit_tools.py card-clear-plan --card-root "<实际卡的完整挂载根>" --snapshot "<source.json>" --rejected-only --out "<clear.json>"
```

`--rejected-only` 列出当前旗标明确的同目录同名打叉组，可以全为空，且不读取 NAS 证明。预演会列明实际卷、原片路径、组、依据及可能被系统一并移除的同名 AppleDouble。工具从不主动删除隐藏伴随项，同名隐藏项若不是验证通过的 AppleDouble 则停止。

若用户限定了照片范围，或同批还要清理已备份视频和照片，将获准路径写成 UTF-8 JSON 数组并改用 `--paths '<approved.json>'`。例如 `["DCIM/100MEDIA/A.ARW", "DCIM/100MEDIA/A.JPG", "DCIM/100MEDIA/A.xmp", "PRIVATE/CLIP/B.MP4", "PRIVATE/CLIP/BM01.XML"]`。同名照片组必须完整；仅批准其中几组时从 `clear.json` 的 `entries` 取这些组的全部键。纳入非叉素材时加 `--archives '<archives.json>'`。该文件使用上节的正式归位回执和索引格式。经中转先后两段时，对应条目另填 `"source_receipt":"<首段 verify-transfer 回执绝对路径>"`。第一段的路径、身份及 SHA-256 必须与最终归位证据连贯，中转媒体可以已清理。视频及随附文件从正式索引核对精确关系。库另有备份数量或其他门槛时，在用户授权执行前另行核实。

```text
python dit_tools.py card-clear-apply --plan "<clear.json>" --confirm "<预演输出的 plan_sha256>" --report "<clear.jsonl>"
python dit_tools.py card-clear-check --plan "<clear.json>"
```

每次都先让用户核对本次预演中的完整规范卡根、设备、明确的待删目录及文件范围、数量、字节数，以及已归档组现存的正式存储路径。可以分列明确的照片库和视频库批次目录，临时中转路径只能作为另列的过程记录。明确标注叉组免查备份，仍须用户确认卡路径和删除意图。旧授权、只说“清卡”、归档成功、打叉、自动化以及命令中的计划摘要都不能代替本次确认。

获明确授权后，在前台交互式终端运行执行命令。终端展示实际卡和存储路径，提示出现后输入完整的卡挂载根，字面准确匹配才继续。直接回车或按 Ctrl+C 取消。命令拒绝管道、重定向和无终端调用，丢弃提示前排队的输入。宿主可以在展示本次范围并取得用户明确同意后代为输入本次卡根，禁止自行确认或复用旧输入。终端检查仅绑定本次路径，用户授权由对话单独取得。

确认后再次核对绑定计划、卷、旗标、路径、正式归档和源内容，临近删除再次检查状态。每组叉片先核整组，在删除各文件前复核当前 XMP 与同目录 PhotoPicker 证据，最后删 XMP。正常素材须有同一原件的现存正式归档，来源 SHA-256 与正式证据一致。无法信任正式文件的变化时间时读回其内容。只移除获准文件，保留目录、数据库及未知项。中止时保留任务记录，用 `card-clear-check --plan` 核对缺失、保留和异常路径。重试、断线、换卡或任何路径和范围变动都须重新复查与取得用户路径确认。

### 原有复制工具日志方式

先按 transfer.md 调用 FastCopy 并保存真实退出码。每批使用新的逐文件日志，不追加旧运行。准备期望清单：

```json
[{"path":"<临时目标文件绝对路径>","size":12345}]
```

```text
python dit_tools.py verify-fastcopy --log <逐文件日志> --manifest <期望清单.json> --exit-code <实际退出码> --out <receipt.json>
```

当前支持 FastCopy 4.2.1 英文 UTF-8 日志，核对成功结尾、错误数、VerifyFiles、每个预期文件的 SHA-256 和大小，以及目标实际大小。漏项、跳过、重复记录、其他哈希算法或不支持的格式均停止。回执复用工具已经完成的校验，不重新读取全部媒体。日志版本改变时先用真实小样扩展解析器；rsync 或其他标准哈希工具的证据应添加相应适配器，不伪装成 FastCopy 日志。

macOS/Linux 使用 rsync 时，保留一次固定源文件清单的 `shasum -a 256`（Linux 为 `sha256sum`）输出和一次固定临时目标清单的输出。以文件级映射调用下列入口；工具验证两份完整清单后会重新流式读取当前源和目标，要求实际 SHA-256 与清单相同、读取前后文件身份/大小/时间戳稳定，源与目标全集没有同一底层文件，且拒绝符号链接。过期清单、同长度替换和自/交叉映射都不能形成回执：

```text
python dit_tools.py verify-sha256-manifests --source-log <source.sha256> --target-log <target.sha256> --manifest <source-target-manifest.json> --out <receipt.json>
```

映射是 `[{"source":"<源绝对路径>","path":"<临时目标绝对路径>","size":12345}]`。结果 `sha256-manifest` 回执可作为同卷归位与索引发布证据；rsync 成功、同名或同长度均不单独构成哈希校验。原有两类日志回执仍可用于原归位索引流程。需要串联回执复用或可执行的清理证据时，使用上面的单遍读回流程。

## 3. 同卷改名和归位

每个素材库分别准备映射；视频、字幕、原片逐文件列出，原片目录名取成片去掉扩展名后的名称：

```json
[{"source":"<库内临时文件或待改名文件绝对路径>","destination":"<最终文件绝对路径>"}]
```

```text
python dit_tools.py relocate-plan --root <本次素材库根> --mapping <映射.json> --receipt <receipt.json> --out <move-plan.json>
python dit_tools.py relocate-apply --plan <move-plan.json>
```

新复制文件必须带回执；仅整理已有库内文件可省略 `--receipt`，此时只证明同卷归位及文件身份/大小/时间未变，不新增哈希结论。工具拒绝越界、跨卷/共享、重复目标、同名覆盖和循环映射；先全量预检，再创建必要父目录并归位。Windows 使用不覆盖的同卷重命名；POSIX 使用同卷硬链接后解除旧名称，不支持硬链接的文件系统会停止，不降级为复制。

归位改名须保留主视频的扩展名，允许大小写变化，例如 `.MP4` 改为 `.mp4`。配套文件仍使用各自的归位映射。

中断后保留计划，再次调用同一计划按文件身份检查已完成项。多文件操作不具备整体事务性；身份无法确认就停止，不盲目重跑。目录级关联变更需在索引变更清单中明确填写。不会自动删除空目录或媒体。

## 4. 索引预检与发布

仅适配 references/index.md 的十字段基线；不自动新建或迁移索引。变更 JSON 是数组，每项包含 `before` 和 `after`：新增的 `before` 为 `null`；更新的 `before` 必须是最新 CSV 中完整原行；`after` 为完整目标行，十个字段值均为字符串。原名和来源不随改名更新。

新增/更改 SHA256 或哈希校验声明时，同项增加：

```json
{"evidence":{"receipt":"<回执绝对路径>","path":"<回执中的已验证临时目标绝对路径>"}}
```

这只是变更项中的附加字段，不能单独作为完整变更项。上例中的临时目标路径适用于原有日志回执，工具核对哈希、大小及最终文件修改时间。采用单遍读回的新流程时，改用归位后的 `archive.json` 和最终 `archive_path`。调用顺序为复制校验→同卷归位→索引发布。原有历史哈希可以保留，不把仅改名说成重新校验。无哈希证据时保留 SHA256 空值并如实填写校验方式。

```text
python dit_tools.py index-plan --root <素材根> --index <素材.csv> --changes <changes.json> --out <index-plan.json>
python dit_tools.py index-apply --plan <index-plan.json>
python dit_tools.py index-check --root <素材根> --index <素材.csv>
```

预检不写索引。发布重新读取最新索引，核对计划基线、路径唯一、实际大小、配套和关联，再在同目录写 UTF-8 BOM 临时 CSV、回读校验并替换。无关行字段保留；同一计划重复执行不新增记录。已完成视频改名的当前路径引用自动同步，已移除行保留历史字段并清空引用；目录或侧车的引用变更需显式列入受影响行。删除媒体仍须另行授权，工具仅维护索引。

默认每个配套/关联字段为一个路径；已有库使用多个路径时，显式提供其既有 `--separator`，不得另创分隔约定。受影响行严格检查；全库只读检查使用 `index-check`。不支持的字段结构或证据类型应扩展共用工具，不能为了通过检查清空字段或降低验证结论。

同一工具的并行写入通过独占锁拒绝；发布前另查索引是否变化。其他编辑器不遵循此锁，发布期间应避免同时编辑。异常断电留下锁时，先确认没有活跃进程、核对实际状态，再清理本任务的残留锁；不自动抢锁。

## 验证与收尾

```text
python -m unittest discover -s <技能目录>/scripts -p "test_*.py" -v
```

测试在独立临时目录运行，不碰真实媒体。共享工具和测试保留在技能目录；每次只生成输入数据与执行回执。成功且当前路径、索引、源状态均核对后，清理本任务临时清单和日志；失败时保留计划及证据用于续作。
