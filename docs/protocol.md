# Inter-agent protocol

How the agents of `devteam` exchange data. The source of truth is the code in
[`src/devteam/protocol/`](../src/devteam/protocol/); this page explains it.

## 1. Principles

1. **Typed, never raw dicts.** Every piece of data passed between agents is a Pydantic v2
   model. Models are **frozen** (immutable) and **strict** (`extra="forbid"`): a field the
   LLM invents makes validation fail, which triggers a retry with the error fed back.
2. **Hub and spoke.** Agents never call each other. Every message has the orchestrator on
   one side. This is enforced by the `Message` model itself, not by convention.
3. **Append-only memory.** Artifacts, messages and decisions are never updated or deleted
   (SQLite triggers reject it). A correction produces a **new version**.
4. **Evidence for feedback.** A message sending work back must say what failed, show the
   evidence and state the expected change.

```mermaid
flowchart LR
    O((Orchestrator))
    A[Analyst] <--> O
    R[Architect] <--> O
    D[Developer] <--> O
    T[Tester] <--> O
    S[Security] <--> O
    V[DevOps] <--> O
    O <--> M[(Shared memory<br/>SQLite + workspace)]
```

## 2. Message envelope (`protocol/messages.py`)

| Field | Type | Meaning |
|---|---|---|
| `id` | UUID | Unique message id |
| `run_id` | UUID | Run the message belongs to |
| `timestamp` | datetime (UTC) | Naive datetimes are converted to UTC |
| `sender` / `recipient` | `AgentName` | `orchestrator`, `analyst`, `architect`, `developer`, `tester`, `security`, `devops`, `evaluator` |
| `type` | `MessageType` | `task`, `result`, `feedback`, `question`, `escalation` |
| `iteration` | int ≥ 0 | Loop counter of the edge this message belongs to |
| `payload` | dict | Serialized Pydantic model (built with `Message.create(payload=model)`) |
| `artifact_refs` | list[str] | Artifact versions involved, e.g. `["code_bundle@v2"]` |
| `reason` | str \| None | Why the message was sent (mandatory for `feedback`) |
| `severity` | `info` \| `warning` \| `blocking` \| None | Urgency |

**Validation rules** (a message breaking them cannot be constructed):

| Rule | Error |
|---|---|
| `sender != recipient` | "sender and recipient must differ" |
| one side is `orchestrator` | "agents never message each other directly" |
| `feedback` has a `reason` | "FEEDBACK messages require a reason" |
| `feedback` payload is a valid `FeedbackPayload` | Pydantic validation error |
| every `artifact_refs` entry matches `kind@vN` | "Invalid artifact reference" |

### FeedbackPayload

```python
class FeedbackPayload:
    what_failed: str          # "2 tests failed"
    evidence: str             # pytest trace, scanner finding, build log...
    expected_change: str      # "return 409 on duplicate email"
    affected_files: list[str] # files the Developer may patch
    requirement_ids: list[str]
```

### Decision log entry

`Decision(run_id, agent, category, summary, rationale, artifact_refs, timestamp)` with
`category` in `assumption`, `design`, `rejected_option`, `loop_trigger`, `escalation`,
`other`. The orchestrator logs one `loop_trigger` decision per backward edge taken
(`"Feedback sent to developer (tester->developer #1): ..."`); the evaluator rebuilds the
loop history from them.

## 3. Artifacts (`protocol/artifacts.py`)

Each artifact has a `kind` and is stored as an immutable version `kind@vN`.

| Kind | Produced by | Main content | Built-in invariants |
|---|---|---|---|
| `user_request` | orchestrator | request text, clarifications | non-empty, ≤ 10 000 chars |
| `specification` | Analyst | actors, functional requirements `FR-NNN` (priority, Given/When/Then criteria), NFRs `NFR-NNN`, entities, assumptions, out of scope, open questions | ≥ 1 FR, every FR has ≥ 1 acceptance criterion, unique ids |
| `design` | Architect | layers, **file manifest**, tables, API contract, pinned dependencies, ADRs, security controls | every element traces `requirement_ids`, relative paths without `..`, dependencies pinned (`==`), unique endpoints/paths |
| `code_bundle` | Developer | files written (`create`/`modify`/`delete` + sha256), entrypoint, commit SHA, `patch_mode` | sha256 required unless deleted, safe relative paths |
| `test_report` | Tester | per-test results with requirement ids and failure classification (`code_bug` / `test_bug` / `spec_gap`), coverage | classification only on failed tests; counts computed |
| `security_report` | Security | findings (severity, CWE, OWASP, file/line, status, **scope** `code`/`design`), dependency CVEs, secrets, verdict | verdict `pass` impossible with an open HIGH/CRITICAL finding, blocking CVE or secret; LLM finding without file/line → `needs_review` |
| `deployment_package` | DevOps | files, image tag, build result + log, smoke test, CI path | smoke test cannot pass if the build failed |
| `evaluation_report` | Evaluator | 6 weighted dimensions, judge scores, traceability matrix, loop history, process metrics | total score and pass/fail computed |

### Versioning

```
specification@v1 ──(Architect: ambiguous)──▶ specification@v2
code_bundle@v1  ──(Tester: 2 failures)────▶ code_bundle@v2 (patch_mode=True)
```

`MemoryStore.put_artifact()` allocates the next version under a write lock, so concurrent
writers never get the same number. `get_latest(kind)` returns the newest one; every older
version stays readable, so the report can show what changed between iterations. The
generated code itself is also versioned: the workspace is a git repository and each agent
step is a commit.

## 4. Backward edges

| Edge | Trigger | Payload highlights |
|---|---|---|
| `architect->analyst` | open questions / contradictions in the spec | questions to resolve |
| `developer->architect` | `DeveloperError` after all fix attempts (e.g. `DEP001` undeclared dependency) | static-check issues |
| `tester->developer` | failures classified `code_bug`, or coverage below target | failing tests + traces, affected files |
| `tester->analyst` | failures classified `spec_gap` | behavior not specified |
| `security->developer` | blocking finding with `scope=code` | finding, CWE/OWASP, file:line, remediation |
| `security->architect` | blocking finding with `scope=design` | threat + required control |
| `devops->developer` | `DevOpsError` (build or runtime) | build log / container log |

Each edge is capped (default 3 iterations, 10 loops in total, plus token and wall-time
budgets). When a cap is reached the orchestrator sends an `escalation` message, logs an
`escalation` decision and ends the run with status `partial`.

## 5. Example: one loop, end to end

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant T as Tester
    participant D as Developer
    participant M as Memory
    O->>T: TASK (code_bundle@v1)
    T->>M: put test_report@v1 (2 failed, code_bug)
    T-->>O: RESULT
    O->>M: decision loop_trigger "tester->developer #1"
    O->>D: FEEDBACK reason="2 tests failed" payload=FeedbackPayload(affected_files=[app/routers/students.py])
    D->>M: put code_bundle@v2 (patch_mode, 1 file modified) + git commit
    D-->>O: RESULT
    O->>T: TASK (code_bundle@v2)
    T->>M: put test_report@v2 (all passed)
```

## 6. Agent-internal LLM schemas

Some models are **not** inter-agent artifacts but the shape an agent asks its LLM to
answer in. They are validated the same way (strict Pydantic, retry on error):

| Agent | Schema | Content |
|---|---|---|
| Developer | `GeneratedBatch`, `PatchSet` | full files of a batch; search/replace edits |
| Tester | `GeneratedTestSuite`, `FailureClassifications` | test files; one classification per failure |
| Security | `SecurityReview` | logic findings with file/line |
| DevOps | `DeploymentFiles` | the 7 deployment files |
| Judge | `JudgeVerdict` | 4 rubric criteria graded 1-5, each exactly once |
