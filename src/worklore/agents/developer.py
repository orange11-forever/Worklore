"""The developer can propose the contents of one file."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Patch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: Literal["filter.mjs"]
    source: str = Field(min_length=1, max_length=64000)

    @field_validator("source")
    @classmethod
    def source_bytes(cls, text):
        if not text.strip() or "\x00" in text or len(text.encode()) > 131072:
            raise ValueError("文件内容无效")
        return text


def implement(lease, model, *, call) -> Patch:
    if call.role != "implement" or str(lease.task_id) not in call.input_refs:
        raise ValueError("实现任务不匹配")
    return Patch.model_validate(model.complete(call).output)
