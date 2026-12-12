<p align="center">
  <img src="docs/brand/worklore-mark.svg" width="72" height="72" alt="">
</p>
<h1 align="center">Worklore</h1>
<p align="center"><strong>团队与智能体共享的工作空间</strong></p>
<p align="center">
  <a href="https://github.com/orange11-forever/Worklore/actions/workflows/ci.yml"><img src="https://github.com/orange11-forever/Worklore/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/Python-3.12-3155e2" alt="Python 3.12">
  <img src="https://img.shields.io/badge/PostgreSQL-17-336791" alt="PostgreSQL 17">
</p>
<p align="center">
  <a href="#start">本地启动</a> · <a href="#walkthrough">双账号体验</a> · <a href="#gallery">界面样板</a> · <a href="#checks">测试与合并检查</a> · <a href="#roadmap">开发路线</a>
</p>

一份需求草稿里，团队需要知道目标和验收条件，个人助理只需要读取技术约定，私人备注则留给自己。Worklore 把**委托读取**和**发布项目副本**分成两次独立操作，让你在发布前看清接收项目和每个字段的去向。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/sharing-dark.png">
  <img src="docs/images/sharing-light.png" alt="分享预览。目标和验收项将发布到产品研发试点，技术约定和私人备注留在原草稿。" width="100%">
</picture>

> 截图来自本地试点的作者视角，使用虚构资料。下方的原草稿仅作者可见。项目成员收到的副本只含上方标为「将分享」的字段。

## 当前能做什么

| 场景 | 已实现的行为 |
| --- | --- |
| 个人工作空间 | 独立登录与退出、按成员关系显示项目、保存并查看私人草稿 |
| 委托个人助理 | 选择助理、项目、可读字段、有效期和次数。拒绝规则优先，支持撤销和用量核对 |
| 分享给团队 | 按项目标识确认接收方，逐字段预览后再发布。重复提交不重复创建副本 |
| 组织管理 | 管理员可设置工具调用上限、停用共享智能体，管理操作保留授权依据 |
| 浏览器操作 | 浅色、深色、跟随系统，移动端抽屉、桌面折叠侧栏和键盘跳转 |

当前版本可验证授权、读取规则和项目分享。试点收件箱显示空状态。自主注册、多组织切换、真实模型执行和自动交付仍在[开发计划](docs/superpowers/plans/2026-12-12-worklore-v0.1-multi-account.md)中。本地体验无需模型密钥。

<a id="start"></a>
## 本地启动

准备 [uv](https://docs.astral.sh/uv/getting-started/installation/) 和带 Compose 的 Docker。应用使用 Python 3.12，默认启动两个彼此独立的 PostgreSQL 17 实例。以下命令从仓库根目录运行。

```powershell
if (-not (Test-Path -LiteralPath '.env')) {
    Copy-Item -LiteralPath '.env.example' -Destination '.env'
}
uv sync --locked --python 3.12
docker compose up -d --wait db test-db
uv run --locked worklore migrate
uv run --locked worklore seed-pilot
uv run --locked worklore web
```

<details>
<summary>macOS / Linux</summary>

```bash
test -f .env || cp .env.example .env
uv sync --locked --python 3.12
docker compose up -d --wait db test-db
uv run --locked worklore migrate
uv run --locked worklore seed-pilot
uv run --locked worklore web
```

</details>

首次初始化时，为 `lin` 和 `chen` 分别输入不同的密码，每个密码至少 12 个字符。再次运行 `seed-pilot` 保留原账号、密码和设置。打开 [127.0.0.1:8000](http://127.0.0.1:8000)，需要换端口时使用 `uv run --locked worklore web --port 8080`。

<a id="walkthrough"></a>
## 双账号体验

1. 在两个独立的浏览器配置文件中分别以 `lin` 和 `chen` 登录。也可以用一个普通窗口和一个隐私窗口。同一窗口里的普通标签页会共享会话。
2. 用 `chen` 打开「私人空间」，填写目标、验收项、技术约定和一条私人备注，保存草稿。
3. 在「委托个人助理」里选择项目和可读字段，设定时长与次数。向同一助理重新签发同一草稿及项目的允许规则，会替换旧允许规则。
4. 在「分享给项目」里只选目标和验收项。打开预览，核对项目名称及 `@标识`，再确认发布。
5. 用 `lin` 进入「私人空间」查看「项目分享」。即使是管理员，也只能看到已发布的字段。用 `chen` 撤销助理委托，再刷新 `lin` 的页面，原项目副本仍然保留。

**撤销委托**会停止该委托的新读取。**解除拒绝**可能让仍有效的允许规则恢复。应用进程重启后，尚未确认的分享需要重新预览。

| 试点账号 | 角色 | 体验重点 |
| --- | --- | --- |
| `lin` · 林悦 | 组织管理员、项目负责人 | 项目概览中的工具调用上限、组织智能体管理 |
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
- 升级已有安装时先备份业务数据，再运行 `uv run --locked worklore migrate`。已有数据卷应使用匹配的 PostgreSQL 主版本。
- 通过 HTTPS 提供服务时启用 `WORKLORE_SECURE_COOKIES=true`。本地 HTTP 使用默认值。
- 按 `Ctrl+C` 停止应用。使用 `docker compose stop db test-db` 停止数据库，保留两个卷中的数据。

<a id="roadmap"></a>
## 开发路线

| 进度 | 内容 |
| --- | --- |
| 当前试点 | 独立会话、私人草稿、授权分享、前端基础组件和页面接入 |
| 下一阶段 | 登录账号与组织成员分离、注册与邀请、项目角色、智能体配置 |
| 后续验证 | 多智能体任务交接、独立测试与返工、人工审批、可追溯交付、经验复用 |

[产品设计](docs/superpowers/specs/2026-12-12-worklore-design.md) · [多账号实施计划](docs/superpowers/plans/2026-12-12-worklore-v0.1-multi-account.md) · [界面设计](docs/superpowers/specs/2026-12-12-worklore-frontend-design.md) · [前端交接](docs/superpowers/specs/worklore-frontend-handoff.md) · [离线交接原型](docs/superpowers/specs/worklore-handoff.html)
