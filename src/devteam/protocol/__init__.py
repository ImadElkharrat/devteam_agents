"""Inter-agent protocol: typed artifacts and message envelope."""

from devteam.protocol.artifacts import (
    ARTIFACT_MODELS,
    Artifact,
    ArtifactKind,
    ArtifactRef,
    CodeBundle,
    DeploymentPackage,
    Design,
    EvaluationReport,
    SecurityReport,
    Specification,
    TestReport,
    UserRequest,
    artifact_model,
)
from devteam.protocol.messages import (
    AgentName,
    Decision,
    DecisionCategory,
    FeedbackPayload,
    Message,
    MessageSeverity,
    MessageType,
)

__all__ = [
    "ARTIFACT_MODELS",
    "AgentName",
    "Artifact",
    "ArtifactKind",
    "ArtifactRef",
    "CodeBundle",
    "Decision",
    "DecisionCategory",
    "DeploymentPackage",
    "Design",
    "EvaluationReport",
    "FeedbackPayload",
    "Message",
    "MessageSeverity",
    "MessageType",
    "SecurityReport",
    "Specification",
    "TestReport",
    "UserRequest",
    "artifact_model",
]
