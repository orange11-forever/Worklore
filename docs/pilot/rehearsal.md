# WL-128 离线演练

演练从空的 PostgreSQL schema 开始。Chromium 为每个账号创建独立会话。林悦确认需求和用例覆盖，陈舟负责技术验收，吴桐负责交付审批。双账号兼容场景由陈舟兼任审核人。两个场景都创建第二组织，并在切换组织后检查主项目的回执访问权限。

## 运行

沿用本机 `.env` 中的 `WORKLORE_TEST_DATABASE_URL`。数据库名须以 `_test` 结尾，并与业务数据库分开。浏览器用例自行迁移和清理独立 schema，无需运行 `seed-pilot`。

```powershell
uv sync --locked
uv run playwright install chromium
docker pull node:22-bookworm-slim
uv run pytest tests/ui/test_wl128.py tests/test_evidence.py -q
uv run pytest -q -m "not live"
```

安装依赖、浏览器和基础镜像后可离线运行。演练使用固定模型响应和本地 Git 仓库。两轮验证固定到同一个 Node 22 镜像 ID，回归用例和独立验收检查均在关闭网络的容器中运行。Chromium 或 Docker 不可用时测试会失败。

三账号与双账号流程均已在 Windows 上用独立 PostgreSQL schema、Chromium 和 Docker 验收。重跑时清空了真实模型与 GitHub 配置，并将外部 HTTP 代理指向不可用的本地端口。两个场景均完成回执隔离、经验采纳和证据导出。

## 验收路径

1. 注册账号，创建两个组织和各自的项目。在主项目分配技术负责人、指定审核人和三个共享智能体。
2. 林悦和陈舟向个人助理分别委托目标和测试约定，各自预览后发布到项目。林悦选中两份副本并确认基线 V1。
3. 研发智能体与测试智能体分别接手实现和用例准备，两项任务并行。林悦确认用例覆盖后，独立验证记录 R1 的清除条件失败和 R2 的修复通过。
4. 指定审核人退回交付说明。补充复现步骤后重新申请，审核人逐项核对并批准。
5. 向本地测试仓库的获批工作分支执行 Git 推送，并模拟创建一条待评审 PR。重放同一批准复用回执。切换到第二组织，回执入口消失，直接访问返回 404。
6. 林悦收录从 R1、R2 得到的项目经验，再为陈舟分配项目负责人角色。陈舟负责「按标签筛选」，在确认新基线时采纳经验。新基线的来源指向 WL-128。

## 证据

测试会在独立临时目录执行证据命令并检查 `summary.json`。对仍保留的演练数据库，可按原基线 UUID 手动导出。

```powershell
$scenario = "替换为实际基线 UUID"
uv run worklore evidence --scenario $scenario
```

产物在 `var/evidence/<基线UUID>/summary.json`。演练应有一条 PR 回执、两次审批决定、一次研发返工，以及下一条需求对 WL-128 经验的采纳。导出还记录确认至交付耗时、审批等待和模型调用用量。人工转述由试点人员记录，缺失时为未知。测试用私人字段标记核对模型与导出的披露范围。证据标记为 `rehearsal`，真实试点资格为否。
