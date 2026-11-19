"""LLM-as-judge with a fixed rubric (plan §8.2).

The judge grades four criteria from 1 to 5 (anchors in ``prompts/judge_system.md``).
Its scores are reported **separately** from the hard metrics and never enter the
/100 score: LLM judgement is useful but biased (self-preference, verbosity...).
To limit self-preference, configure a different model with ``JUDGE_MODEL``; the
report states which model judged and warns when it equals the generator model.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from devteam.agents.base import PROMPTS_DIR

if TYPE_CHECKING:
    from devteam.llm.client import LLMClient
    from devteam.memory.workspace import Workspace
    from devteam.protocol.artifacts import Design, Specification

DEFAULT_MAX_CODE_CHARS = 50_000


class Criterion(StrEnum):
    DESIGN_QUALITY = "design_quality"
    CODE_READABILITY = "code_readability"
    SPEC_FAITHFULNESS = "spec_faithfulness"
    ERROR_HANDLING = "error_handling"


class CriterionScore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    criterion: Criterion
    score: int = Field(ge=1, le=5)
    justification: str = Field(min_length=1)


class JudgeVerdict(BaseModel):
    """LLM answer; must grade every rubric criterion exactly once."""

    model_config = ConfigDict(extra="forbid")

    scores: list[CriterionScore]
    summary: str = ""

    @model_validator(mode="after")
    def _all_criteria_once(self) -> Self:
        graded = [s.criterion for s in self.scores]
        if sorted(graded) != sorted(Criterion):
            raise ValueError(
                f"Grade each criterion exactly once: {', '.join(c.value for c in Criterion)}",
            )
        return self

    def as_dict(self) -> dict[str, float]:
        return {s.criterion.value: float(s.score) for s in self.scores}

    @property
    def mean(self) -> float:
        return sum(s.score for s in self.scores) / len(self.scores)


class Judge:
    """Grades a run's spec/design/code with the fixed rubric."""

    def __init__(self, llm: LLMClient, *, max_code_chars: int = DEFAULT_MAX_CODE_CHARS) -> None:
        self.llm = llm
        self.max_code_chars = max_code_chars
        self._system_prompt = (PROMPTS_DIR / "judge_system.md").read_text(encoding="utf-8")

    @property
    def model_name(self) -> str:
        return f"{self.llm.config.provider.value}/{self.llm.config.model}"

    def build_prompt(self, spec: Specification | None, design: Design | None, ws: Workspace) -> str:
        parts: list[str] = []
        if spec is not None:
            lines = []
            for r in spec.functional_requirements:
                criteria = "; ".join(
                    f"given {c.given}, when {c.when}, then {c.then}" for c in r.acceptance_criteria
                )
                lines.append(f"- {r.id} {r.title}: {r.description} [{criteria}]")
            parts += ["## Functional requirements", "\n".join(lines)]
        if design is not None:
            parts += [
                "## Design",
                f"Architecture: {design.architecture_style}",
                "\n".join(
                    f"- {e.method} {e.path} -> {sorted(e.status_codes)} (auth={e.auth_required})"
                    for e in design.api_contract
                ),
            ]
        code: list[str] = []
        used = 0
        for path in ws.list_files():
            if not path.endswith(".py") or path.startswith("tests/"):
                continue
            block = f"### {path}\n```python\n{ws.read_file(path)}\n```"
            if used + len(block) > self.max_code_chars:
                code.append(f"(code truncated at {self.max_code_chars} characters)")
                break
            code.append(block)
            used += len(block)
        parts += ["## Application code", "\n".join(code) or "(no code)"]
        return "\n\n".join(parts)

    def grade(
        self,
        spec: Specification | None,
        design: Design | None,
        ws: Workspace,
    ) -> JudgeVerdict:
        return self.llm.generate_structured(
            self.build_prompt(spec, design, ws),
            JudgeVerdict,
            system=self._system_prompt,
        )
