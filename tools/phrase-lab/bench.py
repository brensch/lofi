#!/usr/bin/env python3
"""Regression bench: re-mine frozen fixtures and report fidelity.

Fixtures are complete run directories (source.json + mix.wav + stems/) frozen
under target/phrase-lab/bench-fixtures/. Run this before and after any change
to the transcription, alignment, extraction, or rendering code:

    ~/.cache/lofi-tools/audio-analysis/.venv/bin/python tools/phrase-lab/bench.py

The output table is the objective before/after for pipeline changes — if the
overall score drops, the change regressed and should not ship. History is
appended to bench-history.jsonl with a label so trends survive the terminal.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "target/phrase-lab/bench-fixtures"
HISTORY = FIXTURES / "bench-history.jsonl"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixtures", type=Path, default=FIXTURES)
    parser.add_argument("--label", default="", help="short note stored with this bench run")
    args = parser.parse_args()

    fixture_dirs = sorted(
        d for d in args.fixtures.iterdir()
        if d.is_dir() and (d / "source.json").exists() and (d / "stems").is_dir()
    ) if args.fixtures.is_dir() else []
    if not fixture_dirs:
        sys.exit(f"no fixtures under {args.fixtures} — copy run dirs (source.json + mix.wav + stems/) there")

    results = []
    for fixture in fixture_dirs:
        with tempfile.TemporaryDirectory(prefix="phrase-bench-") as tmp:
            tmp_path = Path(tmp)
            work = tmp_path / "run"
            shutil.copytree(fixture, work)
            subprocess.run(
                [sys.executable, str(Path(__file__).with_name("mine.py")),
                 "--mine-only", str(work),
                 "--output", str(tmp_path / "mined.jsonl"),
                 "--gallery", str(tmp_path / "gallery")],
                check=True, capture_output=True, text=True,
            )
            entry = tmp_path / "gallery" / work.name / "meta.json"
            fid = json.loads(entry.read_text()).get("fidelity", {}) if entry.exists() else {}
            results.append({"fixture": fixture.name, "fidelity": fid})

    print(f"{'fixture':<32} {'overall':>7}  lanes")
    overall_values = []
    for row in results:
        fid = row["fidelity"]
        overall = fid.get("overall")
        if isinstance(overall, (int, float)):
            overall_values.append(overall)
        lanes = "  ".join(
            f"{k}:{v['score']:.2f}" for k, v in fid.items() if k != "overall"
        )
        shown = f"{overall:.3f}" if isinstance(overall, (int, float)) else "—"
        print(f"{row['fixture']:<32} {shown:>7}  {lanes}")
    mean = sum(overall_values) / len(overall_values) if overall_values else 0.0
    print(f"{'MEAN':<32} {mean:>7.3f}")

    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with HISTORY.open("a") as handle:
        handle.write(json.dumps({
            "ts": int(time.time()), "label": args.label,
            "mean_overall": round(mean, 4), "results": results,
        }) + "\n")


if __name__ == "__main__":
    main()
