# M8 · 开发与本地交付

在测试库执行 `worklore migrate`，再开启 Web 和 worker。沿用 [M6 的来源目录与命令](m6-project-context.md)，不改原有只读项目。在来源别名下增加以下字段，替换示例镜像 ID。只给受信任的操作者登记 Git 根目录、镜像和目录的权限。

```json
{
  "paths": ["src", "tests"],
  "development": {
    "write": ["src"],
    "tests": ["tests"],
    "profile": {
      "stack": "python312",
      "directory": ".",
      "image": "sha256:1111111111111111111111111111111111111111111111111111111111111111",
      "required": ["tests/test_old.py"],
      "timeout": 60
    },
    "local": true,
    "self_review": false
  }
}
```

- 用 `docker build -t worklore-python:m8 -f runner/Python.Dockerfile runner` 准备 Python 3.12 和 pytest。Node 22 可用 `docker pull node:22-bookworm-slim`，设置 `stack` 为 `node22` 并指定原有的 Node 内置测试文件。用 `docker image inspect 镜像名 --format "{{.Id}}"` 获取本机固定标识。项目依赖应预装到可信镜像，含 /bin/sh 与 tar。执行时不下载依赖。必需检查按仓库相对路径逐项指定，位于工作目录内。省略 profile 只提供未验证预览。
- 重新登记、组织审批、启用读者并同步。给项目负责人、指定审核人、协调、研发与测试智能体读取权。研发还需「提出变更」，测试需「运行检查」。使用同一账号自审时需额外登记 self_review 并同时具备项目负责人和审核人角色。
- 勾选本次授权的全部必要文件，包括依赖与原有测试。按 [M7](m7-goal-comparison.md) 完成调查与核对。进入目标详情的「隔离开发」，确认实际输入、执行器、人员、交付终点与分支。未选文件不进入模型或容器。当前只处理 SHA-1、可无损重建的 UTF-8 Git 树、普通文本新增与修改。保护现有测试、配置和范围外文件，拒绝冲突、删除及重命名。
- 保持 worker 运行。独立测试智能体只读原始输入，按每条验收项给出可执行用例名。分别运行原有基准、新用例在原版的行为、候选原有检查、候选回归。核对历史失败、覆盖和风险。用例必须具名且在新增回归中唯一。环境异常、授权变化或需求疑问会停止，修正配置或目标后重新确认。最多两轮代码返工，沿用同一套测试，每轮完整复验。
- 负责人核实覆盖后送审，审核人从收件箱查看逐文件差异与精确版本后批准或拒绝。本地只会创建 worklore/ 下的新分支。原工作目录、索引和当前分支保持原样。中断后按原操作核对，不覆盖已存在的分支。可用 `git diff main...worklore/名称` 复查。
- 可选 Codex 实现需在 development 内登记 `"codex": {"image":"sha256:…","version":"已验证的数字版本号","network":"worklore-codex-project","limit":3,"timeout":300}`。专用镜像预装 codex、sh、grep、tar，支持 [非交互模式](https://developers.openai.com/codex/noninteractive/)、临时会话与工作区沙箱。运行端提供仅允许模型通信的专用 Docker 网络，禁止访问宿主服务或其他容器。只在 worker 设置 `WORKLORE_CODEX_<组织大写无横杠UUID>_<项目大写无横杠UUID>_KEY`。不挂载个人目录或会话。临时容器结束后核验事件、实际文件差异与用量。失败不会切换工具。无受限网络、可信镜像或专用凭据时保持关闭。

## 检查失败时

启动开发的项目负责人兼任本次配置联系人。收件箱中的「核对执行环境与测试配置」指向具体阶段。每个文件必须收集到可识别的用例。新增回归在原版上允许有明确的断言失败，导入阶段失败或未收集到用例则阻断交付。新功能可将依赖新接口的导入放在测试函数中。用例身份或数量变化也需人工复核。

| 原因 | 核对项 |
| --- | --- |
| `no_cases` / `collection` | 各文件是否有具名测试，目录、依赖与授予的输入是否齐全 |
| `timeout` / `container` / `runtime` | Docker、资源上限、镜像 ID 和运行时版本。镜像还需 /usr/bin/timeout |
| `missing_output` / `invalid_output` | 缺失或不可解析的结果、跳过的用例或不一致的退出码 |
| `stop_unknown` | 不能确认进程已停止。按运行编号和容器标签 worklore.run 排查，确认前不要重发 |

自动检查适用于团队已审查的仓库和测试环境。容器限制资源且不挂载主机文件，项目代码仍可能干预同一进程中的测试框架。人工审核需检查用例是否确实覆盖需求。离线测试采用临时仓库、固定模型回答和容器，Codex 事件由测试构造。真实 Codex、真实模型开发及真实项目验收留给 M11。
