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

**M9 · 跟进 GitHub 交付。** 完成项目调查后，负责人可授权 [隔离开发与独立验证](docs/pilot/m8-development.md)。选择 GitHub 交付时，指定审核人需要核对分支、提交、检查与 PR 内容。团队可以跟进当前提交的 CI 和评审，修复并再次获批后更新原 PR。详见 [M9 操作与限制](docs/pilot/m9-github.md)。

默认只读。开始前请阅读 [M6 资料接入](docs/pilot/m6-project-context.md)和 [M7 启动、对照试验与限制](docs/pilot/m7-goal-comparison.md)。仅确认目标或启动调查不会修改仓库或运行项目检查。

<details>
<summary>查看同一目标在三个样例项目中的进展</summary>

以「导出符合筛选条件的名单」为例，三个合成项目使用相同的目标和验收项。下图是分页项目补充新依据后的 V2 计划，隐私调查结果沿用，取数问题仍待澄清。另可查看[已完成独立核对的计划](docs/images/m7-plan-a.png)、[重排记录](docs/images/m7-history-b.png)和[手机端待办](docs/images/m7-decision-c.png)。

<img src="docs/images/m7-plan-b.png" alt="协作计划 V2 保留已完成的字段隐私调查，取数与排序调查正在等待澄清" width="100%">
</details>

<details>
<summary>查看 M6 的项目问答与目标确认演练</summary>

测试团队用本地 Git 副本和模拟模型演练名单导出。选择材料后，可在[目标确认页](docs/images/m6-goal-review.png)展开代码引用，或查看[手机端的确认结果](docs/images/m6-goal-mobile.png)。

<img src="docs/images/m6-project-question.png" alt="在项目中选择协调智能体、报名资料和两个仓库文件，分别使用问项目和分析目标" width="100%">
</details>

已发布的 [v0.1.0](https://github.com/orange11-forever/Worklore/releases/tag/v0.1.0) 用 WL-128 验证了独立测试、返工和审批交付。试点由一人审核、两个测试账号代办，未验证两位真人独立操作。可查看[离线演练](docs/pilot/rehearsal.md)和[试点手册](docs/pilot/live.md)。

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
| 项目来源 | 运行端登记本地 Git 或 GitHub，组织批准后由项目选择读者。仅同步指定范围的已提交文本及可选 Issue |
| 问项目与目标确认 | 先选取资料行段，再生成有引用的回答或草案。负责人可澄清、重新分析和确认版本。问答不创建任务 |
| 协作计划 | 按能力、授权、工作负担和依赖选人。同类调查可并行，汇总与独立核对等待各自必需的结果 |
| 定向求证 | 智能体可以引用获准的原文行段直接答复。无依据或出现冲突时交给有权人员，其他工作继续 |
| 计划变化 | 按来源和依赖重开受影响任务，拒绝迟到结果。可暂停、改派、恢复、取消和查询有记录依据的进展 |
| 需求与基线 | 本人预览助理草稿后才分享。协调智能体整理选中的副本，负责人确认版本，其他成员可订阅更新 |
| 分工与交接 | 实现与用例准备可同时接手。按当前授权、任务版本和剩余额度执行，负责人可暂停、改派、恢复或取消 |
| 独立验证 | 指定负责人逐项确认覆盖关系。隔离环境运行回归用例和独立检查，失败直接退回研发，最多自动修复两轮 |
| 人工审批 | 仅指定审核人能批准、退回或拒绝。变更说明需要重新批准，变更代码或检查规则需要复验 |
| 仓库交付 | 独立连接器复核指定仓库、分支、提交和有效批准，保存推送与 PR 回执。中断后先核对远端 |
| 项目经验 | 从失败和修复报告提出检查项。负责人可修改、收录、丢弃或撤回。新基线保留采纳来源与当时版本 |
| 试点核验 | 只读检查环境，按基线导出脱敏证据。模拟模型或模拟交付的结果标为演练 |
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
## 从分享整理需求

1. 在组织的「智能体」和项目的「配置项目智能体」中授权。协调角色需要读取项目资料，研发需要读取项目资料和提出变更，测试需要读取项目资料和运行检查。研发与测试须选择不同智能体。为项目指定技术负责人和审核人，覆盖确认由一名项目负责人承担。
2. 为组织配置兼容 Chat Completions 的服务。按 [.env.example](.env.example) 将占位符替换为组织 UUID 去掉连字符后的大写形式，设置 `BASE_URL`、`API_KEY`、`DEFAULT` 及所用的 `FAST` 或 `REASONING`。组织 UUID 可从登录后页面的 `body[data-org-id]` 取得。配置保留在运行环境，变更后重启服务。缺少配置时，模型请求会阻塞，其他团队功能仍可使用。
3. 在私人空间授予助理读取指定字段的权限，点击「请助理起草」。核对生成稿和目标项目后再确认发布。撤销委托会阻止继续读取和分享该生成稿。
4. 在项目概览创建需求，选择一份或多份分享并点击「整理基线」。确认版本后，选择覆盖确认人、技术负责人和审核人，点击「请协调智能体分工」。旧版本的未完成工作会在新基线确认时取消。
5. 在运行工作进程前按下方步骤准备隔离镜像。工作进程可重启，旧租约不能覆盖新成果。每轮最多 10 分钟，同一任务累计工具次数最多 20 次，调度重试不重置计数。

测试使用独立 PostgreSQL 和注入的离线模型。模拟页面常驻提示，HTTP 请求格式、失败和重试通过本地传输替身验证。未配置真实模型时，不能据此判定真实试点通过。

## 在本地验证 WL-128

当前执行器支持[任务看板样例](examples/task-board/)。请先安装 Git 并启动 Docker 的 Linux 容器引擎。首次构建需能取得 `node:22-bookworm-slim` 基础镜像。网页与工作进程使用同一数据库和本地对象目录，默认在启动目录下的 `var/objects`，可用 `WORKLORE_OBJECTS` 指定共同的绝对路径。

```shell
uv run --locked worklore runner-build
uv run --locked worklore worker
```

使用 `--once` 每次最多处理一项任务。可以启动两个工作进程，让研发与测试同时接手。其他类型的需求也可以整理、确认基线，但本阶段只登记了 WL-128 的执行和验收规则。

1. 按[验收样本](docs/superpowers/specs/2026-12-12-worklore-design.md#wl-128-的验收样本)整理四项要求。选择陈舟只显示 T1、T2，选择未分配只显示 T4、T5。组合条件应能得到空列表，仅清除负责人时保留进行中状态，显示 T1、T3、T4。
2. 分工后，研发只能提交 `filter.mjs`，测试只能提交 `tests/owner.test.mjs`。在收件箱打开「确认用例覆盖」，逐项核对基线要求、独立检查和具名回归用例。不对应时先调整基线。确认后系统在本地 Git 对象库合成并记录候选提交。
3. 隔离容器禁用网络，不挂载宿主目录。每次检查最多 60 秒、1 个 CPU、512 MiB 内存、1 MiB 输出。运行镜像缺失或内容不符时任务阻塞，重新构建后由负责人恢复。新增回归用例和四项独立检查都必须通过。失败会直接退回原研发任务，第三次失败后交技术负责人处理。
4. 打开验证或交付任务，核对报告后发起审核。协调智能体整理说明，指定审核人在收件箱处理。屏幕宽度低于 640 像素时审阅页只读。退回后可以补充说明再申请，拒绝则终止该申请。改派审核人、撤销角色或确认新基线会使旧批准失效。
5. 「已批准，待交付」只记录该范围的决定。默认本地样例不会写入外部仓库。备份和恢复时请同时保留数据库和 Git 对象目录。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/delivery-review-dark.png">
  <img src="docs/images/delivery-review-light.png" alt="WL-128 审核页面。左侧列出仓库、分支、基准与候选提交及代码差异，右侧为指定审核人核对清单。" width="100%">
</picture>

> 来自本地双会话演练。审核人需核对目标、差异、验证报告和交付说明，全部勾选后才能确认批准。

## 从交付到复用

只想验证流程时，按[离线演练手册](docs/pilot/rehearsal.md)从空库注册，使用临时 Git 仓库、固定模型和真实 Docker 检查。下列命令使用独立测试库，不需要 GitHub 令牌。

```shell
uv run --locked pytest -q tests/ui/test_wl128.py tests/test_evidence.py
```

正式试点按[操作手册](docs/pilot/live.md)配置一个项目和一个独立的 GitHub 测试仓库。**在分工之前**用 `worklore connector --import-base` 导入目标分支，并运行 `worklore preflight`。网页、工作进程都不需要 GitHub 令牌。连接器单独运行，每次只处理该项目的一轮待交付批准。

| 当前状态 | 可以做什么 |
| --- | --- |
| 已批准，待交付 | 确认本次确实要写入测试仓库后，运行 `uv run --locked worklore connector`。只允许推送获批提交并创建或复用本需求的待评审 PR。不同需求请指定不同的工作分支 |
| 已推送、结果不明 | 打开任务的「查看交付记录」，核对操作编号、远端提交和 PR。运行 `uv run --locked worklore connector --reconcile <操作 UUID>` 可能继续尚未发出的写入。已发出但无法判定结果的请求不会自动重发 |
| 需要重新审核 | 分支或授权变化时暂停。若基准移动，重新导入、确认新基线、复验并申请批准。系统不会删除已推送的分支 |
| 已交付 | 按回执进入仓库评审。合并和发布由仓库负责人处理。运行 `uv run --locked worklore evidence --scenario <基线 UUID>` 导出脱敏证据，基线编号可在项目概览中复制 |

遇到「清除负责人时丢失状态」并经复验修复后，可在项目的「经验」页核对失败与修复记录。收录后，另一位负责人在同项目创建「按标签筛选」需求，选择「列表筛选」类别，在确认基线时采纳检查项或填写跳过原因。撤回后旧基线保留历史。当前受保护的自动检查只覆盖 WL-128，采纳经验本身不能证明标签筛选功能已实现。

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
uv run --locked worklore runner-build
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

从 M4 升级执行 018–021，新增仓库绑定、交付、项目经验和任务执行者历史。旧的本地批准不会自动变成 GitHub 授权。从 M3 升级还需执行 015–017，新增成果、证据和审批记录。从 M2 升级还需执行 010–014，原有智能体仍需明确配置工具权限。从 M1 升级还需执行 007–009。请先[检查旧项目的负责人](docs/pilot/onboarding.md#旧项目升级前检查)。没有有效负责人的项目会被冻结，需要在升级前明确接任人。项目成员 ID 保持不变，原有角色转入独立分配表。已有个人助理按所属真人保留，缺少助理的成员会获得默认助理。旧版本中已停用的共享智能体需在启用后重新分配项目权限。只有首次执行 003 时才会统一清除旧会话。

<a id="roadmap"></a>
## 开发路线

| 进度 | 内容 |
| --- | --- |
| M0–M1 | 账号注册、会话管理、多组织创建与切换、一次性邀请、私人草稿与授权分享 |
| M2 | 组织成员管理、所有权交接、项目创建与角色分配、智能体配置和多团队验收 |
| M3 | 个人助理整理需求、确认项目基线、分配任务、交接、暂停与恢复 |
| M4 | 隔离执行、独立测试与返工、人工审批 |
| M5 | 可追溯交付、经验复用、离线演练和单人审核的技术验收 |
| M6 | [项目资料、只读问答和目标确认](docs/pilot/m6-project-context.md)。升级时追加 022–024，旧需求保持原流程 |
| M7 | [动态分工、求证、局部重排和记录问答](docs/pilot/m7-goal-comparison.md)。从 M6 升级追加 025–028，既有目标不会自动启动 |
| M8 | [项目开发、独立回归与本地交付](docs/pilot/m8-development.md)。迁移 029 |
| M9 | [GitHub 审核交付、反馈修复与可选研发摘要](docs/pilot/m9-github.md)。迁移 030，已有来源默认保持原权限 |
| 后续 M10–M11 | 周报审核与版本评估，详见 [v0.2 规划](docs/superpowers/plans/2026-12-15-worklore-v0.2-roadmap.md) |

[产品设计](docs/superpowers/specs/2026-12-12-worklore-design.md) · [多账号实施计划](docs/superpowers/plans/2026-12-12-worklore-v0.1-multi-account.md) · [界面设计](docs/superpowers/specs/2026-12-12-worklore-frontend-design.md) · [前端交接](docs/superpowers/specs/worklore-frontend-handoff.md) · [离线交接原型](docs/superpowers/specs/worklore-handoff.html)
