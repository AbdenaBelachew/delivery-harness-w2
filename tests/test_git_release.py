import multiprocessing as mp
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from harness.delivery.repo import ProductRepo, RepoError, repository_lock


def git(cwd, *args, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise AssertionError(f"git {args} failed: {r.stderr or r.stdout}")
    return r


def init_bare(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "--bare", str(path)], check=True)
    return path


def make_repo(path: Path, remote: Path, content: str, tag: str | None = "v1-o1") -> ProductRepo:
    repo = ProductRepo(str(path), str(remote))
    repo.init()
    repo.write_files({"app.py": content})
    repo.commit("c", product_id="prod-o1", version="v1", stage="IMPLEMENT", run_id="run-1")
    if tag:
        repo.tag(tag)
    return repo


def remote_sha(bare: Path, ref: str) -> str:
    r = git(bare, "rev-parse", "--verify", ref, check=False)
    return r.stdout.strip() if r.returncode == 0 else ""


def test_normal_successful_push(tmp_path):
    bare = init_bare(tmp_path / "remote.git")
    repo = make_repo(tmp_path / "work", bare, "one")
    ok, err = repo.push(tag="v1-o1")
    assert ok, err
    assert remote_sha(bare, "refs/heads/main") == repo.head()
    assert remote_sha(bare, "refs/tags/v1-o1") == repo.head()


def test_stale_remote_tracking_references_are_refreshed(tmp_path):
    bare = init_bare(tmp_path / "remote.git")
    first = make_repo(tmp_path / "work", bare, "one")
    assert first.push(tag="v1-o1")[0]
    first.write_files({"app.py": "two"})
    first.commit("c2", product_id="prod-o1", version="v1", stage="IMPLEMENT", run_id="run-1")
    first.tag("v1-o1-next")
    git(first.path, "update-ref", "-d", "refs/remotes/origin/main")
    ok, err = first.push(tag="v1-o1-next")
    assert ok, err
    assert remote_sha(bare, "refs/heads/main") == first.head()
    assert remote_sha(bare, "refs/tags/v1-o1") == git(first.path, "rev-parse", "v1-o1").stdout.strip()
    assert remote_sha(bare, "refs/tags/v1-o1-next") == first.head()


def test_remote_branch_updated_by_another_process(tmp_path):
    bare = init_bare(tmp_path / "remote.git")
    local = make_repo(tmp_path / "local", bare, "one")
    assert local.push(tag="v1-o1")[0]
    other = ProductRepo(str(tmp_path / "other"), str(bare))
    other.init()
    git(other.path, "fetch", "origin")
    git(other.path, "checkout", "-q", "-B", "main", "origin/main")
    other.write_files({"app.py": "other"})
    other_sha = other.commit("other", product_id="prod-o1", version="v1", stage="IMPLEMENT", run_id="run-2")
    git(other.path, "push", "origin", "HEAD:refs/heads/main")
    local.write_files({"app.py": "local"})
    local.commit("local", product_id="prod-o1", version="v1", stage="IMPLEMENT", run_id="run-1")
    local.tag("v1-o1-local")
    ok, err = local.push(tag="v1-o1-local")
    assert not ok
    assert "not an ancestor" in err or "refusing to rewrite" in err
    assert remote_sha(bare, "refs/heads/main") == other_sha


def test_concurrent_release_attempts_against_one_product_repository(tmp_path):
    bare = init_bare(tmp_path / "remote.git")
    repo = make_repo(tmp_path / "work", bare, "one")
    results = []

    def worker():
        results.append(repo.push(tag="v1-o1"))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results and all(ok for ok, _ in results)
    assert remote_sha(bare, "refs/heads/main") == repo.head()
    assert remote_sha(bare, "refs/tags/v1-o1") == repo.head()


def test_missing_remote_branch_is_created(tmp_path):
    bare = init_bare(tmp_path / "remote.git")
    repo = make_repo(tmp_path / "work", bare, "one")
    assert remote_sha(bare, "refs/heads/main") == ""
    ok, err = repo.push(tag="v1-o1")
    assert ok, err
    assert remote_sha(bare, "refs/heads/main") == repo.head()


def test_existing_remote_tag_at_same_commit_is_idempotent(tmp_path):
    bare = init_bare(tmp_path / "remote.git")
    repo = make_repo(tmp_path / "work", bare, "one")
    assert repo.push(tag="v1-o1")[0]
    ok, err = repo.push(tag="v1-o1")
    assert ok, err
    assert remote_sha(bare, "refs/tags/v1-o1") == repo.head()


def test_tag_pointing_to_unexpected_commit_is_rejected(tmp_path):
    bare = init_bare(tmp_path / "remote.git")
    first = make_repo(tmp_path / "first", bare, "one")
    assert first.push(tag="v1-o1")[0]
    published = first.head()
    restarted = make_repo(tmp_path / "restart", bare, "two")
    ok, err = restarted.push(tag="v1-o1")
    assert not ok
    assert "already points to" in err or "not an ancestor" in err
    assert remote_sha(bare, "refs/heads/main") == published
    assert remote_sha(bare, "refs/tags/v1-o1") == published


def test_push_rejected_because_remote_history_changed(tmp_path):
    bare = init_bare(tmp_path / "remote.git")
    local = make_repo(tmp_path / "local", bare, "base")
    assert local.push(tag="v1-o1")[0]
    base = local.head()
    other = ProductRepo(str(tmp_path / "other"), str(bare))
    other.init()
    git(other.path, "fetch", "origin")
    git(other.path, "checkout", "-q", "-B", "main", "origin/main")
    other.write_files({"app.py": "diverged"})
    other_sha = other.commit("diverged", product_id="prod-o1", version="v1", stage="IMPLEMENT", run_id="run-x")
    git(other.path, "push", "origin", "HEAD:refs/heads/main")
    local.write_files({"app.py": "next"})
    local.commit("next", product_id="prod-o1", version="v1", stage="IMPLEMENT", run_id="run-1")
    local.tag("v2-o1")
    ok, err = local.push(tag="v2-o1")
    assert not ok
    assert remote_sha(bare, "refs/heads/main") == other_sha
    assert remote_sha(bare, "refs/heads/main") != base
    assert "ancestor" in err or "rewrite" in err or "lease" in err


def test_network_failure_during_push(tmp_path):
    missing = tmp_path / "missing.git"
    repo = make_repo(tmp_path / "work", missing, "one")
    ok, err = repo.push(tag="v1-o1")
    assert not ok
    assert err


def test_retry_after_successful_publication(tmp_path):
    bare = init_bare(tmp_path / "remote.git")
    repo = make_repo(tmp_path / "work", bare, "one")
    assert repo.push(tag="v1-o1")[0]
    sha = repo.head()
    ok, err = repo.push(tag="v1-o1")
    assert ok, err
    assert remote_sha(bare, "refs/heads/main") == sha
    log = git(bare, "log", "--oneline", "main").stdout.strip().splitlines()
    assert len(log) == 1


def test_partial_push_main_succeeds_tag_fails(tmp_path, monkeypatch):
    bare = init_bare(tmp_path / "remote.git")
    repo = make_repo(tmp_path / "work", bare, "one")
    original = repo._git

    def flaky(*args, check=True):
        if args and args[0] == "push" and any(str(a).startswith("refs/tags/") for a in args):
            return subprocess.CompletedProcess(args, 1, "", "simulated tag push failure")
        return original(*args, check=check)

    monkeypatch.setattr(repo, "_git", flaky)
    ok, err = repo.push(tag="v1-o1")
    assert not ok
    assert "tag" in err or "simulated tag push failure" in err
    assert remote_sha(bare, "refs/heads/main") == repo.head()
    assert remote_sha(bare, "refs/tags/v1-o1") == ""
    monkeypatch.setattr(repo, "_git", original)
    ok, err = repo.push(tag="v1-o1")
    assert ok, err
    assert remote_sha(bare, "refs/tags/v1-o1") == repo.head()


def test_exact_release_already_published(tmp_path):
    bare = init_bare(tmp_path / "remote.git")
    repo = make_repo(tmp_path / "work", bare, "one")
    assert repo.push(tag="v1-o1")[0]
    clone = ProductRepo(str(tmp_path / "clone"), str(bare))
    clone.init()
    git(clone.path, "fetch", "origin")
    git(clone.path, "checkout", "-q", "-B", "main", "origin/main")
    if git(clone.path, "rev-parse", "-q", "--verify", "refs/tags/v1-o1", check=False).returncode != 0:
        git(clone.path, "tag", "v1-o1")
    ok, err = clone.push(tag="v1-o1")
    assert ok, err
    assert remote_sha(bare, "refs/heads/main") == repo.head()


def test_fetch_then_bare_lease_would_rewrite_but_safe_push_refuses(tmp_path):
    bare = init_bare(tmp_path / "remote.git")
    first = make_repo(tmp_path / "first", bare, "one")
    assert first.push(tag="v1-o1")[0]
    published = first.head()
    restarted = make_repo(tmp_path / "restarted", bare, "two")
    git(restarted.path, "fetch", "origin")
    lease = git(restarted.path, "push", "origin", "main", "--force-with-lease", check=False)
    assert lease.returncode == 0
    git(bare, "update-ref", "refs/heads/main", published)
    ok, err = restarted.push(tag="v1-o1")
    assert not ok
    assert remote_sha(bare, "refs/heads/main") == published
    assert remote_sha(bare, "refs/tags/v1-o1") == published
    assert err


def _hold_repo_lock(remote, started, release, marker):
    with repository_lock(remote):
        Path(marker).write_text(str(os.getpid()), encoding="utf-8")
        started.set()
        release.wait(15)
        Path(marker).unlink()


def _wait_repo_lock(remote, started, attempting, result, marker):
    started.wait(10)
    attempting.set()
    t0 = time.monotonic()
    with repository_lock(remote):
        result.put((time.monotonic() - t0, Path(marker).exists()))


def test_cross_process_repository_lock(tmp_path):
    remote = str(tmp_path / "prod-lock.git")
    marker = str(tmp_path / "held.marker")
    ctx = mp.get_context("spawn")
    started, attempting, release, result = ctx.Event(), ctx.Event(), ctx.Event(), ctx.Queue()
    holder = ctx.Process(target=_hold_repo_lock, args=(remote, started, release, marker))
    waiter = ctx.Process(target=_wait_repo_lock, args=(remote, started, attempting, result, marker))
    holder.start()
    assert started.wait(10)
    waiter.start()
    assert attempting.wait(10)
    time.sleep(0.6)
    blocked = waiter.is_alive() and result.empty()
    release.set()
    waited, marker_present = result.get(timeout=10)
    holder.join(10)
    waiter.join(10)
    assert blocked and marker_present is False and waited >= 0.4
    assert holder.exitcode == 0 and waiter.exitcode == 0


def test_local_tag_cannot_be_moved(tmp_path):
    bare = init_bare(tmp_path / "remote.git")
    repo = make_repo(tmp_path / "work", bare, "one")
    repo.write_files({"app.py": "two"})
    repo.commit("c2", product_id="prod-o1", version="v1", stage="IMPLEMENT", run_id="run-1")
    with pytest.raises(RepoError):
        repo.tag("v1-o1")
