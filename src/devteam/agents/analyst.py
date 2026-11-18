"""Analyst agent: turns a UserRequest into a Specification (§4.1).

The Analyst never asks the human for clarification; it makes explicit
assumptions and records them in the ``assumptions`` list of the
``Specification``.  Every requirement must be testable.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, ClassVar

from devteam.agents.base import AgentContext, BaseAgent
from devteam.protocol.artifacts import Artifact, Specification, UserRequest
from devteam.protocol.messages import AgentName, Decision, DecisionCategory

if TYPE_CHECKING:
    from uuid import UUID

logger = logging.getLogger(__name__)


class AnalystAgent(BaseAgent):
    """Specialist that produces a testable :class:`Specification` from a :class:`UserRequest`."""

    name: ClassVar[str] = AgentName.ANALYST
    output_schema: ClassVar[type[Artifact]] = Specification

    # ---- prompt building --------------------------------------------------

    def _build_user_prompt(self, ctx: AgentContext) -> str:
        stored = self.memory.get_latest(ctx.run_id, UserRequest)
        if stored is None:
            msg = f"No UserRequest found for run {ctx.run_id}"
            raise ValueError(msg)
        request = stored.artifact
        if not isinstance(request, UserRequest):
            msg = "Expected UserRequest artifact"  # pragma: no cover
            raise TypeError(msg)

        parts: list[str] = [
            "## User Request",
            f"```\n{request.text}\n```",
        ]

        if request.clarifications:
            parts.append("\n## Clarifications")
            parts.extend(f"- {clarification}" for clarification in request.clarifications)

        # BaxBench fields passed through extra context
        technical_constraints = ctx.extra.get("technical_constraints")
        if technical_constraints:
            parts.append(f"\n## Technical Constraints\n{technical_constraints}")

        reference_openapi = ctx.extra.get("reference_openapi")
        if reference_openapi:
            parts.append(
                f"\n## Reference OpenAPI Contract\n```yaml\n{reference_openapi}\n```"
            )

        if ctx.feedback:
            parts.append(f"\n## Feedback from downstream agent\n{ctx.feedback}")

        return "\n".join(parts)

    # ---- decision logging -------------------------------------------------

    def _log_decisions(self, run_id: UUID, artifact: Artifact) -> list[str]:
        """Log each assumption as a decision (§4.1: make explicit assumptions)."""
        if not isinstance(artifact, Specification):
            return []  # pragma: no cover

        summaries: list[str] = []
        for assumption in artifact.assumptions:
            decision = Decision(
                run_id=run_id,
                agent=AgentName(self.name),
                category=DecisionCategory.ASSUMPTION,
                summary=assumption,
                rationale="Explicit assumption made by Analyst in absence of user clarification.",
            )
            self.memory.log_decision(decision)
            summaries.append(assumption)

        return summaries
