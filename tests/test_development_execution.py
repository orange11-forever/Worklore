import io
import json
import os
import tarfile

import pytest

from worklore.development import checks
from worklore.development import execution as ex


def events():
    return b"\n".join(
        json.dumps(x).encode()
        for x in [
            {"type": "thread.started", "thread_id": "id"},
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": json.dumps({"reason": "fix", "risk": "new"})},
            },
            {"type": "turn.completed", "usage": {"input_tokens": 2, "output_tokens": 3}},
        ]
    )


def test_external_uses_actual_files_and_usage():
    before = {"app.py": "v=1"}
    result, usage = ex.extract(before, ex.archive({"events": events(), "job/app.py": "v=2", "job/b.py": "new"}))
    assert result.files() == {"app.py": "v=2", "b.py": "new"}
    assert usage == {"input_tokens": 2, "output_tokens": 3}


@pytest.mark.parametrize(
    "files",
    [
        {"events": events()},
        {"events": events(), "job/app.py": "v=1"},
        {"events": b'{"type":"turn.completed"}', "job/app.py": "new"},
        {"events": events() + b'\n{"type":"error"}', "job/app.py": "new"},
        {"events": events(), "job/../file": "hidden", "job/app.py": "new"},
    ],
)
def test_codex_cannot_claim_success_with_missing_or_invalid_outputs(files):
    with pytest.raises(ValueError):
        ex.extract({"app.py": "v=1"}, ex.archive(files))


def test_symlink_is_not_a_file():
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        link = tarfile.TarInfo("job/app.py")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tar.addfile(link)
    with pytest.raises(ValueError):
        ex.extract({}, data.getvalue())


@pytest.mark.parametrize(
    "payload", [b"", b"{}", b'{"status":"passed"}', b"[]", b'[["one","skipped"]]', b"nonsense"]
)
def test_empty_incomplete_or_skipped_output_is_not_green(payload):
    assert checks.parse(0, payload)["status"] != "passed"


@pytest.mark.parametrize(
    "stack,files,case,name",
    [
        (
            "node22",
            {
                "math.js": "module.exports=2",
                "test/a.test.js": """const test=require('node:test')
test('adds',()=>require('node:assert').equal(require('../math.js'),2))""",
            },
            "test/a.test.js",
            "adds",
        ),
        (
            "python312",
            {"calc.py": "value=2", "test/test_a.py": "import calc\ndef test_adds(): assert calc.value==2\n"},
            "test/test_a.py",
            "test_adds",
        ),
    ],
)
def test_container_profiles(stack, files, case, name):
    image = os.getenv("WORKLORE_TEST_" + stack.upper())
    if not image:
        pytest.skip("Set the dedicated integration image ID to exercise this container")
    config = ex.Profile(stack=stack, image=image, required=[case])

    def run(text):
        return checks.run(config, files | {case: text}, [case], lambda: True)

    assert run(files[case])["passed"] == [name]
    assert run(files[case].replace(",2)", ",3)").replace("==2", "==3"))["status"] == "failed"
    assert run("# none" if stack == "python312" else "//none")["status"] != "passed"
    with pytest.raises(ValueError, match="停止"):
        checks.run(config, files, [case], lambda: False)


def test_missing_mapping_and_disappearing_tests_block():
    ok = {"status": "passed", "passed": ["one"], "failed": []}
    assert checks.decide(ok, ok, ok, ["one"]) == "verified"
    assert checks.decide(ok, ok, ok, ["missing"]) == "coverage"
    assert checks.decide(ok, ok | {"passed": ["other"]}, ok, ["one"]) == "environment"
    assert checks.decide(ok, ok, ok | {"status": "failed"}, ["one"]) == "repair"
    assert checks.decide(ok, ok, {"status": "unknown"}, ["one"]) == "environment"
