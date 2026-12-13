from uuid import uuid4

from worklore.agents.ports import ModelCall, ModelResult


class FakeModel:
    simulated = True

    def __init__(self, output: dict | None = None):
        self.output = output
        self.calls: list[ModelCall] = []

    def complete(self, call: ModelCall) -> ModelResult:
        self.calls.append(call)
        output = call.inputs if self.output is None else self.output
        return ModelResult(str(uuid4()), "offline", output, 3, {"total_tokens": 20}, simulated=True)
