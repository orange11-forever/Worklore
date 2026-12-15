"""Shared collection limits, applied before a blob is sent to any model."""
import re
from dataclasses import dataclass

from .catalog import valid_path

MAX_FILE = 128 * 1024
MAX_BYTES = 8 * 1024 * 1024
MAX_FILES = 500
PRIVATE = re.compile(
    r"(?i)(?:^|/)(?:\.env(?:rc)?(?:\..*)?|\.git|\.ssh|\.aws|\.npmrc|\.pypirc|\.netrc|"
    r"[^/]*(?:credential|secret|password|private[_-]?key)[^/]*|id_(?:rsa|ed25519)|"
    r"[^/]+\.(?:pem|p12|pfx|key|keystore))(?:$|/)"
)
SECRET = re.compile(
    r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:api[_-]?key|password|token|secret)['\"]?\s*[:=]\s*\S"
    r"|(?:aws_secret_access_key|aws_access_key_id|access_key|client_secret)['\"]?\s*[:=]\s*\S"
    r"|(?:gh[pousr]_|github_pat_|sk-)[A-Za-z0-9_-]{12,}|(?:bearer|basic)\s+\S{8,}|://[^/\s]+:[^/\s]+@"
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]"
)


@dataclass(frozen=True)
class Entry:
    kind: str
    name: str
    revision: str
    body: str


@dataclass(frozen=True)
class Snapshot:
    commit_sha: str
    entries: tuple[Entry, ...]
    omitted: tuple[str, ...]


def safe_text(raw):
    if not raw or len(raw) > MAX_FILE or b"\0" in raw:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        return None
    return text if text.strip() and not SECRET.search(text) else None


def collect_tree(binding, sha, entries, read, issue=None, *, truncated=False):
    omitted = {"目录不完整"} if truncated else set()
    results = [issue] if issue else []
    used = len(issue.body.encode()) if issue else 0
    for path, mode, size, oid in sorted(entries):
        if not any(p == "." or path == p or path.startswith(p + "/") for p in binding.paths):
            continue
        if (not valid_path(path) or mode not in ("100644", "100755")
                or PRIVATE.search(path) or SECRET.search(path)):
            omitted.add("敏感路径、链接或特殊文件")
            continue
        if len(results) >= MAX_FILES:
            omitted.add("文件数量超限")
            break
        if not 0 < size <= MAX_FILE or used + size > MAX_BYTES:
            omitted.add("空文件或容量超限")
            continue
        raw = read(oid)
        body = safe_text(raw)
        if len(raw) != size or body is None:
            omitted.add("二进制、敏感或无效内容")
            continue
        used += len(raw)
        results.append(Entry("file", path, sha, body))
    return Snapshot(sha, tuple(results), tuple(sorted(omitted)))
