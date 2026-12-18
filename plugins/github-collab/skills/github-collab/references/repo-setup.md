# 附录：把仓库配成这个形态（管理者一次性动作）

本文件是一次性配置，由管理者执行，不是日常流程。分支保护的前提与角色判定见 `SKILL.md` §1。

## 权限颗粒度取舍

个人账号的私有仓库，collaborator 权限只有 **read+write 捆绑这一档**，给不了"能提 PR 但不能直推"这种只读级别——五档细粒度角色（read / triage / write / maintain / admin）是 organization 仓库专属。所以本 skill 讲的形态，落地手段是**给协作者 write 权限、再用分支保护把 write 架空**，而不是靠授予更低的权限档位。

三个方案的取舍：

| 方案 | 权限粒度 | 能强制 PR 审查 | 能限死谁可以合并（`restrictions`） | Actions 额度 | 成本 |
|------|----------|----------------|-----------------------------------|--------------|------|
| 个人账号 + Pro | 只有 read+write 捆绑一档 | 能（靠分支保护） | ❌ 不支持，`restrictions` 是 organization 专属 | 私有仓库有限额度 | 个人订阅费 |
| Free organization | 五档细粒度角色 | 能 | ✅ | 组织级额度，免费档更紧 | 免费 |
| Team organization | 五档细粒度角色 + 更多治理功能 | 能 | ✅ | 组织级额度，更宽 | 按席位收费 |

个人账号仓库靠分支保护能达成「没有管理者 approve 就谁都合不了」，但**达不成「只有管理者能合」**——要限死合并者身份，或者要更细的权限分层（某些人只读、某些人只能 triage），才是迁往 organization 的理由。

## 分支保护规则模板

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

## 四个陷阱

1. **`enforce_admins=true` 在单人仓库导致合并死锁**：作者不能 approve 自己的 PR，owner 又被 `enforce_admins` 卡住不能走 bypass，PR 永远合不上。单人/双人仓库务必设 `enforce_admins=false`，靠 `--admin` bypass 走管理者自己的 PR。
2. **required status checks 选到带触发条件的 job，check 永久 pending**：如果某个 job 有 `if: github.event_name == 'push'` 之类的条件，它在 PR 事件上根本不会运行，对应的 check 永远显示 pending，所有 PR 永久卡住。选 required checks 时确认该 job 在 `pull_request` 事件下会真正跑。
3. **CODEOWNERS 只在默认分支上生效**：必须先把 CODEOWNERS 文件本身合入默认分支，"Require review from Code Owners" 这条保护规则才会真正生效，两者有先后依赖。
4. **「纯文档 PR 跑全套 CI」与「`paths-ignore` 撞陷阱②」是伪二分**：正确做法是把「跑不跑重活」和「required check 是否满足」拆开。重 workflow 用 `paths` / `paths-ignore` 过滤，只在代码路径运行；另建一个 always-on 的轻量 required check（例如 changes 检测 job：文档 PR 直接 success，代码 PR 校验重 workflow 的结论），把它设为唯一 required status。不应把 path 过滤的重 workflow 设为唯一 required check——否则它在文档 PR 上永久 pending，根因同陷阱②。

## 仓库维护基线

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
- 按需扩缩容的 self-hosted runner 池：需求检测不能只看 `runs?status=queued`。上一 run 被 `cancel-in-progress` 取消后顶替的新 run 可能停在 run 级 `pending`（见 `references/friction-lookup.md`），`queued` 查询为空不代表没有需求，池子会在零台状态空转。
