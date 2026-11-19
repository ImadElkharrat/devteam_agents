"""Run the benchmark: each request x N repeats → evaluation reports + comparison table.

Usage (from the project root, with an LLM configured in .env):
    python scripts/run_benchmark.py                          # 6 requests x 3 runs
    python scripts/run_benchmark.py --cases students-api --repeats 1
    python scripts/run_benchmark.py --baxbench 5             # + 5 BaxBench FastAPI scenarios
    python scripts/run_benchmark.py --no-judge

Outputs: reports/benchmark-<timestamp>/summary.md (table), results.csv, results.json,
and one evaluation report per run in reports/runs/<run_id>/.
"""

import argparse
import logging
import sys
from pathlib import Path

from devteam.config import LLMProvider, load_settings
from devteam.datasets import build_corpus, load_requests, load_scenarios
from devteam.evaluation import BenchmarkRunner, Judge, make_pipeline
from devteam.llm.client import LLMClient
from devteam.memory.store import MemoryStore

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--cases", help="comma-separated case ids (default: all requests)")
    parser.add_argument(
        "--baxbench", type=int, default=0, help="add the first N BaxBench scenarios"
    )
    parser.add_argument("--no-judge", action="store_true", help="skip the LLM judge")
    parser.add_argument("--threshold", type=float, default=70.0)
    parser.add_argument("--reports-dir", type=Path, default=ROOT / "reports")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    settings = load_settings()
    if settings.llm.provider == LLMProvider.FAKE or not settings.llm.api_key:
        print("A real LLM is required: set LLM_PROVIDER and its API key in .env.")
        return 2

    requests = load_requests(ROOT / "benchmarks" / "requests.yaml")
    scenarios = []
    if args.baxbench:
        scenarios = load_scenarios(settings.data_dir / "baxbench_fastapi_scenarios.csv")[
            : args.baxbench
        ]
    cases = build_corpus(requests, scenarios)
    if args.cases:
        wanted = {c.strip() for c in args.cases.split(",")}
        cases = [c for c in cases if c.id in wanted]
        unknown = wanted - {c.id for c in cases}
        if unknown:
            print(f"Unknown case ids: {', '.join(sorted(unknown))}")
            return 2

    memory = MemoryStore(settings.workspaces_dir / "devteam.db")
    judge = None if args.no_judge else Judge(LLMClient(settings.judge))
    runner = BenchmarkRunner(
        memory,
        settings.workspaces_dir,
        args.reports_dir,
        make_pipeline(settings, memory),
        judge=judge,
        threshold=args.threshold,
        generator_model=f"{settings.llm.provider.value}/{settings.llm.model}",
    )
    print(f"Benchmark: {len(cases)} case(s) x {args.repeats} repeat(s)")
    out_dir = runner.run(cases, repeats=args.repeats)
    print((out_dir / "summary.md").read_text(encoding="utf-8"))
    print(f"Results written to {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
