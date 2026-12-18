"""Per-product git repository. Issues are files under issues/ (ASSUMPTION: no remote issue API is documented).
Commit messages carry trailers for traceability. Commit hashes come from git itself, never fabricated."""
import subprocess
from datetime import datetime, timezone
from pathlib import Path

RESERVED = (".git",)


class RepoError(Exception):
    pass


class ProductRepo:
    def __init__(self, path: str, remote: str = ""):
        self.path, self.remote = Path(path), remote

    def _git(self, *args, check=True):
        r = subprocess.run(["git", "-c", "user.name=delivery-harness", "-c", "user.email=harness@localhost", *args],
                           cwd=self.path, capture_output=True, text=True)
        if check and r.returncode != 0:
            raise RepoError(f"git {args[0]} failed: {r.stderr.strip()[:300]}")
        return r

    def init(self):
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
        self._git("tag", "-f", name)

    def push(self) -> tuple[bool, str]:
        """Returns (ok, error). Caller decides about retry; a failed push must fail the release, never be hidden."""
        if not self.remote:
            return False, "no remote configured"
        r = self._git("push", "-q", "origin", "main", "--tags", "--force-with-lease", check=False)
        return r.returncode == 0, r.stderr.strip()[:300]
