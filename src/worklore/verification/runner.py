"""The only execution path for candidate JavaScript is a disposable container."""
import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from types import MappingProxyType
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from worklore.db import PACKAGE, ROOT
from worklore.verification.wl128 import PROBES, probes

if TYPE_CHECKING:
    from worklore.agents.runtime import Permit

IMAGE = "worklore-wl128:1"
CHECK_COMMAND = ("node", "--test", "--test-reporter=tap", "tests/owner.test.mjs")
BASE_FILES = ("tasks.json", "index.html", "filter.mjs")
TEST_PATH = "tests/owner.test.mjs"
RESOURCES = PACKAGE if (PACKAGE / "runner").is_dir() else ROOT


class RunnerBlocked(RuntimeError):
    pass


@dataclass(frozen=True)
class Suite:
    source: str
    mapping: dict[str, str]
    version: int = 1
    id: UUID | None = None
    bindings: dict[str, int] = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, "mapping", MappingProxyType(dict(self.mapping)))
        object.__setattr__(self, "bindings", MappingProxyType(dict(self.bindings)))


@dataclass(frozen=True)
class Snapshot:
    base_sha: str
    commit_sha: str
    files: dict[str, str]
    id: UUID | None = None

    def __post_init__(self):
        object.__setattr__(self, "files", MappingProxyType(dict(self.files)))

    @property
    def digests(self) -> dict[str, str]:
        return {path: sha256(text.encode()).hexdigest() for path, text in self.files.items()}


@dataclass(frozen=True)
class RawRun:
    results: list
    tests_passed: bool
    log: str
    image_id: str = ""


def sample_files():
    path = RESOURCES / "examples" / "task-board"
    return {key: (path / key).read_text(encoding="utf8") for key in BASE_FILES}


def driver_digest():
    return sha256(b"\0".join((RESOURCES / "runner" / name).read_text(encoding="utf8").encode()
                            for name in ("Dockerfile", "run.mjs"))).hexdigest()


def build_image():
    try:
        subprocess.run(["docker", "build", "--network=none", "--label", "wl.driver=" + driver_digest(),
                        "-t", IMAGE, str(RESOURCES / "runner")],
                       check=True, timeout=180)
    except (subprocess.SubprocessError, OSError):
        raise RunnerBlocked("无法构建 WL-128 隔离镜像，请检查 Docker 和 Node 22 基础镜像") from None


def run_checks(snapshot: Snapshot, suite: Suite, permit: "Permit", *, command=CHECK_COMMAND) -> RawRun:
    if (command != CHECK_COMMAND or permit.action != "run_checks"
            or not all(re.fullmatch("[0-9a-f]{40}", v) for v in (snapshot.base_sha, snapshot.commit_sha))
            or set(snapshot.files) != {*BASE_FILES, TEST_PATH} or snapshot.files[TEST_PATH] != suite.source
            or set(suite.mapping) != PROBES.keys() or len(set(suite.mapping.values())) != len(PROBES)
            or any(not val or len(val.encode()) > 131072 for val in snapshot.files.values())):
        raise ValueError("只允许已登记的快照、用例与检查命令")
    job = "wl-check-" + uuid4().hex
    args = ["docker", "run", "--rm", "-i", "--pull=never", "--name", job,
            "--network=none", "--read-only", "--cpus=1", "--memory=512m", "--memory-swap=512m",
            "--pids-limit=64", "--cap-drop=ALL", "--cap-add=SETUID", "--cap-add=SETGID",
            "--security-opt=no-new-privileges", "--tmpfs=/work:rw,nosuid,noexec,nodev,size=4m,mode=0755", IMAGE]
    start = datetime.now(UTC)
    seconds = min(60, (permit.deadline - start).total_seconds())
    payload = json.dumps({"files": dict(snapshot.files), "probes": probes(), "names": list(suite.mapping.values()),
                          "deadline": int((start.timestamp() + seconds) * 1000)})
    if seconds <= 0:
        raise RunnerBlocked("本轮执行已超时")
    try:
        inspect = subprocess.run(["docker", "image", "inspect", IMAGE, "--format",
                                  '{{.Id}} {{index .Config.Labels "wl.driver"}}'],
                                 capture_output=True, timeout=min(5, seconds), check=True)
        image_id, stamp = inspect.stdout.decode().split()
        if not re.fullmatch("sha256:[0-9a-f]{64}", image_id) or stamp != driver_digest():
            raise RunnerBlocked("隔离镜像版本不匹配，请重新运行 runner-build")
        args[-1] = image_id
        remaining = seconds - (datetime.now(UTC) - start).total_seconds()
        if remaining <= 0:
            raise RunnerBlocked("检查已超时")
        output = subprocess.run(args, input=payload.encode(), capture_output=True, timeout=remaining, check=True)
        if len(output.stdout) + len(output.stderr) > 1048576:
            raise RunnerBlocked("隔离检查输出过大")
        data = json.loads(output.stdout)
        if (not isinstance(data, dict) or not isinstance(data.get("results"), list)
                or not isinstance(data.get("log"), str) or type(data.get("tests_passed")) is not bool):
            raise RunnerBlocked("隔离检查结果不完整")
        return RawRun(**data, image_id=image_id)
    except subprocess.TimeoutExpired:
        try:
            subprocess.run(["docker", "rm", "--force", job], timeout=8, capture_output=True, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
        raise RunnerBlocked("隔离检查超时，结果无效") from None
    except (subprocess.SubprocessError, OSError, ValueError, TypeError, RecursionError):
        raise RunnerBlocked("隔离检查不可用或输出无效，请检查 Docker 和运行镜像") from None
