# haql-closeout

Deterministic month-end closeout QC for oil and gas production data. Checks well tests vs daily, downtime consistency, field balance, and date continuity.

**Design principles:** No AI. Every finding traces to a source row and input SHA-256. Never modifies source data. Never guesses units when ambiguous. Runs offline.

## What it checks

- **CC001_WELL_TEST_VS_DAILY** – Well test rates vs. reported daily average (large swings)
- **CC002_DOWNTIME_VS_PRODUCTION** – Well reports shut-in (zero uptime) but producing (material volume)
- **CC003_DATE_CONTINUITY** – Unexpected gaps in reporting per well (based on well's own cadence)
- **CC004_FIELD_BALANCE** – Field-level balance sanity (produced vs disposed/sold/inventory delta)
- **CC005_CUMULATIVE_DECREASING** – Cumulative totals that decrease
- **CC006_NEGATIVE_RATES** – Negative production/injection rates
- **CC007_DUPLICATE_WELL_DATE** – Same well/date appears twice

## Installation

```bash
pip install .
```

## Usage

```bash
haql-closeout -i production.csv -r closeout.json
```

Common options:

```bash
haql-closeout -i production.csv --list-rules      # ruleset + severities, no input needed
haql-closeout -i production.csv --columns         # detected columns + input sha256
haql-closeout -i production.csv --fail-on high    # exit 1 only at/above high
python -m haql_closeout -i production.csv         # run without installing the script
```

Exit codes:

| Code | Meaning |
|------|---------|
| 0 | clean run, no findings at or above `--fail-on` |
| 1 | findings present (any severity, when `--fail-on never`, the default) |
| 2 | input missing/unreadable, **or a rule raised an error** |

A crashed rule always exits `2` and is recorded under `rule_errors` in the
report with `"complete": false`. A partial audit is never reported as a
clean one.

## Output

`closeout.json` carries `input.sha256`, `summary`, `rule_errors`, and one
entry per finding. Every finding includes `source_row` — a 1-indexed row in
the input file.

`CC004_FIELD_BALANCE` is an aggregate rule: its `source_row` is an anchor
(the first contributing sold row for that date) rather than the sole culprit,
and `context.note` says so explicitly.

## License

Proprietary, source-available. See LICENSE.
