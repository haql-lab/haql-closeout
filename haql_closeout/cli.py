from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

from . import __version__
from ._version import RULESET_VERSION
from .loader import load_csv
from .rules import RULES, RULE_META, run_all

_SEV_ORDER = {"critical": 5, "high": 4, "medium": 3, "low": 2, "info": 1}

def _exit_code(report, fail_on: str) -> int:
    """2 when a rule crashed, else 1 if a finding meets --fail-on, else 0.

    A crashed rule outranks a finding: a partial audit is not a pass.
    """
    if report.rule_errors:
        return 2
    if fail_on == "never":
        return 1 if report.summary()["issue_count"] > 0 else 0
    threshold = _SEV_ORDER[fail_on]
    worst = max((_SEV_ORDER[i.severity.value] for i in report.issues), default=0)
    return 1 if worst >= threshold else 0

def main(argv=None):
    p = argparse.ArgumentParser(prog="haql-closeout", description="Deterministic month-end closeout QC")
    p.add_argument("-i", "--input", help="input production CSV")
    p.add_argument("-r", "--report", default="closeout.json")
    p.add_argument("--well-column", default="well_id")
    p.add_argument("--date-column", default="date")
    p.add_argument("--format", choices=["json", "jsonl"], default="json")
    p.add_argument("--list-rules", action="store_true", help="list rule ids and exit")
    p.add_argument("--columns", action="store_true", help="print detected columns and exit")
    p.add_argument("--fail-on", choices=["critical", "high", "medium", "low", "info", "never"], default="never",
                   help="exit non-zero when a finding at or above this severity exists")
    p.add_argument("--version", action="version", version=f"haql-closeout {__version__} (ruleset {RULESET_VERSION})")
    args = p.parse_args(argv)

    # informational subcommands must work without an input file
    if args.list_rules:
        for rid in sorted(RULES):
            meta = RULE_META[rid]
            print(f"{rid:32} {meta['default_severity']:8} {meta['description']}")
        return 0

    if not args.input:
        p.error("-i/--input is required (or use --list-rules / --columns)")

    path = Path(args.input)
    if not path.exists():
        print(f"haql-closeout: {path} not found", file=sys.stderr)
        return 2

    rows, cols, sha = load_csv(path, well_col=args.well_column, date_col=args.date_column)

    if args.columns:
        print(f"rows={len(rows)} sha256={sha}")
        for c in cols:
            print(f"  {c}")
        return 0

    report = run_all(rows, cols, sha, str(path))
    out = Path(args.report)
    if args.format == "jsonl":
        with out.open("w", encoding="utf-8") as f:
            for iss in report.issues:
                f.write(json.dumps(iss.to_dict(), default=str) + "\n")
        print(f"wrote {out}")
        return _exit_code(report, args.fail_on)

    out.write_text(json.dumps(report.to_dict(), indent=2, default=str), encoding="utf-8")
    s = report.summary()
    print(f"rows={s['rows_read']} wells={s['wells_seen']} issues={s['issue_count']} high={s['by_severity'].get('high',0)} med={s['by_severity'].get('medium',0)} crit={s['by_severity'].get('critical',0)}")

    # a partial audit must not read as a clean one
    if report.rule_errors:
        print(f"WARNING: {len(report.rule_errors)} rule(s) failed and were skipped:", file=sys.stderr)
        for rid, err in sorted(report.rule_errors.items()):
            print(f"  {rid}: {err}", file=sys.stderr)

    print(f"report -> {out}")

    # A crashed rule outranks any threshold: a partial audit is not a pass,
    # including under the default --fail-on never.
    if report.rule_errors:
        return 2

    if args.fail_on == "never":
        # historical behaviour: findings alone do not fail the run
        return 1 if s["issue_count"] > 0 else 0
    return _exit_code(report, args.fail_on)

if __name__ == "__main__":
    sys.exit(main())
