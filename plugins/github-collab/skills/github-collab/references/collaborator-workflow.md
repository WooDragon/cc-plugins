# 协作者工作流

适用角色：仓库协作者（权限位无 admin，判定方法见 `SKILL.md` §1）。

## 1. 认领或自开 issue

任务可以是管理者派给你的，也可以是你自己发现问题自己开的——issue 不是管理者的专属产出。

两条路的差别不在于谁写，在于**动手前三要素有没有落进 issue 正文**。派给你的 issue，正文里通常已经有了；自己开的往往只写了「我遇到了什么」，没写「要做成什么、不做什么」——这一段得你自己补进正文，正文是唯一权威，管理者不会替你改：

```bash
gh issue create --title "..." --body "背景 / 验收标准 / 边界"
```

**别自己 assign 自己。** assign 是管理者的放行信号——管理者看过正文、认可边界，才把 issue 指到你头上。自指派等于伪造这个信号，写完了管理者不认，返工成本已经出去了。等 assignee 落到你头上再动手；不确定的地方**在 issue 里问清楚再动手**，不要写完一半发现理解错了再回头问。

## 2. 开分支

先过硬门禁，再谈偏好——`SKILL.md` §1 的判定直接决定这一步，不是「看情况」。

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

## 3. 提 PR

描述该覆盖四点，不是随手一句话：
- 改了什么
- 为什么这么改
- 怎么验证的（跑了哪些测试、手测步骤）
- 有没有风险 / 副作用

关联 issue 用 `Closes #<issue-number>`。

## 4. CI 挂了

自己先诊断根因，不要一挂就甩给管理者。区分两种情况：
- **我这次改动引入的失败** → 修，塞进当前 PR
- **和这次改动无关的既有 flaky** → 单独开一个 issue 记录，不要顺手在当前 PR 里"顺便"修掉——那会让这个 PR 的 diff 超出 issue 划定的边界，管理者审起来分不清哪部分是任务本身

## 5. 收到 review

逐条响应，不要挑软柿子捏：
- 同意就改，改完在对话线程里回一句说明改了什么
- 不同意就在线程里讲清楚理由，别沉默 force push 直接把讨论盖掉
- 改完调用 re-request review，让管理者知道可以回来再看一轮

```bash
gh pr edit <pr-number> --add-reviewer <maintainer-username>
```

## 6. 合不了是正常的

```bash
gh pr view <pr-number> --json mergeStateStatus,reviewDecision
# mergeStateStatus: BLOCKED, reviewDecision: REVIEW_REQUIRED
```

这是分支保护按设计工作，不是权限故障，不用去查自己权限哪里出了问题。**也不要去找 `--admin` 参数**——那是管理者专属的 bypass 通道，协作者没有这个权限，也不该有，硬加这个参数只会被拒。卡住时对照 `references/friction-lookup.md` 按症状找根因与责任人。
