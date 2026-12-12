from dataclasses import replace

from worklore.ui.shell import NavProject, OrgOption, Shell, Theme

LONG_ORG_NAME = "跨地域多账号智能组织工作空间协作平台WorkloreEnterpriseMultiTenantOrgAlpha00001"
LONG_PROJECT_NAME = "多智能体协同研发任务看板与交付验收试点工作流WorkloreTaskBoardDeliveryPipeline00001"

_SECTIONS = ("overview", "briefs", "tasks", "knowledge", "activity", "members")

_ORG_MAIN = OrgOption(id="org-product", name="产品组", role="owner", status="active", pending=True)
_ORG_RESEARCH = OrgOption(id="org-research", name="研究组", role="member", status="active", pending=False)
_ORG_SUSPENDED = OrgOption(id="org-archive", name="历史归档组", role="member", status="suspended", pending=False)
_ORG_LONG = OrgOption(id="org-long", name=LONG_ORG_NAME, role="admin", status="active", pending=True)

_PROJ_PILOT = NavProject(id="proj-pilot", name="任务看板试点", sections=_SECTIONS)
_PROJ_MOBILE = NavProject(id="proj-mobile", name="移动端改版", sections=("overview", "briefs", "tasks"))
_PROJ_LONG = NavProject(id="proj-long", name=LONG_PROJECT_NAME, sections=_SECTIONS)

SHELL_VARIANTS: dict[str, Shell] = {
    "zero": Shell(
        display_name="周宁",
        username="zhouning",
        actor_id=None,
        csrf_token="dev-csrf-token",
        theme="light",
        org=None,
        orgs=(),
        inbox_count=0,
        projects=(),
        entries=frozenset(),
        current="zero",
        project_roles=(),
        demo=False,
        context_version=None,
    ),
    "single-member": Shell(
        display_name="韩青",
        username="hanqing",
        actor_id="actor-hanqing",
        csrf_token="dev-csrf-token",
        theme="light",
        org=OrgOption(id="org-product", name="产品组", role="member", status="active", pending=False),
        orgs=(OrgOption(id="org-product", name="产品组", role="member", status="active", pending=False),),
        inbox_count=1,
        projects=(_PROJ_PILOT,),
        entries=frozenset({"inbox", "work", "private", "org.members", "org.agents"}),
        current="project:proj-pilot:briefs",
        project_roles=("collaborator",),
        demo=False,
        context_version=1,
    ),
    "multi-owner": Shell(
        display_name="林悦",
        username="lin",
        actor_id="actor-lin",
        csrf_token="dev-csrf-token",
        theme="light",
        org=_ORG_MAIN,
        orgs=(_ORG_MAIN, _ORG_RESEARCH, _ORG_SUSPENDED),
        inbox_count=2,
        projects=(_PROJ_PILOT, _PROJ_MOBILE),
        entries=frozenset(
            {"inbox", "work", "private", "project.create", "org.members", "org.agents", "org.settings"}
        ),
        current="inbox",
        project_roles=("owner", "reviewer"),
        demo=False,
        context_version=3,
    ),
    "long-names": Shell(
        display_name="林悦（长名称排版验证样本）",
        username="lin_enterprise_workspace_admin",
        actor_id="actor-lin-long",
        csrf_token="dev-csrf-token",
        theme="light",
        org=_ORG_LONG,
        orgs=(_ORG_LONG, _ORG_RESEARCH),
        inbox_count=12,
        projects=(_PROJ_LONG, _PROJ_PILOT),
        entries=frozenset({"inbox", "work", "private", "project.create", "org.members", "org.agents"}),
        current="project:proj-long:briefs",
        project_roles=("owner", "technical", "reviewer"),
        demo=False,
        context_version=2,
    ),
    "demo": Shell(
        display_name="林悦",
        username="lin",
        actor_id="actor-lin-demo",
        csrf_token="dev-csrf-token",
        theme="light",
        org=_ORG_MAIN,
        orgs=(_ORG_MAIN,),
        inbox_count=2,
        projects=(_PROJ_PILOT,),
        entries=frozenset({"inbox", "work", "private", "org.members", "org.agents"}),
        current="inbox",
        project_roles=("owner",),
        demo=True,
        context_version=1,
    ),
}


def shell_with_theme(variant: str, theme: Theme) -> Shell:
    return replace(SHELL_VARIANTS[variant], theme=theme)


def _person(
    display_name: str,
    username: str,
    *,
    kind: str = "human",
    owner_name: str | None = None,
    departed: bool = False,
) -> dict:
    return {
        "display_name": display_name,
        "username": username,
        "kind": kind,
        "owner_name": owner_name,
        "departed": departed,
    }


SAMPLE_PEOPLE = {
    "lin": _person("林悦", "lin"),
    "chen": _person("陈舟", "chen"),
    "zhou_a": _person("周宁", "zhouning"),
    "zhou_b": _person("周宁", "zhou-ning"),
    "personal": _person("林悦助理", "lin-assistant", kind="personal", owner_name="林悦"),
    "coord": _person("协调智能体", "coordinator", kind="org_agent"),
    "dev": _person("研发智能体", "developer", kind="org_agent"),
    "tester": _person("测试智能体", "tester", kind="org_agent"),
    "departed": _person("许川", "xuchuan", departed=True),
}


def _build_30_candidates() -> list[dict]:
    items = [
        {"id": "cand-01", "person": SAMPLE_PEOPLE["zhou_a"], "disabled_reason": None},
        {"id": "cand-02", "person": SAMPLE_PEOPLE["zhou_b"], "disabled_reason": "未加入项目"},
        {"id": "cand-03", "person": SAMPLE_PEOPLE["lin"], "disabled_reason": None},
        {"id": "cand-04", "person": SAMPLE_PEOPLE["chen"], "disabled_reason": None},
        {"id": "cand-05", "person": SAMPLE_PEOPLE["dev"], "disabled_reason": None},
        {"id": "cand-06", "person": SAMPLE_PEOPLE["tester"], "disabled_reason": "缺少审核能力"},
    ]
    for i in range(7, 31):
        disabled = "已停用" if i % 9 == 0 else ("未加入项目" if i % 7 == 0 else None)
        items.append(
            {
                "id": f"cand-{i:02d}",
                "person": _person(f"成员{i:02d}", f"member{i:02d}"),
                "disabled_reason": disabled,
            }
        )
    return items


CANDIDATE_SETS: dict[int, list[dict]] = {
    0: [],
    1: [{"id": "cand-01", "person": SAMPLE_PEOPLE["zhou_a"], "disabled_reason": None}],
    3: [
        {"id": "cand-01", "person": SAMPLE_PEOPLE["zhou_a"], "disabled_reason": None},
        {"id": "cand-02", "person": SAMPLE_PEOPLE["zhou_b"], "disabled_reason": "未加入项目"},
        {"id": "cand-03", "person": SAMPLE_PEOPLE["chen"], "disabled_reason": None},
    ],
    30: _build_30_candidates(),
}

GALLERY_SAMPLES: dict = {
    "people": SAMPLE_PEOPLE,
    "candidates": CANDIDATE_SETS,
    "table_rows": [
        {"id": "T-1", "title": "实现负责人筛选", "actor": SAMPLE_PEOPLE["dev"], "state": ("ok", "R2 已交"), "evidence": "diff a41c", "selected": False},
        {"id": "T-2", "title": "编写四项验收用例", "actor": SAMPLE_PEOPLE["tester"], "state": ("ok", "完成"), "evidence": "cases v2", "selected": False},
        {"id": "T-3", "title": "验证 R1", "actor": SAMPLE_PEOPLE["tester"], "state": ("bad", "3/4 退回"), "evidence": "rpt 0912", "selected": False},
        {"id": "T-4", "title": "复验 R2", "actor": SAMPLE_PEOPLE["tester"], "state": ("ok", "4/4 通过"), "evidence": "rpt 0917", "selected": False},
        {"id": "T-5", "title": "交付待评审 PR", "actor": SAMPLE_PEOPLE["lin"], "state": ("human", "待你审批"), "evidence": "rev 0001", "selected": True},
    ],
    "kv_pairs": [
        ("需求", "WL-128 任务列表支持按负责人筛选"),
        ("仓库", "task-board"),
        ("分支", "wl-128 → main"),
        ("提交", "a41c9e2 · 基准 main@7f30c1"),
        ("报告", "rpt 0917 · 4/4 通过 · 仅对 R2 有效"),
        ("申请人", "协调智能体"),
    ],
    "timeline_events": [
        {"round": None, "time": "09:40", "actor": SAMPLE_PEOPLE["lin"], "summary": "确认基线 V1 · 固定四项检查", "ref": "V1"},
        {"round": 1, "time": "10:12", "actor": SAMPLE_PEOPLE["dev"], "summary": "研发智能体提交 R1 → 交给测试", "ref": "diff 3c02"},
        {
            "round": 1,
            "time": "10:20",
            "actor": SAMPLE_PEOPLE["tester"],
            "summary": "测试退回 R1：清除负责人时丢失原有状态条件",
            "status": {"state": "bad", "label": "3/4 退回"},
            "ref": "rpt 0912",
            "notes": ["复现：先选「进行中」与陈舟，再仅清除负责人，返回了全部 5 条任务。"],
        },
        {"round": 2, "time": "10:33", "actor": SAMPLE_PEOPLE["dev"], "summary": "研发智能体提交 R2 → 交给测试", "ref": "diff a41c"},
        {"round": 2, "time": "10:41", "actor": SAMPLE_PEOPLE["tester"], "summary": "测试复验 R2 全部通过", "status": {"state": "ok", "label": "4/4 通过"}, "ref": "rpt 0917"},
        {
            "round": 2,
            "time": "10:44",
            "actor": SAMPLE_PEOPLE["coord"],
            "summary": "协调智能体申请审批推送并创建 PR",
            "status": {"state": "human", "label": "待你决定"},
            "ref": "rev 0001",
            "notes": ["已整理变更摘要、R2 报告与交付说明 v2。", "建议沉淀检查项：清除单项筛选时保留其他条件。"],
        },
    ],
    "diff_files": [
        {
            "path": "src/filter.mjs",
            "added": 3,
            "removed": 1,
            "lines": [
                {"kind": "hunk", "old": "", "new": "", "text": "@@ -14,6 +14,8 @@ export function applyFilter(tasks, state, action) {"},
                {"kind": "ctx", "old": 14, "new": 14, "text": "  if (action.type === 'clear-owner') {"},
                {"kind": "del", "old": 15, "new": None, "text": "    return { state: {}, ids: tasks.map((t) => t.id) };"},
                {"kind": "add", "old": None, "new": 15, "text": "    const next = { ...state, owner: null };"},
                {"kind": "add", "old": None, "new": 16, "text": "    return runFilter(tasks, next);"},
                {"kind": "add", "old": None, "new": 17, "text": "  }"},
            ],
        }
    ],
    "field_preview": [
        {"label": "目标", "value": "任务列表支持按负责人筛选，并保留原有状态筛选", "shared": True},
        {"label": "边界条件", "value": "区分「未分配」与「全部负责人」；清除单项不影响状态", "shared": True},
        {"label": "私人备注", "value": "仅限本人阅读的未分享草稿内容", "shared": False},
    ],
    "checklist": [
        {"id": "repo", "label": "目标仓库与分支（task-board · wl-128 → main）", "href": "#c-kv", "checked": True},
        {"id": "diff", "label": "改动范围（src/filter.mjs +3 −1）", "href": "#c-diff", "checked": True},
        {"id": "report", "label": "验证报告对应 R2（rpt 0917 · 4/4 通过）", "href": "#c-timeline", "checked": False},
        {"id": "notes", "label": "交付说明 v2 与动作范围", "href": "#c-field-preview", "checked": False},
    ],
}
