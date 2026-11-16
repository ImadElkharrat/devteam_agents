"""Filesystem workspace for a generated project: ``workspaces/<run_id>/`` (plan §6).

* Every path is resolved against the workspace root; anything escaping it
  (absolute paths, ``..``, symlinks pointing outside, the ``.git`` dir) is rejected.
* The workspace is a local git repository; agents commit after each step,
  which gives diffs between iterations and rollback for free.
"""

import hashlib
import re
import shutil
import subprocess
from pathlib import Path, PurePosixPath, PureWindowsPath
from uuid import UUID

from pydantic import BaseModel

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_GIT_AUTHOR = ("devteam-agent", "devteam-agent@localhost")
MAX_FILE_BYTES = 2 * 1024 * 1024


class PathTraversalError(ValueError):
    """Raised when a path would resolve outside the workspace."""


class GitError(RuntimeError):
    """Raised when a git command fails."""


class CommitInfo(BaseModel):
    sha: str
    message: str


class Workspace:
    """Sandboxed directory holding one run's generated project."""

    def __init__(self, base_dir: Path | str, run_id: UUID | str, *, use_git: bool = True) -> None:
        run_id_str = str(run_id)
        if not _RUN_ID_RE.match(run_id_str):
            raise PathTraversalError(f"Invalid run id for a workspace: {run_id_str!r}")
        self.run_id = run_id_str
        self.root = (Path(base_dir) / run_id_str).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.use_git = use_git
        if use_git:
            self._init_git()

    # ---- path safety ------------------------------------------------------

    def resolve(self, relative_path: str | Path) -> Path:
        """Return the absolute path for ``relative_path`` or raise ``PathTraversalError``."""
        raw = str(relative_path)
        if not raw or raw.strip() != raw or "\x00" in raw:
            raise PathTraversalError(f"Invalid path: {raw!r}")
        win, posix = PureWindowsPath(raw), PurePosixPath(raw.replace("\\", "/"))
        if win.is_absolute() or win.drive or win.root or posix.is_absolute():
            raise PathTraversalError(f"Absolute paths are not allowed: {raw!r}")
        if ".." in posix.parts:
            raise PathTraversalError(f"Parent traversal is not allowed: {raw!r}")
        if posix.parts and posix.parts[0].lower() == ".git":
            raise PathTraversalError(f"The .git directory is off-limits: {raw!r}")

        target = (self.root / posix).resolve()  # follows symlinks
        if not target.is_relative_to(self.root) or target == self.root:
            raise PathTraversalError(f"Path escapes the workspace: {raw!r}")
        return target

    def relative(self, absolute: Path) -> str:
        return absolute.resolve().relative_to(self.root).as_posix()

    # ---- file operations ----------------------------------------------------

    def write_file(self, relative_path: str | Path, content: str | bytes) -> Path:
        data = content.encode("utf-8") if isinstance(content, str) else content
        if len(data) > MAX_FILE_BYTES:
            raise ValueError(f"File too large ({len(data)} bytes): {relative_path}")
        target = self.resolve(relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)  # bytes → no newline translation on Windows
        return target

    def read_file(self, relative_path: str | Path) -> str:
        return self.resolve(relative_path).read_bytes().decode("utf-8")

    def exists(self, relative_path: str | Path) -> bool:
        return self.resolve(relative_path).is_file()

    def delete_file(self, relative_path: str | Path) -> None:
        self.resolve(relative_path).unlink()

    def sha256(self, relative_path: str | Path) -> str:
        return hashlib.sha256(self.resolve(relative_path).read_bytes()).hexdigest()

    def list_files(self) -> list[str]:
        """All files in the workspace (POSIX relative paths), excluding ``.git``."""
        return sorted(
            p.relative_to(self.root).as_posix()
            for p in self.root.rglob("*")
            if p.is_file() and ".git" not in p.relative_to(self.root).parts
        )

    # ---- git ----------------------------------------------------------------

    def _git(self, *args: str, check: bool = True) -> str:
        git = shutil.which("git")
        if git is None:
            raise GitError("git executable not found on PATH")
        name, email = _GIT_AUTHOR
        result = subprocess.run(  # noqa: S603 - fixed executable, no shell
            [git, "-c", f"user.name={name}", "-c", f"user.email={email}", *args],
            cwd=self.root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if check and result.returncode != 0:
            raise GitError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
        return result.stdout

    def _init_git(self) -> None:
        if (self.root / ".git").exists():
            return
        self._git("init", "--quiet", "--initial-branch=main")
        # Repo-local settings for this tool-owned repo: deterministic line endings and
        # auto-commits that do not depend on the user's global signing setup.
        self._git("config", "core.autocrlf", "false")
        self._git("config", "commit.gpgsign", "false")

    def commit(self, message: str) -> str | None:
        """Stage everything and commit. Returns the new SHA, or ``None`` if nothing changed."""
        if not self.use_git:
            return None
        self._git("add", "--all")
        if not self._git("status", "--porcelain").strip():
            return None
        self._git("commit", "--quiet", "-m", message)
        return self.head()

    def head(self) -> str | None:
        if not self.use_git:
            return None
        out = self._git("rev-parse", "HEAD", check=False).strip()
        return out if re.fullmatch(r"[0-9a-f]{40}", out) else None

    def log(self) -> list[CommitInfo]:
        """Commits, oldest first."""
        if not self.use_git or self.head() is None:
            return []
        out = self._git("log", "--reverse", "--format=%H%x1f%s")
        return [
            CommitInfo(sha=sha, message=msg)
            for sha, msg in (line.split("\x1f", 1) for line in out.splitlines() if line)
        ]

    def diff(self, from_ref: str, to_ref: str = "HEAD") -> str:
        for ref in (from_ref, to_ref):
            if not re.fullmatch(r"[0-9a-fA-F]{4,40}|HEAD(~\d+)?", ref):
                raise ValueError(f"Invalid git ref: {ref!r}")
        return self._git("diff", from_ref, to_ref)

    def rollback(self, ref: str) -> None:
        """Hard-reset the workspace to a previous commit."""
        if not re.fullmatch(r"[0-9a-fA-F]{4,40}|HEAD(~\d+)?", ref):
            raise ValueError(f"Invalid git ref: {ref!r}")
        self._git("reset", "--hard", "--quiet", ref)
        self._git("clean", "-fdq")
