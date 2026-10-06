from __future__ import annotations
import re
from collections import defaultdict
from datetime import datetime
from typing import Iterable, Any

from .schema import Issue, Severity

RULES = {}
RULE_META = {}

def rule(rule_id: str, *, description: str, default_severity: Severity):
    def wrap(fn):
        RULES[rule_id] = fn
        RULE_META[rule_id] = {"description": description, "default_severity": default_severity.value}
        return fn
    return wrap

# Stream keywords mapped to a canonical phase. Only these exact keywords are
# used for phase detection; "bbl"/"mcf"/"sm3" are unit tokens and are handled
# separately so a unit name alone never implies a phase.
_PHASE_OIL = ("oil", "crude", "liquid")
_PHASE_GAS = ("gas", "sgas", "casinghead", "associated")
_PHASE_WATER = ("water", "brine", "wat")
_PHASES = _PHASE_OIL + _PHASE_GAS + _PHASE_WATER

def _has_kw(c: str, kws) -> bool:
    """Keyword match on token boundaries so 'wi' does not match 'willow'."""
    toks = set(_tokens(c))
    return any(k in toks for k in kws)

def _is_inj_col(c: str) -> bool:
    return _has_kw(c, ("inj", "inject", "injection", "wi", "gi", "ginj", "winj"))

def _is_rate_col(c: str) -> bool:
    """True for a per-period production/injection volume column.

    Requires a phase keyword or a volumetric unit, and excludes cumulative
    totals. An earlier version matched bare substrings, which classified
    columns such as 'producing_wells' or 'water_depth' as rates and produced
    false HIGH findings in CC002/CC006.
    """
    cl = str(c).lower()
    if _is_uptime_col(c) or _is_cum_col(c):
        return False
    if _has_kw(cl, _COUNT_TOKENS):
        return False  # 'active_wi_count' is a well count, not a rate
    has_phase = _has_kw(cl, _PHASES)
    has_unit = _has_kw(cl, ("bbl", "mcf", "sm3", "bbls", "m3", "scf", "bopd", "mcfd", "l"))
    # injection columns count as rates too (they are per-period volumes)
    if _is_inj_col(c):
        has_phase = True
    return has_phase or has_unit

def _is_cum_col(c: str) -> bool:
    return _has_kw(c, ("cum", "cumulative", "total", "tot"))

def _is_uptime_col(c: str) -> bool:
    toks = set(_tokens(c))
    if "uptime" in toks:
        return True
    # on_stream / stream_hrs / hours_on_stream style
    if "stream" in toks and toks & {"on", "hrs", "hours", "hr", "h"}:
        return True
    return False

# Disposition / sales columns. Matched on tokens and on multi-word phrases,
# checked BEFORE the production match so 'oil_sold' is classified as sold
# rather than being added to production as well.
_SOLD_PHRASES = (
    "sold", "sales", "delivered", "deliveries", "delivery", "disposition",
    "disposed", "disp", "transferred", "transfer", "removed", "lifted",
    "lifts", "exported", "pumped",
)
_PROD_PHRASES = (
    "produced", "production", "prod", "gross", "net", "recovered", "recovery",
    "volume", "vol", "volumes", "allocated", "allocation",
)

# A count of wells is not a volumetric rate, even when the column name also
# carries a phase or injection token (e.g. 'active_wi_count').
_COUNT_TOKENS = ("count", "counts", "num", "number", "n", "no", "wells", "well")

def _classify_volume_col(c: str) -> str | None:
    """Return 'sold' | 'produced' | None for a per-period volume column.

    Exclusivity matters: a column lands in exactly one bucket, so the same
    value is never summed into both sides of the balance. Checked in token
    space, so 'oil_sold' is 'sold' and never also counted as production.
    """
    cl = str(c).lower()
    if _is_uptime_col(c) or _is_cum_col(c):
        return None
    if not _is_rate_col(c):
        return None
    if _has_kw(cl, _SOLD_PHRASES):
        return "sold"
    if _has_kw(cl, _PROD_PHRASES):
        return "produced"
    # a bare phase column ('oil', 'gas') is production by default
    if _has_kw(cl, _PHASES):
        return "produced"
    return None

def _tokens(name: str) -> list[str]:
    """Split a column name into lowercase tokens on non-alphanumerics."""
    return [t for t in re.split(r"[^a-z0-9]+", str(name).lower()) if t]

# Define actual rules
@rule("CC001_WELL_TEST_VS_DAILY", description="Well test rate vs reported daily average shows large swing", default_severity=Severity.MEDIUM)
def r001_test_vs_daily(rows, cols, **kw):
    issues = []
    # look for common columns
    test_cols = [c for c in cols if _has_kw(c, ("test", "tests", "tested")) and _is_rate_col(c)]
    daily_cols = [c for c in cols if _has_kw(c, ("daily", "day", "dd", "per", "avg", "average", "mean")) and _is_rate_col(c)]
    test_cols = [c for c in test_cols if c not in daily_cols]
    if not test_cols or not daily_cols:
        return issues  # don't guess
    for r in rows:
        if not r.well_id or not r.date:
            continue
        for tc in test_cols:
            tv = r.values.get(tc)
            if tv is None or tv <= 0:
                continue
            for dc in daily_cols:
                dv = r.values.get(dc)
                if dv is None or dv <= 0:
                    continue
                if dv == 0:
                    continue
                ratio = abs(tv / dv) if dv != 0 else 0
                if ratio > 2.0 or ratio < 0.5:  # >100% swing either way
                    issues.append(Issue(
                        rule_id="CC001_WELL_TEST_VS_DAILY",
                        well_id=r.well_id,
                        date=r.date,
                        severity=Severity.MEDIUM,
                        message=f"large swing between {tc} and {dc}",
                        source_row=r.line,
                        column=tc,
                        observed={"test": tv, "daily": dv, "ratio": ratio},
                        expected="test within ~50-200% of daily",
                        suggestion="verify test data and daily allocation",
                        original_value=str(tv),
                        context={"other_col": dc},
                    ))
    return issues

@rule("CC002_DOWNTIME_VS_PRODUCTION", description="Zero uptime but material production", default_severity=Severity.HIGH)
def r002_downtime_vs_prod(rows, cols, **kw):
    issues = []
    uptime = None
    for c in cols:
        if _is_uptime_col(c):
            uptime = c
            break
    if not uptime:
        return issues
    rate_cols = [c for c in cols if _is_rate_col(c) and not _is_uptime_col(c)]
    for r in rows:
        if not r.well_id or not r.date: continue
        uh = r.values.get(uptime)
        if uh is None or uh != 0:
            continue
        for rc in rate_cols:
            v = r.values.get(rc)
            if v is None or v <= 0:
                continue
            if v > 0.01:  # material threshold
                issues.append(Issue(
                    rule_id="CC002_DOWNTIME_VS_PRODUCTION",
                    well_id=r.well_id,
                    date=r.date,
                    severity=Severity.HIGH,
                    message=f"zero {uptime} but {rc}={v}",
                    source_row=r.line,
                    column=uptime,
                    observed={uptime: uh, rc: v},
                    expected="uptime>0 when producing",
                    suggestion="resolve contradiction between uptime and volumes",
                    original_value=str(v),
                ))
    return issues

@rule("CC003_DATE_CONTINUITY", description="Unusual gap in reporting per well", default_severity=Severity.MEDIUM)
def r003_gaps(rows, cols, **kw):
    issues = []
    # keep the source line alongside each date so a gap can be anchored
    by_well = defaultdict(list)
    for r in rows:
        if r.well_id and r.date:
            try:
                by_well[r.well_id].append((datetime.fromisoformat(r.date), r.line))
            except Exception:
                pass
    for wid, seq in by_well.items():
        if len(seq) < 2: continue
        seq.sort()
        dates = [d for d, _ in seq]
        diffs = [(b - a).days for a, b in zip(dates, dates[1:])]
        if not diffs: continue
        med = sorted(diffs)[len(diffs)//2]
        if med <= 0:
            continue
        for i, dd in enumerate(diffs):
            if dd > med * 2 + 1 and dd > 3:  # gap > 2x typical
                prev_date, prev_line = seq[i]
                gap_date, gap_line = seq[i + 1]
                missing = dd - 1
                issues.append(Issue(
                    rule_id="CC003_DATE_CONTINUITY",
                    well_id=wid,
                    date=gap_date.date().isoformat(),
                    severity=Severity.MEDIUM,
                    message=f"gap of {dd} days (typical ~{med}), {missing} day(s) missing",
                    # anchored on the first row after the gap; the last row
                    # before it is carried in context so the span is visible
                    source_row=gap_line,
                    observed={"gap_days": dd, "prev": prev_date.date().isoformat()},
                    expected=f"~{med} day intervals",
                    suggestion="verify missing reports",
                    original_value=str(dd),
                    context={
                        "anchor": "first row after gap",
                        "row_before_gap": prev_line,
                        "row_after_gap": gap_line,
                        "gap_days": dd,
                        "typical_interval_days": med,
                    },
                ))
    return issues

@rule("CC004_FIELD_BALANCE", description="Field balance sanity check", default_severity=Severity.MEDIUM)
def r004_balance(rows, cols, **kw):
    issues = []
    # exclusive classification: each column goes to exactly one side
    prod_cols, sold_cols = [], []
    for c in cols:
        kind = _classify_volume_col(c)
        if kind == "produced":
            prod_cols.append(c)
        elif kind == "sold":
            sold_cols.append(c)
    if not prod_cols or not sold_cols:
        return issues  # never guess a balance from one side only

    by_date = defaultdict(lambda: {
        "prod": 0.0, "sold": 0.0,
        "prod_rows": [], "sold_rows": [],
        "prod_cols": set(), "sold_cols": set(),
    })
    for r in rows:
        if not r.date: continue
        b = by_date[r.date]
        for c in prod_cols:
            v = r.values.get(c)
            if v is None or v <= 0: continue
            b["prod"] += v
            b["prod_rows"].append(r.line)
            b["prod_cols"].add(c)
        for c in sold_cols:
            v = r.values.get(c)
            if v is None or v < 0: continue
            b["sold"] += v
            b["sold_rows"].append(r.line)
            b["sold_cols"].add(c)

    for d in sorted(by_date):
        s = by_date[d]
        if s["prod"] <= 0 or s["sold"] <= s["prod"] * 1.5:
            continue
        # an aggregate rule still needs an anchor: point at the smallest
        # contributing row on the sold side, which is where an operator
        # starts looking, and list every contributing row in context
        anchor = min(s["sold_rows"]) if s["sold_rows"] else 0
        issues.append(Issue(
            rule_id="CC004_FIELD_BALANCE",
            well_id=None,
            date=d,
            severity=Severity.MEDIUM,
            message=(
                f"sold/delivered {s['sold']:.4g} exceeds produced "
                f"{s['prod']:.4g} by >50%"
            ),
            source_row=anchor,
            observed={"produced": s["prod"], "sold": s["sold"]},
            expected="sold <= 1.5 * produced",
            suggestion="check disposition/sales vs production",
            original_value=str(s["sold"]),
            context={
                "anchor": "first contributing sold row for this date",
                "produced_columns": sorted(s["prod_cols"]),
                "sold_columns": sorted(s["sold_cols"]),
                "rows_counted": len(set(s["sold_rows"]) | set(s["prod_rows"])),
                "note": "aggregate rule: source_row is an anchor, not the sole culprit",
            },
        ))
    return issues

@rule("CC005_CUMULATIVE_DECREASING", description="Cumulative total decreases", default_severity=Severity.HIGH)
def r005_cum_dec(rows, cols, **kw):
    issues = []
    cum_cols = [c for c in cols if _is_cum_col(c)]
    # per well
    by_well = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if not r.well_id or not r.date: continue
        try:
            dt = datetime.fromisoformat(r.date)
        except Exception: continue
        for cc in cum_cols:
            v = r.values.get(cc)
            if v is not None:
                by_well[r.well_id][cc].append((dt, v, r.line))
    for wid, cdict in by_well.items():
        for cc, seq in cdict.items():
            seq.sort(key=lambda x: x[0])
            prev = None
            for dt,v,ln in seq:
                if prev is not None and v < prev - 1e-9:  # decreased
                    issues.append(Issue(
                        rule_id="CC005_CUMULATIVE_DECREASING",
                        well_id=wid,
                        date=dt.date().isoformat(),
                        severity=Severity.HIGH,
                        message=f"{cc} decreased",
                        source_row=ln,
                        column=cc,
                        observed={"prev": prev, "curr": v},
                        expected="monotonic non-decreasing",
                        suggestion="investigate cumulative reset/correction",
                        original_value=str(v),
                    ))
                prev = v
    return issues

@rule("CC006_NEGATIVE_RATES", description="Negative production/injection rate", default_severity=Severity.HIGH)
def r006_neg(rows, cols, **kw):
    issues = []
    rate_cols = [c for c in cols if _is_rate_col(c) and not _is_uptime_col(c)]
    for r in rows:
        if not r.well_id or not r.date: continue
        for rc in rate_cols:
            v = r.values.get(rc)
            if v is not None and v < 0:
                issues.append(Issue(
                    rule_id="CC006_NEGATIVE_RATES",
                    well_id=r.well_id,
                    date=r.date,
                    severity=Severity.HIGH,
                    message=f"negative {rc}",
                    source_row=r.line,
                    column=rc,
                    observed=v,
                    expected=">= 0",
                    suggestion="check sign convention",
                    original_value=str(v),
                ))
    return issues

@rule("CC007_DUPLICATE_WELL_DATE", description="Duplicate well/date", default_severity=Severity.HIGH)
def r007_dup(rows, cols, **kw):
    issues = []
    seen = {}
    for r in rows:
        if not r.well_id or not r.date: continue
        k = (r.well_id, r.date)
        if k in seen:
            issues.append(Issue(
                rule_id="CC007_DUPLICATE_WELL_DATE",
                well_id=r.well_id,
                date=r.date,
                severity=Severity.HIGH,
                message="duplicate well/date",
                source_row=r.line,
                observed=f"line {r.line}",
                expected="exactly one row",
                suggestion="resolve duplicate",
                original_value=str(r.line),
                context={"first": seen[k]},
            ))
        else:
            seen[k] = r.line
    return issues

def run_all(rows, cols, sha, path):
    from .schema import AuditReport
    from datetime import datetime
    report = AuditReport(
        tool="haql-closeout",
        tool_version="0.1.0",
        input_path=path,
        input_sha256=sha,
        run_started=datetime.utcnow().isoformat() + "Z",
        rows_read=len(rows),
        wells_seen=len({r.well_id for r in rows if r.well_id}),
    )
    # A rule that raises must never look like a clean run. Errors are
    # recorded on the report so a partial audit is visible to the caller
    # instead of being silently reported as 'no findings'.
    errors = {}
    for rid, fn in RULES.items():
        try:
            issues = fn(rows, cols)
        except Exception as exc:
            errors[rid] = f"{type(exc).__name__}: {exc}"
            continue
        for iss in issues:
            report.add(iss)
    report.config["rule_errors"] = errors
    report.rule_errors = errors
    report.run_finished = datetime.utcnow().isoformat() + "Z"
    return report
