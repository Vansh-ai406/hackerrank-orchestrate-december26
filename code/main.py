"""Command-line entry point for the campaign planning agent."""

from __future__ import annotations

import argparse
from pathlib import Path

from agent import CampaignAgent, EvidenceStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate evidence-backed campaign budget plans.")
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "dataset",
        help="Directory containing the provided CSVs, SQLite files, briefs, and media.",
    )
    parser.add_argument(
        "--requests",
        type=Path,
        default=None,
        help="Optional request CSV; defaults to marketing_requests.csv in the dataset directory.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "output.csv",
        help="Destination CSV path.",
    )
    parser.add_argument(
        "--traces",
        type=Path,
        default=Path(__file__).resolve().parent / "agent_traces.jsonl",
        help="Destination for structured per-request evidence retrieval traces.",
    )
    args = parser.parse_args()
    store = EvidenceStore(args.dataset, args.requests)
    rows = CampaignAgent(store).run(args.output, args.traces)
    print(f"Wrote {len(rows)} plans to {args.output}")
    print(f"Wrote retrieval traces to {args.traces}")


if __name__ == "__main__":
    main()