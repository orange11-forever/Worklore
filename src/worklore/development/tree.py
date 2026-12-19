"""Compute exact Git objects in memory. Never use a checkout, index, filter or hook."""

import difflib
import hashlib
import os
import re
import subprocess
import unicodedata
from pathlib import PurePosixPath

from worklore.sources import github, local
from worklore.sources.catalog import valid_path
from worklore.sources.content import PRIVATE, SECRET, safe_text


def oid(kind, data):
    return hashlib.sha1(f"{kind} {len(data)}\0".encode() + data).hexdigest()


def inventory(binding, origin, sha, files):
    entries = {}
    if origin == "local":
        if local.head(binding) != sha or len(sha) != 40:
            raise ValueError("基准变化或不支持的 Git 格式")
        root = local._git(binding, "rev-parse", sha + "^{tree}").decode().strip()
        for item in local._git(binding, "ls-tree", "-rz", sha).split(b"\0"):
            if item:
                info, name = item.split(b"\t", 1)
                mode, _, key = info.decode().split()
                entries[name.decode()] = [mode, key]
    else:
        current, root = github.head(binding)
        if current != sha:
            raise ValueError("远端基准已变化")
        index = github._get(binding, "/git/trees/" + root, recursive="1")
        if index.get("truncated", True):
            raise ValueError("仓库目录不完整")
        for row in index["tree"]:
            if row["type"] != "tree":
                entries[row["path"]] = [row["mode"], github._sha(row["sha"])]
    original = {}
    if _trees(entries, original) != root:
        raise ValueError("无法无损保留原始 Git 树")
    for name, text in files.items():
        mode, key = entries[name]
        if mode not in ("100644", "100755") or oid("blob", text.encode()) != key:
            raise ValueError("文件与已确认版本不符")
    return {"sha": sha, "root": root, "entries": entries, "existing": set(original)}


def allowed(path, roots):
    return any(p == "." or path == p or path.startswith(p + "/") for p in roots)


def portable(path):
    return (
        valid_path(path)
        and not PRIVATE.search(path)
        and not SECRET.search(path)
        and all(
            re.fullmatch(r"[\w.-]+", p) and not p.startswith(".") and not p.endswith(".")
            for p in path.split("/")
        )
    )


def _normalized(path):
    return unicodedata.normalize("NFKC", path).casefold()


def integrate(base, files, read, write, tests, parts, suite):
    entries = base["entries"]
    paths = {}
    for name in entries:
        for p in (name, *map(str, PurePosixPath(name).parents)):
            paths[_normalized(p)] = p
    changed = {}
    for testing, edits in [(False, item) for item in parts] + [(True, suite)]:
        for name, text in edits.items():
            if not portable(name) or not allowed(name, read) or not allowed(name, tests if testing else write):
                raise ValueError("变更超出批准路径")
            path = PurePosixPath(name)
            if path.suffix not in (".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".css", ".html", ".md"):
                raise ValueError("文件类型未开放")
            test_file = re.fullmatch(r"(?:test_\w+|\w+_test)\.py|[\w.-]+\.test\.[cm]?js", path.name)
            if testing:
                if not test_file or name in entries:
                    raise ValueError("只能新增独立测试文件")
            elif (
                test_file
                or allowed(name, tests)
                or re.search(
                    r"(?i)(^|[/._-])(tests?|specs?|conftest|setup|ci|hooks|node_modules|__tests__|config)([/._-]|$)",
                    name,
                )
            ):
                raise ValueError("禁止修改测试或配置")
            if (
                name in changed
                or name in entries
                and name not in files
                or name not in entries
                and _normalized(name) in paths
            ):
                raise ValueError("文件冲突或未批准的原始文件")
            for p in (name, *map(str, path.parents)):
                if paths.setdefault(_normalized(p), p) != p or (p != name and (p in entries or p in changed)):
                    raise ValueError("路径冲突")
            if files.get(name) == text or safe_text(text.encode()) is None:
                raise ValueError("空变更、超限或敏感内容")
            changed[name] = text
    return changed


def _trees(entries, objects):
    directories = {"": {}}
    for path, (mode, key) in entries.items():
        parent, _, name = path.rpartition("/")
        directories.setdefault(parent, {})[name] = (mode, key)
        while parent:
            parent = parent.rpartition("/")[0]
            directories.setdefault(parent, {})
    for path in sorted(directories, key=len, reverse=True):
        items = directories[path]
        names = sorted(items, key=lambda n: (n + ("/" if items[n][0] == "40000" else "")).encode())
        data = b"".join(f"{items[n][0]} {n}\0".encode() + bytes.fromhex(items[n][1]) for n in names)
        key = oid("tree", data)
        objects[key] = ("tree", data)
        if path:
            parent, _, name = path.rpartition("/")
            directories[parent][name] = ("40000", key)
    return key


def build(base, changes, parent, timestamp, message):
    entries = base["entries"].copy()
    objects = {}
    for path, text in changes.items():
        key = oid("blob", text.encode())
        objects[key] = ("blob", text.encode())
        entries[path] = [entries.get(path, ["100644"])[0], key]
    tree = _trees(entries, objects)
    author = f"Worklore <worklore@example.org> {timestamp} +0000"
    data = f"tree {tree}\nparent {parent}\nauthor {author}\ncommitter {author}\n\n{message}".encode()
    sha = oid("commit", data)
    objects[sha] = ("commit", data)
    return {
        "sha": sha,
        "tree": tree,
        "objects": objects,
        "parent": parent,
        "timestamp": timestamp,
        "message": message,
    }


def diff(files, changes):
    result = {}
    for name, text in sorted(changes.items()):
        lines = difflib.unified_diff(
            files.get(name, "").splitlines(True),
            text.splitlines(True),
            "a/" + name if name in files else "/dev/null",
            "b/" + name,
        )
        result[name] = "".join(s if s.endswith("\n") else s + "\n\\ No newline at end of file\n" for s in lines)
    return result


def branch_name(branch):
    if not (re.fullmatch(r"worklore/[a-zA-Z0-9][\w-]{0,85}", branch, re.ASCII)):
        raise ValueError("请使用 worklore/ 加字母、数字、横线或下划线")
    return "refs/heads/" + branch


def prepare_publication(binding, base, candidate, branch):
    ref = branch_name(branch)
    if local.head(binding) != base["sha"] or candidate["parent"] != base["sha"]:
        raise ValueError("基准已移动")
    env = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1"
    )

    def put(data, *args):
        try:
            return (
                subprocess.run(
                    ["git", "--no-replace-objects", "-c", "core.hooksPath=" + os.devnull, *args],
                    cwd=binding.local,
                    env=env,
                    input=data,
                    capture_output=True,
                    check=True,
                    timeout=20,
                )
                .stdout.decode()
                .strip()
            )
        except (OSError, subprocess.SubprocessError):
            raise ValueError("无法写入新分支，请检查基准与分支占用") from None

    if local._git(binding, "for-each-ref", "--format=%(refname)", ref):
        raise ValueError("分支已存在")
    for key, (kind, data) in candidate["objects"].items():
        if key in base["existing"]:
            continue
        if put(data, "hash-object", "-t", kind, "-w", "--stdin") != key:
            raise ValueError("对象版本不一致")
    command = f"verify refs/heads/{binding.ref} {base['sha']}\ncreate {ref} {candidate['sha']}\n"

    def commit():
        if local.head(binding) != base["sha"]:
            raise ValueError("基准已移动")
        put(command.encode(), "update-ref", "--no-deref", "--stdin")

    return commit
