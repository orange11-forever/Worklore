"""Build and inspect local Git objects. Only the connector supplies remote credentials."""
import os
import re
import subprocess
from pathlib import Path
from uuid import UUID

from worklore.verification.runner import BASE_FILES, TEST_PATH, sample_files


def git(project_id: UUID, *args: str, stdin: str = "", authorization: str | None = None,
        timeout: int = 10) -> str:
    path = Path(os.getenv("WORKLORE_OBJECTS", "var/objects")).resolve() / project_id.hex
    if args and args[0] == "init":
        path.mkdir(parents=True, exist_ok=True)
    elif "ls-remote" in args and not path.exists():
        # A read-only preflight can run before the first local import.
        path = Path(path.anchor)
    env = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GIT_AUTHOR_NAME="Worklore", GIT_COMMITTER_NAME="Worklore",
               GIT_AUTHOR_EMAIL="worker@worklore.invalid", GIT_COMMITTER_EMAIL="worker@worklore.invalid",
               GIT_AUTHOR_DATE="2000-01-01T00:00:00Z", GIT_COMMITTER_DATE="2000-01-01T00:00:00Z")
    if authorization:
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraHeader",
                   GIT_CONFIG_VALUE_0="Authorization: " + authorization)
    try:
        proc = subprocess.run(["git", "--no-replace-objects", *args], cwd=path, env=env, input=stdin.encode(),
                              capture_output=True, timeout=timeout, check=True)
        return proc.stdout.decode("utf8")
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise RuntimeError("无法完成 Git 操作，请核对仓库、基准和访问权限") from None


def _sha(text):
    if not re.fullmatch("[0-9a-f]{40}", text):
        raise ValueError("无效的 Git 对象编号")
    return text


def commit(project_id: UUID, files: dict[str, str], parent: str | None = None):
    if set(files) != (set(BASE_FILES) | ({TEST_PATH} if parent else set())):
        raise ValueError("快照文件范围不符")

    def oid(*args, data):
        return _sha(git(project_id, *args, stdin=data).strip())

    entries = []
    for path, content in sorted(files.items()):
        blob = oid("hash-object", "-w", "--stdin", data=content)
        if path == TEST_PATH:
            tree = oid("mktree", data=f"100644 blob {blob}\towner.test.mjs\n")
            entries.append(f"040000 tree {tree}\ttests\n")
        else:
            entries.append(f"100644 blob {blob}\t{path}\n")
    tree = oid("mktree", data="".join(entries))
    parents = ["-p", _sha(parent)] if parent else []
    return oid("commit-tree", tree, *parents, data="WL-128 candidate\n" if parent else "Task board baseline\n")


def read_tree(project_id: UUID, sha: str, *, candidate=False):
    paths = (*BASE_FILES, TEST_PATH) if candidate else BASE_FILES
    entries = git(project_id, "ls-tree", "-r", _sha(sha)).splitlines()
    if len(entries) != len(paths) or any(not e.startswith("100644 blob ") or e.split("\t")[-1] not in paths
                                        for e in entries):
        raise ValueError("基准目录含未登记文件")
    # Use one process for the whole tree. Git batch frames contain byte
    # lengths, so file contents (including arbitrary newlines) stay distinct.
    payload = "".join(f"{sha}:{name}\n" for name in paths)
    data = git(project_id, "cat-file", "--batch", stdin=payload).encode()
    files = {}
    for name in paths:
        header, _, data = data.partition(b"\n")
        _, kind, size = header.split()
        n = int(size)
        if kind != b"blob" or data[n:n+1] != b"\n" or n > 131072:
            raise ValueError("无效的 Git 文件")
        files[name], data = data[:n].decode(), data[n+1:]
    return files


def ensure_repository(tx, project_id: UUID):
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,1))", (str(project_id),))
    record = tx.execute("SELECT * FROM project_repositories WHERE project_id=%s FOR SHARE", (project_id,)).fetchone()
    if not record:
        git(project_id, "init", "--bare", "--initial-branch=main", "--template=", ".")
        base = commit(project_id, sample_files())
        git(project_id, "update-ref", "refs/heads/main", base)
        record = tx.execute(
            """INSERT INTO project_repositories (project_id,base_sha,repository) VALUES (%s,%s,%s) RETURNING *""",
            (project_id, base, "local/task-board/" + project_id.hex),
        ).fetchone()
    if git(project_id, "rev-parse", "--verify", "refs/heads/main").strip() != record["base_sha"]:
        raise RuntimeError("隔离样例的基准提交已变化")
    return record
