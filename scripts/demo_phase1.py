"""Démo manuelle de la Phase 1 : protocole, store SQLite et workspace git."""

import sys
from pathlib import Path

from pydantic import ValidationError

from devteam.memory import MemoryStore, Workspace
from devteam.memory.workspace import PathTraversalError
from devteam.protocol import AgentName, FeedbackPayload, Message, MessageType, UserRequest

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

base = Path("workspaces")
store = MemoryStore(base / "demo.db")

# 1. Un run + un artefact versionné deux fois
run_id = store.create_run("Create a student management API")
print("Run créé :", run_id)
print("Stocké   :", store.put_artifact(run_id, UserRequest(text="v1"), AgentName.ORCHESTRATOR))
print("Stocké   :", store.put_artifact(run_id, UserRequest(text="v2"), AgentName.ORCHESTRATOR))
print("Dernière version :", store.latest(run_id, UserRequest))

# 2. Un message FEEDBACK (Tester -> orchestrateur -> Developer)
store.log_message(
    Message.create(
        run_id=run_id,
        sender=AgentName.ORCHESTRATOR,
        recipient=AgentName.DEVELOPER,
        type=MessageType.FEEDBACK,
        reason="2 tests échouent",
        payload=FeedbackPayload(
            what_failed="test_create_student",
            evidence="AssertionError: 500 != 201",
            expected_change="Renvoyer 201 sur un payload valide",
        ),
    ),
)

# 3. Règle du protocole : deux agents ne peuvent pas se parler directement
try:
    Message(
        run_id=run_id, sender=AgentName.TESTER, recipient=AgentName.DEVELOPER, type=MessageType.TASK
    )
except ValidationError as exc:
    print("Refusé (attendu) :", exc.errors()[0]["msg"])

# 4. Workspace git + protection path-traversal
ws = Workspace(base, run_id)
ws.write_file("app/main.py", "print('v1')\n")
ws.commit("developer: v1")
ws.write_file("app/main.py", "print('v2')\n")
ws.commit("developer: fix")
print("Fichiers :", ws.list_files())
print("Commits  :", [c.message for c in ws.log()])
try:
    ws.write_file("../../evil.py", "x")
except PathTraversalError as exc:
    print("Refusé (attendu) :", exc)

# 5. Trace complète du run
print("\nHistorique :")
for event in store.history(run_id):
    print(" -", event.summary)
print("\nWorkspace :", ws.root)
