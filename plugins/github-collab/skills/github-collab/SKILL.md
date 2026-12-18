---
name: github-collab
description: |
  GitHub 管理者与协作者工作流：对齐、分派或自认领 issue，选择同仓分支或 fork，提交 PR、响应 review、审批与合并；配置协作者权限、分支保护、CODEOWNERS、合并后自动删除 head 分支与 CI runner 选型（不用 GitHub 托管的 macOS runner），排查 PR BLOCKED/REVIEW_REQUIRED、CI 失败或 pending、未解决 review、分支落后及合并权限问题；issue 治理（批量清理、核验关闭、FIXED/STALE 判定、completed 与 not planned）。适用于已有或准备配置受保护 main 的仓库；AI 评审调用使用 pr-review。
---

# GitHub 协作模式：管理者与协作者怎么干活

前提形态：仓库已配成「main 有分支保护，没有管理者 approve 谁都合不了」。issue 两边都能开——本 skill 讲两个角色在这个形态下**各自的日常工作流**，配置本身只在 `references/repo-setup.md` 里给一次性动作。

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

> **分支保护挡的是「条件」，不是「人」。** 管理者 approve、CI 转绿之后，有 write 权限的协作者**可以自己点 merge**——GitHub 不会因为合并者不是 owner 就拦下这次合并。要把「只有某些人能合」限死到身份，需要分支保护的 `restrictions` 字段，而它**只对 organization 拥有的仓库生效**（官方原文：*"User, app, and team restrictions are only available for organization-owned repositories."*），个人账号仓库用不了它。
>
> 所以个人账号仓库下这套形态的真实保证是：**没有管理者的 approve，谁都合不了**；而不是「只有管理者能合」。要后者就得迁到 organization（见 `references/repo-setup.md`）。

判断自己当前是哪个角色，别猜，查权限位——判的就是当前这个仓库，不用管它是不是 fork：

```bash
gh api 'repos/{owner}/{repo}' --jq '.permissions |
  if .admin then "管理者 → references/maintainer-workflow.md"
  elif .push then "协作者·可开同仓分支 → references/collaborator-workflow.md"
  else "协作者·须 fork → references/collaborator-workflow.md" end'
```

`repos/{owner}/{repo}` 是 `gh` 的占位符，从当前工作目录的 remote 自动解析，不用手填。第三档（无 push 权限）决定协作者工作流的开分支步骤只能走 fork。

## 模块索引（按需加载）

本文件只放角色边界与路由。具体工作流与速查内容拆在 `references/` 下（路径相对本 SKILL.md 所在目录），按需读取：**只读当前任务需要的模块，不要一次加载全部。**

| 何时读 | 文件 |
|--------|------|
| 管理者：对齐 issue 边界、PR 到达后的 CI 与评审、要求修改、合并，以及自己的 PR 怎么合 | `references/maintainer-workflow.md` |
| 协作者：认领或自开 issue、选择同仓分支或 fork、提 PR、响应 review、合不了时怎么办 | `references/collaborator-workflow.md` |
| PR 卡住：按症状（红叉 CI、pending check、REVIEW_REQUIRED、未 resolve 线程、分支落后、CODEOWNERS、自托管 runner 不起）查根因与责任人 | `references/friction-lookup.md` |
| 首次把仓库配成这个形态：权限颗粒度、分支保护模板、四个陷阱、仓库维护基线 | `references/repo-setup.md` |
| 批量清理 open issue、核验 issue 是否已达成、判定 FIXED/PARTIAL/OPEN/STALE 并关闭或保留 | `references/issue-governance.md` |
