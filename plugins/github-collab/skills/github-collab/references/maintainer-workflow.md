# 管理者工作流

适用角色：仓库管理者（权限位为 admin，判定方法见 `SKILL.md` §1）。前提：main 已配分支保护，没有管理者 approve 谁都合不了。

按事件顺序排列，不按功能罗列。

## 1. 对齐 issue 边界

issue 从哪边来都行——你出题指派，或者协作者自己发现问题自己开。**你在这一步的职责不是"出题"，是在有人动手之前确认边界已经落进 issue 正文**，因为 approve 那道门是你把的。

不管谁写的，动手前正文得写到协作者**不用回来追问就能直接开工**的粒度，三要素缺一不可：
- **背景**：为什么要做这个、现状是什么
- **验收标准**：怎么判定这个 issue 算做完（可验证的行为，不是"优化一下"这种空话）
- **边界**：明确不做什么，防止协作者顺手扩大范围

协议钉死两条，两边按同一套来：

- **issue 正文是唯一权威，由 issue 的作者维护。** 协作者自己开的 issue 常缺后两项——它是按「我遇到了什么」写的，不是按「要做成什么」写的。这时候你在评论里说缺什么，让协作者自己补进正文，**不要用 `gh issue edit --body` 替协作者改**：那个参数是 *"Set the new body"*，整段覆盖不是追加，会把协作者写的现状描述抹掉。
- **assign 就是放行信号。** 三要素齐了才 assign，assignee 落到谁头上谁才开工。这样本文件「2. PR 到达」一步审 PR 时对照的边界，和协作者动手时看的边界是同一份。

```bash
# 你出题并指派
gh issue create --title "..." --body "..." --assignee <collaborator-username> --label "..."

# 协作者开的 issue 正文缺三要素：让协作者自己补
gh issue comment <issue-number> --body "验收标准和边界还缺，补进正文我再指派"

# 正文齐了，assign 放行
gh issue edit <issue-number> --add-assignee <collaborator-username>
```

## 2. PR 到达

**先看 CI 再看代码**——CI 未绿就不进入人工 review，否则等 CI 跑完代码又要改一轮，人工评审等于白做一次：

```bash
gh pr checks <pr-number>
```

CI 绿了之后再判断这个 PR 值不值得细看：改动范围是否和 issue 描述的边界一致、diff 大小是否合理、有没有顺手夹带的无关改动。

## 3. 评审

第一遍交给 AI 评审做初筛，具体后端与命令参数见 `pr-review` skill，这里不重复。AI 评审的输出是**建议**，人来做**采纳裁决**：每一条意见都必须显式吸收或驳回，驳回要写明理由，不能沉默忽略——沉默忽略等于让协作者猜你是不是压根没看。

## 4. 要求修改

`Request changes` 与普通 comment 不是一回事：

- **`Request changes`**：阻塞合并，`reviewDecision` 变成 `CHANGES_REQUESTED`。**作者推新 commit 不会自动解除它**——必须由提出这条 review 的人重新提交一次 approve，或由有权限的人显式 dismiss 掉这条 review
- **普通 comment**：不阻塞合并，纯讨论

分支保护开了 `dismiss_stale_reviews` 时，作者一推新 commit，之前的 **approve 会被自动作废**、需要重走一轮 review——这是设计如此，不是 bug。注意它作废的**只有 approve**，`CHANGES_REQUESTED` 不在其列，仍然要那位 reviewer 本人改判才解得开。

## 5. 合并

统一 squash + delete-branch：

```bash
gh pr merge <pr-number> --squash --delete-branch
```

PR 描述里用关闭关键字（`Closes #12`、`Fixes #34`）自动关联并关闭 issue，**每条关键字只认自己后面那一个 issue 编号**——要关闭多个 issue 得写多条关键字（`Closes #12, Closes #34` 或分行各写一条），不能指望一个关键字带多个编号生效。

## 6. 自己的 PR 怎么合

GitHub 平台硬规则：**PR 作者不能 approve 自己的 PR**。单人或双人仓库里，owner 自己开的 PR 永远凑不齐 required approve 数量，正常合并路径走不通，必须走 admin bypass：

```bash
gh pr merge <pr-number> --squash --delete-branch --admin
```

前提：分支保护规则的 `enforce_admins` 必须是 `false`（见 `references/repo-setup.md` 的「四个陷阱」第 1 条），否则这条命令本身也会被拒。
