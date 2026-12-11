# devteam-agents

> Multi-agent software development system — from a single natural-language request to a complete, tested, audited, and deployable software project.

A team of specialized AI agents (Analyst, Architect, Developer, Tester, Security, DevOps) orchestrated by LangGraph collaborates to produce production-ready Python/FastAPI projects. The orchestrator manages backward feedback loops so that test failures, security findings, and build errors are automatically routed back to the responsible agent for correction.

## Quick Start

```bash
# Create a virtual environment
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # Linux/macOS

# Install in editable mode with dev dependencies
pip install -e ".[dev]"

# Copy and fill in your environment config
copy .env.example .env          # then edit .env with your API keys

# Verify the installation
devteam --help
pytest
```

Generated projects target **Python 3.11** (their pinned dependencies may not have wheels for newer versions).

### FreeLLMAPI desktop

Keep the FreeLLMAPI desktop app running on the same computer as the backend.
Copy the unified API key from the FreeLLMAPI dashboard into your local `.env`.

```dotenv
LLM_PROVIDER=freellmapi
LLM_MODEL=auto
FREELLMAPI_ENDPOINT=http://127.0.0.1:31415
FREELLMAPI_API_KEY=<unified-api-key>
JUDGE_PROVIDER=freellmapi
JUDGE_MODEL=
```

Restart the backend after editing `.env`. The backend calls `/v1/chat/completions`.
`auto` lets FreeLLMAPI route requests. Set `LLM_MODEL` to an ID from the gateway's
`/v1/models` catalog to pin a model. Leave `JUDGE_MODEL` empty to reuse the generator's model.

### Azure OpenAI

In Microsoft Foundry, deploy **`gpt-6.2-sol`** as **Global Standard** if available
for your region and quota. It supports Chat Completions and the long inputs and
outputs used for architecture reviews and multi-file code generation.
[Foundry model catalog](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure#gpt-62)
· [Regional availability](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure-region-availability)

Update your local `.env` with the resource endpoint, key and exact deployment name.
The example assumes you named the deployment `gpt-6.2-sol`.

```dotenv
LLM_PROVIDER=azure_openai
LLM_MODEL=gpt-6.2-sol
AZURE_OPENAI_ENDPOINT=https://<resource-name>.openai.azure.com
AZURE_OPENAI_API_KEY=<resource-key>
JUDGE_PROVIDER=azure_openai
JUDGE_MODEL=
```

The endpoint can also include `/openai/v1/`. Azure calls use the deployment's
default sampling settings. An empty `JUDGE_MODEL` reuses the generator's
deployment when both providers match. Set it to a different deployment name
to evaluate with a separate Azure OpenAI model.

```powershell
devteam run "Create a student management API with CRUD endpoints"
```

## Progress

| Phase | Content | Status |
|---|---|---|
| 0 | Skeleton, config, `LLMClient` + `FakeLLM`, CLI | ✅ |
| 1 | Protocol (Pydantic artifacts, messages), SQLite memory, git workspace | ✅ |
| 2 | `BaseAgent`, Analyst, Architect | ✅ |
| 3 | Developer (batch generation, static checks, patch mode) | ✅ |
| 4 | Tester + Docker sandbox | ✅ |
| 5 | Security (bandit, detect-secrets, pip-audit, LLM/OWASP review) + DevOps (Dockerfile, compose, CI, real build + /health) | ✅ |
| 6 | LangGraph orchestrator with feedback loops | ✅ |
| 7 | Evaluation (6 weighted metrics, traceability, LLM judge, reports) + benchmark runner | ✅ |
| 8 | CLI / API / dashboard | ✅ |
| 9 | Documentation, final report with screenshots of real runs | ✅ (benchmark with a real LLM still to run) |

## Project Structure

```
src/devteam/
├── config.py              # settings from .env
├── cli.py                 # `devteam` command
├── llm/client.py          # provider-agnostic LLM wrapper, FakeLLM for tests
├── protocol/              # inter-agent contract
│   ├── artifacts.py       #   Specification, Design, CodeBundle, TestReport, ...
│   └── messages.py        #   Message envelope, FeedbackPayload, Decision
├── memory/
│   ├── store.py           # SQLite: runs, versioned artifacts, messages, decisions
│   └── workspace.py       # workspaces/<run_id>/: safe file access + git
├── agents/
│   ├── base.py            # BaseAgent: prompt → LLM → validate → store
│   ├── analyst.py         # request → Specification
│   ├── architect.py       # Specification → Design
│   ├── developer.py       # Design → code + CodeBundle (generation / patch)
│   ├── tester.py          # spec-driven tests run in the Docker sandbox → TestReport
│   ├── security.py        # scanners + LLM review (OWASP) → SecurityReport
│   ├── devops.py          # Dockerfile, compose, CI, real build + /health → DeploymentPackage
│   └── prompts/*.md       # system prompts (never inline in Python)
├── tools/
│   ├── static_checks.py   # ruff + import resolution on generated code
│   ├── project_runner.py  # install + start a generated project, probe /health
│   ├── sandbox.py         # Docker sandbox for running generated tests
│   ├── security_scans.py  # bandit, detect-secrets, pip-audit → findings (CWE + OWASP)
│   └── docker_build.py    # docker build + container smoke test
├── datasets/              # BaxBench loader, benchmark corpus
├── orchestrator/          # (Phase 6)
└── evaluation/            # metrics, LLM judge, evaluator, reports, benchmark runner

tests/
├── unit/                        # one test file per module
└── fixtures/llm_recordings/     # recorded LLM answers (deterministic tests)

data/                # BaxBench FastAPI scenarios (see data/README.md)
benchmarks/          # our benchmark requests
scripts/             # dataset preparation, demo
docs/architecture.md # design decisions
```

## Useful Commands

```bash
pytest                                   # unit tests (no network, no real LLM)
pytest -m live                           # network/Docker tests: Hugging Face, pip-audit, install + docker build of a generated project
ruff check . && ruff format --check .    # lint + format
mypy src                                 # strict type checking
python scripts/prepare_dataset.py        # re-download the BaxBench scenarios
python scripts/demo_phase1.py            # demo of the shared memory and workspace
python scripts/run_benchmark.py          # benchmark: 6 requests x 3 runs -> reports/benchmark-*/summary.md
python scripts/update_report.py          # insert the latest benchmark table into the final report
python scripts/replay_demo.py            # full real run with recorded LLM answers (no API key, Docker needed)
python scripts/replay_demo.py --with-loop  # same, with an injected bug -> tester->developer loop
python scripts/capture_screenshots.py    # screenshots of the dashboard and API for the report
```

## Documentation

- `docs/architecture.md` — architecture overview, then design decisions per phase
- `docs/protocol.md` — inter-agent protocol: messages, artifacts, versioning, backward edges
- `docs/report/rapport_final.md` — final report (French) with screenshots in `docs/report/img/`
- `data/README.md` — dataset source, columns and preparation
- `.agent/rules/project.md` — project conventions

## License

MIT
