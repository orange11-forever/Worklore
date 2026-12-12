# Worklore 前端基础 Implementation Plan

> F01–F05 已在本分支实现。下文保留实施时的分工与步骤。后续范围见[多账号与智能组织计划](2026-12-12-worklore-v0.1-multi-account.md)。

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal**　落地前端设计的共用部分：颜色变量与两套主题、页面框架与侧栏、组件宏、局部刷新与快捷键脚本、组件样板页；并把现有的登录、首页、私人空间迁到新框架。之后的 A01–A08、T03–T16 页面直接套用。

**Architecture**　服务端渲染不变。新增 `worklore/ui/` 包，负责页面框架的视图数据、局部渲染、主题偏好、安全响应头和样板页；模板放在 `templates/base.html`、`templates/components/`、`templates/dev/`，样式和脚本放在 `static/ui/`。F01–F04 只新增文件，不修改 T02 正在改动的文件；F05 等 T02 合入后再改 `app.py` 和现有模板。

**Tech Stack**　Python 3.12、FastAPI、Jinja2、原生 JavaScript（ES2022，无构建步骤）、pytest、Playwright（Chromium）。

**Spec**　[前端设计](../specs/2026-12-12-worklore-frontend-design.md) · [前端设计交接](../specs/worklore-frontend-handoff.md) · [多账号实施计划](2026-12-12-worklore-v0.1-multi-account.md)

## Global Constraints

- CSP 保持 `default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`。模板中禁止出现 `style=` 属性、无 `src` 的 `<script>`、`on*=` 事件属性。
- 颜色只通过 CSS 变量使用；变量名和初始取值照抄设计 §4.1。`<html>` 的 `data-theme` 取 `light`、`dark`、`system`。
- 颜色语义按设计 §4.2：橙色只表示需要真人决定；阻塞和暂停用 `--warn`；品牌渐变 `#3b5bfd → #8b5cf6` 只用于标志和登录页品牌区。
- 正文字体 `"Segoe UI Variable Text", "Segoe UI", "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", system-ui, sans-serif`；等宽字体 `"Cascadia Mono", Consolas, "SFMono-Regular", monospace`；基础字号 14px；字号阶梯 12/13/14/16/20/24；字重 400/600/700。
- 间距单位 4px；圆角：控件 6px、面板 10px、标签全圆角；控件高度 32px，主按钮 36px，触控视口 40px。
- 不加载网络字体和第三方脚本；图标为手绘的 16px 线性 SVG（1.5px 描边），放在一个 sprite 里，无需第三方许可证。
- 界面文案为简体中文；编号、提交、分支保持原文并使用等宽字体。
- 页面只渲染视图数据中给出的入口，不在模板里按角色名判断权限。
- 现有表单的字段名、请求方式，以及测试依赖的钩子（`meta[name="csrf-token"]`、`data-actor-id`、`id="share-preview"`、文案「暂无可见项目」）保持不变。
- 命令在 Windows PowerShell 的 `E:\Worklore` 下执行。F01–F04 的测试不连接数据库；F05 使用 `.env` 中以 `_test` 结尾的测试库。
- 每次提交前用 `git add -- <本任务路径>` 明确暂存范围，并用 `git diff --cached --check` 核对。不得暂存 T02 的未提交文件。

## Review Focus

1. **深色主题下的半透明状态色**：`--ok-bg` 等带透明度的颜色叠在 `--bg` 上后，文字对比度仍要达到 4.5:1。F01 的对比度测试先合成颜色再计算。
2. **超长且无空格的组织名、项目名**：侧栏和组织切换器不能被撑破，悬停时显示全称。F03 的样板页用 60 个字符的中英混排名称截图，F04 断言侧栏宽度不变。
3. **关闭脚本**：局部刷新链接、主题菜单、组织切换都要能退化为普通链接或表单。F04 用禁用 JavaScript 的浏览器上下文验证。
4. **输入框内按单字母快捷键**：在搜索框或文本框里打 `g` `i` 不能跳转页面。F04 覆盖。
5. **快速连点提交按钮**：第二次点击不能再次发出请求。F04 断言服务端只收到一次请求。

---

## 文件结构

| 路径 | 职责 |
| --- | --- |
| `src/worklore/ui/__init__.py` | 包入口（空） |
| `src/worklore/ui/shell.py` | 页面框架视图数据：`Shell`、`OrgOption`、`NavProject`，主题偏好解析 |
| `src/worklore/ui/render.py` | `render()`：整页渲染，或带 `X-Worklore-Partial` 时只渲染指定区块 |
| `src/worklore/ui/security.py` | 安全响应头常量与中间件，`app.py` 和样板应用共用 |
| `src/worklore/ui/samples.py` | 样板页使用的假数据（框架变体、评审样本、各组件示例） |
| `src/worklore/ui/dev.py` | 样板页路由 `register_dev_ui()`，以及独立运行的 `build_dev_app()` |
| `src/worklore/templates/base.html` | 已登录页面框架 |
| `src/worklore/templates/auth.html` | 登录、注册等未登录页面的框架 |
| `src/worklore/templates/components/*.html` | 组件宏 |
| `src/worklore/templates/dev/*.html` | 样板页 |
| `src/worklore/static/ui/worklore.css` | 变量、基础样式、组件样式（单文件分节） |
| `src/worklore/static/ui/worklore.js` | 局部刷新、快捷键、Ctrl K 外壳、主题、标签页通知、防重复提交、退出登录 |
| `src/worklore/static/ui/icons.svg` | 图标 sprite |
| `tests/ui/` | 前端测试；`conftest.py` 提供不连库的应用和浏览器夹具 |

---

### Task F01　颜色变量、基础样式与对比度检查

**Files:**
- Create: `src/worklore/static/ui/worklore.css`
- Create: `tests/ui/__init__.py`、`tests/ui/test_tokens.py`

**Interfaces:**
- Produces: `worklore.css` 中的变量（设计 §4.1 全表）；三个主题选择器 `:root, [data-theme="light"]`、`[data-theme="dark"]`、`@media (prefers-color-scheme: dark) { [data-theme="system"] { … } }`；后续任务使用的类名前缀统一为 `wl-`。

- [ ] **Step 1: 写失败的测试 `tests/ui/test_tokens.py`**

测试读取 CSS 文本，用正则拆出三个主题块中的 `--name: #rrggbb[aa];`，并自带两个工具函数：`composite(fg_hex, bg_hex)` 把带透明度的颜色叠到背景上；`contrast(a, b)` 按 WCAG 2.x 相对亮度公式计算对比度。

```python
THEMES = ("light", "dark", "system")
TEXT_PAIRS = [
    ("--fg", "--bg"), ("--fg", "--bg-subtle"), ("--fg-muted", "--bg"), ("--fg-muted", "--bg-subtle"),
    ("--accent-fg", "--accent"), ("--accent", "--bg"),
    ("--ok", "--ok-bg"), ("--bad", "--bad-bg"), ("--warn", "--warn-bg"),
    ("--human", "--human-bg"), ("--agent", "--agent-bg"),
]

def test_every_theme_defines_same_tokens():
    sets = {name: set(tokens(name)) for name in THEMES}
    assert sets["light"] == sets["dark"] == sets["system"]
    assert REQUIRED <= sets["light"]          # REQUIRED = 设计 §4.1 的 22 个变量名

def test_system_theme_mirrors_dark():
    assert tokens("system") == tokens("dark")

@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("fg,bg", TEXT_PAIRS)
def test_text_contrast_meets_aa(theme, fg, bg):
    t = tokens(theme)
    base = composite(t[bg], t["--bg"])
    assert contrast(composite(t[fg], base), base) >= 4.5

@pytest.mark.parametrize("theme", ["light", "dark"])
def test_badge_text_on_human_fill(theme):
    t = tokens(theme)
    assert contrast("#ffffff", composite(t["--human"], t["--bg"])) >= 4.5

def test_brand_gradient_only_in_brand_rules():
    css = CSS.read_text(encoding="utf-8")
    hits = [m.start() for m in re.finditer(r"#3b5bfd", css, re.I)]
    assert hits and all(".wl-brand" in css[css.rfind("}", 0, i):i] for i in hits)
```

- [ ] **Step 2: 运行测试，确认失败**

Run: `uv run pytest tests/ui/test_tokens.py -q`
Expected: FAIL，原因是 `worklore.css` 不存在。

- [ ] **Step 3: 编写 `static/ui/worklore.css` 的变量与基础分节**

分节顺序：`/* 1 tokens */`、`/* 2 base */`（盒模型、字体、标题、链接、焦点环 `outline: 2px solid var(--focus); outline-offset: 2px`、`prefers-reduced-motion` 关闭过渡）、`/* 3 layout */`、`/* 4 components */`、`/* 5 pages */`（3–5 节先留空注释，由后续任务填写）。取值先照抄设计 §4.1，然后按测试结果在同一色相内调整未达标的颜色（预计需要调深的有：浅色的 `--human`、`--agent`、`--warn`、`--fg-muted`）。每处调整在行尾注释原值，例如 `--human: #c2410c; /* 设计稿 #f26b1d，调深以满足 AA */`。

- [ ] **Step 4: 运行测试，确认通过**

Run: `uv run pytest tests/ui/test_tokens.py -q`
Expected: PASS。

- [ ] **Step 5: 提交**

```powershell
git add -- src/worklore/static/ui/worklore.css tests/ui/__init__.py tests/ui/test_tokens.py
git commit -m "feat(ui): add design tokens with light and dark themes"
```

---

### Task F02　页面框架、组件宏与局部渲染

**Files:**
- Create: `src/worklore/ui/__init__.py`、`ui/shell.py`、`ui/render.py`、`ui/security.py`
- Create: `src/worklore/templates/base.html`、`templates/auth.html`
- Create: `src/worklore/templates/components/{nav,identity,status,data,feedback,forms,evidence}.html`
- Create: `src/worklore/templates/dev/_render_probe.html`（继承 `base.html`，`main` 区块内容为 `<p id="probe-main">probe-main</p>`，仅供测试）
- Create: `src/worklore/static/ui/icons.svg`
- Modify: `src/worklore/static/ui/worklore.css`（第 3、4 节）
- Test: `tests/ui/conftest.py`、`tests/ui/test_shell.py`、`tests/ui/test_components.py`

**Interfaces:**
- Produces（`ui/shell.py`）：

```python
Theme = Literal["light", "dark", "system"]
THEME_COOKIE = "wl_theme"

@dataclass(frozen=True)
class OrgOption:
    id: str; name: str; role: Literal["owner", "admin", "member"]; status: Literal["active", "suspended", "removed"]; pending: bool

@dataclass(frozen=True)
class NavProject:
    id: str; name: str; sections: tuple[str, ...]   # 取自 ("overview","briefs","tasks","knowledge","activity","members")

@dataclass(frozen=True)
class Shell:
    display_name: str; username: str; actor_id: str | None; csrf_token: str; theme: Theme
    org: OrgOption | None; orgs: tuple[OrgOption, ...]
    inbox_count: int; projects: tuple[NavProject, ...]
    entries: frozenset[str]   # 取自 {"inbox","work","private","project.create","org.members","org.agents","org.settings"}
    current: str              # 例如 "inbox"、"private"、"project:<id>:briefs"、"org.agents"
    project_roles: tuple[str, ...] = ()   # 当前项目中本人的角色，用于顶栏
    demo: bool = False
    context_version: int | None = None

def theme_preference(request: Request) -> Theme   # 读 wl_theme Cookie，非法值返回 "system"
```

- Produces（`ui/render.py`）：`render(request: Request, templates: Jinja2Templates, name: str, context: dict, *, block: str = "main", status_code: int = 200) -> HTMLResponse`。请求头 `X-Worklore-Partial: 1` 时只渲染模板中的 `block`，并加响应头 `Vary: X-Worklore-Partial`；否则整页渲染。
- Produces（`ui/security.py`）：`SECURITY_HEADERS: dict[str, str]`（与当前 `app.py` 中的取值逐字一致）和 `async def security_headers(request, call_next)`；`/static/`、`/brand/` 之外的响应加 `Cache-Control: no-store`。
- Produces（模板）：`base.html` 定义区块 `title`、`breadcrumbs`、`tabs`、`page_actions`、`main`、`inspector`，模板变量为 `shell: Shell`。`<html lang="zh-CN" data-theme="{{ shell.theme }}">`；`<body data-actor-id="{{ shell.actor_id or '' }}" data-org-id="{{ shell.org.id if shell.org else '' }}" data-context-version="{{ shell.context_version or '' }}">`；`<meta name="csrf-token">` 保留。`auth.html` 定义区块 `title`、`main`，模板变量为 `theme`、`csrf_token`。
- Produces（组件宏，调用方式 `{% from "components/status.html" import status_chip %}`）：
  - `nav.html`：`sidebar(shell)`、`org_switcher(shell)`、`account_menu(shell)`
  - `identity.html`：`avatar(person)`、`nameplate(person, disambiguate=False)`；`person` 需要字段 `display_name`、`username`、`kind`（`human` / `personal` / `org_agent`）、`owner_name`、`departed`
  - `status.html`：`status_chip(state, label)`；`state` 取自 `ok`、`bad`、`warn`、`human`、`agent`、`neutral`
  - `data.html`：`mono_id(text, href=None)`、`kv_list(pairs)`、`role_chips(roles, name=None, choices=())`（传入 `name` 时渲染为复选框）
  - `feedback.html`：`empty_state(text, action=None)`、`banner(kind, text, action=None)`
  - `forms.html`：`command_fields(csrf_token, version, command_id)`、`member_picker(name, candidates, selected=None, search_url=None)`；候选项字段为 `id`、`person`、`disabled_reason`
  - `evidence.html`：`timeline(events)`、`diff_view(files)`、`field_preview(fields)`、`checklist(name, items)`

- [ ] **Step 1: 写失败的测试**

`tests/ui/conftest.py` 提供这些夹具和工具：`jinja`（`Jinja2Templates(directory=PACKAGE/"templates")`）；`shell_factory(**overrides) -> Shell`（默认值：单组织成员、1 个项目、`entries={"inbox","work","private","org.members","org.agents"}`）；`page_html(shell) -> str`（渲染 `dev/_render_probe.html`）；`macro(file, name, *args, **kwargs) -> str`（用 `jinja.env.get_template("components/" + file).module` 调用宏）；`person(display_name, username, kind="human", owner_name=None, departed=False) -> dict`；`candidate(id, display_name, disabled_reason=None) -> dict`；`fake_request(cookies=None, headers=None) -> Request`；`all_macro_samples`（每个宏至少渲染一次后的 HTML 列表）。同一个正则 `INLINE` 也放在 conftest 中供各测试导入。

```python
INLINE = re.compile(r'\sstyle=|<script(?![^>]*\bsrc=)|\son[a-z]+=', re.I)

def test_base_has_no_inline_code(page_html):              # page_html: 渲染一个继承 base.html 的最小子模板
    assert not INLINE.search(page_html(shell_factory()))

def test_theme_attribute(page_html):
    assert '<html lang="zh-CN" data-theme="dark"' in page_html(shell_factory(theme="dark"))

def test_zero_org_hides_org_entries(page_html):
    html = page_html(shell_factory(org=None, orgs=(), projects=(), entries=frozenset()))
    assert 'href="/inbox"' not in html and "/projects/" not in html
    assert "还没有组织" in html and "创建组织" in html and "输入邀请码" in html

def test_entries_follow_view_data(page_html):
    member = page_html(shell_factory())
    owner = page_html(shell_factory(entries=frozenset({"inbox", "org.members", "org.agents", "org.settings"})))
    assert 'href="/org/settings"' not in member and 'href="/org/settings"' in owner

def test_current_entry_marked(page_html):
    html = page_html(shell_factory(current="private"))
    assert re.search(r'href="/private"[^>]*aria-current="page"', html)

def test_inbox_badge_and_empty_projects(page_html):
    assert ">2<" in page_html(shell_factory(inbox_count=2))
    assert "暂无可见项目" in page_html(shell_factory(projects=()))

def test_demo_banner(page_html):
    assert "演示数据" in page_html(shell_factory(demo=True))

def test_theme_preference_cookie():
    assert theme_preference(fake_request(cookies={"wl_theme": "dark"})) == "dark"
    assert theme_preference(fake_request(cookies={"wl_theme": "neon"})) == "system"
    assert theme_preference(fake_request()) == "system"

def test_partial_render_returns_block_only(jinja):
    full = render(fake_request(), jinja, "dev/_render_probe.html", {"shell": shell_factory()})
    part = render(fake_request(headers={"X-Worklore-Partial": "1"}), jinja, "dev/_render_probe.html", {"shell": shell_factory()})
    assert "<html" in full.body.decode() and "<html" not in part.body.decode()
    assert "probe-main" in part.body.decode() and part.headers["vary"] == "X-Worklore-Partial"
```

`tests/ui/test_components.py`：

```python
def test_same_name_is_disambiguated(macro):
    html = macro("identity.html", "nameplate", person("周宁", "zhouning"), disambiguate=True)
    assert "周宁" in html and "@zhouning" in html

def test_agent_and_human_avatars_differ(macro):
    assert "wl-avatar--agent" in macro("identity.html", "avatar", person("测试", "tester", kind="org_agent"))
    assert "wl-avatar--human" in macro("identity.html", "avatar", person("周宁", "zhouning"))

def test_status_chip_has_text(macro):
    html = macro("status.html", "status_chip", "bad", "3/4 退回")
    assert "wl-chip--bad" in html and "3/4 退回" in html

def test_member_picker_submits_ids_and_reasons(macro):
    html = macro("forms.html", "member_picker", "assignee", [candidate("m1", "周宁"), candidate("m2", "周宁", disabled_reason="未加入项目")])
    assert 'value="m1"' in html and "未加入项目" in html and re.search(r'value="m2"[^>]*disabled', html)

def test_role_chips_editable(macro):
    html = macro("data.html", "role_chips", ("owner",), name="roles", choices=("owner", "reviewer"))
    assert re.search(r'type="checkbox"[^>]*name="roles"[^>]*value="owner"[^>]*checked', html)

def test_checklist_inputs_are_required(macro):
    html = macro("evidence.html", "checklist", "checks", [{"id": "scope", "label": "改动范围", "href": "#diff"}])
    assert 'name="checks"' in html and 'value="scope"' in html and "required" in html

def test_components_have_no_inline_code(all_macro_samples):
    assert not any(INLINE.search(html) for html in all_macro_samples)
```

- [ ] **Step 2: 运行测试，确认失败**

Run: `uv run pytest tests/ui/test_shell.py tests/ui/test_components.py -q`
Expected: FAIL，原因是 `worklore.ui` 模块和模板不存在。

- [ ] **Step 3: 实现 `ui/shell.py`、`ui/render.py`、`ui/security.py`**

`render()` 渲染单个区块的方式：`template = templates.get_template(name)`，`ctx = template.new_context(context | {"request": request})`，`"".join(template.blocks[block](ctx))`。

- [ ] **Step 4: 编写 `base.html`、`auth.html`、组件宏、`icons.svg`，补充 CSS 第 3、4 节**

布局按设计 §6.1：侧栏 232px（折叠后 56px）、顶栏 44px、检查面板 320px；按设计 §8 设置 1200 / 960 / 640px 三个断点。侧栏结构按设计 §5.2，`localStorage` 中的折叠和展开状态以组织 ID 为键（由 F04 的脚本读写；模板输出 `data-collapsible` 和 `data-key="nav:<org_id>:<project_id>"`）。主题菜单是 `<form method="get">` 里的三个按钮 `name="theme"`（不开脚本时由 F05 的路由处理；开脚本时由 F04 拦截）。`icons.svg` 包含这些 `<symbol>`：`inbox`、`work`、`lock`、`folder`、`chevron-right`、`chevron-down`、`plus`、`search`、`settings`、`users`、`bot`、`sun`、`moon`、`monitor`、`log-out`、`x`、`check`、`alert`、`external`、`copy`。所有图标使用 `viewBox="0 0 16 16"`、`stroke="currentColor"`、`stroke-width="1.5"`、`fill="none"`。

- [ ] **Step 5: 运行测试，确认通过**

Run: `uv run pytest tests/ui -q`
Expected: PASS。

- [ ] **Step 6: 提交**

```powershell
git add -- src/worklore/ui src/worklore/templates/base.html src/worklore/templates/auth.html src/worklore/templates/components src/worklore/templates/dev/_render_probe.html src/worklore/static/ui tests/ui
git commit -m "feat(ui): add page shell, component macros and partial rendering"
```

---

### Task F03　组件样板页

**Files:**
- Create: `src/worklore/ui/samples.py`、`src/worklore/ui/dev.py`
- Create: `src/worklore/templates/dev/{ui,shell,fragment}.html`
- Modify: `src/worklore/static/ui/worklore.css`（第 5 节：样板页所需的少量样式）
- Test: `tests/ui/test_dev_ui.py`

**Interfaces:**
- Consumes: F02 的 `Shell`、`render()`、`SECURITY_HEADERS`、全部组件宏。
- Produces（`ui/samples.py`）：`SHELL_VARIANTS: dict[str, Shell]`，键为 `zero`、`single-member`、`multi-owner`、`long-names`、`demo`；`CANDIDATE_SETS: dict[int, list[dict]]`，键为 `0`、`1`、`3`、`30`，其中 3 人组里有两位同名「周宁」（`@zhouning`、`@zhou-ning`）；以及每个组件至少一个示例。
- Produces（`ui/dev.py`）：
  - `register_dev_ui(app: FastAPI, templates: Jinja2Templates) -> None`，注册 `GET /dev/ui`（所有组件，每节用 `id="c-<组件名>"`）、`GET /dev/ui/shell/{variant}`、`GET /dev/ui/fragment/{n}`（供局部刷新测试，`n` 为 1–3，页面带 `data-swap` 链接互相跳转）、`GET /dev/ui/form`（显示一个 `form[data-guard]`，带随机生成的隐藏字段 `token`；POST 时按 token 分别计数，303 跳回 `/dev/ui/form?token=…`，页面的 `[data-submit-count]` 显示该 token 的计数）、`POST /dev/ui/switch`（模拟切换组织，返回 303）。
  - `build_dev_app() -> FastAPI`：挂载 `/static`、`/brand`、安全响应头中间件，并调用 `register_dev_ui`。`if __name__ == "__main__":` 用 uvicorn 在 `127.0.0.1:8010` 启动，供人工查看。
  - 每个样板页接受 `?theme=light|dark|system`，用于覆盖 Cookie 中的主题。

- [ ] **Step 1: 写失败的测试 `tests/ui/test_dev_ui.py`**

```python
COMPONENTS = ["buttons", "status", "avatar", "nameplate", "member-picker", "role-chips", "mono-id", "table",
              "kv", "timeline", "diff", "field-preview", "checklist", "dialog", "banner", "empty"]

def test_gallery_lists_every_component(dev_client):
    html = dev_client.get("/dev/ui").text
    assert all(f'id="c-{name}"' in html for name in COMPONENTS)

def test_gallery_theme_override(dev_client):
    assert 'data-theme="dark"' in dev_client.get("/dev/ui?theme=dark").text

@pytest.mark.parametrize("variant", ["zero", "single-member", "multi-owner", "long-names", "demo"])
def test_shell_variants_render(dev_client, variant):
    response = dev_client.get(f"/dev/ui/shell/{variant}")
    assert response.status_code == 200 and not INLINE.search(response.text)

def test_member_samples_cover_review_sizes(dev_client):
    html = dev_client.get("/dev/ui").text
    for size in (0, 1, 3, 30):
        assert f'data-candidates="{size}"' in html
    assert "@zhouning" in html and "@zhou-ning" in html

def test_zero_org_variant_has_no_fiction(dev_client):
    html = dev_client.get("/dev/ui/shell/zero").text
    assert "助理" not in html and "/projects/" not in html

def test_security_headers_match_app(dev_client):
    assert dev_client.get("/dev/ui").headers["content-security-policy"] == SECURITY_HEADERS["Content-Security-Policy"]
```

`dev_client` 夹具为 `TestClient(build_dev_app())`，写在 `tests/ui/conftest.py` 中。

- [ ] **Step 2: 运行测试，确认失败**

Run: `uv run pytest tests/ui/test_dev_ui.py -q`
Expected: FAIL，原因是 `worklore.ui.dev` 不存在。

- [ ] **Step 3: 实现 `ui/samples.py`、`ui/dev.py` 和 `templates/dev/*.html`**

`long-names` 变体使用 60 个字符的中英混排、无空格的组织名和项目名。样板页的示例文案沿用 WL-128 的故事（R1 3/4 退回、R2 4/4 通过、等待审批），并在页面顶部用 `banner("warn", "组件样板 · 虚构数据")` 标明是假数据。

- [ ] **Step 4: 运行测试，确认通过**

Run: `uv run pytest tests/ui -q`
Expected: PASS。

- [ ] **Step 5: 人工查看**

Run: `uv run python -m worklore.ui.dev`，打开 `http://127.0.0.1:8010/dev/ui`，对照设计 §4、§9 检查浅色和深色两套主题。完成后按 `Ctrl+C` 停止。

- [ ] **Step 6: 提交**

```powershell
git add -- src/worklore/ui/samples.py src/worklore/ui/dev.py src/worklore/templates/dev src/worklore/static/ui/worklore.css tests/ui
git commit -m "feat(ui): add component gallery with review samples"
```

---

### Task F04　前端脚本：局部刷新、快捷键、主题与标签页通知

**Files:**
- Create: `src/worklore/static/ui/worklore.js`
- Modify: `src/worklore/templates/base.html`、`templates/auth.html`（引入脚本：`<script src="/static/ui/worklore.js" defer></script>`）
- Test: `tests/ui/test_browser.py`；在 `tests/ui/conftest.py` 中补充 `live_server` 夹具

**Interfaces:**
- Consumes: F03 的样板页路由。
- Produces（DOM 约定，后续页面照此使用）：
  - `a[data-swap="#id"]`、`form[data-swap="#id"]`：局部刷新；替换后用 `history.pushState` 更新网址，并把焦点移到新区块内的第一个 `h1, h2, [data-focus]`。响应不是 2xx 时退化为整页跳转。
  - `[data-write]`：写操作按钮。页面过期时全部禁用。
  - `form[data-org-switch]`：提交前通过 `BroadcastChannel("worklore")` 广播 `{type: "org-switched", orgId, orgName}`。
  - `form[data-theme-menu]`：开脚本时拦截，设置 `document.documentElement.dataset.theme`，并写入 Cookie `wl_theme=<值>; Path=/; Max-Age=31536000; SameSite=Lax`。
  - `button[data-logout]`：沿用现有 `DELETE /session` 加 `X-CSRF-Token` 的逻辑（从 `session.js` 移来）。
  - `#wl-live`：`aria-live="polite"` 区域，`worklore.announce(text)` 向它写入。
  - 全局对象 `window.worklore = { swap(url, target), announce(text) }`。
  - 快捷键按设计 §6.4。`Ctrl K` / `⌘K` 打开 `<dialog id="wl-jump">`；在 `/search` 接口就绪前，只按标签文字过滤侧栏中已有的链接和固定命令。
  - 防重复提交：表单提交后，禁用其中的 `[type=submit]`，直到页面卸载或局部刷新完成。
  - 骨架屏：请求超过 300ms 后，目标区域加上 `aria-busy="true"` 和类 `wl-loading`。

- [ ] **Step 1: 写失败的测试 `tests/ui/test_browser.py`**

`live_server` 夹具（作用域为 session）：在后台线程中用 `uvicorn.Server` 启动 `build_dev_app()`，端口取一个空闲端口，返回基础网址，测试结束时停止服务。测试使用 `playwright.sync_api`：`browser` 为 session 作用域的 Chromium；`context` 为每个测试新建的上下文；`page` 由 `context` 创建，并把 `console` 中类型为 `error` 的消息和 `pageerror` 事件收集到附加属性 `page.errors`（列表）中。

```python
def test_no_console_or_csp_errors(page, live_server):
    page.goto(live_server + "/dev/ui")
    assert page.errors == []

def test_theme_menu_persists(page, live_server):
    page.goto(live_server + "/dev/ui/shell/single-member")
    page.click("[data-account-menu]"); page.click("button[name=theme][value=dark]")
    assert page.get_attribute("html", "data-theme") == "dark"
    page.reload()
    assert page.get_attribute("html", "data-theme") == "dark"

def test_partial_swap_updates_url_and_focus(page, live_server):
    page.goto(live_server + "/dev/ui/fragment/1")
    page.click("a[data-swap][href$='/fragment/2']")
    assert page.url.endswith("/dev/ui/fragment/2")
    assert page.evaluate("document.activeElement.closest('#fragment') !== null")
    page.go_back()
    assert page.url.endswith("/dev/ui/fragment/1")

def test_works_without_javascript(browser, live_server):
    page = browser.new_context(java_script_enabled=False).new_page()
    page.goto(live_server + "/dev/ui/fragment/1")
    page.click("a[href$='/fragment/2']")
    assert page.url.endswith("/dev/ui/fragment/2")

def test_ctrl_k_and_shortcut_guard(page, live_server):
    page.goto(live_server + "/dev/ui/shell/single-member")
    page.keyboard.press("Control+k")
    assert page.is_visible("#wl-jump")
    page.keyboard.type("gi")
    assert page.url.endswith("/dev/ui/shell/single-member")
    page.keyboard.press("Escape")
    assert not page.is_visible("#wl-jump")

def test_other_tab_goes_stale_after_org_switch(context, live_server):
    a, b = context.new_page(), context.new_page()
    for p in (a, b): p.goto(live_server + "/dev/ui/shell/multi-owner")
    a.click("[data-org-switcher]"); a.click("form[data-org-switch] button >> nth=1")
    b.wait_for_selector("[data-stale-banner]")
    assert b.eval_on_selector_all("[data-write]", "els => els.every(e => e.disabled)")

def test_double_submit_sends_once(page, live_server):
    page.goto(live_server + "/dev/ui/form")
    page.dblclick("form[data-guard] [type=submit]")
    page.wait_for_load_state()
    assert page.text_content("[data-submit-count]") == "1"

def test_long_names_do_not_widen_sidebar(page, live_server):
    page.goto(live_server + "/dev/ui/shell/long-names")
    assert page.eval_on_selector(".wl-sidebar", "e => e.getBoundingClientRect().width") == 232

@pytest.mark.parametrize("theme", ["light", "dark"])
def test_gallery_screenshots(page, live_server, theme):
    page.goto(f"{live_server}/dev/ui?theme={theme}")
    page.screenshot(path=f"test-results/ui-gallery-{theme}.png", full_page=True)
```

- [ ] **Step 2: 准备浏览器并运行测试，确认失败**

Run: `uv run playwright install chromium`，然后运行 `uv run pytest tests/ui/test_browser.py -q`
Expected: FAIL，原因是 `worklore.js` 不存在（切换主题、局部刷新、快捷键等断言失败）。

- [ ] **Step 3: 实现 `static/ui/worklore.js`**

单文件，用 IIFE 包住，不污染全局（只暴露 `window.worklore`）。局部刷新部分控制在约 150 行以内（设计 §7.1）。用户开启 `prefers-reduced-motion` 时不做高亮动画。

- [ ] **Step 4: 运行全部前端测试，确认通过**

Run: `uv run pytest tests/ui -q`
Expected: PASS，并在 `test-results/` 下生成两张截图（该目录已被忽略）。

- [ ] **Step 5: 提交**

```powershell
git add -- src/worklore/static/ui/worklore.js src/worklore/templates/base.html src/worklore/templates/auth.html tests/ui
git commit -m "feat(ui): add partial navigation, shortcuts, theme and tab staleness script"
```

---

### Task F05　把现有页面迁到新框架（T02 合入后开始）

**前置条件**　T02 已经按多账号计划 M0 独立提交并复审。开始前运行 `git status --short`，确认 `app.py`、`home.html`、`private.html`、`static/worklore.css` 没有未提交的改动。如果仍有改动，停止并报告，不要覆盖。

**Files:**
- Modify: `src/worklore/app.py`（改用 `ui.security`；主题和登录页使用 `auth.html`；新增路由；在 `WORKLORE_DEV_UI=true` 时注册样板页）
- Modify: `src/worklore/briefs/sharing.py`（`private_page` 传入 `shell`，改用 `render()`）
- Create: `src/worklore/ui/context.py`
- Create: `src/worklore/templates/inbox.html`、`templates/project.html`、`templates/org_agents.html`、`templates/unavailable.html`
- Modify: `src/worklore/templates/login.html`（继承 `auth.html`）、`templates/private.html`（继承 `base.html`，按设计 §10.7 调整布局）
- Delete: `src/worklore/templates/home.html`、`static/worklore.css`、`static/session.js`
- Modify: `.env.example`（加入 `WORKLORE_DEV_UI=false`）、`README.md`（新增“界面样板”一小节）
- Test: `tests/test_shell_routes.py`；`tests/test_identity.py` 中只有依赖页面结构的断言可以调整

**Interfaces:**
- Consumes: F02 的 `Shell`、`render()`、`theme_preference()`、`security_headers`；F03 的 `register_dev_ui()`；现有的 `find_session()`、`check_write()`、`apply_admin_command()`。
- Produces（`ui/context.py`）：`build_shell(tx: Tx, request: Request, session, *, current: str, project_id: UUID | None = None) -> Shell`。在 A03 之前，组织字段由当前 actor 所在的单一组织构造（`role` 取 `"admin"` 或 `"member"`，与 `session.is_admin` 一致），`inbox_count=0`，`projects` 来自现有首页的项目查询，`entries` 中只放已经实现的入口：`inbox`、`private`，管理员额外有 `org.agents`。A03 之后由后端改为读取成员关系。
- Produces（路由）：
  - `GET /`：未登录时返回登录页（状态码 401 不变）；已登录时 303 跳转到 `/inbox`。
  - `GET /inbox`：收件箱的空状态（设计 §11 第 5 步）。
  - `GET /projects/{id}`：项目概览的最小版本：名称、本人角色；有管理权限时显示「项目设置」区块，里面是原来的工具调用上限表单（表单仍然提交到 `POST /projects/{id}/limits`）。项目不属于当前组织或本人没有加入时，返回 404 和 `unavailable.html`。
  - `GET /org/agents`：组织智能体列表；管理员可以看到停用按钮（仍然提交到 `POST /agents/{id}/disable`）；非管理员返回 404。
  - `GET /preferences/theme?theme=…&next=…`：关闭脚本时使用的主题回退。设置 `wl_theme` Cookie 后 303 跳转到 `next`；`next` 只接受以 `/` 开头、且不以 `//` 开头的路径。
  - 原来的 `POST /projects/{id}/limits` 和 `POST /agents/{id}/disable` 成功后，分别跳转到 `/projects/{id}` 和 `/org/agents`。

- [ ] **Step 1: 写失败的测试 `tests/test_shell_routes.py`（使用现有的 `case` 夹具）**

文件内定义工具函数 `only_project_id(case) -> str`：用 `case.app.state.transaction()` 查询 `SELECT id FROM projects`，断言只有一行并返回其 ID。

```python
INLINE = re.compile(r'\sstyle=|<script(?![^>]*\bsrc=)|\son[a-z]+=', re.I)

def test_home_redirects_to_inbox(case):
    assert case.login("lin").status_code == 303
    response = case.clients["lin"].get("/", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/inbox"

def test_inbox_shell_lists_projects(case):
    case.login("lin"); case.login("guest")
    assert "产品研发试点" in case.home("lin").text
    assert "暂无可见项目" in case.home("guest").text

def test_pages_have_no_inline_code(case):
    case.login("lin")
    project_id = only_project_id(case)
    for path in ("/inbox", "/private", f"/projects/{project_id}", "/org/agents"):
        assert not INLINE.search(case.clients["lin"].get(path).text), path

def test_admin_entries_follow_role(case):
    case.login("lin"); case.login("chen")
    assert 'href="/org/agents"' in case.home("lin").text
    assert 'href="/org/agents"' not in case.home("chen").text
    assert case.clients["chen"].get("/org/agents").status_code == 404

def test_project_settings_only_for_admin(case):
    case.login("lin"); case.login("chen"); case.login("guest")
    path = f"/projects/{only_project_id(case)}"
    assert 'action="' + path + '/limits"' in case.clients["lin"].get(path).text
    assert "/limits" not in case.clients["chen"].get(path).text
    assert case.clients["guest"].get(path).status_code == 404
    assert "产品研发试点" not in case.clients["guest"].get(path).text

def test_theme_cookie_renders_server_side(case):
    case.login("lin")
    case.clients["lin"].cookies.set("wl_theme", "dark")
    assert 'data-theme="dark"' in case.home("lin").text

def test_theme_fallback_rejects_open_redirect(case):
    case.login("lin")
    ok = case.clients["lin"].get("/preferences/theme?theme=dark&next=/private", follow_redirects=False)
    bad = case.clients["lin"].get("/preferences/theme?theme=dark&next=//evil.example", follow_redirects=False)
    assert ok.headers["location"] == "/private" and bad.headers["location"] == "/inbox"

def test_dev_ui_disabled_by_default(case):
    case.login("lin")
    assert case.clients["lin"].get("/dev/ui").status_code == 404
```

- [ ] **Step 2: 运行测试，确认失败**

Run: `uv run pytest tests/test_shell_routes.py -q`
Expected: FAIL，原因是 `/` 还没有跳转到 `/inbox`，相关路由也不存在。

- [ ] **Step 3: 实现 `ui/context.py`、路由和模板迁移**

`private.html` 迁移时，保留所有表单的 `action`、字段名，以及 `id="share-preview"` 区块的结构；布局改为设计 §10.7 的“左侧列表 + 右侧只读详情 + 两个操作区”。原 `home.html` 中的管理功能分别移到 `project.html` 和 `org_agents.html`。`app.py` 中原有的中间件函数删除，改用 `app.middleware("http")(security_headers)`。

- [ ] **Step 4: 运行全部测试，确认通过**

Run: `uv run pytest -q`
Expected: PASS（包括 `tests/test_identity.py`、`tests/test_sharing.py`、`tests/ui/`）。如果 `test_identity.py` 中有断言依赖已经删除的结构，只改该断言，并在提交说明中写明。

- [ ] **Step 5: 在浏览器中人工核对**

按 README 启动服务，分别用 `lin` 和 `chen` 在两个浏览器配置文件中登录，检查收件箱、私人空间、项目概览、智能体页面在浅色和深色主题下的显示；关闭浏览器的 JavaScript 后，再走一遍分享流程。

- [ ] **Step 6: 提交**

```powershell
git add -- src/worklore/app.py src/worklore/briefs/sharing.py src/worklore/ui/context.py src/worklore/templates src/worklore/static .env.example README.md tests/test_shell_routes.py tests/test_identity.py
git commit -m "feat(ui): move existing pages onto the shared shell"
```

---

## 之后的页面

以下页面不在本计划中，由多账号计划中的对应任务交付；每个任务都继承 `base.html`、使用组件宏，并在 `/dev/ui` 中补充新状态：

| 设计章节 | 页面 | 随哪个任务 |
| --- | --- | --- |
| §10.1 | 注册 | A02 |
| §10.3 | 账号设置（含主题偏好改存到账号） | A02 |
| §10.2、§7.5 | 无组织引导、组织选择、切换组织后的 409 提示 | A03 |
| §10.9 | 成员与邀请 | A04–A05 |
| §10.10 | 项目成员 | A06 |
| §10.11 | 智能体 | A07 |
| §6.3 | `/search` 接入 Ctrl K | A06 之后 |
| §10.4、§10.5 | 收件箱、需求详情 | T04–T07 |
| §7.2 | SSE 实时更新 | T06 |
| §10.6 | 审阅页 | T11 |
| §10.12 | 交付、经验 | T12–T14 |
