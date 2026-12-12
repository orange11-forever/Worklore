# Worklore

Worklore 是用于团队协作与任务交接的工作空间。试点中，林悦负责项目并兼任组织管理员，陈舟负责技术决策、处理技术例外与验收。两人各有一个个人助理，项目共享协调、研发与测试三个组织智能体。

## 本地启动

安装 Python 3.12、uv 和 Docker Compose。在仓库根目录运行以下 PowerShell 命令。已有 `.env` 时沿用其中的连接配置。

```powershell
if (-not (Test-Path -LiteralPath '.env')) { Copy-Item -LiteralPath '.env.example' -Destination '.env' }
uv sync --python 3.12
docker compose up -d --wait db test-db
uv run worklore migrate
uv run worklore seed-pilot
uv run worklore web
```

打开 [本地工作空间](http://127.0.0.1:8000)，使用初始化时为 `lin`（林悦）或 `chen`（陈舟）设置的密码登录。两个用户可以在不同浏览器配置文件中独立登录。初始化命令可重复运行，保留现有密码、项目设置与成员关系。

首页仅显示当前账号加入的项目。林悦可以调整项目内每项任务的工具调用上限，或停用同一组织的共享智能体。个人助理由对应账号独立持有。

## 测试与数据库边界

使用 `uv run pytest -q` 运行测试。默认 Compose 配置使用 PostgreSQL 17 和两个独立的数据卷，端口均绑定在本机。

| 服务 | 连接变量 | 端口 | 数据库 | 数据卷 |
| --- | --- | --- | --- | --- |
| `db` | `WORKLORE_DATABASE_URL` | 55432 | `worklore` | `db-data` |
| `test-db` | `WORKLORE_TEST_DATABASE_URL` | 55433 | `worklore_test` | `test-data` |

迁移、初始化和网页使用业务库连接。测试夹具读取测试库连接，连接前检查指定的库名以 `_test` 结尾，连接后核对实际库名。用专门的测试库运行测试，其中的业务样本会在每条测试前清理。

在网页进程中按 `Ctrl+C` 停止服务。运行 `docker compose stop db test-db` 停止数据库，已有数据仍保留在各自的卷中。示例数据库凭据用于本地试点。经 HTTPS 访问时，将 `WORKLORE_SECURE_COOKIES` 设为 `true`。

## 设计资料

- [产品与系统设计](docs/superpowers/specs/2026-12-12-worklore-design.md)
- [实现计划](docs/superpowers/plans/2026-12-12-worklore-v0.1.md)
- [任务交接流程草图](docs/superpowers/specs/worklore-handoff.html)
