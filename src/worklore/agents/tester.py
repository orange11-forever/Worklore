from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from worklore.agents.developer import Patch
from worklore.verification.runner import Suite
from worklore.verification.wl128 import PROBES, VERSION


class Coverage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    check: int = Field(strict=True, ge=1, le=4)
    test: str = Field(min_length=1, max_length=120)


class TestFile(Patch):
    path: Literal["tests/owner.test.mjs"]
    mapping: dict[str, Coverage]

    @field_validator("mapping")
    @classmethod
    def named_checks(cls, values):
        names = {entry.test for entry in values.values()}
        if (values.keys() != PROBES.keys() or len(names) != len(PROBES)
                or {v.check for v in values.values()} != {1,2,3,4}
                or any(not s.strip() or not s.isprintable() for s in names)):
            raise ValueError("覆盖映射不完整")
        return values


class Explanation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    explanation: str = Field(min_length=1, max_length=4000)
    steps: str = Field(min_length=1, max_length=4000)


def prepare_checks(lease, model, *, call) -> Suite:
    if call.role != "prepare_checks" or str(lease.task_id) not in call.input_refs:
        raise ValueError("用例任务不匹配")
    file = TestFile.model_validate(model.complete(call).output)
    if any(entry.test not in file.source for entry in file.mapping.values()):
        raise ValueError("映射必须引用文件中的测试名称")
    return Suite(file.source, {k: v.test for k,v in file.mapping.items()},
                 bindings={k: v.check for k,v in file.mapping.items()})


def repaired_checklist_item(failed, passed):
    """Suggest the generalized check only if the specific regression was observed."""
    if (failed["success"] or not passed["success"] or failed["check_version"] != VERSION
            or passed["check_version"] != VERSION or failed["command_digest"] != passed["command_digest"]
            or failed["image_id"] != passed["image_id"]):
        return None
    probe = "clear_owner"
    regression = failed["results"].get(probe, {})
    repaired = passed["results"].get(probe, {})
    failure = regression.get("failure") or {}
    actual_state = (failure.get("actual") or {}).get("state", {})
    expected_state = (failure.get("expected") or {}).get("state", {})
    if (regression.get("passed") is not False or repaired.get("passed") is not True
            or failure.get("step") != len(PROBES[probe]) or "status" not in actual_state
            or not expected_state.get("status") or actual_state["status"] == expected_state["status"]):
        return None
    return {
        "category": "列表筛选",
        "check_text": "清除单项筛选时，检查其他条件是否保留",
        "counterexample": failure,
        "verification": {"probe": probe, "failure_round": failed["round"], "success_round": passed["round"],
                         "observed": repaired["actual"], "passed": passed["passed"],
                         "tests_passed": passed["tests_passed"]},
    }
