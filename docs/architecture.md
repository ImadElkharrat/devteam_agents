# Architecture notes

Living document: non-obvious decisions, recorded as they are made (see `IMPLEMENTATION_PLAN.md` for the full design).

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
