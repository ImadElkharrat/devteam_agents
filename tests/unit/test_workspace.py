"""Tests for devteam.memory.workspace."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from devteam.memory.workspace import PathTraversalError, Workspace

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path / "workspaces", "run-1")


class TestIsolation:
    def test_root_location(self, ws: Workspace, tmp_path: Path) -> None:
        assert ws.root == (tmp_path / "workspaces" / "run-1").resolve()
        assert ws.root.is_dir()

    @pytest.mark.parametrize("run_id", ["../escape", "a/b", "", ".hidden", "x" * 100])
    def test_invalid_run_id(self, tmp_path: Path, run_id: str) -> None:
        with pytest.raises(PathTraversalError):
            Workspace(tmp_path, run_id, use_git=False)

    @pytest.mark.parametrize(
        "path",
        [
            "../outside.txt",
            "app/../../outside.txt",
            "..\\outside.txt",
            "/etc/passwd",
            "C:\\Windows\\win.ini",
            "C:relative.txt",
            "\\\\server\\share\\x",
            ".git/config",
            ".GIT/hooks/pre-commit",
            "",
            ".",
            "a\x00b",
        ],
    )
    def test_rejects_unsafe_paths(self, ws: Workspace, path: str) -> None:
        with pytest.raises(PathTraversalError):
            ws.write_file(path, "x")

    def test_rejects_symlink_escape(self, ws: Workspace, tmp_path: Path) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        try:
            (ws.root / "link").symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks not permitted on this system")
        with pytest.raises(PathTraversalError):
            ws.write_file("link/pwned.txt", "x")
        assert not (outside / "pwned.txt").exists()

    def test_runs_are_isolated(self, tmp_path: Path) -> None:
        a = Workspace(tmp_path, "run-a", use_git=False)
        b = Workspace(tmp_path, "run-b", use_git=False)
        a.write_file("app/main.py", "A")
        assert not b.exists("app/main.py")


class TestFiles:
    def test_write_read_list_delete(self, ws: Workspace) -> None:
        ws.write_file("app/main.py", "print('hi')\n")
        ws.write_file("README.md", "# demo\n")
        assert ws.read_file("app/main.py") == "print('hi')\n"
        assert ws.list_files() == ["README.md", "app/main.py"]
        assert len(ws.sha256("README.md")) == 64
        ws.delete_file("README.md")
        assert ws.list_files() == ["app/main.py"]

    def test_no_newline_translation(self, ws: Workspace) -> None:
        path = ws.write_file("a.txt", "x\ny\n")
        assert path.read_bytes() == b"x\ny\n"

    def test_size_limit(self, ws: Workspace) -> None:
        with pytest.raises(ValueError, match="too large"):
            ws.write_file("big.bin", b"0" * (3 * 1024 * 1024))


class TestGit:
    def test_commit_and_log(self, ws: Workspace) -> None:
        assert ws.log() == []
        ws.write_file("app/main.py", "v1\n")
        sha1 = ws.commit("developer: initial code")
        assert sha1 is not None
        assert ws.commit("nothing changed") is None

        ws.write_file("app/main.py", "v2\n")
        sha2 = ws.commit("developer: fix after tester feedback")
        assert [c.message for c in ws.log()] == [
            "developer: initial code",
            "developer: fix after tester feedback",
        ]
        diff = ws.diff(sha1, sha2)  # type: ignore[arg-type]
        assert "-v1" in diff
        assert "+v2" in diff

    def test_rollback(self, ws: Workspace) -> None:
        ws.write_file("a.py", "good\n")
        good = ws.commit("good")
        ws.write_file("a.py", "bad\n")
        ws.write_file("extra.py", "junk\n")
        ws.commit("bad")
        ws.rollback(good)  # type: ignore[arg-type]
        assert ws.read_file("a.py") == "good\n"
        assert not ws.exists("extra.py")

    def test_reopen_existing_workspace(self, ws: Workspace, tmp_path: Path) -> None:
        ws.write_file("a.py", "x\n")
        ws.commit("c1")
        again = Workspace(tmp_path / "workspaces", "run-1")
        assert len(again.log()) == 1

    def test_git_dir_hidden_from_listing(self, ws: Workspace) -> None:
        assert (ws.root / ".git").is_dir()
        assert ws.list_files() == []

    @pytest.mark.parametrize("ref", ["--output=/tmp/x", "HEAD; rm -rf /", "main..evil"])
    def test_rejects_unsafe_refs(self, ws: Workspace, ref: str) -> None:
        with pytest.raises(ValueError, match="Invalid git ref"):
            ws.diff(ref)

    def test_without_git(self, tmp_path: Path) -> None:
        ws = Workspace(tmp_path, "nogit", use_git=False)
        ws.write_file("a.py", "x")
        assert ws.commit("noop") is None
        assert ws.log() == []
        assert not (ws.root / ".git").exists()
