# Architecture

`devteam` turns one natural-language request (e.g. *"Create a student management API"*)
into a tested, audited and deployable FastAPI project, using six specialist agents
coordinated by a LangGraph orchestrator. This page gives the overview first, then the
design decisions phase by phase. The message and artifact formats are in
[protocol.md](protocol.md).

![Architecture](report/img/architecture.svg)

## 1. Components

| Layer | Module | Responsibility |
|---|---|---|
| Interfaces | `cli.py`, `server.py`, `dashboard.py` | Typer CLI with live event display, FastAPI REST API, Streamlit dashboard |
| Entry point | `pipeline.py` | Builds agents + orchestrator from settings; accepts a request or a BaxBench scenario |
| Orchestration | `orchestrator/` | LangGraph `StateGraph`, routers for the 7 backward edges, budget, events, SQLite checkpoints |
| Agents | `agents/` | Analyst, Architect, Developer, Tester, Security, DevOps (`BaseAgent`: prompt → LLM → validate → store) |
| Prompts | `agents/prompts/*.md` | One system prompt per agent + the judge rubric (never inline in Python) |
| Protocol | `protocol/` | Pydantic artifacts and message envelope, enforced invariants |
| Memory | `memory/` | SQLite store (append-only, versioned) + per-run git workspace with path-traversal protection |
| Tools | `tools/` | Static checks (ruff + AST imports), Docker test sandbox, docker build + smoke test, security scanners |
| Evaluation | `evaluation/` | 6 weighted hard metrics, traceability, LLM judge, reports, benchmark runner |
| LLM | `llm/client.py` | Provider-agnostic client (OpenAI / Anthropic / Google), structured output with validation retry, `FakeLLM` |
| Data | `datasets/`, `data/` | BaxBench FastAPI scenarios + our requests → benchmark corpus |

## 2. One run, step by step

```mermaid
flowchart LR
    U([Request]) --> AN[Analyst<br/>Specification]
    AN --> AR[Architect<br/>Design + manifest]
    AR --> DE[Developer<br/>code, static checks]
    DE --> TE[Tester<br/>tests in Docker sandbox]
    TE --> SE[Security<br/>scanners + LLM review]
    SE --> DO[DevOps<br/>docker build + /health]
    DO --> EV[Evaluator<br/>score /100 + report]
    AR -. open questions .-> AN
    DE -. design infeasible .-> AR
    TE -. code bug .-> DE
    TE -. spec gap .-> AN
    SE -. vuln in code .-> DE
    SE -. design flaw .-> AR
    DO -. build/health fails .-> DE
```

1. **Analyst** turns the request into testable requirements (`FR-NNN` with Given/When/Then), making assumptions explicit in the decision log.
2. **Architect** produces the design: layers, a file manifest, tables, the API contract, pinned dependencies, ADRs; every element traces to requirement ids.
3. **Developer** writes the manifest batch by batch; `requirements.txt` comes from the pinned dependencies, not from the LLM; ruff + import resolution run after each batch.
4. **Tester** writes tests from the acceptance criteria (not from the code), runs them in a Docker container without network, classifies each failure (`code_bug` / `test_bug` / `spec_gap`).
5. **Security** runs bandit, detect-secrets and pip-audit, then an LLM review for logic flaws; every finding gets a CWE, an OWASP category and a `scope`.
6. **DevOps** writes Dockerfile, compose, CI, Makefile, README; a real `docker build` runs and `GET /health` must answer 200.
7. **Evaluator** scores the run on six weighted dimensions and writes the report; the LLM judge is reported separately.

Every agent output is a versioned artifact in shared memory, every step is a git commit in
the run's workspace, and every loop is a logged decision, so a run can be inspected and
replayed afterwards (dashboard, `reports/runs/<run_id>/`).

## 3. Safety boundaries

| Risk | Control |
|---|---|
| Generated code escaping its folder | `Workspace.resolve()` rejects absolute paths, `..`, UNC, `.git`, symlinks outside the root; manifests validated too |
| Running untrusted code | Tests run in Docker with `--network none`, CPU/memory limits, non-root user, timeout |
| Infinite or costly loops | 3 iterations per edge, 10 loops total, token and wall-time budget → status `partial` |
| Malformed LLM output | Strict Pydantic validation + retry with the error fed back |
| Hallucinated security findings | LLM findings must cite an existing file and line, otherwise `needs_review` (non-blocking) |
| Secrets | Read from environment only; detect-secrets scans generated code; `.env` git-ignored |

---

# Design decisions by phase

Non-obvious decisions, recorded as they were made.

## Phase 1 — Protocol & memory

### Protocol (`src/devteam/protocol/`)

- **All protocol models are frozen and `extra="forbid"`.** Artifacts are immutable (§5.3): a new iteration means a new object (`model_copy(update=...)`) stored as a new version. Unknown keys are rejected so LLM hallucinated fields fail validation and trigger a retry instead of passing silently.
- **Artifact kind is a `ClassVar`**, not a field: it doesn't appear in the JSON the LLM must produce, and `ARTIFACT_MODELS` maps kind → class to deserialize from the store.
- **References are `kind@vN`** (`ArtifactRef`), e.g. `specification@v2`. Messages and decisions validate every ref they carry.
- **Requirement IDs follow `FR-NNN` / `NFR-NNN`.** Every design element (file, table, endpoint, ADR, security control) inherits `Traced.requirement_ids`, so `Design.referenced_requirement_ids()` gives the traceability set used in Phase 2 and the evaluator.
- **Business invariants live in validators**, so an inconsistent artifact cannot even be constructed:
  - `SecurityReport(verdict="pass")` is rejected if there are open HIGH/CRITICAL findings, blocking dependency CVEs or secrets.
  - LLM findings without a file *and* a line are automatically set to `needs_review` (non-blocking), as §4.5 requires.
  - Test failure classification is only allowed on failed or error tests.
  - Manifest/file paths must be relative with no `..`. This is a first barrier; the workspace enforces it again.
  - Dependencies must be pinned to an exact version.
- **Derived values are computed**, never stored as input: `TestReport.total/passed/failed`, `EvaluationReport.total_score/passed`. They are serialized for readability and dropped again when the JSON is validated back.
- **`Message` enforces §5.2 itself:** one side of every message must be `orchestrator`, so agents can't talk to each other directly. A `FEEDBACK` message needs a `reason` and a payload that validates as `FeedbackPayload` (what failed, evidence, expected change). `Message.create()` takes a Pydantic model, never a raw dict.

### Store (`src/devteam/memory/store.py`)

- Plain `sqlite3` (stdlib), not SQLAlchemy: four tables, no ORM needed, and the file can be inspected with any SQLite browser.
- **Append-only by construction:** SQLite triggers abort any `UPDATE`/`DELETE` on `artifacts`, `messages` and `decisions`. Only `runs.status` is mutable.
- Version numbers are allocated under `BEGIN IMMEDIATE`, so concurrent writers (e.g. future parallel Tester + Security) always get distinct versions. This is covered by a threaded test.
- One connection per operation, with WAL mode, so the store is safe to call from LangGraph worker threads.
- `history(run_id)` merges artifacts, messages and decisions into one chronological trace (the replayable log required by §5.2 rule 4).

### Workspace (`src/devteam/memory/workspace.py`)

- Root: `workspaces/<run_id>/`. The run id itself is validated (`[A-Za-z0-9_-]`, max 64 chars) so it can't be used for traversal.
- `resolve()` rejects absolute paths (POSIX, Windows drive, UNC), `..`, NUL bytes, the `.git` directory (case-insensitive), and resolves symlinks before checking that the target is still inside the root.
- Files are written as bytes, so Windows doesn't turn `\n` into `\r\n` (keeps git diffs and Linux containers clean). Size limit: 2 MB per file.
- Git runs through `subprocess` with no shell and a resolved executable. The author identity is passed with `-c`, and the repo-local config sets `core.autocrlf=false` and `commit.gpgsign=false`: the repo belongs to the tool, so auto-commits must not depend on the user's global git setup. Refs passed to `diff`/`rollback` are whitelisted (hex SHA or `HEAD~N`) to prevent option injection.

## Datasets (`src/devteam/datasets/`)

- **BaxBench is fetched through the Hugging Face datasets-server REST API** with the standard library, so no pandas/pyarrow dependency for ~70 rows. The URL prefix is checked before every request, and transient 5xx/network errors are retried with back-off (4xx are not).
- **Normalization happens in the Pydantic model** (`BaxBenchScenario`): CWE ids come as ints in BaxBench and as a string in AutoBaxBench, and are stored as `CWE-NNN`. Every `api_specification` must parse as an OpenAPI document with at least one path.
- **One corpus, three sources:** `build_corpus()` merges `benchmarks/requests.yaml` (our 6 requests, no ground truth) with BaxBench and AutoBaxBench (expected endpoints and CWEs as ground truth) into `BenchmarkCase` objects with unique ids (`students-api`, `baxbench-ClickCount`…). The evaluator (Phase 7) only needs this one type.
- The generated CSVs are committed in `data/` so the project works offline; `tests/unit/test_datasets.py` checks they stay valid. The only network test is marked `live` and is deselected by default (`pytest -m live` to run it).

## Phase 3 — Developer (`src/devteam/agents/developer.py`)

- **`requirements.txt` is not generated by the LLM**: it is rendered from the pinned `Design.dependencies`, so pinning cannot be hallucinated and the Developer can never add a dependency on its own.
- **Batches follow the manifest order** (5 files per LLM call). Each call gets the design, the functional requirements and only the *signatures* of files already written (`interface_summary`), not their full content, to keep the prompt small.
- **Static checks after every batch, without installing anything**: ruff restricted to "cannot run" rules (`E9,F63,F7,F82`), plus an AST import checker. Local imports must resolve to a file *and* a defined name; third-party imports must belong to a declared dependency (`DEP001`). Imports pointing to manifest files not written yet are accepted, then everything is checked again once all files exist. Failures are sent back to the LLM with the exact issue list; after `max_retries` the agent raises `DeveloperError` carrying the issues (a `DEP001` is a design gap for the orchestrator to route to the Architect in Phase 6).
- **Patch mode uses exact search/replace edits** on the files named in `ctx.extra["affected_files"]` only. Each `search` must match exactly once; a patch touching another file is rejected; a patch that breaks the static checks is rolled back before retrying.
- **Acceptance check (`tools/project_runner.py`)** installs the project in a throwaway venv with the target Python (3.11), imports `app.main:app`, starts uvicorn and probes `GET /health`. It needs the network and runs code on the host, so it is only used in the `live` test; Phase 4 moves execution to the Docker sandbox.

## Phase 5 — Security & DevOps

### Security (`agents/security.py`, `tools/security_scans.py`)

- **Scanners first, LLM second.** bandit, detect-secrets and pip-audit run deterministically; their results are passed to the LLM ("do not repeat"), which only looks for logic flaws (access control, authentication, insecure design). An LLM finding identical to a scanner finding (same file, line and CWE) is dropped.
- **Severity policy.** bandit under-rates exploitable patterns (string-built SQL is MEDIUM with LOW confidence; hard-coded passwords are LOW). Checks that detect a directly exploitable pattern (`B608` SQL, `B602`/`B605` shell, `B105-B107` passwords, `eval`/`exec`, unsafe deserialization) are raised to HIGH so they block. Checks that only flag a risky *import* (`B404`) keep bandit's rating.
- **Evidence or no block.** LLM findings must cite a file and line that exist in the workspace (paths are resolved through `Workspace`, so `../` is rejected); otherwise they become `needs_review`. Every finding has a CWE and an OWASP Top 10 2021 category (from the LLM if valid, else from a CWE→OWASP table).
- **`scope` on findings** (`code` / `design`, added to `SecurityFinding`) tells the Phase 6 router whether to send the finding to the Developer or to the Architect.
- **Test files are not scanned**: fake credentials and `assert` are normal there.
- **pip-audit** audits the exact pins (`--no-deps --disable-pip`, no installation) but needs the network and gives no severity: vulnerabilities default to MEDIUM (reported and scored, not blocking). When a scanner cannot run, a non-blocking `needs_review` marker is recorded instead of failing the audit.

### DevOps (`agents/devops.py`, `tools/docker_build.py`)

- The LLM writes 7 files; **static validation** runs before any build: multi-stage, every `FROM` is `python:3.11` (pinned wheels exist for 3.11), final `USER` is not root, `EXPOSE` present, uvicorn on `0.0.0.0` with the right entrypoint, CI has lint → test → security → build, Makefile recipes use TABs, `.dockerignore` excludes `.env`, and **every env var read by the code** (`os.environ` / `os.getenv`) is declared in `.env.example`.
- Then a **real `docker build`**, the container runs with memory/CPU limits and its port published on `127.0.0.1` only, and `GET /health` must return 200. The container is always removed; the image too unless `keep_image=True`.
- Validation problems and build/runtime logs are fed back to the LLM. After `max_retries`, `DevOpsError(stage, log)` carries the evidence for the DevOps → Developer edge (Phase 6).
- Without Docker, the files are still written but the package says `build_succeeded=False` with an explicit log, so the evaluator scores deployability accordingly instead of pretending.
- The first build on a machine can be very slow (base image + dependency download; 41 min measured here, cached afterwards), hence a 30-minute default `build_timeout`.

## Phase 6 — Orchestrator with loops (`src/devteam/orchestrator/`)

### State Machine & LangGraph Integration

- **Explicit `StateGraph` over `GraphState`**: LangGraph coordinates all specialist agents as nodes. The graph state tracks the run ID, curated context (`extra`), latest versioned artifact references (`artifacts`), iteration counters per backward edge (`iterations`), total loop count, resource budget, status, errors, and visited history.
- **Node-level state commit**: In LangGraph, conditional routing functions are read-only branching predicates that cannot commit state mutations. Therefore, node functions evaluate outcomes and update `state` (updating `status`, `iterations`, `pending_feedback`, `affected_files`, and `next_node`) directly before returning, ensuring LangGraph commits all state mutations to the channel and checkpointer.
- **Backward Edges (§3.2)**:
  1. `Architect -> Analyst`: Triggers if the specification contains unresolved open questions or ambiguity. Analyst clarifies assumptions.
  2. `Developer -> Architect`: Triggers on `DeveloperError` (e.g. missing dependency or infeasible manifest). Architect updates dependencies/ADRs.
  3. `Tester -> Developer`: Triggers on test failures classified as `CODE_BUG` or coverage shortfall. Developer enters patch mode on affected files.
  4. `Tester -> Analyst`: Triggers on test failures classified as `SPEC_GAP` (behavior not specified). Analyst adds missing requirements.
  5. `Security -> Developer`: Triggers on blocking findings with `scope == FindingScope.CODE` (e.g. SQLi / CWE-89). Developer patches vulnerable code.
  6. `Security -> Architect`: Triggers on blocking findings with `scope == FindingScope.DESIGN` (e.g. missing auth / CWE-284). Architect adds security controls.
  7. `DevOps -> Developer`: Triggers when container build or `/health` smoke test fails (`DevOpsError` or `DeploymentPackage` failure). Developer fixes entrypoint or imports.
- **Safeguards & Loop Exhaustion**:
  - `BudgetTracker` enforces per-edge caps (default 3 iterations), total loop limits (default 10 loops), token caps, and wall-time limits.
  - When a cap is exceeded, the orchestrator logs an `ESCALATION` decision in shared memory, dispatches an `ESCALATION` message, emits `LOOP_EXHAUSTED` or `BUDGET_EXCEEDED` events, transitions `status` to `RunStatus.PARTIAL`, and halts at `END` gracefully with no unhandled crashes.
- **Checkpointing (`SqliteSaver`)**:
  - Integrated with LangGraph's native SQLite checkpointer (`SqliteSaver` from `langgraph.checkpoint.sqlite`), saving full state at every node transition under `thread_id=str(run_id)`.
- **Event Streaming**:
  - `EventEmitter` dispatches structured `OrchestratorEvent`s (`RUN_STARTED`, `AGENT_STARTED`, `AGENT_FINISHED`, `FEEDBACK_SENT`, `LOOP_EXHAUSTED`, `BUDGET_EXCEEDED`, `RUN_COMPLETED`) for CLI/UI and test observability.


## Phase 7 — Evaluation (`src/devteam/evaluation/`)

- **Hard metrics only in the /100 score** (`metrics.py`, weights of plan §8.1). Each dimension comes with a `details` string saying exactly how it was measured, so a score can always be explained:
  - *Requirements coverage*: share of **functional** requirements with at least one *passing* test (traceability matrix). NFRs are not counted: most are not testable by a unit test.
  - *Test health*: half pass rate, half coverage relative to the target (capped).
  - *Code quality*: ruff issue density (5 points per issue per 100 LOC). `B008` is ignored because `Depends(...)` defaults are the idiomatic FastAPI style; line length follows the project (100). Code that cannot run (undefined names, syntax) is capped at 40. Duplication and mypy are not measured (documented limitation).
  - *Security*: 100 minus penalties per **open** finding (critical 40, high 25, medium 10, low 3), half for dependency CVEs, 25 per secret.
  - *Deployability*: build 40 + healthy container 40 + valid CI workflow 20 (same checker as the DevOps agent).
  - *Documentation & consistency*: README 30 + API contract vs **routes actually declared in the code** 50 (AST: `@router.get(...)` with `APIRouter(prefix=...)`, path params normalized; Jaccard similarity) + manifest files present 20. Prefixes passed to `include_router(prefix=...)` are not resolved.
- **LLM judge reported separately** (`judge.py`): fixed rubric in `prompts/judge_system.md` (4 criteria, 1-5 with anchors, evidence required). A verdict must grade every criterion exactly once. The judge never changes the /100 score; if it fails, the evaluation still completes. `JUDGE_PROVIDER` / `JUDGE_MODEL` select another model, and the report warns when judge and generators are the same model (self-preference bias).
- **Loop history** comes from the orchestrator state when available, otherwise it is rebuilt from the `LOOP_TRIGGER` decisions in the store, so a report can be regenerated later from the database alone.
- **Evaluator backward edge**: `recommend_route()` maps the weakest dimension to the agent owning it (`DIMENSION_OWNERS`). It is not wired into the graph yet: the orchestrator can call it after DevOps.
- **Reports** go to `reports/runs/<run_id>/evaluation_report.{md,json}` (git-ignored), never into the generated project.
- **Benchmark** (`benchmark.py`, `scripts/run_benchmark.py`): the pipeline is injected, so the runner is tested with a fake pipeline. The real one (`make_pipeline`) gives each agent its own `LLMClient` to count tokens per agent. A crashed run is recorded as failed (score `None`) and the benchmark continues. *Success* = pipeline completed **and** score ≥ threshold. Outputs: `summary.md` (comparison table: mean ± std, success rate, judge, loops, tokens, duration, mean per dimension), `results.csv`, `results.json`.

## Phase 8 — Interface & polish (`cli.py`, `server.py`, `dashboard.py`, `pipeline.py`)

- **Unified Pipeline Factory (`pipeline.py`)**:
  - Encapsulates resolving requests and BaxBench scenarios (`resolve_baxbench_scenario()`), preparing specialist agents, memory, and LangGraph orchestrator instances.
  - Allows CLI, FastAPI REST service, Streamlit UI, and unit tests to execute runs consistently with identical behavior and safeguards.
- **Typer CLI (`cli.py`)**:
  - `devteam run [REQUEST]`: Supports natural language requests and `--baxbench-id <task_id>` lookups from `baxbench_fastapi_scenarios.csv`.
  - Live visual demo output powered by `rich`: real-time event streaming (`RUN_STARTED`, `AGENT_STARTED`, `AGENT_FINISHED`), backward-loop alerts with failure details (`FEEDBACK_SENT`), escalation notices (`LOOP_EXHAUSTED`, `BUDGET_EXCEEDED`), artifact summary tables, and optional automated quality evaluation tables.
  - `--human-review`: Pauses execution at LangGraph interrupt points (after Analyst and Architect), prints artifact summaries, prompts the operator interactively (`[y/n]`), and resumes upon approval.
  - `devteam benchmark`: CLI command wrapping the benchmark runner over requests and BaxBench scenarios with repeated iterations.
  - `devteam serve`: Launches the FastAPI server via uvicorn.
  - `devteam dashboard`: Launches the visual Streamlit dashboard.
- **FastAPI REST API (`server.py`)**:
  - Endpoints: `GET /health`, `POST /runs`, `GET /runs`, `GET /runs/{run_id}`, `GET /runs/{run_id}/artifacts`, `GET /runs/{run_id}/artifacts/{kind}`, `GET /runs/{run_id}/events`, `POST /runs/{run_id}/approve`.
  - Runs background thread execution workers while keeping run status synced with `MemoryStore`.
- **Streamlit Visual Studio (`dashboard.py`)**:
  - Multi-panel UI providing run inspection, launch interface (custom query or BaxBench scenario picker), live stage progress indicators, backward-edge loop graphs, interactive artifact viewers (with code syntax highlighting), and the complete agent decision log.

## Phase 9 — Real executions (`scripts/replay_demo.py`, `scripts/capture_screenshots.py`)

- **Replay = the real system with recorded LLM answers.** Without an API key, `replay_demo.py` runs the real orchestrator, the six agents, the Docker sandbox, the scanners, `docker build` + `/health` and the evaluator; only each agent's LLM is a `FakeLLM` primed with the answers in `tests/fixtures/llm_recordings/`. `--with-loop` injects a real bug (400 instead of 409 on a duplicate email) to exercise the tester → developer edge. This validates the mechanics, not LLM quality.
- **Bugs found only by real runs** (all unit tests were green, because they mock Docker and the UI):
  - Test sandbox: the non-root user could not write `.coverage` in root-owned `/app`; pytest-cov crashed after all tests passed, coverage read 0 % and triggered a useless loop. Fixed with `COVERAGE_FILE=/tmp/.coverage`.
  - Developer patch mode checked the Tester's files too (`import pytest` → `DEP001`), so every correct patch was rejected. The Developer now checks only application files (`code_files()`).
  - pip-audit lists the same advisory several times; it is now counted once.
  - Dashboard read field names that do not exist in the protocol (artifact viewer, decision log, loops tab); CLI feedback panel showed `UNKNOWN ➔ UNKNOWN`. Both aligned with the real models/events.
- Each fix has a regression test.
