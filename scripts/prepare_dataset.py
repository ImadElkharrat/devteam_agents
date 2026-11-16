"""Download BaxBench from Hugging Face and export the Python-FastAPI scenarios to CSV.

Usage (from the project root):
    python scripts/prepare_dataset.py            # BaxBench + AutoBaxBench
    python scripts/prepare_dataset.py --no-auto  # BaxBench only
"""

import argparse
import sys
from collections import Counter
from pathlib import Path

from devteam.datasets import (
    FASTAPI_ENV_ID,
    BaxBenchSource,
    build_corpus,
    export_csv,
    fetch_scenarios,
    load_requests,
    load_scenarios,
)

ROOT = Path(__file__).resolve().parent.parent
OUTPUTS = {
    BaxBenchSource.BAXBENCH: ROOT / "data" / "baxbench_fastapi_scenarios.csv",
    BaxBenchSource.AUTOBAXBENCH: ROOT / "data" / "autobaxbench_fastapi_scenarios.csv",
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-auto", action="store_true", help="skip AutoBaxBench")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    sources = [BaxBenchSource.BAXBENCH]
    if not args.no_auto:
        sources.append(BaxBenchSource.AUTOBAXBENCH)

    all_scenarios = []
    for source in sources:
        print(f"Téléchargement de {source.value} ({FASTAPI_ENV_ID})...")
        scenarios = fetch_scenarios(source)
        written = export_csv(scenarios, OUTPUTS[source])
        reloaded = load_scenarios(OUTPUTS[source])  # round-trip check
        assert len(reloaded) == written  # noqa: S101
        cwes = Counter(c for s in scenarios for c in s.potential_cwes)
        endpoints = sum(len(s.endpoints()) for s in scenarios)
        print(f"  {written} scénarios -> {OUTPUTS[source].relative_to(ROOT)}")
        print(f"  {endpoints} endpoints attendus, CWE les plus fréquents : {cwes.most_common(5)}")
        all_scenarios.extend(scenarios)

    requests = load_requests(ROOT / "benchmarks" / "requests.yaml")
    corpus = build_corpus(requests, all_scenarios)
    by_source = Counter(c.source.value for c in corpus)
    print(f"Corpus fusionné : {len(corpus)} cas {dict(by_source)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
