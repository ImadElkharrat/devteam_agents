"""Streamlit dashboard for observing and interacting with devteam multi-agent runs (§1, §9 Phase 8).

Features:
- Run selector and new run launcher (custom request or BaxBench scenario).
- Live agent timeline & pipeline execution flow.
- Feedback loop graph and iteration counters.
- Interactive versioned artifacts viewer (Spec, Design, Code, Tests, Security, DevOps, Eval).
- Agent decision log.
"""

from __future__ import annotations

from pathlib import Path

from devteam.config import load_settings
from devteam.datasets.baxbench import BaxBenchScenario, load_scenarios
from devteam.evaluation.evaluator import loop_history_from_memory
from devteam.memory.store import MemoryStore, RunInfo
from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import ArtifactKind


def load_baxbench_catalog(data_dir: Path) -> dict[str, BaxBenchScenario]:
    catalog: dict[str, BaxBenchScenario] = {}
    csv_candidates = [
        data_dir / "baxbench_fastapi_scenarios.csv",
        Path("data/baxbench_fastapi_scenarios.csv"),
    ]
    for csv_file in csv_candidates:
        if csv_file.exists():
            for sc in load_scenarios(csv_file):
                catalog[sc.task_id] = sc
    return catalog


def render_dashboard() -> None:
    try:
        import streamlit as st
    except ImportError:
        print("Streamlit is not installed. To run the dashboard, install streamlit:")
        print("  pip install streamlit")
        return

    st.set_page_config(
        page_title="devteam — Multi-Agent Studio",
        page_icon="🤖",
        layout="wide",
    )

    settings = load_settings()
    memory = MemoryStore(settings.workspaces_dir / "devteam.db")

    st.title("🤖 devteam — Multi-Agent Software Development Studio")
    st.caption("Autonomous multi-agent system from natural language / BaxBench to tested software.")

    # Sidebar: Run selection & Run launcher
    st.sidebar.header("Run Management")
    runs: list[RunInfo] = []
    try:
        runs = memory.list_runs()
    except Exception as exc:
        st.sidebar.error(f"Error accessing database: {exc}")

    run_options = {
        f"{r.run_id} ({r.status.value}) - {r.request[:40]}...": r for r in reversed(runs)
    }

    selected_label = st.sidebar.selectbox(
        "Select a run to inspect:",
        options=list(run_options.keys()) if run_options else ["None"],
    )

    st.sidebar.markdown("---")
    st.sidebar.subheader("Launch New Run")
    run_mode = st.sidebar.radio("Run Mode", ["Custom Request", "BaxBench Scenario"])

    baxbench_catalog = load_baxbench_catalog(settings.data_dir)
    submitted_prompt: str | None = None
    submitted_baxbench_id: str | None = None

    if run_mode == "Custom Request":
        custom_input = st.sidebar.text_area(
            "Request",
            value="Create a student management API with CRUD and validation",
        )
        if st.sidebar.button("Run Pipeline", type="primary"):
            submitted_prompt = custom_input
    else:
        sc_id = st.sidebar.selectbox(
            "BaxBench Scenario",
            options=list(baxbench_catalog.keys()) if baxbench_catalog else ["None"],
        )
        if st.sidebar.button("Run BaxBench Scenario", type="primary"):
            submitted_baxbench_id = sc_id

    if submitted_prompt or submitted_baxbench_id:
        st.sidebar.info("Starting run... View progress in CLI or refresh after execution.")
        try:
            from devteam.pipeline import run_pipeline

            _active_orch, final_state = run_pipeline(
                request=submitted_prompt,
                baxbench_id=submitted_baxbench_id,
                settings=settings,
                memory=memory,
            )
            run_st = final_state.get("status")
            st.sidebar.success(f"Run completed with status: {run_st}!")
            st.rerun()
        except Exception as exc:
            st.sidebar.error(f"Run failed: {exc}")

    if not run_options or selected_label == "None":
        st.info("No runs found in database. Submit a run using the sidebar or CLI `devteam run`.")
        return

    active_run = run_options[selected_label]
    run_uuid = active_run.run_id

    # Run Header Details
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Run ID", str(run_uuid)[:8] + "...")
    col2.metric("Status", active_run.status.value.upper())
    col3.metric("Created At", active_run.created_at.strftime("%Y-%m-%d %H:%M:%S"))
    col4.metric("Updated At", active_run.updated_at.strftime("%Y-%m-%d %H:%M:%S"))

    st.info(f"**Request:** {active_run.request}")

    # Main Tabs
    tab_timeline, tab_loops, tab_artifacts, tab_decisions = st.tabs(
        [
            "📊 Agent Timeline",
            "🔄 Feedback Loops",
            "📦 Artifacts Viewer",
            "🧠 Decision Log",
        ]
    )

    # Tab 1: Agent Timeline
    with tab_timeline:
        st.subheader("Agent Execution Pipeline")
        pipeline_stages = [
            ("Analyst", "Requirements & Specifications"),
            ("Architect", "System Architecture & API Design"),
            ("Developer", "Code Implementation"),
            ("Tester", "Test Generation & Sandbox Execution"),
            ("Security", "Security Scans & CWE/OWASP Audit"),
            ("DevOps", "Docker Build & Smoke Test"),
            ("Evaluator", "Final Quality Scoring"),
        ]

        history_events = memory.history(run_uuid)
        stored_artifacts = memory.list_artifacts(run_uuid)
        present_kinds = {a.ref.kind.value for a in stored_artifacts}

        stage_cols = st.columns(len(pipeline_stages))
        for idx, (stage_name, desc) in enumerate(pipeline_stages):
            with stage_cols[idx]:
                kind_map = {
                    "Analyst": ArtifactKind.SPECIFICATION.value,
                    "Architect": ArtifactKind.DESIGN.value,
                    "Developer": ArtifactKind.CODE_BUNDLE.value,
                    "Tester": ArtifactKind.TEST_REPORT.value,
                    "Security": ArtifactKind.SECURITY_REPORT.value,
                    "DevOps": ArtifactKind.DEPLOYMENT_PACKAGE.value,
                    "Evaluator": ArtifactKind.EVALUATION_REPORT.value,
                }
                is_done = kind_map.get(stage_name) in present_kinds
                st.markdown(f"**{'✅' if is_done else '⏳'} {stage_name}**")
                st.caption(desc)

        st.markdown("### Execution History Trace")
        if history_events:
            event_rows = [
                {
                    "Time": h.timestamp.strftime("%H:%M:%S"),
                    "Type": h.event.upper(),
                    "Summary": h.summary,
                }
                for h in history_events
            ]
            st.table(event_rows)
        else:
            st.write("No history events logged yet.")

    # Tab 2: Feedback Loops
    with tab_loops:
        st.subheader("Backward Edges & Iterations")
        decisions = memory.get_decisions(run_uuid)
        loop_decisions = [
            d for d in decisions if d.category.value in ("loop_trigger", "escalation")
        ]

        if loop_decisions:
            st.warning(f"Total Feedback Events: {len(loop_decisions)}")
            per_edge = loop_history_from_memory(memory, run_uuid)
            if per_edge:
                st.table(
                    [{"Edge": edge, "Iterations": n} for edge, n in sorted(per_edge.items())],
                )
            for dec in loop_decisions:
                exp_title = (
                    f"↩ {dec.agent.value.upper()} [{dec.category.value.upper()}] - "
                    f"{dec.timestamp.strftime('%H:%M:%S')}"
                )
                with st.expander(exp_title, expanded=True):
                    st.write(dec.summary)
                    if dec.rationale:
                        st.code(dec.rationale)
        else:
            st.success("Clean execution! No backward feedback loops were required.")

    # Tab 3: Artifacts Viewer
    with tab_artifacts:
        st.subheader("Generated Project Artifacts")
        if not stored_artifacts:
            st.info("No artifacts created yet.")
        else:
            art_tabs = st.tabs([str(a.ref) for a in stored_artifacts])
            for idx, stored in enumerate(stored_artifacts):
                with art_tabs[idx]:
                    stamp = stored.created_at.strftime("%Y-%m-%d %H:%M:%S")
                    st.caption(f"Created by **{stored.created_by.value}** at {stamp}")
                    content = stored.artifact.model_dump(mode="json")
                    kind = stored.ref.kind

                    if kind == ArtifactKind.SPECIFICATION:
                        st.markdown(f"### {content.get('title', 'Specification')}")
                        st.markdown(f"**Summary:** {content.get('summary', '')}")
                        st.markdown("#### Functional Requirements")
                        for fr in content.get("functional_requirements", []):
                            st.markdown(
                                f"- **{fr.get('id')}**: {fr.get('title')} ({fr.get('priority')})",
                            )
                            for ac in fr.get("acceptance_criteria", []):
                                st.caption(
                                    f"  *Given* {ac.get('given')} *When* {ac.get('when')} "
                                    f"*Then* {ac.get('then')}",
                                )
                    elif kind == ArtifactKind.DESIGN:
                        arch_st = content.get("architecture_style", "Layered")
                        st.markdown(f"### Architecture: {arch_st}")
                        st.markdown("#### Endpoints")
                        for ep in content.get("api_contract", []):
                            st.code(f"{ep.get('method')} {ep.get('path')} -> {ep.get('summary')}")
                        st.markdown("#### File Manifest")
                        for f in content.get("file_manifest", []):
                            st.markdown(f"- `{f.get('path')}`: {f.get('purpose')}")
                    elif kind == ArtifactKind.CODE_BUNDLE:
                        # The bundle lists files + hashes; their content lives in the workspace.
                        files = [f["path"] for f in content.get("files", [])]
                        st.caption(
                            f"{len(files)} file(s), commit `{content.get('commit_sha') or '-'}`"
                            + (" — patch mode" if content.get("patch_mode") else ""),
                        )
                        if files:
                            chosen_file = st.selectbox(
                                "Select file to view:",
                                files,
                                key=f"file_sel_{idx}",
                            )
                            ws = Workspace(settings.workspaces_dir, run_uuid)
                            if ws.exists(chosen_file):
                                lang = "python" if chosen_file.endswith(".py") else None
                                st.code(ws.read_file(chosen_file), language=lang)
                            else:
                                st.warning("File no longer present in the workspace.")
                        else:
                            st.write("No files in bundle.")
                    elif kind == ArtifactKind.TEST_REPORT:
                        st.metric("Coverage", f"{content.get('coverage_percent', 0):.1f}%")
                        pass_cnt = content.get("passed", 0)
                        tot_cnt = content.get("total", 0)
                        st.metric("Passed / Total", f"{pass_cnt} / {tot_cnt}")
                        for tc in content.get("results", []):
                            status_icon = "✅" if tc.get("outcome") == "passed" else "❌"
                            st.write(
                                f"{status_icon} **{tc.get('name')}** ({tc.get('outcome')})",
                            )
                    elif kind == ArtifactKind.SECURITY_REPORT:
                        col_v, col_f, col_d = st.columns(3)
                        col_v.metric("Verdict", str(content.get("verdict", "?")).upper())
                        col_f.metric("Total Findings", len(content.get("findings", [])))
                        col_d.metric(
                            "Dependency CVEs",
                            len(content.get("dependency_vulnerabilities", [])),
                        )
                        for f in content.get("findings", []):
                            sev = f.get("severity", "").upper()
                            cwe = f.get("cwe") or "-"
                            owasp = f.get("owasp") or "-"
                            where = f"{f.get('file')}:{f.get('line')}" if f.get("file") else "-"
                            st.markdown(
                                f"- **[{sev}]** {cwe} / {owasp}: {f.get('title')} "
                                f"(`{where}`, {f.get('status')})",
                            )
                        for v in content.get("dependency_vulnerabilities", []):
                            fixed = ", ".join(v.get("fixed_versions", [])) or "-"
                            st.markdown(
                                f"- **[DEP]** {v.get('package')}=={v.get('installed_version')}: "
                                f"{v.get('vuln_id')} (fixed in {fixed})",
                            )
                    elif kind == ArtifactKind.DEPLOYMENT_PACKAGE:
                        b_ok = content.get("build_succeeded", False)
                        s_ok = content.get("smoke_test_passed", False)
                        st.markdown(f"**Docker build passed:** {b_ok}")
                        st.markdown(f"**Smoke test (GET /health) passed:** {s_ok}")
                        ws = Workspace(settings.workspaces_dir, run_uuid)
                        if ws.exists("Dockerfile"):
                            st.code(ws.read_file("Dockerfile"), language="dockerfile")
                    elif kind == ArtifactKind.EVALUATION_REPORT:
                        tot_sc = content.get("total_score", 0)
                        st.metric("Total Quality Score", f"{tot_sc:.1f} / 100")
                        for d in content.get("dimensions", []):
                            d_sc = d.get("score", 0)
                            d_wt = d.get("weight")
                            st.write(f"- **{d.get('name')}**: {d_sc:.1f} (weight {d_wt})")
                    else:
                        st.json(content)

    # Tab 4: Decision Log
    with tab_decisions:
        st.subheader("Agent Decision Log")
        decisions = memory.get_decisions(run_uuid)
        if decisions:
            dec_rows = [
                {
                    "Time": d.timestamp.strftime("%H:%M:%S"),
                    "Agent": d.agent.value.upper(),
                    "Category": d.category.value.upper(),
                    "Summary": d.summary,
                    "Rationale": d.rationale[:200],
                }
                for d in decisions
            ]
            st.table(dec_rows)
        else:
            st.info("No decisions recorded for this run.")


if __name__ == "__main__":
    render_dashboard()
