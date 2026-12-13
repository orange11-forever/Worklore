from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from worklore.agents.developer import Patch
from worklore.verification.runner import Suite
from worklore.verification.wl128 import PROBES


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
