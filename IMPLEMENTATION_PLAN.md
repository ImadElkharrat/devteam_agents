# Implementation Plan — Multi-Agent Software Development System

**Module:** Development of Intelligent Applications
**Goal:** From a single natural-language request (e.g. *"Create a student management API"*), a team of specialized agents under an orchestrator produces a complete, tested, audited and deployable software project.
**Working environment:** Antigravity (agent-first IDE)

---

## 0. How to use this plan in Antigravity

1. Create an empty repo `devteam-agents/` and open it as a workspace in Antigravity.
2. Put this file at the repo root as `IMPLEMENTATION_PLAN.md`. Tell the Antigravity agent to treat it as the source of truth.
3. Add project rules (`.agent/rules/project.md`, see §12) so every agent session follows the same conventions.
4. Execute **one phase per Antigravity task/conversation**. Each phase has a ready-to-paste prompt (§13). Review the plan/artifacts the agent produces before approving code changes.
5. Use the Agent Manager to run independent work in parallel (e.g. Phase 4 agents are mostly independent once Phase 2–3 are done).
6. After each phase: run tests, tick the acceptance checklist, commit.

> Antigravity's file conventions (rules/workflows folders, artifact review) evolve. Check the current docs if a path differs from what is written here; the content of the rules matters more than the exact location.

---

## 1. Scope and success criteria

### In scope
- Orchestrator with explicit state machine and feedback loops
- Six specialist agents: **Analyst, Architect, Developer, Tester, Security, DevOps**
- Inter-agent communication protocol (typed messages)
- Shared memory (project state + artifact store + decision log)
- Real code generation, real test execution in a sandbox, real security scanning
- Final quality evaluation (automated score + report)
- CLI and minimal REST/UI to submit a request and follow progress

### Out of scope (v1)
- Multi-language targets (v1 generates **Python/FastAPI** projects only)
- Production cloud deployment (v1 generates Docker + CI/CD files and validates a local build)

### Definition of done
| # | Criterion | Target |
|---|-----------|--------|
| 1 | Request → runnable project without human edits on the reference demo | Yes |
| 2 | Generated tests pass, coverage | ≥ 80 % |
| 3 | Security scan: no HIGH/CRITICAL findings left unresolved | 0 |
| 4 | Generated Docker image builds and `/health` responds | Yes |
| 5 | Backward loops work (Tester → Developer, Security → Developer, etc.) | Demonstrated with logs |
| 6 | Final quality score produced with breakdown | Yes |
| 7 | Benchmark on ≥ 5 different requests | Done, results tabulated |

---

## 2. Technology choices

| Concern | Choice | Why |
|---|---|---|
| Language | Python 3.11+ | Ecosystem for agents and generated target |
| Orchestration | **LangGraph** | Explicit graph, conditional edges (loops), checkpointing |
| LLM access | LangChain chat models behind a thin `LLMClient` wrapper | Swap providers (Gemini / Claude / local) without touching agents |
| Structured I/O | Pydantic v2 | Validates every inter-agent message |
| Shared memory | SQLite (state, messages, decisions) + filesystem workspace + optional Chroma (semantic recall) | Simple, inspectable, free |
| Sandbox | Docker (ephemeral container per test run) | Safe execution of generated code |
| Target stack | FastAPI + SQLAlchemy + Pydantic + SQLite/PostgreSQL | Fits the "student API" demo |
| Testing (target) | pytest, pytest-cov, httpx | Standard |
| Security tooling | bandit, pip-audit, semgrep (optional), detect-secrets | Deterministic checks backing the LLM review |
| Quality tooling | ruff, mypy (optional) | Static gate before tests |
| Observability | Structured JSON logs + LangSmith or Langfuse (optional) | Needed to demonstrate the loops |
| Project UI | Typer CLI + FastAPI endpoint + optional Streamlit dashboard | Demo-friendly |

---

## 3. Architecture

### 3.1 High-level flow

```
User request
     │
     ▼
┌───────────────┐
│ Orchestrator  │◄──────────── shared memory (state, artifacts, decisions)
└──────┬────────┘
       ▼
  Analyst ──► Architect ──► Developer ──► Tester ──► Security ──► DevOps ──► Evaluator
                  ▲             ▲           │           │           │
                  │             └───────────┘           │           │
                  │             └───────────────────────┘           │
                  └─────────────────────────────────────────────────┘
                         (backward edges on failure, bounded retries)
```

### 3.2 Backward-edge rules (the "send work back" requirement)

| From | Condition | Goes back to | Payload |
|---|---|---|---|
| Architect | Requirements ambiguous/contradictory | Analyst | List of open questions |
| Developer | Design infeasible or incomplete | Architect | Blocking issues |
| Tester | Tests fail / coverage < threshold | Developer | Failing tests + traces |
| Tester | Spec gap revealed (behavior not specified) | Analyst | Missing requirement |
| Security | HIGH/CRITICAL finding in code | Developer | Findings + fix guidance |
| Security | Design-level flaw (e.g. missing authN) | Architect | Threat + required control |
| DevOps | Build/container fails | Developer | Build log |
| Evaluator | Score < threshold | Orchestrator picks weakest dimension, routes to owner | Score breakdown |

**Safeguards:** max 3 iterations per edge, global budget (tokens, wall time, total loops), and escalation to "partial result + report" if exhausted. No infinite loops.

### 3.3 Proposed repository layout

```
devteam-agents/
├── IMPLEMENTATION_PLAN.md
├── .agent/
│   ├── rules/project.md
│   └── workflows/            # optional reusable Antigravity workflows
├── pyproject.toml
├── README.md
├── src/devteam/
│   ├── config.py
│   ├── llm/client.py          # provider-agnostic LLM wrapper, retries, JSON mode
│   ├── protocol/
│   │   ├── messages.py        # Message envelope + payload models
│   │   └── artifacts.py       # Artifact types (Spec, Design, CodeBundle, TestReport...)
│   ├── memory/
│   │   ├── store.py           # SQLite access
│   │   ├── workspace.py       # Generated-project filesystem manager
│   │   └── recall.py          # optional semantic memory
│   ├── agents/
│   │   ├── base.py            # BaseAgent (prompt, run, validate, emit)
│   │   ├── analyst.py
│   │   ├── architect.py
│   │   ├── developer.py
│   │   ├── tester.py
│   │   ├── security.py
│   │   ├── devops.py
│   │   └── prompts/*.md
│   ├── tools/
│   │   ├── sandbox.py         # Docker runner
│   │   ├── files.py           # safe read/write inside workspace
│   │   ├── static_checks.py   # ruff, mypy
│   │   ├── security_scans.py  # bandit, pip-audit, detect-secrets
│   │   └── docker_build.py
│   ├── orchestrator/
│   │   ├── state.py           # TypedDict / Pydantic graph state
│   │   ├── graph.py           # LangGraph definition
│   │   ├── router.py          # conditional edges and retry policy
│   │   └── budget.py
│   ├── evaluation/
│   │   ├── metrics.py
│   │   ├── judge.py           # LLM-as-judge rubric
│   │   └── report.py
│   └── cli.py
├── tests/
│   ├── unit/
│   ├── integration/
│   └── fixtures/llm_recordings/   # recorded LLM responses for deterministic tests
├── benchmarks/requests.yaml
├── workspaces/                # generated projects (git-ignored)
└── docs/
    ├── architecture.md
    ├── protocol.md
    └── report/
```

---

## 4. Agent specifications

Each agent follows the same contract: **receives typed input → calls LLM (and tools) → returns a validated typed output + a decision-log entry.** Outputs failing Pydantic validation are retried with the validation error appended.

### 4.1 Analyst
- **Role:** Turn the raw request into a precise specification.
- **Input:** `UserRequest`, optional clarifications, feedback from downstream agents.
- **Output:** `Specification` — actors, functional requirements (ID, priority, acceptance criteria in Given/When/Then), non-functional requirements, data entities, assumptions, out-of-scope list, open questions.
- **Rules:** Never ask the human by default; make explicit assumptions and record them. Every requirement must be testable.
- **Example (students API):** CRUD on students, fields (id, first/last name, email, birth date, program, enrollment year), validation rules, pagination, search, unique email, authentication for write operations.

### 4.2 Architect
- **Role:** Design the solution.
- **Output:** `Design` — layered structure, module/file tree, data model (tables/relations), API contract (OpenAPI-style endpoint list with schemas and status codes), dependency list, key technical decisions with rationale (ADR-lite), security-relevant design (authN/authZ, input validation).
- **Rules:** Design must trace back to requirement IDs. Produce a **file manifest** the Developer must follow exactly.

### 4.3 Developer
- **Role:** Write the code from the design.
- **Output:** `CodeBundle` — files written into the workspace + manifest of created/modified files.
- **Process:** Generate file by file following the manifest; run `ruff` and import check after each batch; fix before handing over. On feedback, patch only the affected files (diff-based edits rather than full regeneration).
- **Rules:** Only write inside the workspace; no network calls at generation time; pin dependencies.

### 4.4 Tester
- **Role:** Generate and execute tests, report objectively.
- **Output:** `TestReport` — tests generated per requirement ID, pass/fail, coverage %, failing traces, classification of each failure (code bug / test bug / spec gap).
- **Process:** Generate unit + API tests from acceptance criteria → run in Docker sandbox → parse pytest + coverage output → decide routing.
- **Rules:** Tests derive from the **spec**, not from reading the code only, to avoid tests that merely mirror bugs. A failing test classified as "test bug" is fixed by the Tester, not sent back.

### 4.5 Security
- **Role:** Audit code, config and dependencies.
- **Output:** `SecurityReport` — findings (severity, CWE/OWASP category, file/line, remediation), dependency vulnerabilities, secrets scan, verdict (pass / fail).
- **Process:** Deterministic scans first (bandit, pip-audit, detect-secrets), then LLM review for logic issues scans miss (broken access control, injection via raw SQL, weak password handling, missing rate limiting, verbose errors). Map to OWASP Top 10 / API Security Top 10.
- **Rules:** LLM findings must cite file and line; unverifiable findings are marked "needs review", not blocking.

### 4.6 DevOps
- **Role:** Make the project deployable.
- **Output:** `DeploymentPackage` — `Dockerfile` (multi-stage, non-root user), `docker-compose.yml`, `.env.example`, GitHub Actions workflow (lint → test → security scan → build), `Makefile`, health-check endpoint verification, README run instructions.
- **Process:** Generate files → actually run `docker build` and a smoke test (`/health`) → report.

### 4.7 Evaluator (final quality gate)
See §8.

---

## 5. Communication protocol

### 5.1 Message envelope

```python
class Message(BaseModel):
    id: UUID
    run_id: UUID
    timestamp: datetime
    sender: AgentName          # analyst | architect | developer | ...
    recipient: AgentName | "orchestrator"
    type: MessageType          # TASK | RESULT | FEEDBACK | QUESTION | ESCALATION
    iteration: int             # loop counter for this edge
    payload: dict              # validated against the artifact model
    artifact_refs: list[str]   # ids of artifacts in shared memory
    reason: str | None         # why this message was sent (esp. for FEEDBACK)
    severity: Literal["info","warning","blocking"] | None
```

### 5.2 Rules
1. Agents never call each other directly; **all messages pass through the orchestrator**.
2. Every payload is a Pydantic model; invalid payloads are rejected and retried.
3. `FEEDBACK` messages must include: what failed, evidence (log/trace), and a concrete expected change.
4. Every message is persisted → full replayable trace of a run.

### 5.3 Artifact versioning
Artifacts (`Specification`, `Design`, `CodeBundle`, …) are immutable and versioned (`spec@v1`, `spec@v2`). A backward edge produces a new version, never an in-place mutation, so diffs between iterations can be shown in the report.

---

## 6. Shared memory

| Layer | Content | Storage |
|---|---|---|
| **Run state** | Current phase, iteration counters, budget used, latest artifact versions | LangGraph state + SQLite checkpointer |
| **Artifact store** | All versioned artifacts and their metadata | SQLite table + files on disk |
| **Message log** | Every `Message` | SQLite table |
| **Decision log** | Assumptions, design decisions, rejected options, why a loop was triggered | SQLite table (`decisions`) |
| **Workspace** | The generated project tree | `workspaces/<run_id>/` (git-initialized, commit after each agent) |
| **Semantic memory** (optional) | Past runs, recurring fixes, prompt lessons | Chroma |

**Design details**
- Commit the workspace to a local git repo after each agent step → free diffing and rollback.
- Each agent receives a **curated context** (only the artifacts it needs, summarized when large) rather than the full history, to control tokens.
- Read/write API: `memory.put_artifact()`, `memory.get_latest(kind)`, `memory.log_decision()`, `memory.history(run_id)`.

---

## 7. Orchestrator

- Implemented as a **LangGraph `StateGraph`**; each agent is a node, routing functions implement §3.2.
- **State** includes: `request`, `artifacts` (latest versions), `iterations` (per edge), `budget`, `status`, `errors`.
- **Checkpointing:** SQLite checkpointer so a run can be resumed after a crash or inspected step by step.
- **Budget control:** max tokens, max wall-clock time, max total loops. Exceeded → graceful stop with partial deliverables and explanation.
- **Human-in-the-loop (optional flag):** pause after Analyst and/or Architect for approval (LangGraph interrupt).
- **Event stream:** emits events (`agent_started`, `agent_finished`, `feedback_sent`, `loop_exhausted`) consumed by CLI/UI.

---

## 8. Final quality evaluation

### 8.1 Automated score (0–100)

| Dimension | Weight | How measured |
|---|---|---|
| Requirements coverage | 20 | % requirements with ≥1 passing test (traceability matrix) |
| Test health | 20 | Pass rate + coverage vs. target |
| Code quality | 15 | ruff/mypy results, complexity, duplication |
| Security | 20 | Open findings weighted by severity, dependency CVEs |
| Deployability | 15 | Docker build OK, container starts, `/health` OK, CI file valid |
| Documentation & consistency | 10 | README, OpenAPI matches implemented routes, design ↔ code consistency |

### 8.2 LLM-as-judge (complementary)
A separate judge prompt with a fixed rubric scores design/code readability and spec-to-code faithfulness. Use a **different model or temperature** than the generators to limit self-preference bias, and report judge scores separately from hard metrics.

### 8.3 Process metrics
Number of loops per edge, tokens and cost per agent, total duration, success rate across benchmark runs.

### 8.4 Output
`evaluation_report.md` + JSON, including traceability matrix, loop history, and the score breakdown.

---

## 9. Phased roadmap

Estimated effort assumes part-time work; adjust to your deadline.

### Phase 0 — Foundations (0.5–1 day)
- [ ] Repo, `pyproject.toml`, ruff, pytest, pre-commit
- [ ] `.agent/rules/project.md`
- [ ] `LLMClient` wrapper with retry, JSON-mode and a **fake LLM** for tests
- [ ] Config via `.env` (never commit keys)

**Acceptance:** `pytest` runs green on a trivial test; `devteam --help` works.

### Phase 1 — Protocol & memory (1 day)
- [ ] Pydantic models: `Message`, `Specification`, `Design`, `CodeBundle`, `TestReport`, `SecurityReport`, `DeploymentPackage`, `EvaluationReport`
- [ ] SQLite store, artifact versioning, decision log
- [ ] Workspace manager with git auto-commit and path-traversal protection

**Acceptance:** unit tests for serialization, versioning, workspace isolation.

### Phase 2 — Agent base + Analyst & Architect (1–2 days)
- [ ] `BaseAgent` (prompt loading, structured output, validation-retry, decision logging)
- [ ] Analyst and Architect with prompt files in `agents/prompts/`
- [ ] Golden tests using recorded LLM responses

**Acceptance:** for the students-API request, a valid `Specification` and `Design` are produced and persisted; every design element references requirement IDs.

### Phase 3 — Developer (1–2 days)
- [ ] File-by-file generation from manifest, `ruff` + import check loop
- [ ] Patch mode for feedback iterations
- [ ] Dependency pinning and `requirements.txt` / `pyproject` generation

**Acceptance:** generated project installs and the app starts locally.

### Phase 4 — Tester & sandbox (2 days)
- [ ] Docker sandbox runner (resource limits, no network, timeout)
- [ ] Test generation from acceptance criteria, pytest/coverage parsing
- [ ] Failure classification (code bug / test bug / spec gap)

**Acceptance:** tests run in an isolated container; report includes coverage and classified failures.

### Phase 5 — Security & DevOps (2 days)
- [ ] Security agent: bandit, pip-audit, detect-secrets + LLM review, OWASP mapping
- [ ] DevOps agent: Dockerfile, compose, CI workflow, real `docker build` + smoke test

**Acceptance:** seeded vulnerability (e.g. SQL string concatenation) is detected; container builds and responds on `/health`.

### Phase 6 — Orchestrator with loops (2 days)
- [ ] LangGraph graph, routers for all backward edges (§3.2)
- [ ] Iteration caps, budget, checkpointing, event stream
- [ ] Integration tests that **force** each loop (inject a failing test, an insecure snippet, a build error)

**Acceptance:** each backward edge is triggered and resolved in at least one automated test; loop exhaustion ends gracefully.

### Phase 7 — Evaluation (1–2 days)
- [ ] Metrics, traceability matrix, LLM judge, report generator
- [ ] Benchmark runner over `benchmarks/requests.yaml`

**Acceptance:** one command runs the benchmark and outputs a comparison table.

### Phase 8 — Interface & polish (1 day)
- [ ] CLI: `devteam run "Create a student management API" --human-review`
- [ ] REST endpoint + optional Streamlit dashboard (live agent timeline, loop graph, artifacts viewer)
- [ ] Logs readable enough for a live demo

### Phase 9 — Documentation & defense (1–2 days)
- [ ] Architecture doc with diagrams, protocol doc
- [ ] Final report (methodology, design choices, results, limitations)
- [ ] Slides + scripted demo + recorded fallback video

---

## 10. Testing strategy for the system itself

1. **Unit tests:** protocol models, memory, router decisions, tools (with temp dirs).
2. **Agent tests with a fake/recorded LLM:** deterministic, fast, no cost.
3. **Integration tests:** full graph on the students-API request using recorded responses.
4. **Loop tests:** inject faults to prove each backward edge works.
5. **Live smoke test:** one real-LLM run, gated behind a flag (`pytest -m live`).
6. **Benchmark:** real runs on varied requests (see §11), repeated 3× to measure variance.

---

## 11. Benchmark requests

| # | Request | Why |
|---|---------|-----|
| 1 | Create a student management API | Reference demo |
| 2 | Create a library book-loan API with due dates and fines | Business rules |
| 3 | Create a to-do list API with user accounts and JWT auth | Auth/security stress |
| 4 | Create an inventory API with stock alerts | Relations + validation |
| 5 | Create a blog API with comments and moderation roles | RBAC |
| 6 | (Adversarial) Ambiguous: "Make something for a school" | Tests Analyst assumptions |

---

## 12. Antigravity project rules (`.agent/rules/project.md`)

```markdown
# Project rules — devteam-agents

- Language: Python 3.11+, type hints everywhere, ruff-clean code.
- Follow IMPLEMENTATION_PLAN.md. Work on ONE phase at a time; do not start later phases.
- Before editing code, produce a short plan listing files to create/modify.
- All inter-agent data uses the Pydantic models in src/devteam/protocol/. Never pass raw dicts between agents.
- Agents never call each other directly; everything goes through the orchestrator.
- Generated projects are written ONLY under workspaces/<run_id>/. Reject any path outside it.
- Never hardcode API keys. Read from environment; keep .env.example updated.
- Every new module needs unit tests. Use the fake LLM in tests; no real LLM calls in unit tests.
- Prompts live in src/devteam/agents/prompts/*.md, not inline in Python.
- After finishing a phase: run ruff + pytest, summarize results, list acceptance criteria met/unmet.
- Prefer small, reviewable changes. Explain non-obvious decisions in docs/architecture.md.
```

---

## 13. Ready-to-paste Antigravity prompts (one per phase)

> Start each with: *"Read IMPLEMENTATION_PLAN.md and .agent/rules/project.md. We are working on Phase N only."*

**Phase 0**
> Implement Phase 0: set up the project skeleton from §3.3, pyproject with ruff/pytest/pre-commit, config loading from .env, and the LLMClient wrapper (retry, structured JSON output) plus a FakeLLM for tests. Show me your plan first, then implement and run the tests.

**Phase 1**
> Implement Phase 1: all Pydantic models from §5 and §4, the SQLite store with artifact versioning and decision log, and the workspace manager with git auto-commit and path-traversal protection. Write unit tests for each.

**Phase 2**
> Implement Phase 2: BaseAgent with validation-retry, then the Analyst and Architect agents with prompts in agents/prompts/. Use the students API request as the reference case. Add golden tests with recorded responses and make sure every design element references requirement IDs.

**Phase 3**
> Implement Phase 3: the Developer agent generating files from the Architect's manifest, running ruff and an import check after each batch, and supporting a patch mode that modifies only files named in feedback.

**Phase 4**
> Implement Phase 4: the Docker sandbox runner (no network, CPU/memory/time limits) and the Tester agent that generates tests from acceptance criteria, executes them, parses pytest and coverage, and classifies failures as code bug, test bug, or spec gap.

**Phase 5**
> Implement Phase 5: the Security agent (bandit, pip-audit, detect-secrets, plus LLM review mapped to OWASP) and the DevOps agent (Dockerfile, compose, CI workflow, real docker build and /health smoke test). Include a test with a deliberately vulnerable code sample.

**Phase 6**
> Implement Phase 6: the LangGraph orchestrator with the backward edges in §3.2, iteration caps, budget control, SQLite checkpointing, and an event stream. Write integration tests that force each backward edge.

**Phase 7**
> Implement Phase 7: evaluation metrics, traceability matrix, LLM-as-judge with a fixed rubric, report generator, and a benchmark runner over benchmarks/requests.yaml.

**Phase 8**
> Implement Phase 8: Typer CLI, a FastAPI endpoint to submit runs, and a Streamlit dashboard showing the agent timeline, loops, and artifacts.

**Phase 9**
> Generate docs/architecture.md, docs/protocol.md, and a final report skeleton using real results from the latest benchmark run.

---

## 14. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Infinite or wasteful loops | Per-edge caps, global budget, escalation to partial result |
| LLM returns malformed output | Pydantic validation + retry with error feedback |
| Generated code executes unsafe operations | Docker sandbox: no network, resource limits, non-root, read-only mounts where possible |
| Tests that just mirror buggy code | Derive tests from spec acceptance criteria; classify failures |
| Context window blowup | Curated context per agent, summarization of large artifacts |
| Non-deterministic results | Recorded LLM fixtures for tests; benchmark repeated 3× and variance reported |
| Cost overrun | Cheaper model for Analyst/DevOps, stronger model for Developer/Security; token budget |
| Prompt injection via the user request | Treat request as data, restrict tools, sandbox, security agent review |
| Evaluator bias | Hard metrics weighted above LLM judge; judge uses a different model |

---

## 15. Deliverables checklist

- [ ] Source code repository (clean history, README)
- [ ] Working demo on the students API (live + recorded fallback)
- [ ] Benchmark results table (6 requests × 3 runs)
- [ ] Evaluation report sample generated by the system
- [ ] Architecture and protocol documentation with diagrams
- [ ] Final report (context, state of the art on multi-agent systems, design, implementation, results, limits, perspectives)
- [ ] Presentation slides

---

## 16. Possible extensions (if time remains)

- Parallel Tester + Security execution (fan-out/fan-in in LangGraph)
- Additional target stacks (Node/Express, Spring Boot) via pluggable "stack profiles"
- Semantic memory of past fixes to reduce loops on repeated issues
- Reviewer agent for pull-request-style code review before testing
- Cost/quality comparison across LLM providers
