---
name: github-collab
description: |
  GitHub 管理者与协作者工作流：对齐、分派或自认领 issue，选择同仓分支或 fork，提交 PR、响应 review、审批与合并；配置协作者权限、分支保护、CODEOWNERS、合并后自动删除 head 分支与 CI runner 选型（不用 GitHub 托管的 macOS runner），排查 PR BLOCKED/REVIEW_REQUIRED、CI 失败或 pending、未解决 review、分支落后及合并权限问题。适用于已有或准备配置受保护 main 的仓库；AI 评审调用使用 pr-review。
---

# GitHub 协作模式：管理者与协作者怎么干活

前提形态：仓库已配成「main 有分支保护，没有管理者 approve 谁都合不了」。issue 两边都能开——本 skill 讲两个角色在这个形态下**各自的日常工作流**，配置本身只在 §5 附录里给一次性动作。

## §1 角色与能力边界

| 能力 | 管理者 | 协作者 |
|------|--------|--------|
| 读代码 / clone | ✅ | ✅ |
| 提 issue | ✅ | ✅ |
| 开分支（同仓） | ✅ | 有 write 权限时 ✅，否则走 fork |
| 提 PR | ✅ | ✅ |
| approve PR | ✅（非自己的 PR） | ✅（非自己的 PR） |
| 合并 PR 到 main | ✅ | 条件满足后 ✅——见表下说明 |
| 改分支保护规则 / 仓库设置 | ✅ | ❌ |

> **分支保护挡的是「条件」，不是「人」。** 管理者 approve、CI 转绿之后，有 write 权限的协作者**可以自己点 merge**——GitHub 不会因为他不是 owner 就拦住他。要把「只有某些人能合」限死到身份，需要分支保护的 `restrictions` 字段，而它**只对 organization 拥有的仓库生效**（官方原文：*"User, app, and team restrictions are only available for organization-owned repositories."*），个人账号仓库用不了它。
>
> 所以个人账号仓库下这套形态的真实保证是：**没有管理者的 approve，谁都合不了**；而不是「只有管理者能合」。要后者就得迁到 organization（见 §5）。

判断自己当前是哪个角色，别猜，查权限位——判的就是当前这个仓库，不用管它是不是 fork：

```bash
gh api 'repos/{owner}/{repo}' --jq '.permissions |
  if .admin then "管理者 → §2"
  elif .push then "协作者·可开同仓分支 → §3"
  else "协作者·须 fork → §3" end'
```

`repos/{owner}/{repo}` 是 `gh` 的占位符，从当前工作目录的 remote 自动解析，不用手填。第三档（无 push 权限）决定 §3 第 2 步只能走 fork。

## §2 管理者工作流

按事件顺序排列，不按功能罗列。

### 1. 对齐 issue 边界

issue 从哪边来都行——你出题指派，或者协作者自己发现问题自己开。**你在这一步的职责不是"出题"，是在有人动手之前确认边界已经落进 issue 正文**，因为 approve 那道门是你把的。

不管谁写的，动手前正文得写到协作者**不用回来追问就能直接开工**的粒度，三要素缺一不可：
- **背景**：为什么要做这个、现状是什么
- **验收标准**：怎么判定这个 issue 算做完（可验证的行为，不是"优化一下"这种空话）
- **边界**：明确不做什么，防止协作者顺手扩大范围

协议钉死两条，两边按同一套来：

- **issue 正文是唯一权威，由 issue 的作者维护。** 协作者自己开的 issue 常缺后两项——它是按「我遇到了什么」写的，不是按「要做成什么」写的。这时候你在评论里说缺什么，让他自己补进正文，**不要用 `gh issue edit --body` 替他改**：那个参数是 *"Set the new body"*，整段覆盖不是追加，会把他写的现状描述抹掉。
- **assign 就是放行信号。** 三要素齐了才 assign，assignee 落到谁头上谁才开工。这样 §2 第 2 步审 PR 时对照的边界，和协作者动手时看的边界是同一份。

```bash
# 你出题并指派
gh issue create --title "..." --body "..." --assignee <collaborator-username> --label "..."

# 协作者开的 issue 正文缺三要素：让他自己补
gh issue comment <issue-number> --body "验收标准和边界还缺，补进正文我再指派"

# 正文齐了，assign 放行
gh issue edit <issue-number> --add-assignee <collaborator-username>
```

### 2. PR 到达

**先看 CI 再看代码**——CI 未绿就不进入人工 review，否则等 CI 跑完代码又要改一轮，人工评审等于白做一次：

```bash
gh pr checks <pr-number>
```

CI 绿了之后再判断这个 PR 值不值得细看：改动范围是否和 issue 描述的边界一致、diff 大小是否合理、有没有顺手夹带的无关改动。

### 3. 评审

第一遍交给 AI 评审做初筛，具体后端与命令参数见 `pr-review` skill，这里不重复。AI 评审的输出是**建议**，人来做**采纳裁决**：每一条意见都必须显式吸收或驳回，驳回要写明理由，不能沉默忽略——沉默忽略等于让协作者猜你是不是压根没看。

### 4. 要求修改

`Request changes` 与普通 comment 不是一回事：

- **`Request changes`**：阻塞合并，`reviewDecision` 变成 `CHANGES_REQUESTED`。**作者推新 commit 不会自动解除它**——必须由提出这条 review 的人重新提交一次 approve，或由有权限的人显式 dismiss 掉这条 review
- **普通 comment**：不阻塞合并，纯讨论

分支保护开了 `dismiss_stale_reviews` 时，作者一推新 commit，之前的 **approve 会被自动作废**、需要重走一轮 review——这是设计如此，不是 bug。注意它作废的**只有 approve**，`CHANGES_REQUESTED` 不在其列，仍然要那位 reviewer 本人改判才解得开。

### 5. 合并

统一 squash + delete-branch：

```bash
gh pr merge <pr-number> --squash --delete-branch
```

PR 描述里用关闭关键字（`Closes #12`、`Fixes #34`）自动关联并关闭 issue，**每条关键字只认自己后面那一个 issue 编号**——要关闭多个 issue 得写多条关键字（`Closes #12, Closes #34` 或分行各写一条），不能指望一个关键字带多个编号生效。

### 6. 自己的 PR 怎么合

GitHub 平台硬规则：**PR 作者不能 approve 自己的 PR**。单人或双人仓库里，owner 自己开的 PR 永远凑不齐 required approve 数量，正常合并路径走不通，必须走 admin bypass：

```bash
gh pr merge <pr-number> --squash --delete-branch --admin
```

前提：分支保护规则的 `enforce_admins` 必须是 `false`（见 §5 陷阱①），否则这条命令本身也会被拒。

## §3 协作者工作流

### 1. 认领或自开 issue

任务可以是管理者派给你的，也可以是你自己发现问题自己开的——issue 不是管理者的专属产出。

两条路的差别不在于谁写，在于**动手前三要素有没有落进 issue 正文**。派给你的 issue，正文里通常已经有了；自己开的往往只写了「我遇到了什么」，没写「要做成什么、不做什么」——这一段得你自己补进正文，正文是唯一权威，管理者不会替你改：

```bash
gh issue create --title "..." --body "背景 / 验收标准 / 边界"
```

**别自己 assign 自己。** assign 是管理者的放行信号——他看过正文、认可边界，才把 issue 指到你头上。自指派等于伪造这个信号，写完了他不认，返工成本已经出去了。等 assignee 落到你头上再动手；不确定的地方**在 issue 里问清楚再动手**，不要写完一半发现理解错了再回头问。

### 2. 开分支

先过硬门禁，再谈偏好——§1 的判定直接决定这一步，不是「看情况」。

**无 push 权限（`协作者·须 fork`）→ 只能 fork，没有第二条路：**

```bash
gh repo fork --remote          # 在上游的 clone 里执行
git checkout -b feat/xxx
git push -u origin feat/xxx
gh pr create --title "..." --body "..." --base main
```

`gh repo fork --remote` 会把新 fork 设成 `origin`、把原来的 `origin`（上游）改名成 `upstream`，要换名用 `--remote-name`。cwd 是上游只读 clone 又不 fork 就直接 `git push -u origin`，会被权限拒绝——那是权限问题，不是配置问题。

**有 push 权限（`协作者·可开同仓分支`）→ 优先同仓分支**，因为 fork PR 有两个坑：

- **fork PR 的 `GITHUB_TOKEN` 被降级为只读，且拿不到仓库 secrets**——这两点是官方明说的。实践后果是它通常也拉不动需要认证的上游私有 package：CI 要拉私有 package 时，fork 出来的 PR 会卡在这一步
- **首次贡献者从 fork 提的 PR，workflow 默认不会自动跑**——官方原文 *"By default, all first-time contributors require approval to run workflows"*，需要有 write 权限的人批准（Actions 页面点 "Approve and run"，也可走 API）。**这条说的是公共仓库**：私有仓库的 fork workflow 审批是另一套机制，别把公共仓库的默认值直接套过去。该设置在仓库 / 组织 / 企业三级都可配，管理员可以调成「所有外部贡献者都需审批」或干脆关掉

```bash
git checkout -b feat/xxx
git push -u origin feat/xxx
gh pr create --title "..." --body "..." --base main
```

### 3. 提 PR

描述该覆盖四点，不是随手一句话：
- 改了什么
- 为什么这么改
- 怎么验证的（跑了哪些测试、手测步骤）
- 有没有风险 / 副作用

关联 issue 用 `Closes #<issue-number>`。

### 4. CI 挂了

自己先诊断根因，不要一挂就甩给管理者。区分两种情况：
- **我这次改动引入的失败** → 修，塞进当前 PR
- **和这次改动无关的既有 flaky** → 单独开一个 issue 记录，不要顺手在当前 PR 里"顺便"修掉——那会让这个 PR 的 diff 超出 issue 划定的边界，管理者审起来分不清哪部分是任务本身

### 5. 收到 review

逐条响应，不要挑软柿子捏：
- 同意就改，改完在对话线程里回一句说明改了什么
- 不同意就在线程里讲清楚理由，别沉默 force push 直接把讨论盖掉
- 改完调用 re-request review，让管理者知道可以回来再看一轮

```bash
gh pr edit <pr-number> --add-reviewer <maintainer-username>
```

### 6. 合不了是正常的

```bash
gh pr view <pr-number> --json mergeStateStatus,reviewDecision
# mergeStateStatus: BLOCKED, reviewDecision: REVIEW_REQUIRED
```

这是分支保护按设计工作，不是权限故障，不用去查自己权限哪里出了问题。**也不要去找 `--admin` 参数**——那是管理者专属的 bypass 通道，协作者没有这个权限，也不该有，硬加这个参数只会被拒。

## §4 摩擦点速查：PR 卡住了，卡在哪

| 症状 | 根因 | 谁来解 |
|------|------|--------|
| CI 显示红叉 | 测试真的失败，或环境问题 | 协作者先诊断；确认是既有 flaky 再找管理者 |
| 自托管 CI 很久没有 runner 接手（job 一直 `queued`，`runner_name` 为空） | run 的对象状态是 `pending` 而不是 `queued`（例如 `cancel-in-progress` 取消上一 run 后顶替的新 run）：`gh run list --status queued` 与 `repos/{owner}/{repo}/actions/runs?status=queued` 都不返回它；按 queued 需求扩缩容的 runner 池因此看不到需求，一直不起 runner | 管理者 / ops：先 `gh api 'repos/{owner}/{repo}/actions/runs?status=pending'` 与 `gh api repos/{owner}/{repo}/actions/runners` 核实；需求检测须计入 `pending`（若仍未计入，核对宿主实际运行的调度脚本版本）；临时绕法是让任意新 run 进入 queued（新 push/PR）以唤起池子，已观测一次有效；cancel 后 rerun 在 queued 变体上有过记录，对 `pending` 变体未验证，不作为依据 |
| 某个 required check 一直转圈不出结果 | workflow 里该 job 挂了 `if:` 条件（如只在 `push` 触发），PR 事件永远不触发它，check 永久 pending | 管理者（改分支保护的 required checks 清单，或改 workflow 条件） |
| `reviewDecision: REVIEW_REQUIRED` | 还没有人 approve，或人数不够 | 管理者去 review |
| review conversation 显示未 resolve | 分支保护开了 "Require conversation resolution"，某条评论线程没人点 resolve | 提出评论的人确认后 resolve，或协作者回复后管理者 resolve |
| 分支落后 main 合不上 | 分支保护开了 `strict`（要求分支是最新的） | 协作者 `git merge main` 或 `git rebase main` 后重新推送 |
| CODEOWNERS 没匹配到人，review 请求发不出去 | CODEOWNERS 规则路径没覆盖到改动文件，或 CODEOWNERS 本身没合入默认分支 | 管理者检查 CODEOWNERS 规则和生效分支 |

> 自托管 runner 的排查顺序：`actions/runners` 的 `total_count` → `actions/runs?status=pending` → `actions/runs?status=queued` → run 的 jobs。`pending` 是 run 级状态（`gh run view <id> --json status`），此时 jobs 可以全是 `queued` 且无 runner——别把 `status=queued` 查询为空当成没有排队需求。调度器计入 `pending` 后，此类 run 应在一个检测周期内拉起 runner；仍无 runner 时先核对宿主运行的调度脚本版本。

## §5 附录：把仓库配成这个形态（管理者一次性动作）

### 权限颗粒度取舍

个人账号的私有仓库，collaborator 权限只有 **read+write 捆绑这一档**，给不了"能提 PR 但不能直推"这种只读级别——五档细粒度角色（read / triage / write / maintain / admin）是 organization 仓库专属。所以本 skill 讲的形态，落地手段是**给协作者 write 权限、再用分支保护把 write 架空**，而不是靠授予更低的权限档位。

三个方案的取舍：

| 方案 | 权限粒度 | 能强制 PR 审查 | 能限死谁可以合并（`restrictions`） | Actions 额度 | 成本 |
|------|----------|----------------|-----------------------------------|--------------|------|
| 个人账号 + Pro | 只有 read+write 捆绑一档 | 能（靠分支保护） | ❌ 不支持，`restrictions` 是 organization 专属 | 私有仓库有限额度 | 个人订阅费 |
| Free organization | 五档细粒度角色 | 能 | ✅ | 组织级额度，免费档更紧 | 免费 |
| Team organization | 五档细粒度角色 + 更多治理功能 | 能 | ✅ | 组织级额度，更宽 | 按席位收费 |

个人账号仓库靠分支保护能达成「没有管理者 approve 就谁都合不了」，但**达不成「只有管理者能合」**——要限死合并者身份，或者要更细的权限分层（某些人只读、某些人只能 triage），才是迁往 organization 的理由。

### 分支保护规则模板

```bash
gh api -X PUT repos/{owner}/{repo}/branches/{branch}/protection \
  --input - <<'EOF'
{
  "required_status_checks": {
    "strict": true,
    "checks": [
      { "context": "ci/build" },
      { "context": "ci/test" }
    ]
  },
  "enforce_admins": false,
  "required_pull_request_reviews": {
    "required_approving_review_count": 1,
    "dismiss_stale_reviews": true,
    "require_code_owner_reviews": false
  },
  "restrictions": null
}
EOF
```

字段作用：

| 字段 | 作用 |
|------|------|
| `required_status_checks.strict` | 要求分支与 base 分支保持最新才能合并 |
| `required_status_checks.checks` | 必须跑绿的 CI check 名单，元素形如 `{"context": "<check 名>"}`，可选加 `"app_id"` 锁定出具该 check 的 App。旧的 `contexts` 字段是纯字符串数组，官方已对它挂出 "Closing down notice" 并明说 *"Use `checks` instead of `contexts` for more fine-grained control"*，新配置不要再用 |
| `enforce_admins` | 是否连管理者也受这套规则约束（见陷阱①，通常设 `false`） |
| `required_pull_request_reviews.required_approving_review_count` | 至少几个 approve 才能合 |
| `required_pull_request_reviews.dismiss_stale_reviews` | 新 commit 是否自动作废旧 approve |
| `required_pull_request_reviews.require_code_owner_reviews` | 是否强制 CODEOWNERS 命中的人 approve |
| `restrictions` | 限制谁能推送 / 合并到该分支。**organization 仓库专属**——官方原文 *"User, app, and team restrictions are only available for organization-owned repositories. Set to null to disable."*；个人账号仓库传 `null`（实测：个人账号仓库回读 protection 时，返回体里根本没有 `restrictions` 这个 key）。传非 `null` 时究竟是报错还是被忽略，官方未作说明，不要当成确定的 422 |

回读验证：

```bash
gh api repos/{owner}/{repo}/branches/{branch}/protection
```

### 四个陷阱

1. **`enforce_admins=true` 在单人仓库导致合并死锁**：作者不能 approve 自己的 PR，owner 又被 `enforce_admins` 卡住不能走 bypass，PR 永远合不上。单人/双人仓库务必设 `enforce_admins=false`，靠 `--admin` bypass 走管理者自己的 PR。
2. **required status checks 选到带触发条件的 job，check 永久 pending**：如果某个 job 有 `if: github.event_name == 'push'` 之类的条件，它在 PR 事件上根本不会运行，对应的 check 永远显示 pending，所有 PR 永久卡住。选 required checks 时确认该 job 在 `pull_request` 事件下会真正跑。
3. **CODEOWNERS 只在默认分支上生效**：必须先把 CODEOWNERS 文件本身合入默认分支，"Require review from Code Owners" 这条保护规则才会真正生效，两者有先后依赖。
4. **「纯文档 PR 跑全套 CI」与「`paths-ignore` 撞陷阱②」是伪二分**：正确做法是把「跑不跑重活」和「required check 是否满足」拆开。重 workflow 用 `paths` / `paths-ignore` 过滤，只在代码路径运行；另建一个 always-on 的轻量 required check（例如 changes 检测 job：文档 PR 直接 success，代码 PR 校验重 workflow 的结论），把它设为唯一 required status。不应把 path 过滤的重 workflow 设为唯一 required check——否则它在文档 PR 上永久 pending，根因同陷阱②。

### 仓库维护基线

一项仓库设置加一条 CI 编写约束，默认按这个来。设置部分适用于自己拥有（个人或组织）的仓库；fork 出来的仓库改不了上游设置。

**合并后自动删除 head 分支**——避免每次合并都在远端留下源分支：

```bash
gh api -X PATCH repos/{owner}/{repo} -F delete_branch_on_merge=true
gh api repos/{owner}/{repo} --jq .delete_branch_on_merge   # 回读确认
```

- 对 fork 提交的 PR，决定是否删除 head 分支的是 **fork 仓库自己的设置**，不是 base 仓库的开关（官方原文：*"GitHub uses the Automatically delete head branches setting on the head repository (the fork), not the base repository where the pull request is merged."*）。自动删除需要同时满足：fork 开启该设置、合并者对 fork 有 write 权限；缺一条就不删，有 fork write 权限的人可在已合并 PR 页面手动删。
- 与合并时的 `gh pr merge --delete-branch` 互补：后者是单 PR 动作，且**合并后会同时删远端和本地分支**（同仓 PR；fork PR 的远端分支按上一条规则处理）；前者让远端默认行为一致，两者可以并存。
- 远端分支被删不会同步到本地：合并后先 `git fetch --prune`，再判断本地分支能不能删。squash 合并后分支提交不是 base 的祖先，`git branch -d` 会拒绝。删本地分支前先核对 `gh pr view <n> --json state,headRefOid`（`<n>` 为 PR 号，`state` 须为 `MERGED`，`headRefOid` 是该 PR 的 head）与 `git rev-parse <branch>`（`<branch>` 为本地分支）是否相等；两者相等且 PR 已合并，才用 `git branch -D`，不相等说明本地还有没进 PR 的提交，先停下来核实，不要删。PR 在别处合并或合并时没带 `--delete-branch` 时，本地分支只能靠这一步手工清。

**CI runner 不用 GitHub 托管的 macOS runner**——`runs-on` 不写 `macos-*`：

- 原因：用它迁就测试里的 macOS 假设，会把「测试其实依赖 macOS」这个缺陷藏起来；计费上 macOS 也只在私有仓库里才有更高倍率。
- 默认 `ubuntu-latest`。确有 macOS 行为要验证时，用 self-hosted runner 或本机验证，不拿托管 macOS runner 当捷径。
- self-hosted runner 不是无条件的替代：公开仓库几乎不应接自托管 runner（官方立场：almost never）——任何人都能对公开仓库提 PR，并可通过改写 workflow 把作业落到已注册的 self-hosted runner 上执行任意代码、污染环境；自己仓库的 workflow 只监听 push 不构成安全边界。self-hosted 只用于私有仓库或 PR 来源受控的场景。公开仓库要验证 macOS 行为，就在本机验证。
- 需要多平台矩阵时，Linux 是必跑项；macOS 只能作为额外的 self-hosted job 存在，不能替代 Linux。
- 按需扩缩容的 self-hosted runner 池：需求检测不能只看 `runs?status=queued`。上一 run 被 `cancel-in-progress` 取消后顶替的新 run 可能停在 run 级 `pending`（见 §4），`queued` 查询为空不代表没有需求，池子会在零台状态空转。
