# devteam-agents

> Multi-agent software development system — from a single natural-language request to a complete, tested, audited, and deployable software project.

A team of specialized AI agents (Analyst, Architect, Developer, Tester, Security, DevOps) orchestrated by LangGraph collaborates to produce production-ready Python/FastAPI projects. The orchestrator manages backward feedback loops so that test failures, security findings, and build errors are automatically routed back to the responsible agent for correction.

## Quick Start

```bash
# Clone and enter the project
git clone <repo-url>
cd devteam-agents

# Create a virtual environment
python -m venv .venv
.venv\Scripts\activate   # Windows
# source .venv/bin/activate  # Linux/macOS

# Install in editable mode with dev dependencies
pip install -e ".[dev]"

# Copy and fill in your environment config
copy .env.example .env   # then edit .env with your API keys

# Verify the installation
devteam --help

# Run tests
pytest
```

## Project Structure

See `IMPLEMENTATION_PLAN.md` for the full architecture and phased roadmap.

## License

MIT

