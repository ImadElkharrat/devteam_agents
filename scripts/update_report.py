"""Insert the latest benchmark results into docs/report/rapport_final.md.

Replaces the block between <!-- BENCHMARK:START --> and <!-- BENCHMARK:END --> with the
``summary.md`` of the most recent ``reports/benchmark-*`` directory, so the report always
shows real, regenerable numbers.

Usage:  python scripts/update_report.py [--benchmark-dir reports/benchmark-YYYYmmdd-HHMMSS]
"""

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORT = ROOT / "docs" / "report" / "rapport_final.md"
START, END = "<!-- BENCHMARK:START -->", "<!-- BENCHMARK:END -->"


def latest_benchmark(reports: Path) -> Path | None:
    runs = sorted(p for p in reports.glob("benchmark-*") if (p / "summary.md").is_file())
    return runs[-1] if runs else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark-dir", type=Path)
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    bench = args.benchmark_dir or latest_benchmark(ROOT / "reports")
    if bench is None or not (bench / "summary.md").is_file():
        print("No benchmark found: run scripts/run_benchmark.py first.")
        return 2
    summary = (bench / "summary.md").read_text(encoding="utf-8")
    # Demote headings so they fit under section 6.4 of the report.
    summary = re.sub(r"^# .*\n+", "", summary, count=1, flags=re.MULTILINE)
    summary = re.sub(r"^## ", "#### ", summary, flags=re.MULTILINE)
    block = (
        f"{START}\nSource : `{bench.relative_to(ROOT).as_posix()}` "
        f"(résultats complets : `results.csv`, `results.json`).\n\n{summary.strip()}\n{END}"
    )

    text = REPORT.read_text(encoding="utf-8")
    if START not in text or END not in text:
        print(f"Markers {START} / {END} not found in {REPORT}")
        return 2
    pattern = re.compile(re.escape(START) + r".*?" + re.escape(END), re.DOTALL)
    REPORT.write_text(pattern.sub(lambda _: block, text), encoding="utf-8", newline="\n")
    print(f"Report updated with {bench.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
