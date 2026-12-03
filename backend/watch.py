"""Check the filing feeds once, for cron / Windows Task Scheduler.

Usage:
  python watch.py              record new IPO/buyback/acquisition filings (free: no model calls)
  python watch.py --analyze    also run the full analysis on each new filing (costs model credits)
"""
import argparse
import sys

from engine import watcher


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--analyze", action="store_true", help="analyze each new filing")
    args = parser.parse_args()

    out = watcher.poll()
    for err in out["errors"]:
        print(f"FEED ERROR {err}")
    print(f"checked {out['checked']} feed(s): {len(out['new'])} new filing(s)")
    for item in out["new"]:
        print(f"  [{item['kind']}] {item['title']}\n      {item['link']}")
        if args.analyze:
            done = watcher.analyze_item(item)
            print(f"      -> {done['status']}{': ' + done['note'] if done.get('note') else ''}")
    return 1 if out["errors"] and not out["new"] else 0


if __name__ == "__main__":
    sys.exit(main())
