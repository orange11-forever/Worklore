<p align="center">
  <img src="docs/brand/worklore-mark.svg" width="72" height="72" alt="">
</p>
<h1 align="center">Worklore</h1>
<p align="center"><strong>人与智能体协作的组织工作空间</strong></p>
<p align="center">
  <img src="docs/brand/stack/python.svg" alt="Python 3.12">
  <img src="docs/brand/stack/fastapi.svg" alt="FastAPI">
  <img src="docs/brand/stack/postgresql.svg" alt="PostgreSQL 17">
  <img src="docs/brand/stack/jinja.svg" alt="Jinja2">
  <img src="docs/brand/stack/javascript.svg" alt="JavaScript">
  <br>
  <img src="docs/brand/stack/uv.svg" alt="uv">
  <img src="docs/brand/stack/docker.svg" alt="Docker Compose">
  <img src="docs/brand/stack/pytest.svg" alt="pytest">
  <img src="docs/brand/stack/playwright.svg" alt="Playwright">
  <img src="docs/brand/stack/ruff.svg" alt="Ruff">
</p>
<p align="center">
  <a href="#start">本地启动</a> · <a href="#team">新建团队</a> · <a href="#walkthrough">授权分享</a> · <a href="#roadmap">路线图</a>
</p>

**Worklore 是一个智能组织协作平台。** 你可以用同一个账号加入多个团队，在每个组织里承担不同职责。哪些资料留给自己，哪些可以委托给个人助理，哪些要分享给项目，都由你决定。

我们先从软件研发做起。以「任务列表支持按负责人筛选」为例，团队成员确定需求和验收条件，个人助理按授权整理资料，组织共享的智能体分别负责开发和测试，最后由人核对证据、决定是否交付。我们的目标是让每次交接都能追溯，让下一个项目用得上这次验证过的做法。

**当前版本 M2** 支持团队自行注册、邀请成员、创建项目、分配角色和配置智能体。每位成员在各自的组织里有独立的个人助理，可以按字段授权读取资料，预览后再发布项目副本。实际调用模型执行研发和测试、由人审批交付的流程仍在[开发路线](#roadmap)中。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/project-members-dark.png">
  <img src="docs/images/project-members-light.png" alt="筛选体验项目的成员分工。韩青同时负责技术和审核，许川是协作成员，吴桐是观察者。" width="100%">
</picture>

> 一个项目可以有多位负责人，一位成员也可以兼任多项职责。这里的名字和数据均来自本地演示。

## 当前能做什么

| 场景 | 已实现的行为 |
| --- | --- |
| 开通账号 | 自助注册、修改展示名和密码、退出其他登录会话。一个账号可以加入多个组织 |
| 创建与加入组织 | 创建者成为所有者。所有者和管理员可发放普通成员邀请码，支持指定账号、撤回和到期失效 |
| 切换组织 | 每次登录独立选择工作空间。切换后其他标签页提示刷新，旧表单无法写入新组织 |
| 个人工作空间 | 独立登录与退出、按成员关系显示项目、保存并查看私人草稿 |
| 委托个人助理 | 选择助理、项目、可读字段、有效期和次数。拒绝规则优先，支持撤销和用量核对 |
| 分享给团队 | 按项目标识确认接收方，逐字段预览后再发布。重复提交不重复创建副本 |
| 成员管理 | 任免管理员、转交组织所有权、暂停、恢复、移除和退出。离组后重新加入会获得新的组织身份 |
| 项目分工 | 为同一个人组合项目负责人、技术负责人、协作成员、审核人和观察者角色。项目之间分别授权 |
| 智能体配置 | 组织设置共享智能体的能力、模型别名和工具范围。项目负责人分配执行能力，缺少执行者时显示待配置 |
| 浏览器操作 | 浅色、深色、跟随系统，移动端抽屉、桌面折叠侧栏和键盘跳转 |

[本地体验](#start)无需模型密钥。可以按[团队开通与权限验收指南](docs/pilot/onboarding.md)走完三人、两组织、三个项目和第四位新成员加入的流程。

<a id="start"></a>
## 本地启动

已有安装请先阅读[升级说明](#upgrade)，备份并完成还原演练后再执行迁移。

准备 [uv](https://docs.astral.sh/uv/getting-started/installation/) 和带 Compose 的 Docker。应用使用 Python 3.12，默认启动两个彼此独立的 PostgreSQL 17 实例。以下命令从仓库根目录运行。

```powershell
if (-not (Test-Path -LiteralPath '.env')) {
    Copy-Item -LiteralPath '.env.example' -Destination '.env'
}
uv sync --locked --python 3.12
docker compose up -d --wait db test-db
uv run --locked worklore migrate
uv run --locked worklore web
```

<details>
<summary>macOS / Linux</summary>

```bash
test -f .env || cp .env.example .env
uv sync --locked --python 3.12
docker compose up -d --wait db test-db
uv run --locked worklore migrate
uv run --locked worklore web
```

</details>

打开 [127.0.0.1:8000](http://127.0.0.1:8000)。需要换端口时使用 `uv run --locked worklore web --port 8080`。

<a id="team"></a>
## 新建团队

1. 点击「注册账号」，填写用户名、展示名和密码，再用新账号登录。用户名去除首尾空白后按 Unicode NFKC 和大小写折叠判断唯一性。展示名可重复，密码长度为 12 到 1024 个字符。
2. 首次登录时，填写组织名称并点击「创建并进入」。你是这个组织的首位所有者。也可以点击「输入邀请码」加入已有团队。
3. 在侧栏打开「邀请成员」。指定已有用户名时只有该账号可领取，留空时任何持码人都可领取。**邀请码只显示一次，48 小时内有效**，请私下交给受邀人。未领取的邀请可随时撤回。
4. 在另一个浏览器配置文件里注册并登录第二个账号，输入邀请码。新成员可以保存自己的草稿，加入组织不会自动获得项目权限。
5. 点击左上角的组织名，创建或切换到另一个组织。每个会话独立选择组织，同一会话的其他标签页需要刷新。只有一个组织时，登录后直接进入收件箱。
6. 组织所有者或管理员点击「新建项目」。创建者自动成为项目负责人，在项目成员页按用户名选人并分配角色。需要发起分享时，授予协作成员、技术负责人或项目负责人角色即可。
7. 在组织的「智能体」页配置共享智能体，再由项目负责人在项目内分配协调、研发或测试能力。配置只需要模型别名，不要填写 API 密钥。停用后原项目分配失效，重新启用仍需重新分配。

在左下角账号菜单进入「账号设置」，可以修改展示名、退出其他会话或更换密码。改密需要当前密码，成功后所有设备都要重新登录。

<details>
<summary>查看多组织切换与项目智能体分配</summary>

韩青是交互研究室的所有者，也是产品研发组的普通成员。她在研究室的管理权限不会带到产品研发组。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/organizations-dark.png">
  <img src="docs/images/organizations-light.png" alt="同一账号在两个组织承担不同角色" width="100%">
</picture>

项目负责人只能从组织已启用的智能体中选择执行者。研发和独立验证需要由不同的智能体承担。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/project-agents-dark.png">
  <img src="docs/images/project-agents-light.png" alt="为筛选体验项目分别分配协调、研发和测试能力" width="100%">
</picture>

</details>

### 权限与交接

组织身份决定谁能管理团队。项目角色决定谁能参与具体工作。管理员未加入项目时不能查看项目内容或修改工具调用上限。调整上限需要同时具备组织管理权限与该项目的负责人或技术负责人角色。

- **暂停与恢复**　暂停成员会使其当前组织会话失效，并撤销个人委托。恢复后保留项目分工，委托需要重新签发。
- **移除与重入**　离开组织时收回项目资格、停用个人助理。使用新邀请加入后，旧草稿、项目角色和委托不会随账号恢复。
- **负责人交接**　组织与项目分别交接。最后一位所有者不能直接退出。项目的唯一负责人被暂停时，项目进入冻结状态。

<a id="walkthrough"></a>
## 授权分享演示（可选）

一份需求草稿里，团队需要知道目标和验收条件，个人助理只需要读取技术约定，私人备注则留给自己。Worklore 把**委托读取**和**发布项目副本**分成两次独立操作。允许助理读取某个字段，项目成员不会因此看到它。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/sharing-dark.png">
  <img src="docs/images/sharing-light.png" alt="分享预览。目标和验收项将发布到产品研发试点，技术约定和私人备注留在原草稿。" width="100%">
</picture>

> 截图使用本地虚构资料。下方原草稿仅作者可见，项目成员收到的副本只含上方标为「将分享」的字段。

在另一个终端运行 `uv run --locked worklore seed-pilot`，为 `lin` 和 `chen` 分别输入不同的密码。再次执行会保留已有试点组织和密码。如果同名真实账号已存在，初始化会停止，保留原有账号。

1. 在两个独立的浏览器配置文件中分别以 `lin` 和 `chen` 登录。也可以用一个普通窗口和一个隐私窗口。同一窗口里的普通标签页会共享会话。
2. 用 `chen` 打开「私人空间」，填写目标、验收项、技术约定和一条私人备注，保存草稿。
3. 在「委托个人助理」里选择项目和可读字段，设定时长与次数。向同一助理重新签发同一草稿及项目的允许规则，会替换旧允许规则。
4. 在「分享给项目」里只选目标和验收项。打开预览，核对项目名称及 `@标识`，再确认发布。
5. 用 `lin` 进入「私人空间」查看「项目分享」。即使是管理员，也只能看到已发布的字段。用 `chen` 撤销助理委托，再刷新 `lin` 的页面，原项目副本仍然保留。

**撤销委托**会停止该委托的新读取。**解除拒绝**可能让仍有效的允许规则恢复。应用进程重启后，尚未确认的分享需要重新预览。

| 试点账号 | 角色 | 体验重点 |
| --- | --- | --- |
| `lin` · 林悦 | 组织所有者、项目负责人 | 邀请成员、项目概览中的工具调用上限、组织智能体管理 |
| `chen` · 陈舟 | 技术决策与验收 | 以普通成员视角核对共享范围 |

这两个账号用于可重复的演示。业务代码按会话身份和成员关系判断权限。多账号与组织成员管理的目标见[设计补充](docs/superpowers/specs/2026-12-12-worklore-membership.md)。

<a id="gallery"></a>
## 界面样板

只想查看组件时，安装依赖后可以直接运行以下命令，无需数据库。

```shell
uv run --locked python -m worklore.ui.dev
```

打开 [127.0.0.1:8010/dev/ui](http://127.0.0.1:8010/dev/ui)。这里展示主题、组件和零组织、多组织、超长名称等模拟状态。主应用默认关闭样板路由，仅在本地调试时设置 `WORKLORE_DEV_UI=true`。

| 快捷键 | 操作 |
| --- | --- |
| `Ctrl K` / `⌘ K` | 在当前可用页面和主题命令中快速跳转 |
| `G` 然后 `I` / `P` | 到收件箱或私人空间 |
| `Esc` | 关闭弹窗、菜单或移动端导航 |

<a id="checks"></a>
## 测试与合并检查

[![Worklore CI](https://github.com/orange11-forever/Worklore/actions/workflows/ci.yml/badge.svg)](https://github.com/orange11-forever/Worklore/actions/workflows/ci.yml)

首次运行浏览器测试前安装 Chromium。Linux 环境缺少浏览器依赖时，在安装命令中加入 `--with-deps`。

```shell
uv run --locked playwright install --only-shell chromium
docker compose config --quiet
uv run --locked ruff check src tests scripts
uv run --locked pytest -q -ra --strict-markers
uv build --wheel
```

[GitHub Actions](.github/workflows/ci.yml) 在分支推送和面向 `main` 的 PR 上运行 **Worklore CI**。检查包括依赖锁、Compose 配置、Python 静态分析、JavaScript 语法、PostgreSQL 测试、Chromium 交互和安装包资源。合并前应确认检查对应 PR 的最新提交。

### 数据与配置

| 服务 | 环境变量 | 默认端口 | 默认数据库 | 数据卷 |
| --- | --- | --- | --- | --- |
| `db` | `WORKLORE_DATABASE_URL` | 55432 | `worklore` | `db-data` |
| `test-db` | `WORKLORE_TEST_DATABASE_URL` | 55433 | `worklore_test` | `test-data` |

> [!WARNING]
> 数据库测试会清空测试库里的业务样本。请使用独立、可丢弃且库名以 `_test` 结尾的数据库。并行验收使用不同的数据库。不要把测试连接指向日常工作库。

- [示例配置](.env.example)只用于本地试点。数据库端口绑定在本机。若调整 `WORKLORE_DB_PORT` 或 `WORKLORE_TEST_DB_PORT`，请同步更新对应的数据库连接地址。
- 本地默认允许注册。将 `WORKLORE_ALLOW_REGISTRATION=false` 写入 `.env` 并重启服务即可关闭。登录和注册分开限流，每分钟同一 IP 最多 80 次，同一 IP 对同一规范化用户名最多 8 次。修改密码按账号独立计数，所有设备合计每分钟最多 8 次。
- 通过 HTTPS 提供服务时启用 `WORKLORE_SECURE_COOKIES=true`。本地 HTTP 使用默认值。
- 按 `Ctrl+C` 停止应用。使用 `docker compose stop db test-db` 停止数据库，保留两个卷中的数据。

<a id="upgrade"></a>
### 从旧版升级

1. 暂停服务和其他写入，备份数据库。先把备份还原到独立测试库，核对原有成员、项目、草稿和分享。
2. 在演练环境中运行 `uv run --locked worklore migrate`。迁移器使用登录时的同一套 Python 规则处理用户名，需通过此命令执行完整迁移。规范化后重名、用户名为空或组织没有唯一有效管理员时，迁移会回滚并列出冲突项。请核对账号归属和所有者后再重试。
3. 核实旧密码可以登录，原项目、授权和分享仍在，再执行正式升级。从 T01 或 T02 首次升级会让旧会话全部失效，唯一有效管理员成为组织所有者。重复执行迁移不会再次退出登录。如需回退，先停写并核对升级后新增的数据，保留原卷和备份。

从 M1 升级仅执行 007–009。请先[检查旧项目的负责人](docs/pilot/onboarding.md#旧项目升级前检查)。没有有效负责人的项目会被冻结，需要在升级前明确接任人。项目成员 ID 保持不变，原有角色转入独立分配表。已有个人助理按所属真人保留，缺少助理的成员会获得默认助理。旧版本中已停用的共享智能体需在启用后重新分配项目权限。只有首次执行 003 时才会统一清除旧会话。

<a id="roadmap"></a>
## 开发路线

| 进度 | 内容 |
| --- | --- |
| M0–M1 | 账号注册、会话管理、多组织创建与切换、一次性邀请、私人草稿与授权分享 |
| 当前阶段 M2 | 组织成员管理、所有权交接、项目创建与角色分配、智能体配置和多团队验收 |
| 下一阶段 M3 | 个人助理整理需求、确认项目基线、分配任务、暂停与恢复 |
| 后续验证 | 多智能体任务交接、独立测试与返工、人工审批、可追溯交付、经验复用 |

[产品设计](docs/superpowers/specs/2026-12-12-worklore-design.md) · [多账号实施计划](docs/superpowers/plans/2026-12-12-worklore-v0.1-multi-account.md) · [界面设计](docs/superpowers/specs/2026-12-12-worklore-frontend-design.md) · [前端交接](docs/superpowers/specs/worklore-frontend-handoff.md) · [离线交接原型](docs/superpowers/specs/worklore-handoff.html)
