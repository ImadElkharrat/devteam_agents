"""Golden tests for the Developer agent using recorded LLM responses."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from devteam.agents.base import AgentContext
from devteam.agents.developer import (
    DeveloperAgent,
    DeveloperError,
    FilePatch,
    SearchReplace,
    apply_patch,
    plan_batches,
    render_requirements,
)
from devteam.config import LLMConfig, LLMProvider
from devteam.llm.client import FakeLLM, LLMClient
from devteam.memory.store import MemoryStore
from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import CodeBundle, Design, FileAction, Specification
from devteam.protocol.messages import AgentName

if TYPE_CHECKING:
    from uuid import UUID

FIXTURES = Path(__file__).parent.parent / "fixtures" / "llm_recordings"
BATCH = 5


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


GENERATED: dict[str, str] = _fixture("developer_students_api.json")["files"]


@pytest.fixture
def design() -> Design:
    return Design.model_validate(_fixture("architect_students_api.json"))


@pytest.fixture
def setup(tmp_path: Path, design: Design) -> tuple[MemoryStore, UUID, Path]:
    store = MemoryStore(tmp_path / "mem.db")
    run_id = store.create_run("Create a student management API")
    store.put_artifact(
        run_id,
        Specification.model_validate(_fixture("analyst_students_api.json")),
        AgentName.ANALYST,
    )
    store.put_artifact(run_id, design, AgentName.ARCHITECT)
    return store, run_id, tmp_path / "workspaces"


def batch_responses(design: Design, files: dict[str, str] | None = None) -> list[dict]:
    """One recorded LLM answer per batch, following the agent's batch plan."""
    files = files or GENERATED
    return [
        {"files": [{"path": p, "content": files[p]} for p in batch]}
        for batch in plan_batches(design.file_manifest, BATCH)
    ]


def make_agent(
    store: MemoryStore, ws_dir: Path, responses: list, retries: int = 2
) -> DeveloperAgent:
    client = LLMClient(LLMConfig(provider=LLMProvider.FAKE, max_retries=retries))
    client.model = FakeLLM(responses=responses)
    return DeveloperAgent(client, store, ws_dir, batch_size=BATCH)


def generate(setup: tuple, design: Design) -> tuple[DeveloperAgent, Workspace]:
    store, run_id, ws_dir = setup
    agent = make_agent(store, ws_dir, batch_responses(design))
    agent.run(AgentContext(run_id=run_id))
    return agent, Workspace(ws_dir, run_id)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_requirements_pinned_and_sorted(self, design: Design) -> None:
        text = render_requirements(design)
        lines = text.splitlines()
        assert lines == sorted(lines, key=str.lower)
        assert "fastapi==0.115.0" in lines
        assert all("==" in line for line in lines)

    def test_requirements_need_dependencies(self, design: Design) -> None:
        with pytest.raises(ValueError, match="no dependencies"):
            render_requirements(design.model_copy(update={"dependencies": []}))

    def test_plan_batches(self, design: Design) -> None:
        batches = plan_batches(design.file_manifest, 5)
        flat = [p for b in batches for p in b]
        assert "requirements.txt" not in flat
        assert len(flat) == 16
        assert [len(b) for b in batches] == [5, 5, 5, 1]
        with pytest.raises(ValueError, match="batch_size"):
            plan_batches(design.file_manifest, 0)

    def test_apply_patch(self) -> None:
        src = "a = 1\nb = 2\n"
        patch = FilePatch(path="x.py", edits=[SearchReplace(search="b = 2", replace="b = 3")])
        assert apply_patch(src, patch) == "a = 1\nb = 3\n"
        assert apply_patch(src, FilePatch(path="x.py", content="new\n")) == "new\n"

    @pytest.mark.parametrize(
        ("patch", "error"),
        [
            (FilePatch(path="x.py", edits=[SearchReplace(search="zzz", replace="")]), "0 times"),
            (FilePatch(path="x.py", edits=[SearchReplace(search="= ", replace="")]), "2 times"),
            (FilePatch(path="x.py"), "no edits"),
            (
                FilePatch(path="x.py", content="c", edits=[SearchReplace(search="a", replace="")]),
                "not both",
            ),
        ],
    )
    def test_apply_patch_errors(self, patch: FilePatch, error: str) -> None:
        with pytest.raises(ValueError, match=error):
            apply_patch("a = 1\nb = 2\n", patch)


# ---------------------------------------------------------------------------
# Generation mode
# ---------------------------------------------------------------------------


class TestGeneration:
    def test_generates_manifest_files(self, setup: tuple, design: Design) -> None:
        store, run_id, ws_dir = setup
        agent = make_agent(store, ws_dir, batch_responses(design))
        result = agent.run(AgentContext(run_id=run_id))

        ws = Workspace(ws_dir, run_id)
        manifest = sorted(f.path for f in design.file_manifest)
        assert ws.list_files() == manifest
        assert ws.read_file("requirements.txt") == render_requirements(design)
        assert ws.read_file("app/main.py") == GENERATED["app/main.py"]

        bundle = result.artifact
        assert isinstance(bundle, CodeBundle)
        assert sorted(f.path for f in bundle.files) == manifest
        assert all(f.action == FileAction.CREATE for f in bundle.files)
        assert all(f.sha256 == ws.sha256(f.path) for f in bundle.files)
        assert not bundle.patch_mode
        assert bundle.commit_sha == ws.head()
        assert str(result.artifact_ref) == "code_bundle@v1"
        assert store.latest(run_id, CodeBundle) == bundle

    def test_one_llm_call_per_batch(self, setup: tuple, design: Design) -> None:
        store, run_id, ws_dir = setup
        agent = make_agent(store, ws_dir, batch_responses(design))
        agent.run(AgentContext(run_id=run_id))
        assert agent.llm.model.call_count == 4  # type: ignore[attr-defined]

    def test_commit_and_decision(self, setup: tuple, design: Design) -> None:
        store, run_id, _ = setup
        _, ws = generate(setup, design)
        assert [c.message for c in ws.log()] == ["developer: generate 17 files"]
        decisions = store.get_decisions(run_id, agent=AgentName.DEVELOPER)
        assert len(decisions) == 1
        assert decisions[0].artifact_refs == ["code_bundle@v1"]

    def test_fixes_batch_after_static_check_failure(self, setup: tuple, design: Design) -> None:
        store, run_id, ws_dir = setup
        responses = batch_responses(design)
        broken = json.loads(json.dumps(responses[0]))
        broken["files"][1]["content"] += "\nprint(undefined_variable)\n"  # app/main.py
        agent = make_agent(store, ws_dir, [broken, *responses])
        agent.run(AgentContext(run_id=run_id))

        assert agent.llm.model.call_count == 5  # type: ignore[attr-defined]
        assert "undefined_variable" not in Workspace(ws_dir, run_id).read_file("app/main.py")

    def test_retries_when_files_do_not_match_batch(self, setup: tuple, design: Design) -> None:
        store, run_id, ws_dir = setup
        responses = batch_responses(design)
        wrong = {"files": [{"path": "app/evil.py", "content": "x = 1\n"}]}
        agent = make_agent(store, ws_dir, [wrong, *responses])
        agent.run(AgentContext(run_id=run_id))
        assert not Workspace(ws_dir, run_id).exists("app/evil.py")

    def test_gives_up_with_evidence(self, setup: tuple, design: Design) -> None:
        store, run_id, ws_dir = setup
        broken = batch_responses(design)[0]
        broken["files"][1]["content"] = "import requests\n"
        agent = make_agent(store, ws_dir, [broken], retries=1)
        with pytest.raises(DeveloperError) as exc_info:
            agent.run(AgentContext(run_id=run_id))
        assert [i.code for i in exc_info.value.issues] == ["DEP001"]
        assert store.latest(run_id, CodeBundle) is None

    def test_path_traversal_rejected(self, setup: tuple, design: Design) -> None:
        store, run_id, ws_dir = setup
        evil = batch_responses(design)[0]
        evil["files"][0]["path"] = "../../escape.py"
        agent = make_agent(store, ws_dir, [evil], retries=0)
        with pytest.raises(DeveloperError, match="PATH"):
            agent.run(AgentContext(run_id=run_id))
        assert not (ws_dir.parent / "escape.py").exists()

    def test_cross_batch_name_error_is_fixed(self, setup: tuple, design: Design) -> None:
        """main.py (batch 1) imports a name that the last batch never defines."""
        store, run_id, ws_dir = setup
        files = dict(GENERATED)
        files["app/main.py"] = files["app/main.py"].replace(
            "from app.routers import health, students",
            "from app.routers import health, students\nfrom app.auth import missing_helper",
        )
        responses = batch_responses(design, files)
        fix = {"files": [{"path": "app/main.py", "content": GENERATED["app/main.py"]}]}
        agent = make_agent(store, ws_dir, [*responses, fix])
        agent.run(AgentContext(run_id=run_id))
        assert "missing_helper" not in Workspace(ws_dir, run_id).read_file("app/main.py")

    def test_requires_design(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "m.db")
        run_id = store.create_run("x")
        agent = make_agent(store, tmp_path / "w", [])
        with pytest.raises(ValueError, match="No Design"):
            agent.run(AgentContext(run_id=run_id))

    def test_prompt_contains_design_and_requirements(self, setup: tuple) -> None:
        store, run_id, ws_dir = setup
        prompt = make_agent(store, ws_dir, [])._build_user_prompt(AgentContext(run_id=run_id))
        assert "## Design" in prompt
        assert "FR-001" in prompt


# ---------------------------------------------------------------------------
# Patch mode
# ---------------------------------------------------------------------------

FIX_PATCH = {
    "summary": "Return 409 instead of 400 on duplicate email",
    "patches": [
        {
            "path": "app/routers/students.py",
            "edits": [
                {
                    "search": "status_code=status.HTTP_400_BAD_REQUEST",
                    "replace": "status_code=status.HTTP_409_CONFLICT",
                },
            ],
        },
    ],
}


def _inject_bug(ws: Workspace) -> None:
    text = ws.read_file("app/routers/students.py").replace(
        "status_code=status.HTTP_409_CONFLICT",
        "status_code=status.HTTP_400_BAD_REQUEST",
    )
    ws.write_file("app/routers/students.py", text)
    ws.commit("bug")


def _patch_ctx(run_id: UUID, files: list[str]) -> AgentContext:
    return AgentContext(
        run_id=run_id,
        feedback="test_duplicate_email expected 409, got 400",
        extra={"affected_files": files, "iteration": 1},
    )


class TestPatchMode:
    def test_patches_only_affected_file(self, setup: tuple, design: Design) -> None:
        store, run_id, ws_dir = setup
        _, ws = generate(setup, design)
        _inject_bug(ws)
        before = {p: ws.read_file(p) for p in ws.list_files()}

        agent = make_agent(store, ws_dir, [FIX_PATCH])
        result = agent.run(_patch_ctx(run_id, ["app/routers/students.py"]))

        bundle = result.artifact
        assert isinstance(bundle, CodeBundle)
        assert bundle.patch_mode
        assert [(f.path, f.action) for f in bundle.files] == [
            ("app/routers/students.py", FileAction.MODIFY),
        ]
        assert "HTTP_409_CONFLICT" in ws.read_file("app/routers/students.py")
        changed = [p for p in before if ws.read_file(p) != before[p]]
        assert changed == ["app/routers/students.py"]
        assert str(result.artifact_ref) == "code_bundle@v2"
        assert ws.log()[-1].message.startswith("developer: patch iteration 1")
        diff = ws.diff("HEAD~1").splitlines()
        assert any(line.startswith("-") and "HTTP_400" in line for line in diff)
        assert any(line.startswith("+") and "HTTP_409" in line for line in diff)

    def test_patch_ignores_tester_files(self, setup: tuple, design: Design) -> None:
        """Regression (found by a real replay): tests import pytest, which is not a
        design dependency; checking them made every correct patch fail with DEP001."""
        store, run_id, ws_dir = setup
        _, ws = generate(setup, design)
        ws.write_file("tests/conftest.py", "import pytest\nfrom app.main import app\n")
        ws.write_file("tests/test_students.py", "import pytest\n\n\ndef test_x():\n    pass\n")
        _inject_bug(ws)
        agent = make_agent(store, ws_dir, [FIX_PATCH], retries=0)
        bundle = agent.run(_patch_ctx(run_id, ["app/routers/students.py"])).artifact
        assert isinstance(bundle, CodeBundle)
        assert bundle.patch_mode

    def test_rejects_patch_on_other_file(self, setup: tuple, design: Design) -> None:
        store, run_id, ws_dir = setup
        _, ws = generate(setup, design)
        _inject_bug(ws)
        sneaky = {
            "summary": "x",
            "patches": [{"path": "app/auth.py", "content": "def require_api_key():\n    pass\n"}],
        }
        agent = make_agent(store, ws_dir, [sneaky, FIX_PATCH])
        agent.run(_patch_ctx(run_id, ["app/routers/students.py"]))
        assert ws.read_file("app/auth.py") == GENERATED["app/auth.py"]

    def test_rolls_back_patch_that_breaks_code(self, setup: tuple, design: Design) -> None:
        store, run_id, ws_dir = setup
        _, ws = generate(setup, design)
        _inject_bug(ws)
        breaking = {
            "summary": "x",
            "patches": [
                {
                    "path": "app/routers/students.py",
                    "edits": [{"search": "from app.auth import require_api_key", "replace": ""}],
                },
            ],
        }
        agent = make_agent(store, ws_dir, [breaking], retries=0)
        with pytest.raises(DeveloperError) as exc_info:
            agent.run(_patch_ctx(run_id, ["app/routers/students.py"]))
        assert "F821" in {i.code for i in exc_info.value.issues}
        assert "from app.auth import require_api_key" in ws.read_file("app/routers/students.py")

    @pytest.mark.parametrize(
        ("files", "error"),
        [
            (["../outside.py"], "Parent traversal"),
            (["app/nope.py"], "does not exist"),
            (["requirements.txt"], "derived from the design"),
        ],
    )
    def test_invalid_targets(self, setup: tuple, design: Design, files: list, error: str) -> None:
        store, run_id, ws_dir = setup
        generate(setup, design)
        agent = make_agent(store, ws_dir, [FIX_PATCH])
        with pytest.raises(ValueError, match=error):
            agent.run(_patch_ctx(run_id, files))

    def test_noop_patch_rejected(self, setup: tuple, design: Design) -> None:
        store, run_id, ws_dir = setup
        _, ws = generate(setup, design)
        noop = {
            "summary": "nothing",
            "patches": [
                {
                    "path": "app/auth.py",
                    "content": ws.read_file("app/auth.py"),
                },
            ],
        }
        agent = make_agent(store, ws_dir, [noop])
        with pytest.raises(ValueError, match="changed nothing"):
            agent.run(_patch_ctx(run_id, ["app/auth.py"]))


# ---------------------------------------------------------------------------
# Acceptance: the generated project installs and starts (network + Python 3.11)
# ---------------------------------------------------------------------------


def _python311() -> str:
    """Target interpreter of generated projects (falls back to the current one)."""
    import shutil  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    launcher = shutil.which("py") or shutil.which("python3.11")
    if launcher:
        is_py_launcher = Path(launcher).stem.lower() == "py"
        args = [launcher, "-3.11"] if is_py_launcher else [launcher]
        found = subprocess.run(  # noqa: S603
            [*args, "-c", "import sys; print(sys.executable)"],
            capture_output=True,
            text=True,
            check=False,
        )
        if found.returncode == 0:
            return found.stdout.strip()
    return sys.executable


@pytest.mark.live
def test_generated_project_installs_and_starts(setup: tuple, design: Design) -> None:
    from devteam.tools.project_runner import smoke_test  # noqa: PLC0415

    _, ws = generate(setup, design)
    result = smoke_test(ws, python=_python311())
    assert result.ok, result.log
