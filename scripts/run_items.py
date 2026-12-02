"""Run benchmark items through a model, one independent API call per item, and score them.

Setup (once):  pip install -r requirements.txt
               export ANTHROPIC_API_KEY=...      # never commit or paste this anywhere

Examples:
  python scripts/run_items.py --list-models
  python scripts/run_items.py --model <model-id> --pilot data/pilot2 --format both
  python scripts/run_items.py --model <model-id> --items items/tier1_v0.jsonl items/tier3_v0.jsonl \\
                              --format coords --style direct
  python scripts/run_items.py --summarize runs/<file>.jsonl

Re-running the same command resumes: calls already logged without an error are skipped.
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from src.items import load_items  # noqa: E402
from src.runner import AnthropicClient, list_anthropic_models, load_log, run_items, summarize  # noqa: E402

DEFAULT_ITEMS = [ROOT / "items" / "tier1_v0.jsonl", ROOT / "items" / "tier3_v0.jsonl"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", help="exact model id (see --list-models)")
    ap.add_argument("--items", nargs="+", type=Path, help="item JSONL files (default: tier1 + tier3)")
    ap.add_argument("--pilot", type=Path, help="pilot folder: run only the item_ids in its answer_key.csv")
    ap.add_argument("--format", choices=["coords", "image", "both"], default="coords")
    ap.add_argument("--style", choices=["direct", "reason"], default="direct")
    ap.add_argument("--thinking", choices=["disabled", "adaptive", "default"], default="disabled",
                    help="extended thinking (default: disabled)")
    ap.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], help="optional effort level")
    ap.add_argument("--limit", type=int, help="run only the first N items (for a quick check)")
    ap.add_argument("--workers", type=int, default=4, help="parallel calls (lower it if you hit rate limits)")
    ap.add_argument("--out", type=Path, help="log file (default: runs/<date>_<model>_<style>.jsonl)")
    ap.add_argument("--list-models", action="store_true")
    ap.add_argument("--summarize", type=Path, help="print the summary of an existing log and exit")
    a = ap.parse_args()

    pd.set_option("display.width", 160)
    if a.list_models:
        print("\n".join(list_anthropic_models()))
        return
    if a.summarize:
        print(summarize(load_log(a.summarize)).to_string(index=False))
        return
    if not a.model:
        ap.error("--model is required (use --list-models to see ids)")

    items = [it for p in (a.items or DEFAULT_ITEMS) if p.exists() for it in load_items(p)]
    if a.pilot:
        keep = set(pd.read_csv(a.pilot / "answer_key.csv").item_id)
        items = [it for it in items if it.item_id in keep]
        missing = keep - {it.item_id for it in items}
        if missing:
            sys.exit(f"pilot item ids not found in the item files: {sorted(missing)}")
    if a.limit:
        items = items[: a.limit]
    formats = ("coords", "image") if a.format == "both" else (a.format,)
    tag = "pilot_" + a.pilot.name if a.pilot else "items"
    out = a.out or ROOT / "runs" / f"{datetime.now():%Y%m%d}_{tag}_{a.model}_{a.style}_think-{a.thinking}.jsonl"

    log = run_items(items, AnthropicClient(a.model, thinking=a.thinking, effort=a.effort), out, formats=formats, style=a.style, workers=a.workers)
    s = summarize(log)
    print("\n" + (s.to_string(index=False) if not s.empty else "no successful calls - see the error above"))
    print(f"\nfull log: {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
