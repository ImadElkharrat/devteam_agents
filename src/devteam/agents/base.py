"""Base agent with prompt loading, structured output, validation-retry, and decision logging (§4).

Every specialist agent inherits from :class:`BaseAgent` and implements
:meth:`_build_user_prompt`.  The ``run()`` method orchestrates:

1. Build the user prompt from the run context.
2. Call the LLM via ``generate_structured`` (Pydantic-validated, with retry).
3. Run agent-specific post-validation (semantic checks the schema cannot express).
4. Store the artifact in shared memory.
5. Log any decisions the agent made.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SerializeAsAny

from devteam.protocol.artifacts import Artifact, ArtifactRef

if TYPE_CHECKING:
    from devteam.llm.client import LLMClient
    from devteam.memory.store import MemoryStore
    from devteam.protocol.messages import AgentName

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).parent / "prompts"


# ---------------------------------------------------------------------------
# Context & result containers
# ---------------------------------------------------------------------------


class AgentContext(BaseModel):
    """Immutable context passed into every agent ``run()`` call."""

    model_config = ConfigDict(frozen=True)

    run_id: UUID
    feedback: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class AgentResult(BaseModel):
    """Value returned by :meth:`BaseAgent.run`."""

    model_config = ConfigDict(frozen=True)

    artifact: SerializeAsAny[Artifact]
    artifact_ref: ArtifactRef
    decisions: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# BaseAgent
# ---------------------------------------------------------------------------


class BaseAgent(ABC):
    """Abstract base for all specialist agents.

    Subclasses must set the class-level ``name`` and ``output_schema`` and
    implement :meth:`_build_user_prompt`.  Optionally override
    :meth:`_post_validate` for semantic checks and :meth:`_log_decisions`
    to persist domain-specific decisions.
    """

    name: ClassVar[AgentName]
    """Agent name matching :class:`~devteam.protocol.messages.AgentName`."""

    output_schema: ClassVar[type[Artifact]]
    """Pydantic model the LLM must produce."""

    def __init__(self, llm: LLMClient, memory: MemoryStore) -> None:
        self.llm = llm
        self.memory = memory
        self._system_prompt = self._load_system_prompt()

    # ---- prompt loading ---------------------------------------------------

    def _load_system_prompt(self) -> str:
        """Load the system prompt from ``agents/prompts/{name}_system.md``."""
        path = PROMPTS_DIR / f"{self.name}_system.md"
        if not path.exists():
            msg = f"System prompt not found: {path}"
            raise FileNotFoundError(msg)
        return path.read_text(encoding="utf-8").strip()

    # ---- hooks for subclasses ---------------------------------------------

    @abstractmethod
    def _build_user_prompt(self, ctx: AgentContext) -> str:
        """Build the user/human message from the run context."""

    def _post_validate(self, artifact: Artifact, ctx: AgentContext) -> Artifact:  # noqa: ARG002
        """Optional semantic validation after schema validation.

        Raise :class:`ValueError` to trigger a retry with the error message
        fed back to the LLM.  Default implementation: return as-is.
        """
        return artifact

    def _log_decisions(self, run_id: UUID, artifact: Artifact) -> list[str]:  # noqa: ARG002
        """Persist agent-specific decisions and return their summaries.

        Default implementation: no-op.
        """
        return []

    # ---- main entry point -------------------------------------------------

    def run(self, ctx: AgentContext) -> AgentResult:
        """Execute the agent: prompt → LLM → validate → store → return.

        The method has two layers of retry:

        * **Schema validation** is handled inside ``LLMClient.generate_structured``.
        * **Post-validation** (semantic checks such as "must include GET /health")
          is handled here: on failure the error is appended to the prompt and the
          LLM is called again.
        """
        logger.info("Agent %s starting on run %s", self.name, ctx.run_id)

        user_prompt = self._build_user_prompt(ctx)
        max_retries = self.llm.config.max_retries

        last_post_validation_error: str | None = None
        artifact: Artifact | None = None

        for attempt in range(max_retries + 1):
            effective_prompt = user_prompt
            if last_post_validation_error:
                effective_prompt += (
                    f"\n\n## CORRECTION NEEDED (attempt {attempt + 1})\n"
                    f"Your previous output failed validation:\n"
                    f"{last_post_validation_error}\n"
                    "Please fix this issue and try again."
                )

            # generate_structured already retries on Pydantic schema errors
            artifact = self.llm.generate_structured(
                effective_prompt,
                self.output_schema,
                system=self._system_prompt,
            )

            try:
                artifact = self._post_validate(artifact, ctx)
                break
            except ValueError as exc:
                last_post_validation_error = str(exc)
                if attempt == max_retries:
                    raise
                logger.warning(
                    "Agent %s post-validation failed (attempt %d/%d): %s",
                    self.name,
                    attempt + 1,
                    max_retries,
                    exc,
                )

        assert artifact is not None  # loop always runs at least once  # noqa: S101

        # Persist the validated artifact
        ref = self.memory.put_artifact(ctx.run_id, artifact, self.name)
        logger.info("Agent %s stored %s", self.name, ref)

        # Log agent-specific decisions
        decision_summaries = self._log_decisions(ctx.run_id, artifact)

        return AgentResult(
            artifact=artifact,
            artifact_ref=ref,
            decisions=decision_summaries,
        )
