# WL-128 真实试点与放行检查

一次试点需要同一组织、同一项目中的正常交付和独立返工两个需求。各自使用新建的需求、两份新生成的助理分享、独立模型调用和已确认的基线 UUID。另建一条需求验证经验采纳。只对正常交付产生一条待评审 PR。离线[流程演练](rehearsal.md)不能计入试点。

## 准备与只读检查

1. 按[团队开通说明](onboarding.md)注册两个独立真人账号。负责人和技术决策人各使用自己的个人助理。指定有项目审核权限的成员验收，可以是第三人。启用协调、研发、测试三个不同的组织智能体，逐一核对角色、工具和模型别名。
2. 只使用获准的独立 GitHub 测试仓库。目标分支根目录包含 `examples/task-board/` 的三个文件。记录目标分支和基准 SHA，选择未使用的工作分支。不要使用 Worklore 源码仓库。令牌只授权测试仓库，允许读取元数据、读写内容和 PR，不授权自动合并或发布。
3. 在受控环境分别配置进程。所有 UUID 环境变量前缀中的 ID 均去掉连字符并转成大写。模型进程使用 `WORKLORE_MODEL_<ORG>_` 下的 `BASE_URL`、`API_KEY`、`DEFAULT` 及实际使用的 `FAST`、`REASONING`。连接器使用 `WORKLORE_CONNECTOR_ORG`、`WORKLORE_CONNECTOR_PROJECT` 和 `WORKLORE_GITHUB_<ORG>_<PROJECT>_` 下的 `REPOSITORY`、`TOKEN`、`WORK_BRANCH`、`TARGET_BRANCH`。Web、worker、连接器和导出进程使用同一数据库和 `WORKLORE_OBJECTS`。仅给需使用凭据的进程提供相应变量。
4. 为导出和核验进程设置独立、随机的 `WORKLORE_PILOT_SIGNING_KEY`，至少 32 个字符。密钥、原始操作记录和导出包不入库。预检进程需要读取所有上述配置。预检只读数据库、模型列表、GitHub 仓库与 PR 列表、远端分支和本机 Docker 镜像。它不发推理请求、不推送、不创建 PR。模型服务需支持 HTTPS（本机回环地址也允许 HTTP）和带凭据的 `GET <BASE_URL>/models`。不支持该接口时只能判为连通性未确认。预检不能证明模型实际能推理、具备足够额度或令牌实际能创建 PR。

先运行 `uv run worklore migrate` 和 `uv run worklore runner-build`。在获准的测试环境用 `uv run worklore connector --import-base` 导入基准，核对输出 SHA。运行 `uv run worklore preflight`。退出码 2 表示存在阻塞项，逐项修复后复查。预检通过后才能开始记录真实试点。

连接器只允许推送获批的单个工作分支。按照 [Git 推送协议中的显式租约](https://git-scm.com/docs/git-push)，首次写入要求远端分支不存在，更新要求远端仍指向已核对的旧提交。若不匹配，先核对远端变更。按 [GitHub PR 接口说明](https://docs.github.com/en/rest/pulls/pulls)，创建 PR 需要 Pull requests 写权限。核对请求的 `head` 为工作分支、`base` 为目标分支，保留返回的 PR 编号。

## 运行前冻结，运行后补录

在受控记录中填写下表，每次改派保留旧人员行。冻结名单至少包含两名独立个人助理、协调、研发和测试。可共用同一模型，每位参与者仍须有独立调用、输入引用、用量和对应成果。

| 记录项 | 填写内容 |
| --- | --- |
| 试点范围 | 组织和项目 UUID、测试仓库、目标分支、基准 SHA、工作分支 |
| 人员 | 两位授权人、覆盖确认人、技术负责人、指定审核人的项目身份 |
| 角色 | 智能体 UUID、职责、模型别名、改派前后身份和生效时间 |
| 预算与停止 | 供应商限额、费用上限、值守人、暂停或取消时间、停用凭据方式 |
| 结果 | 两条基线 UUID、候选 SHA、唯一 PR 编号、复验和经验采纳记录 |

把试点观察表保存在受控文件中，用 `WORKLORE_PILOT_RECORD` 指向其路径。下列对象按基线 UUID 索引，分别为两次试验填写一项。把尖括号替换为实际 UUID。确认基线后关联原冻结名单，勿用最终人员覆盖原名单。

```json
{
  "<基线 UUID>": {
    "roster": [
      {"actor_id": "<需求助理 UUID>", "role": "personal"},
      {"actor_id": "<约定助理 UUID>", "role": "personal"},
      {"actor_id": "<协调 UUID>", "role": "coordinator"},
      {"actor_id": "<研发 UUID>", "role": "engineering"},
      {"actor_id": "<测试 UUID>", "role": "testing"}
    ],
    "manual_substitution": null,
    "manual_relays": null,
    "control_ms": null
  }
}
```

试验后由值守人按实际情况填写 `manual_substitution`。确认没有人代写补丁、用例或改判结果才填 `false`。发生替代填 `true`，不确定保留 `null`，两者都不能通过。人工转述次数和同类人工任务耗时（毫秒）未知时保留 `null`，无对照不推断节省时间。签名用于验证文件从可信导出环境到核验环境的完整性。仍需独立保管冻结记录，核查数据库、供应商和仓库的原始回执。

每次执行最多 10 分钟，每任务累计最多 20 次工具调用，自动修复至多两轮。异常时负责人在任务页暂停或取消，停止 worker 和连接器，根据情况撤销委托或令牌。已发出的请求可能仍产生外部效果，先核对远端与本地回执。获准恢复后才运行 `uv run worklore connector --reconcile <操作 UUID>`，该命令可能补写。

## 两次试验与复用

1. 正常交付时，两位成员各自授权、预览并分享助理生成的目标和测试约定。协调智能体整理四项检查并提出分工。确认基线后，运行 `uv run worklore worker` 处理研发与测试任务。负责人在页面核对用例覆盖，待独立验证通过后申请交付。首轮通过即可。指定审核人核对目标、实际差异、回归用例、四项报告和说明后自主决定。批准后运行一次 `uv run worklore connector`，核对唯一待评审 PR。切换基准前导出正常交付包。
2. 停止其他任务，运行 `uv run worklore connector --import-rework tests/fixtures/wl128/faulty.mjs`。新建独立需求，重新授权并分享，重复分工与验证。研发智能体先保留已知缺陷，测试智能体定位清除负责人丢失状态的问题，R1 应为 3/4。核对失败直接退回研发、模型读取本次失败报告、提交修复以及独立复验 R2 达到 4/4 且回归通过。勿申请交付。
3. 收录返工产生的检查项，保留失败和通过报告的来源。重新导入正常基准，复核远端 SHA。由另一位负责人在同项目发起同类新需求，选择「列表筛选」并将该项采纳到确认基线。例如提出「复查负责人筛选与状态联动」，先列出指定负责人、未分配、组合条件三项，再采纳「清除单项筛选时，检查其他条件是否保留」作为第四项。核对该项与用例 `clear_owner` 的编号对应。继续真实分工和独立复验，确认新需求验证通过，无需另建 PR。此后导出返工包。现有执行器只支持 WL-128 四项检查，不能用它证明按标签筛选等其他功能已完成。

## 导出和只读验收

在项目概览中复制已确认的基线编号，用 `uv run worklore evidence --scenario <基线 UUID>` 导出对应的 `var/evidence/<基线 UUID>/summary.json`。含模拟调用或模拟交付的记录标为 `rehearsal`。输入引用、模型和供应商调用编号均用摘要关联，按日志 UUID 在受控系统中核对原始编号。包内包含执行者、报告、回执、采纳结果、缺项和指标。对比 `metrics.delivery_ms` 和 `control_ms` 时同时列出转述、修复轮数、审批等待、模型消耗、工具次数和质量结果。

将两个已签名文件的路径依次设置为 `WORKLORE_STANDARD_EVIDENCE`、`WORKLORE_REWORK_EVIDENCE`，使用相同签名密钥执行 `uv run pytest tests/live/test_pilot_evidence.py -m live -q`。此步骤仅读取文件。证据缺失或签名不符时阻塞，模拟记录、角色缺证、错误交付或返工链不完整时不通过。两包通过且原始记录复核无误后，才能登记真实试点验收。
