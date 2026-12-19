import subprocess
from types import SimpleNamespace

import pytest

from worklore.development import tree


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        return subprocess.check_output(
            [
                "git",
                "-c",
                "core.autocrlf=false",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=test@example.org",
                *args,
            ],
            cwd=tmp_path,
        ).strip()

    git("init", "-b", "main")
    for path in ("src/a.py", "src/private.py", "tests/test_old.py", "other", "src/untouched/bin"):
        file = tmp_path / path
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(b"old\n")
    git("add", ".")
    git("update-index", "--chmod=+x", "src/a.py")
    git("commit", "-m", "base")
    sha = git("rev-parse", "HEAD").decode()
    binding = SimpleNamespace(local=tmp_path, github=None, paths=("src", "tests"), ref="main")
    files = {"src/a.py": "old\n", "tests/test_old.py": "old\n"}
    return git, binding, tree.inventory(binding, "local", sha, files), files


def test_isolated_commit_preserves_index_dirty_files_modes_and_unrelated_trees(repo):
    git, b, base, files = repo
    (b.local / "other").write_text("staged")
    git("add", "other")
    (b.local / "src/a.py").write_text("dirty")
    (b.local / "mine").write_text("untracked")
    before = git("status", "--porcelain"), git("write-tree")
    change = {"src/a.py": "new", "src/deep/b.py": "another\n", "tests/test_new.py": "assert 1\n"}
    candidate = tree.build(base, change, base["sha"], 1777777777, "Example")
    assert not git("branch", "--list", "worklore/run")
    tree.prepare_publication(b, base, candidate, "worklore/run")()
    assert git("rev-parse", "worklore/run").decode() == candidate["sha"]
    assert git("show", "worklore/run:src/a.py") == b"new"
    assert git("ls-tree", "worklore/run", "src/a.py").startswith(b"100755")
    assert git("ls-tree", "worklore/run", "src/untouched") == git("ls-tree", "HEAD", "src/untouched")
    assert git("rev-parse", "--abbrev-ref", "HEAD") == b"main"
    assert before == (git("status", "--porcelain"), git("write-tree"))
    assert (b.local / "src/a.py").read_text() == "dirty" and (b.local / "mine").read_text() == "untracked"
    assert tree.diff(files, change)["src/a.py"].endswith("\\ No newline at end of file\n")
    with pytest.raises(ValueError):
        tree.prepare_publication(b, base, candidate, "worklore/run")()
    git("commit", "-m", "moved")
    with pytest.raises(ValueError):
        tree.prepare_publication(b, base, candidate, "worklore/next")()
    assert not git("branch", "--list", "worklore/next")


@pytest.mark.parametrize(
    "path",
    [
        "src/private.py",
        "src/a.py/z",
        "src/../a.py",
        "src/.git/config",
        "src/.env",
        "src/requirements.txt",
        "src/.github/workflows/job.yml",
        "src/test_a.py",
        "src/a.test.js",
        "src/package.json",
        "tests/test_old.py",
        "src/untouched",
        "other",
        "SRC/a.py",
        "src/A.py",
        "src/.codex/hooks.json",
    ],
)
def test_protected_or_omitted_paths_are_never_overwritten(repo, path):
    _, b, base, files = repo
    with pytest.raises(ValueError):
        tree.integrate(base, files, b.paths, ("src",), ("tests",), [{path: "new"}], {})


def test_independent_additions_overlap_and_sensitive_text(repo):
    _, b, base, files = repo

    def combine(*edits, tests=None):
        return tree.integrate(base, files, b.paths, ("src",), ("tests",), edits, tests or {})

    code = {"src/a.py": "new"}
    cases = {"tests/test_new.py": "test"}
    assert combine(code, tests=cases) == code | cases
    for edits, tests in [
        ([code, code], {}),
        ([{"src/a.py": "token = 'leak'"}], {}),
        ([code], files),
        ([code], {"src/b.py": "new"}),
        ([{"src/a.py": "old\n"}], {}),
        ([code], {"tests/conftest.py": "x"}),
    ]:
        with pytest.raises(ValueError):
            combine(*edits, tests=tests)
