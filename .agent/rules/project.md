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

