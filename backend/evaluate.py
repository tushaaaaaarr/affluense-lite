"""Score saved reports against the hand-checked answer keys in benchmarks/.

Usage:
  python evaluate.py                          every saved report that read a benchmarked filing
  python evaluate.py outputs/<event>/report.json
  python evaluate.py --json                   machine-readable scores (for dashboards/CI)
  python evaluate.py --min-recall 0.9 --min-precision 0.95   exit 1 if the totals are below
"""
import argparse
import json
import sys
from pathlib import Path

from engine.shared import benchmark, config


def _pct(rate):
    return "n/a" if rate is None else f"{rate:.0%}"


def show(path, s):
    print(f"\n{s['name']}\n  report:  {path}\n  checked: {s['checked_against']}")
    print(f"  recall     {s['recall']['found']}/{s['recall']['expected']} sellers ({_pct(s['recall']['rate'])})")
    for group in ("individuals", "institutions"):
        g = s[group]
        missed = f"  missed: {', '.join(g['missed'])}" if g["missed"] else ""
        print(f"    {group:<13}{g['found']}/{g['expected']}{missed}")
    p = s["precision"]
    print(f"  precision  {p['correct']}/{p['claimed']} claimed sellers are real ({_pct(p['rate'])})"
          + (f"  false: {', '.join(p['false_positives'])}" if p["false_positives"] else ""))
    r = s["routing"]
    print(f"  routing    {r['correct']}/{r['checked']} put in the right list (person vs institution)"
          + (f"  wrong: {', '.join(r['misrouted'])}" if r["misrouted"] else ""))
    sh = s["shares"]
    print(f"  shares     {sh['exact']}/{sh['checked']} offered-share counts exact")
    for m in sh["mismatches"]:
        print(f"    {m['name']}: expected {m['expected']:,}, got {m['got']}")
    if s["other_leads"]:
        print(f"  outside the answer key (other transaction types): {len(s['other_leads'])}")
    f = s["run"]
    v = f["versions"]
    print(f"  run        model {v.get('model', '?')}, extract prompt {v.get('extract_prompt', '?')}, "
          f"${f['cost_usd']}, {f['wall_seconds']}s, quote pass rate {_pct(f['quote_pass_rate'])}, "
          f"{f['mentions_repaired']} repaired")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("reports", nargs="*", type=Path)
    parser.add_argument("--json", action="store_true", help="print scores as JSON")
    parser.add_argument("--min-recall", type=float)
    parser.add_argument("--min-precision", type=float)
    parser.add_argument("--min-shares", type=float, help="minimum share-count exact-match rate")
    args = parser.parse_args()

    scored = []
    for path in args.reports or sorted(config.OUT_DIR.glob("*/report.json")):
        result = json.loads(path.read_text(encoding="utf-8"))
        s = benchmark.for_result(result)
        if s:
            s["report"] = str(path)
            s["run"] = benchmark.run_facts(result)
            scored.append(s)
    if not scored:
        print("No saved report read a benchmarked filing. Try: python run.py events/sedemac_ipo.json")
        return 1 if any(x is not None for x in (args.min_recall, args.min_precision, args.min_shares)) else 0

    totals = benchmark.aggregate(scored)
    gates = [("recall", args.min_recall), ("precision", args.min_precision), ("shares_exact", args.min_shares)]
    failed = [f"{name} {totals[name]} < {limit}" for name, limit in gates
              if limit is not None and (totals[name] is None or totals[name] < limit)]

    if args.json:
        print(json.dumps({"totals": totals, "failed_gates": failed, "runs": scored}, indent=2, ensure_ascii=False))
    else:
        for s in scored:
            show(s["report"], s)
        print(f"\nTOTAL over {totals['runs']} run(s): recall {_pct(totals['recall'])}, "
              f"precision {_pct(totals['precision'])}, routing {_pct(totals['routing'])}, "
              f"shares exact {_pct(totals['shares_exact'])}")
        for line in failed:
            print(f"GATE FAILED: {line}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
