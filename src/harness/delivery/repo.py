"""Per-product git repository. Issues are files under issues/ (ASSUMPTION: no remote issue API is documented).
Commit messages carry trailers for traceability. Commit hashes come from git itself, never fabricated."""
import os
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

RESERVED = (".git",)
PUSH_ATTEMPTS = 3
_THREAD_LOCKS: dict[str, threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()
_LOCK_STATE = threading.local()


class RepoError(Exception):
    pass


def _lock_key(remote_or_path: str) -> str:
    value = str(remote_or_path or "")
    if not value:
        return ""
    if "://" in value or value.startswith("git@"):
        return value
    return str(Path(value).resolve())


def _thread_lock_for(key: str) -> threading.RLock:
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _THREAD_LOCKS[key] = lock
        return lock


def _lock_file_for(key: str) -> Path:
    path = Path(key)
    if path.name.endswith(".git") or path.suffix == ".git":
        return Path(str(path) + ".release.lock")
    git_dir = path / ".git"
    if git_dir.exists():
        return git_dir / "harness-release.lock"
    return Path(str(path) + ".release.lock")


class _FileLock:
    def __init__(self, path: Path):
        self.path = path
        self.fh = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "a+b")
        if os.name == "nt":
            import msvcrt
            self.fh.seek(0, os.SEEK_END)
            if self.fh.tell() == 0:
                self.fh.write(b"0")
                self.fh.flush()
            while True:
                try:
                    self.fh.seek(0)
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
                    return
                except OSError:
                    time.sleep(0.05)
        else:
            import fcntl
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX)

    def release(self):
        if not self.fh:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
        finally:
            self.fh.close()
            self.fh = None


@contextmanager
def repository_lock(remote_or_path: str):
    """Serialize Git mutations for one product remote across threads and processes."""
    key = _lock_key(remote_or_path)
    if not key:
        yield
        return
    thread_lock = _thread_lock_for(key)
    thread_lock.acquire()
    depths = getattr(_LOCK_STATE, "depths", None)
    if depths is None:
        depths = {}
        _LOCK_STATE.depths = depths
    flocks = getattr(_LOCK_STATE, "flocks", None)
    if flocks is None:
        flocks = {}
        _LOCK_STATE.flocks = flocks
    depths[key] = depths.get(key, 0) + 1
    try:
        if depths[key] == 1 and "://" not in key and not key.startswith("git@"):
            flock = _FileLock(_lock_file_for(key))
            flock.acquire()
            flocks[key] = flock
        yield
    finally:
        depths[key] -= 1
        if depths[key] == 0:
            flock = flocks.pop(key, None)
            if flock:
                flock.release()
            depths.pop(key, None)
        thread_lock.release()


class ProductRepo:
    def __init__(self, path: str, remote: str = ""):
        self.path, self.remote = Path(path), remote

    def _git(self, *args, check=True):
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        r = subprocess.run(["git", "-c", "user.name=delivery-harness", "-c", "user.email=harness@localhost", *args],
                           cwd=self.path, capture_output=True, text=True, env=env)
        if check and r.returncode != 0:
            raise RepoError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()[:1000]}")
        return r

    def _lock_target(self) -> str:
        return self.remote or str(self.path)

    def init(self):
        with repository_lock(self._lock_target()):
            self.path.mkdir(parents=True, exist_ok=True)
            if not (self.path / ".git").exists():
                self._git("init", "-q", "-b", "main")
            if self.remote and self._git("remote", "get-url", "origin", check=False).returncode != 0:
                self._git("remote", "add", "origin", self.remote)

    def write_files(self, files: dict[str, str]):
        root = self.path.resolve()
        for rel, content in files.items():
            if not isinstance(rel, str) or not isinstance(content, str):
                raise RepoError("files must be a map of path to text")
            parts = Path(rel).parts
            if not rel or Path(rel).is_absolute() or ".." in parts or any(p in RESERVED for p in parts):
                raise RepoError(f"path escapes repo: {rel}")
            self._check_dependency(rel, content)
            dest = (root / rel).resolve()
            if dest == root or not dest.is_relative_to(root):
                raise RepoError(f"path escapes repo: {rel}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")

    @staticmethod
    def _check_dependency(rel: str, content: str):
        if Path(rel).name != "requirements.txt":
            return
        for line in content.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s.startswith("-") or "://" in s or s.startswith("git+"):
                raise RepoError("requirements.txt may only name packages, not URLs or installer options")

    def create_issue(self, title: str, body: str = "") -> int:
        d = self.path / "issues"
        d.mkdir(exist_ok=True)
        n = len(list(d.glob("*.md"))) + 1
        (d / f"{n:03d}.md").write_text(f"# {title}\n\n{body}\n", encoding="utf-8")
        return n

    def commit(self, subject: str, *, product_id: str, version: str, stage: str, issue: int | None = None, run_id: str | None = None) -> str:
        ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
        msg = (f"{subject}\n\nProduct-Id: {product_id}\nProduct-Version: {version}\nIssue: {'#%d' % issue if issue else 'none'}\n"
               f"SimHours-Run: {run_id or 'unknown'}\nStage: {stage}\nTimestamp: {ts}\n")
        self._git("add", "-A")
        self._git("commit", "-q", "--allow-empty", "-m", msg)
        return self.head()

    def head(self) -> str:
        return self._git("rev-parse", "HEAD").stdout.strip()

    def tag(self, name: str):
        with repository_lock(self._lock_target()):
            existing = self._git("rev-parse", "-q", "--verify", f"refs/tags/{name}", check=False)
            head = self.head()
            if existing.returncode == 0:
                current = existing.stdout.strip()
                if current != head:
                    raise RepoError(f"local tag {name} already points to {current}, expected {head}")
                return
            self._git("tag", name)

    def push(self, tag: str | None = None) -> tuple[bool, str]:
        """Publish main and the release tag. Returns (ok, error). Success only after remote verification."""
        if not self.remote:
            return False, "no remote configured"
        with repository_lock(self._lock_target()):
            return self._push_locked(tag)

    def published_sha(self, tag_name: str | None = None) -> str | None:
        """Return the remote main SHA when main and the release tag agree. None if unpublished or split."""
        if not self.remote:
            return None
        with repository_lock(self._lock_target()):
            fetched, _err = self._refresh_remote_refs()
            if not fetched:
                return None
            try:
                refs = self._remote_refs()
            except RepoError:
                return None
            main = refs.get("refs/heads/main")
            if not main:
                return None
            if tag_name and refs.get(f"refs/tags/{tag_name}") != main:
                return None
            return main

    def checkout_commit(self, sha: str) -> str:
        """Point the working tree at an already published commit. Does not move remote refs."""
        if not sha:
            raise RepoError("published commit is missing")
        with repository_lock(self._lock_target()):
            if self.remote:
                self._git("fetch", "origin", "--tags", check=False)
                self._refresh_remote_refs()
            present = self._git("cat-file", "-e", f"{sha}^{{commit}}", check=False)
            if present.returncode != 0 and self.remote:
                fetched = self._git("fetch", "origin", sha, check=False)
                if fetched.returncode != 0:
                    raise RepoError((fetched.stderr or fetched.stdout).strip()[:1000] or f"cannot fetch published commit {sha}")
            self._git("checkout", "-q", "-B", "main", sha)
            head = self.head()
            if head != sha:
                raise RepoError(f"checkout {sha} left HEAD at {head}")
            return head

    def _push_locked(self, tag: str | None) -> tuple[bool, str]:
        intended = self.head()
        tag_name = tag or self._default_tag()
        last_error = "git push failed"
        for attempt in range(1, PUSH_ATTEMPTS + 1):
            fetched, fetch_err = self._refresh_remote_refs()
            if not fetched:
                last_error = fetch_err
                if attempt < PUSH_ATTEMPTS and self._transient(fetch_err):
                    time.sleep(0.05 * attempt)
                    continue
                return False, last_error
            try:
                remote_refs = self._remote_refs()
            except RepoError as e:
                last_error = str(e)
                if attempt < PUSH_ATTEMPTS and self._transient(last_error):
                    time.sleep(0.05 * attempt)
                    continue
                return False, last_error

            remote_main = remote_refs.get("refs/heads/main")
            remote_tag = remote_refs.get(f"refs/tags/{tag_name}") if tag_name else None
            decision, reason = self._publication_decision(intended, tag_name, remote_main, remote_tag)
            if decision == "done":
                ok, verify_err = self._verify_published(intended, tag_name, remote_refs)
                return (True, "") if ok else (False, verify_err)
            if decision == "abort":
                return False, reason

            pushed, push_err = self._publish_refs(intended, tag_name, remote_main, remote_tag)
            if pushed:
                try:
                    after = self._remote_refs()
                except RepoError as e:
                    last_error = str(e)
                    if attempt < PUSH_ATTEMPTS:
                        time.sleep(0.05 * attempt)
                        continue
                    return False, last_error
                ok, verify_err = self._verify_published(intended, tag_name, after, before=remote_refs)
                if ok:
                    return True, ""
                last_error = verify_err
                if attempt < PUSH_ATTEMPTS:
                    continue
                return False, last_error

            last_error = push_err
            if self._lease_rejected(push_err) or self._transient(push_err):
                if attempt < PUSH_ATTEMPTS:
                    time.sleep(0.05 * attempt)
                    continue
                if self._lease_rejected(push_err):
                    return False, f"remote refs changed during push; lease rejected: {push_err}"
            return False, last_error
        return False, last_error

    def _default_tag(self) -> str | None:
        tags = self._git("tag", "--points-at", "HEAD", check=False).stdout.split()
        return tags[0] if len(tags) == 1 else (tags[0] if tags else None)

    def _refresh_remote_refs(self) -> tuple[bool, str]:
        r = self._git("fetch", "--prune", "origin", "+refs/heads/*:refs/remotes/origin/*", check=False)
        if r.returncode != 0:
            err = (r.stderr or r.stdout).strip()[:1000]
            # An empty newly created bare remote has no refs yet; that is a missing-branch case, not a hard failure.
            if "couldn't find remote ref" in err.lower() or "no such ref" in err.lower():
                return True, ""
            if self._remote_reachable():
                return True, ""
            return False, err or "git fetch failed"
        return True, ""

    def _remote_reachable(self) -> bool:
        r = self._git("ls-remote", "origin", check=False)
        return r.returncode == 0

    def _remote_refs(self) -> dict[str, str]:
        r = self._git("ls-remote", "origin", check=False)
        if r.returncode != 0:
            raise RepoError((r.stderr or r.stdout).strip()[:1000] or "git ls-remote failed")
        refs = {}
        for line in r.stdout.splitlines():
            if "\t" not in line:
                continue
            sha, name = line.split("\t", 1)
            refs[name] = sha
        return refs

    def _publication_decision(self, intended: str, tag_name: str | None, remote_main: str | None, remote_tag: str | None) -> tuple[str, str]:
        if tag_name and remote_tag and remote_tag != intended:
            return "abort", (f"remote tag {tag_name} already points to {remote_tag}, expected {intended}; "
                             "refusing to move a published tag")
        if remote_main == intended and (not tag_name or remote_tag == intended):
            return "done", ""
        if remote_main and remote_main != intended:
            if not self._is_ancestor(remote_main, intended):
                return "abort", (f"remote main {remote_main} is not an ancestor of local release {intended}; "
                                 "refusing to rewrite published product history")
        if tag_name:
            local_tag = self._git("rev-parse", "-q", "--verify", f"refs/tags/{tag_name}", check=False)
            if local_tag.returncode != 0:
                return "abort", f"local release tag {tag_name} is missing"
            if local_tag.stdout.strip() != intended:
                return "abort", f"local tag {tag_name} points to {local_tag.stdout.strip()}, expected {intended}"
        return "publish", ""

    def _is_ancestor(self, maybe_ancestor: str, descendant: str) -> bool:
        present = self._git("cat-file", "-e", f"{maybe_ancestor}^{{commit}}", check=False)
        if present.returncode != 0:
            return False
        r = self._git("merge-base", "--is-ancestor", maybe_ancestor, descendant, check=False)
        return r.returncode == 0

    def _publish_refs(self, intended: str, tag_name: str | None, remote_main: str | None, remote_tag: str | None) -> tuple[bool, str]:
        if remote_main != intended:
            lease = f"--force-with-lease=refs/heads/main:{remote_main or ''}"
            r = self._git("push", "origin", f"{intended}:refs/heads/main", lease, check=False)
            if r.returncode != 0:
                return False, (r.stderr or r.stdout).strip()[:1000]
        if tag_name and remote_tag != intended:
            lease = f"--force-with-lease=refs/tags/{tag_name}:"
            r = self._git("push", "origin", f"refs/tags/{tag_name}:refs/tags/{tag_name}", lease, check=False)
            if r.returncode != 0:
                return False, (r.stderr or r.stdout).strip()[:1000]
        return True, ""

    def _verify_published(self, intended: str, tag_name: str | None, remote_refs: dict[str, str], before: dict[str, str] | None = None) -> tuple[bool, str]:
        remote_main = remote_refs.get("refs/heads/main")
        if remote_main != intended:
            return False, f"push verification failed: remote main is {remote_main or 'missing'}, expected {intended}"
        if tag_name:
            remote_tag = remote_refs.get(f"refs/tags/{tag_name}")
            if remote_tag != intended:
                return False, f"push verification failed: remote tag {tag_name} is {remote_tag or 'missing'}, expected {intended}"
        if before:
            protected = {"refs/heads/main"}
            if tag_name:
                protected.add(f"refs/tags/{tag_name}")
            for ref, sha in before.items():
                if ref in protected or ref == "HEAD":
                    continue
                if remote_refs.get(ref) != sha:
                    return False, f"push verification failed: unrelated ref {ref} changed from {sha} to {remote_refs.get(ref)}"
            for ref in remote_refs:
                if ref in protected or ref == "HEAD" or ref in before:
                    continue
                return False, f"push verification failed: unexpected new remote ref {ref}"
        return True, ""

    @staticmethod
    def _lease_rejected(error: str) -> bool:
        text = (error or "").lower()
        return "stale info" in text or "force-with-lease" in text or "[rejected]" in text or "failed to push some refs" in text

    @staticmethod
    def _transient(error: str) -> bool:
        text = (error or "").lower()
        return any(token in text for token in (
            "could not read from remote", "connection timed out", "connection reset", "network is unreachable",
            "temporary failure", "unable to access", "failed to connect", "repository not found", "does not appear to be a git repository",
        ))
