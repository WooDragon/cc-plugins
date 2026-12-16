# 摩擦点速查：PR 卡住了，卡在哪

PR 卡住时按症状对号入座，看根因与责任人。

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
