"""SQLite-backed shared memory: runs, versioned artifacts, messages, decisions (plan §6).

Artifacts and messages are append-only: SQLite triggers reject UPDATE and DELETE,
so a new iteration always produces a new version (``spec@v1`` → ``spec@v2``).

A fresh connection is opened per operation, which keeps the store safe to use
from LangGraph worker threads without sharing a connection.
"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, TypeVar, cast
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, SerializeAsAny

from devteam.protocol.artifacts import Artifact, ArtifactKind, ArtifactRef, artifact_model
from devteam.protocol.messages import AgentName, Decision, Message

A = TypeVar("A", bound=Artifact)

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id      TEXT PRIMARY KEY,
    request     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'running',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifacts (
    run_id      TEXT NOT NULL REFERENCES runs(run_id),
    kind        TEXT NOT NULL,
    version     INTEGER NOT NULL CHECK (version >= 1),
    created_by  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    content     TEXT NOT NULL,
    PRIMARY KEY (run_id, kind, version)
);

CREATE TABLE IF NOT EXISTS messages (
    id            TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL REFERENCES runs(run_id),
    seq           INTEGER NOT NULL,
    timestamp     TEXT NOT NULL,
    sender        TEXT NOT NULL,
    recipient     TEXT NOT NULL,
    type          TEXT NOT NULL,
    iteration     INTEGER NOT NULL,
    content       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_run ON messages(run_id, seq);

CREATE TABLE IF NOT EXISTS decisions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT NOT NULL REFERENCES runs(run_id),
    timestamp   TEXT NOT NULL,
    agent       TEXT NOT NULL,
    category    TEXT NOT NULL,
    content     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_decisions_run ON decisions(run_id, id);
"""

_IMMUTABILITY_TRIGGERS = "".join(
    f"""
CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()}
BEFORE {op} ON {table}
BEGIN SELECT RAISE(ABORT, '{table} are append-only'); END;
"""
    for table in ("artifacts", "messages", "decisions")
    for op in ("UPDATE", "DELETE")
)


class RunNotFoundError(KeyError):
    """Raised when an operation targets an unknown run."""


class ArtifactNotFoundError(KeyError):
    """Raised when a requested artifact version does not exist."""


class RunStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class RunInfo(BaseModel):
    run_id: UUID
    request: str
    status: RunStatus
    created_at: datetime
    updated_at: datetime


class StoredArtifact(BaseModel):
    """Metadata + content of one artifact version."""

    run_id: UUID
    ref: ArtifactRef
    created_by: AgentName
    created_at: datetime
    artifact: SerializeAsAny[Artifact]


class HistoryEvent(BaseModel):
    """One entry of a run's chronological trace."""

    timestamp: datetime
    event: str = Field(description="'artifact' | 'message' | 'decision'")
    summary: str
    data: dict[str, Any]


def _now() -> str:
    return datetime.now(UTC).isoformat()


class MemoryStore:
    """Shared memory backed by a single SQLite file."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA + _IMMUTABILITY_TRIGGERS)
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:  # commits on success, rolls back on error
                yield conn
        finally:
            conn.close()

    # ---- runs -------------------------------------------------------------

    def create_run(self, request: str, run_id: UUID | None = None) -> UUID:
        run_id = run_id or uuid4()
        now = _now()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO runs (run_id, request, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (str(run_id), request, RunStatus.RUNNING.value, now, now),
            )
        return run_id

    def get_run(self, run_id: UUID) -> RunInfo:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (str(run_id),)).fetchone()
        if row is None:
            raise RunNotFoundError(str(run_id))
        return RunInfo.model_validate(dict(row))

    def set_run_status(self, run_id: UUID, status: RunStatus) -> None:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE runs SET status = ?, updated_at = ? WHERE run_id = ?",
                (status.value, _now(), str(run_id)),
            )
        if cur.rowcount == 0:
            raise RunNotFoundError(str(run_id))

    def list_runs(self) -> list[RunInfo]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM runs ORDER BY created_at").fetchall()
        return [RunInfo.model_validate(dict(r)) for r in rows]

    def _require_run(self, conn: sqlite3.Connection, run_id: UUID) -> None:
        if conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (str(run_id),)).fetchone() is None:
            raise RunNotFoundError(str(run_id))

    # ---- artifacts --------------------------------------------------------

    def put_artifact(self, run_id: UUID, artifact: Artifact, created_by: AgentName) -> ArtifactRef:
        """Store a new immutable version of ``artifact``; returns its reference."""
        kind = artifact.kind
        with self._connect() as conn:
            self._require_run(conn, run_id)
            # BEGIN IMMEDIATE takes the write lock so concurrent writers get distinct versions.
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) FROM artifacts WHERE run_id = ? AND kind = ?",
                (str(run_id), kind.value),
            ).fetchone()
            version = int(row[0]) + 1
            conn.execute(
                "INSERT INTO artifacts (run_id, kind, version, created_by, created_at, content) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    str(run_id),
                    kind.value,
                    version,
                    created_by.value,
                    _now(),
                    artifact.model_dump_json(),
                ),
            )
        return ArtifactRef(kind=kind, version=version)

    def get_artifact(self, run_id: UUID, ref: ArtifactRef | str) -> StoredArtifact:
        ref = ArtifactRef.parse(ref) if isinstance(ref, str) else ref
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM artifacts WHERE run_id = ? AND kind = ? AND version = ?",
                (str(run_id), ref.kind.value, ref.version),
            ).fetchone()
        if row is None:
            raise ArtifactNotFoundError(f"{run_id}/{ref}")
        return self._row_to_artifact(row)

    def get_latest(self, run_id: UUID, kind: ArtifactKind | type[A]) -> StoredArtifact | None:
        """Latest version of an artifact kind, or ``None`` if none stored yet."""
        kind_value = kind.kind.value if isinstance(kind, type) else ArtifactKind(kind).value
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM artifacts WHERE run_id = ? AND kind = ? "
                "ORDER BY version DESC LIMIT 1",
                (str(run_id), kind_value),
            ).fetchone()
        return self._row_to_artifact(row) if row else None

    def latest(self, run_id: UUID, model: type[A]) -> A | None:
        """Typed shortcut: ``store.latest(run_id, Specification)``."""
        stored = self.get_latest(run_id, model)
        return cast("A", stored.artifact) if stored else None

    def list_versions(self, run_id: UUID, kind: ArtifactKind) -> list[StoredArtifact]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE run_id = ? AND kind = ? ORDER BY version",
                (str(run_id), ArtifactKind(kind).value),
            ).fetchall()
        return [self._row_to_artifact(r) for r in rows]

    def list_artifacts(self, run_id: UUID) -> list[StoredArtifact]:
        """All artifact versions stored for a run, ordered by kind and version."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE run_id = ? ORDER BY kind, version",
                (str(run_id),),
            ).fetchall()
        return [self._row_to_artifact(r) for r in rows]

    def latest_refs(self, run_id: UUID) -> dict[ArtifactKind, ArtifactRef]:
        """Latest version reference of every artifact kind in the run."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT kind, MAX(version) AS version FROM artifacts WHERE run_id = ? "
                "GROUP BY kind",
                (str(run_id),),
            ).fetchall()
        return {
            ArtifactKind(r["kind"]): ArtifactRef(kind=r["kind"], version=r["version"]) for r in rows
        }

    @staticmethod
    def _row_to_artifact(row: sqlite3.Row) -> StoredArtifact:
        model = artifact_model(row["kind"])
        return StoredArtifact(
            run_id=row["run_id"],
            ref=ArtifactRef(kind=row["kind"], version=row["version"]),
            created_by=row["created_by"],
            created_at=row["created_at"],
            artifact=model.model_validate_json(row["content"]),
        )

    # ---- messages ---------------------------------------------------------

    def log_message(self, message: Message) -> None:
        with self._connect() as conn:
            self._require_run(conn, message.run_id)
            conn.execute("BEGIN IMMEDIATE")
            seq = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM messages WHERE run_id = ?",
                (str(message.run_id),),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO messages (id, run_id, seq, timestamp, sender, recipient, type, "
                "iteration, content) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(message.id),
                    str(message.run_id),
                    seq,
                    message.timestamp.isoformat(),
                    message.sender.value,
                    message.recipient.value,
                    message.type.value,
                    message.iteration,
                    message.model_dump_json(),
                ),
            )

    def get_messages(
        self,
        run_id: UUID,
        *,
        sender: AgentName | None = None,
        recipient: AgentName | None = None,
    ) -> list[Message]:
        query = "SELECT content FROM messages WHERE run_id = ?"
        params: list[str] = [str(run_id)]
        if sender is not None:
            query += " AND sender = ?"
            params.append(sender.value)
        if recipient is not None:
            query += " AND recipient = ?"
            params.append(recipient.value)
        with self._connect() as conn:
            rows = conn.execute(query + " ORDER BY seq", params).fetchall()
        return [Message.model_validate_json(r["content"]) for r in rows]

    # ---- decisions --------------------------------------------------------

    def log_decision(self, decision: Decision) -> int:
        with self._connect() as conn:
            self._require_run(conn, decision.run_id)
            cur = conn.execute(
                "INSERT INTO decisions (run_id, timestamp, agent, category, content) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    str(decision.run_id),
                    decision.timestamp.isoformat(),
                    decision.agent.value,
                    decision.category.value,
                    decision.model_dump_json(),
                ),
            )
        return int(cur.lastrowid or 0)

    def get_decisions(self, run_id: UUID, *, agent: AgentName | None = None) -> list[Decision]:
        query = "SELECT content FROM decisions WHERE run_id = ?"
        params: list[str] = [str(run_id)]
        if agent is not None:
            query += " AND agent = ?"
            params.append(agent.value)
        with self._connect() as conn:
            rows = conn.execute(query + " ORDER BY id", params).fetchall()
        return [Decision.model_validate_json(r["content"]) for r in rows]

    # ---- full trace -------------------------------------------------------

    def history(self, run_id: UUID) -> list[HistoryEvent]:
        """Chronological, replayable trace of a run (artifacts, messages, decisions)."""
        self.get_run(run_id)  # raises if unknown
        events: list[tuple[datetime, int, HistoryEvent]] = []

        with self._connect() as conn:
            art_rows = conn.execute(
                "SELECT kind, version, created_by, created_at FROM artifacts WHERE run_id = ? "
                "ORDER BY rowid",
                (str(run_id),),
            ).fetchall()
        for i, r in enumerate(art_rows):
            ts = datetime.fromisoformat(r["created_at"])
            ref = f"{r['kind']}@v{r['version']}"
            events.append(
                (
                    ts,
                    i,
                    HistoryEvent(
                        timestamp=ts,
                        event="artifact",
                        summary=f"{r['created_by']} stored {ref}",
                        data={"ref": ref, "created_by": r["created_by"]},
                    ),
                ),
            )
        for i, m in enumerate(self.get_messages(run_id)):
            events.append(
                (
                    m.timestamp,
                    i,
                    HistoryEvent(
                        timestamp=m.timestamp,
                        event="message",
                        summary=f"{m.sender} -> {m.recipient} [{m.type}] iter={m.iteration}",
                        data=m.model_dump(mode="json"),
                    ),
                ),
            )
        for i, d in enumerate(self.get_decisions(run_id)):
            events.append(
                (
                    d.timestamp,
                    i,
                    HistoryEvent(
                        timestamp=d.timestamp,
                        event="decision",
                        summary=f"{d.agent} [{d.category}] {d.summary}",
                        data=d.model_dump(mode="json"),
                    ),
                ),
            )

        events.sort(key=lambda e: (e[0], e[1]))
        return [e[2] for e in events]

    def export_history_json(self, run_id: UUID) -> str:
        return json.dumps([e.model_dump(mode="json") for e in self.history(run_id)], indent=2)
