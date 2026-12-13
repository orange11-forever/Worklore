import json
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx2
import pytest

from tests.fakes.model import FakeModel
from worklore.agents.personal import draft_brief
from worklore.agents.ports import ModelCall, ModelError
from worklore.agents.providers import ChatCompletionsModel
from worklore.identity.accounts import Actor


class PersonalCase:
    canary = "仅第一位成员授权的目标-91fc"

    def __init__(self, identity):
        self.identity = identity
        self.state = identity.app.state
        self.state.model = FakeModel()
        self.owners = set()
        for user in ("lin", "chen"):
            assert identity.login(user).status_code == 303
        with self.state.transaction() as tx:
            self.project = tx.execute("SELECT id FROM projects").fetchone()["id"]

    def post(self, user, path, **fields):
        return self.identity.post(user, path, **({"command_id": uuid4(), "expected_version": 1} | fields))

    def grant(self, user="lin", *, fields=("goal",), goal=None, limit=2):
        owner = UUID(self.identity.me(user))
        self.owners.add(owner)
        with self.state.transaction() as tx:
            assistant = tx.execute(
                "SELECT id FROM actors WHERE owner_id=%s AND is_default_assistant", (owner,),
            ).fetchone()["id"]
        draft = self.post(user, "/drafts", goal=goal or self.canary, checks="只检查排序",
                          technical_agreement="禁用的约定", private_note="不许出现在模型里")
        draft_id = draft.headers["location"].split("draft_id=")[1]
        response = self.post(user, "/grants", draft_id=draft_id, assistant_id=assistant, project_id=self.project,
                             fields=list(fields), minutes=30, call_limit=limit)
        assert response.status_code == 303
        with self.state.transaction() as tx:
            return tx.execute("SELECT id FROM private_grants WHERE draft_id=%s", (draft_id,)).fetchone()["id"]

    def run(self, grant_id, user="lin", **fields):
        return self.post(user, f"/grants/{grant_id}/draft", **fields)

    def authorized_member_ids(self):
        return self.owners

    def assistant_owners(self):
        with self.state.transaction() as tx:
            return {row["owner_id"] for row in tx.execute(
                "SELECT owner_id FROM model_calls c JOIN actors a ON a.id=c.actor_id AND a.org_id=c.org_id"
            )}

    def other_side_trace(self):
        call = self.state.model.calls[1]
        return str((call, call.inputs)) + self.identity.clients["chen"].get("/private").text

    def run_status(self):
        with self.state.transaction() as tx:
            return tx.execute("SELECT status FROM model_calls ORDER BY created_at DESC LIMIT 1").fetchone()["status"]

    def shares(self):
        with self.state.transaction() as tx:
            return tx.execute("SELECT fields FROM project_shares").fetchall()


@pytest.fixture
def personal(case):
    return PersonalCase(case)


def test_isolated_prompts(personal):
    case = personal
    first = case.grant(limit=1)
    second = case.grant("chen", fields=["checks"], goal="第二位的未授权目标")
    assert case.run(first, "chen").status_code == 404
    assert case.run(first, csrf_token="invalid").status_code == 403
    assert case.run(first, expected_version=2).status_code == 409
    command = uuid4()
    response = case.run(first, command_id=command)
    assert response.status_code == 303
    assert case.run(first, command_id=command).headers["location"] == response.headers["location"]
    assert case.run(first).status_code == 403
    assert case.run(second, "chen").status_code == 303
    assert case.assistant_owners() == case.authorized_member_ids()
    assert case.canary not in case.other_side_trace()
    assert [c.inputs for c in case.state.model.calls] == [{"goal": case.canary}, {"checks": "只检查排序"}]
    assert all(c.role == "personal" and c.goal and c.output_schema["required"] == list(c.inputs)
               for c in case.state.model.calls)
    assert case.shares() == []
    with case.state.transaction() as tx:
        logs = tx.execute("SELECT * FROM model_calls").fetchall()
        assert len(logs) == 2 and all(row["input_refs"] and row["call_id"] for row in logs)
        assert case.canary not in str(logs) and "只检查排序" not in str(logs)
        assert [r["used_calls"] for r in tx.execute("SELECT used_calls FROM private_grants")] == [1, 1]


def test_provider_unavailable(personal, monkeypatch):
    case = personal
    grant_id = case.grant()
    with case.state.transaction() as tx:
        org = tx.execute("SELECT org_id FROM private_grants WHERE id=%s", (grant_id,)).fetchone()["org_id"]
    monkeypatch.delenv(f"WORKLORE_MODEL_{org.hex.upper()}_API_KEY", raising=False)
    case.state.model = ChatCompletionsModel()
    response = case.run(grant_id)
    assert response.status_code == 303
    assert case.run_status() == "blocked"
    page = case.identity.clients["lin"].get(response.headers["location"])
    assert "模型不可用" in page.text
    assert case.shares() == []
    case.state.model = FakeModel()
    assert case.run(grant_id).status_code == 303 and case.run_status() == "completed"


def test_same_account_two_organizations(personal):
    first = personal.grant()
    old = personal.run(first).headers["location"]
    assert personal.post("lin", "/organizations", name="独立团队").status_code == 303
    project = personal.post("lin", "/projects", name="新项目")
    personal.project = UUID(project.headers["location"].split("/")[2])
    second = personal.grant(goal="新组织的目标")
    assert personal.run(first).status_code == 404
    assert personal.identity.clients["lin"].get(old).status_code == 404
    assert personal.run(second).status_code == 303
    one, two = personal.state.model.calls
    assert one.org_id != two.org_id and personal.canary not in str((two, two.inputs))
    assert personal.canary not in personal.identity.clients["lin"].get("/private").text
    assert len(personal.assistant_owners()) == 2


@pytest.mark.parametrize("output", [
    {"goal": "确认搜索结果", "grant": "admin"},
    {"goal": "确认搜索结果", "checks": "额外字段"},
    {"goal": ["不是文本"]}, {"goal": ""}, {"goal": "a" * 4001}, {},
])
def test_untrusted_output_never_creates_a_draft(personal, output):
    personal.state.model = FakeModel(output)
    response = personal.run(personal.grant())
    page = personal.identity.clients["lin"].get(response.headers["location"])
    assert "模型返回格式无效" in page.text and personal.run_status() == "blocked"
    assert personal.shares() == []
    with personal.state.transaction() as tx:
        assert tx.execute("SELECT count(*) AS n FROM private_drafts").fetchone()["n"] == 1


def test_revoked_during_model_request(personal):
    grant = personal.grant()

    class RevokingModel(FakeModel):
        def complete(self, call):
            result = super().complete(call)
            assert personal.post("lin", f"/grants/{grant}/revoke").status_code == 303
            return result

    personal.state.model = RevokingModel({"goal": "不可写回"})
    assert personal.run(grant).status_code == 303
    assert personal.run_status() == "blocked"
    with personal.state.transaction() as tx:
        assert tx.execute("SELECT count(*) AS n FROM private_drafts").fetchone()["n"] == 1
        log = tx.execute("SELECT * FROM model_calls").fetchone()
        assert log["call_id"] and log["reason"] == "authorization_changed"
    assert personal.run(grant).status_code == 403


def test_owner_can_pause_during_last_grant_call(personal):
    grant = personal.grant(limit=1)

    class PauseModel(FakeModel):
        def complete(self, call):
            with personal.state.transaction() as tx:
                task = tx.execute("SELECT * FROM tasks WHERE kind='personal'").fetchone()
            page = personal.identity.clients["lin"].get("/private?draft_id=" + str(task["resource_id"]))
            assert "暂停助理任务" in page.text
            path = f"/tasks/{task['id']}/control"
            assert personal.post("lin", path, expected_version=task["version"], reason="复核", action="pause").status_code == 303
            return super().complete(call)

    personal.state.model = PauseModel()
    assert personal.run(grant).status_code == 303
    assert personal.run_status() == "blocked" and personal.shares() == []


def test_timeout_preserves_one_read_and_retry_uses_new_command(personal):
    grant = personal.grant()

    class SlowModel(FakeModel):
        def complete(self, call):
            raise TimeoutError("sensitive provider details")

    personal.state.model = SlowModel()
    command = uuid4()
    for _ in range(2):
        response = personal.run(grant, command_id=command)
        page = personal.identity.clients["lin"].get(response.headers["location"])
        assert "模型调用超时" in page.text and "重新起草" in page.text
        assert "sensitive provider details" not in page.text
    with personal.state.transaction() as tx:
        rows = tx.execute("SELECT * FROM model_calls").fetchall()
        assert len(rows) == 1 and rows[0]["usage"] is None and "sensitive provider details" not in str(rows)
        assert rows[0]["simulated"]
        assert tx.execute("SELECT used_calls FROM private_grants").fetchone()["used_calls"] == 1
        row = tx.execute("SELECT * FROM private_grants").fetchone()
    actor = Actor(row["assistant_id"], row["org_id"], "personal", row["owner_id"])
    retry = draft_brief(actor, row["draft_id"], row["project_id"], FakeModel(), transaction=personal.state.transaction)
    assert retry.status == "completed" and retry.draft_id and retry.fields == ("goal",)
    with personal.state.transaction() as tx:
        assert tx.execute("SELECT tools_used FROM tasks WHERE kind='personal'").fetchone()["tools_used"] == 2
        assert not tx.execute("SELECT * FROM task_events").fetchone()
        assert tx.execute("SELECT count(DISTINCT task_id) n FROM model_calls").fetchone()["n"] == 1
    assert personal.shares() == []


@pytest.mark.parametrize("revoke", [False, True])
def test_only_owner_can_confirm_generated_preview(personal, revoke):
    grant = personal.grant(limit=1)
    personal.state.model = FakeModel({"goal": "助理整理的目标"})
    url = personal.run(grant).headers["location"]
    draft_id = parse_qs(urlsplit(url).query)["draft_id"][0]
    owner = personal.identity.clients["lin"]
    assert personal.identity.clients["chen"].get(url).status_code == 404
    page = owner.get(url)
    preview = page.text.split('id="share-preview"', 1)[1].split("</section>", 1)[0]
    assert "助理整理的目标" in preview and personal.canary not in preview
    assert personal.shares() == []
    other = personal.post("lin", "/projects", name="其他项目").headers["location"].split("/")[2]
    assert owner.get("/private", params={"draft_id": draft_id, "project_id": other, "fields": "goal"}).status_code == 403
    form = {"draft_id": draft_id, "project_id": personal.project, "fields": ["goal"]}
    for key in ("preview_token", "command_id"):
        form[key] = preview.split(f'name="{key}" value="', 1)[1].split('"', 1)[0]
    assert personal.post("chen", "/shares", **form).status_code == 404
    if revoke:
        assert personal.post("lin", f"/grants/{grant}/revoke").status_code == 303
        assert personal.post("lin", "/shares", **form).status_code == 403
        assert personal.shares() == []
    else:
        assert personal.post("lin", "/shares", **form).status_code == 303
        assert personal.shares() == [{"fields": {"goal": "助理整理的目标"}}]


def test_org_scoped_chat_completions(monkeypatch):
    call = ModelCall(uuid4(), "coordinator", "整理", ("share:123",), {"goal": "搜索"}, {"type": "object"}, "fast")
    prefix = f"WORKLORE_MODEL_{call.org_id.hex.upper()}_"
    for key, value in {"BASE_URL": "https://model.invalid/v1", "FAST": "quick", "API_KEY": "test-secret"}.items():
        monkeypatch.setenv(prefix + key, value)
    payload = {"id": "request-12", "model": "quick-v1",
               "choices": [{"message": {"content": '{"goal":"搜索"}'}, "finish_reason": "stop"}]}

    def respond(request):
        assert str(request.url) == "https://model.invalid/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-secret"
        body = json.loads(request.content)
        assert body["model"] == "quick" and "test-secret" not in str(body)
        assert "share:123" in str(body) and "搜索" in str(body)
        return httpx2.Response(200, json=payload)

    model = ChatCompletionsModel(transport=httpx2.MockTransport(respond))
    result = model.complete(call)
    assert (result.call_id, result.model, result.output, result.usage) == ("request-12", "quick-v1", {"goal": "搜索"}, None)
    payload["usage"] = {"prompt_tokens": 11, "total_tokens": 18, "sensitive": "test-secret"}
    assert model.complete(call).usage == {"prompt_tokens": 11, "total_tokens": 18}
    with pytest.raises(ModelError, match="unavailable"):
        model.complete(replace(call, org_id=uuid4()))
    payload["choices"][0]["message"]["content"] = '{"goal":"a","goal":"b"}'
    with pytest.raises(ModelError, match="invalid_response"):
        model.complete(call)
    payload["choices"][0]["message"]["content"] = r'{"goal":["test\u002dsecret"]}'
    with pytest.raises(ModelError, match="invalid_response"):
        model.complete(call)
    payload["choices"][0]["message"]["content"] = '{"goal":"搜索"}'
    payload["id"] = "test-secret"
    with pytest.raises(ModelError, match="invalid_response") as error:
        model.complete(call)
    assert error.value.result is None

    def timeout(request):
        raise httpx2.ReadTimeout("test-secret")

    with pytest.raises(ModelError, match="^timeout$"):
        ChatCompletionsModel(transport=httpx2.MockTransport(timeout)).complete(call)
