"""Inspect committed objects only. Never fetch or walk the working directory."""
import os
import re
import subprocess

from .catalog import Binding
from .content import Snapshot, collect_tree


def _git(binding, *args):
    env = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TMP", "TEMP")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_OPTIONAL_LOCKS="0")
    try:
        return subprocess.run(["git", "--no-replace-objects", *args], cwd=binding.local,
                              env=env, timeout=20, capture_output=True, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        raise ValueError("本地仓库不可读，请检查登记路径和分支") from None


def head(binding):
    if not binding.local or not (binding.local / ".git").exists():
        raise ValueError("需要登记 Git 工作区根目录")
    if binding.github:
        remote = _git(binding, "config", "--local", "--no-includes", "--get", "remote.origin.url").decode().strip()
        allowed = {prefix + binding.github.lower() for prefix in (
            "https://github.com/", "git@github.com:", "ssh://git@github.com/")}
        if remote.lower().removesuffix(".git") not in allowed:
            raise ValueError("本地 origin 与绑定的 GitHub 身份不同")
    result = _git(binding, "rev-parse", "--verify", "refs/heads/" + binding.ref + "^{commit}").decode().strip()
    if not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", result):
        raise ValueError("无效的本地基准")
    return result


def collect(binding: Binding, revision: str) -> Snapshot:
    entries = []
    for item in _git(binding, "ls-tree", "--long", "-rz", revision).split(b"\0"):
        if not item:
            continue
        meta, path = item.split(b"\t", 1)
        mode, kind, oid, size = meta.decode("ascii").split()
        entries.append((path.decode("utf-8", "surrogateescape"), mode,
                        int(size) if kind == "blob" else 0, oid))
    return collect_tree(binding, revision, entries, lambda oid: _git(binding, "cat-file", "blob", oid))
