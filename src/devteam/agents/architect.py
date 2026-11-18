"""Architect agent: turns a Specification into a Design (§4.2).

Supports two modes:

* **Autonomous** (``strict_contract=False``): designs endpoints from the spec.
* **Contract-guided** (``strict_contract=True`` + ``reference_openapi``): all
  route paths, HTTP methods, and schemas must match the reference OpenAPI.

Every design must include a ``GET /health`` endpoint returning HTTP 200 OK.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, ClassVar

from devteam.agents.base import AgentContext, BaseAgent
from devteam.protocol.artifacts import Artifact, Design, Specification
from devteam.protocol.messages import AgentName, Decision, DecisionCategory

if TYPE_CHECKING:
    from uuid import UUID

logger = logging.getLogger(__name__)


class ArchitectAgent(BaseAgent):
    """Specialist that produces a :class:`Design` from a :class:`Specification`."""

    name: ClassVar[str] = AgentName.ARCHITECT
    output_schema: ClassVar[type[Artifact]] = Design

    # ---- prompt building --------------------------------------------------

    def _build_user_prompt(self, ctx: AgentContext) -> str:
        stored = self.memory.get_latest(ctx.run_id, Specification)
        if stored is None:
            msg = f"No Specification found for run {ctx.run_id}"
            raise ValueError(msg)
        spec = stored.artifact
        if not isinstance(spec, Specification):
            msg = "Expected Specification artifact"  # pragma: no cover
            raise TypeError(msg)

        parts: list[str] = [
            "## Specification",
            f"```json\n{spec.model_dump_json(indent=2)}\n```",
        ]

        reference_openapi: str | None = ctx.extra.get("reference_openapi")
        strict_contract: bool = ctx.extra.get("strict_contract", False)

        if reference_openapi and strict_contract:
            parts.append(
                "\n## CONTRACT MODE (strict_contract=True)\n"
                "You MUST design endpoints that match the following OpenAPI contract "
                "exactly — same paths, HTTP methods, and response schemas.\n"
                f"```yaml\n{reference_openapi}\n```"
            )
        elif reference_openapi:
            parts.append(
                "\n## Reference OpenAPI (guidance, not strict)\n"
                f"```yaml\n{reference_openapi}\n```"
            )

        if ctx.feedback:
            parts.append(f"\n## Feedback from downstream agent\n{ctx.feedback}")

        # Mandatory reminder
        parts.append(
            "\n## MANDATORY\n"
            "Include a `GET /health` endpoint returning HTTP 200 OK with "
            '`{"status": "ok"}` in the `api_contract`, in addition to all '
            "business endpoints.  Use `requirement_ids: []` for it."
        )

        return "\n".join(parts)

    # ---- post-validation --------------------------------------------------

    def _post_validate(self, artifact: Artifact, ctx: AgentContext) -> Artifact:  # noqa: ARG002
        """Ensure the design includes ``GET /health``."""
        if not isinstance(artifact, Design):
            msg = "Expected Design artifact"  # pragma: no cover
            raise TypeError(msg)

        has_health = any(
            e.method == "GET" and e.path == "/health" for e in artifact.api_contract
        )
        if not has_health:
            msg = (
                "Design is missing the mandatory GET /health endpoint. "
                "Every design MUST include GET /health returning 200 OK."
            )
            raise ValueError(msg)

        return artifact

    # ---- decision logging -------------------------------------------------

    def _log_decisions(self, run_id: UUID, artifact: Artifact) -> list[str]:
        """Log each ADR as a design decision."""
        if not isinstance(artifact, Design):
            return []  # pragma: no cover

        summaries: list[str] = []
        for adr in artifact.decisions:
            decision = Decision(
                run_id=run_id,
                agent=AgentName(self.name),
                category=DecisionCategory.DESIGN,
                summary=f"{adr.id}: {adr.title}",
                rationale=adr.rationale,
            )
            self.memory.log_decision(decision)
            summaries.append(f"{adr.id}: {adr.title}")

        return summaries
