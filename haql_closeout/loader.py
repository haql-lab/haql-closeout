from __future__ import annotations
import csv
import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

@dataclass
class Row:
    line: int
    well_id: str | None
    date: str | None
    values: dict[str, float | None] = field(default_factory=dict)
    raw: dict[str, str] = field(default_factory=dict)
    invalid_numeric: set[str] = field(default_factory=set)

def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        h.update(f.read())
    return h.hexdigest()

def load_csv(path: Path, well_col="well_id", date_col="date") -> tuple[list[Row], list[str], str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    # normalize
    lines = text.splitlines()
    if not lines:
        return [], [], _sha256(path)

    # simple csv
    reader = csv.DictReader(lines)
    cols = reader.fieldnames or []
    rows = []
    for i, r in enumerate(reader, start=2):  # header line 1
        well_id = r.get(well_col) or r.get("WELL_BORE_CODE") or r.get("well")
        if well_id:
            well_id = well_id.strip()
        else:
            well_id = None
        d = r.get(date_col) or r.get("DATEPRD") or r.get("date")
        if d:
            d = d.strip()
            # try parse
            try:
                dt = datetime.fromisoformat(d.replace("/", "-"))
                d_iso = dt.date().isoformat()
            except Exception:
                d_iso = d
        else:
            d_iso = None
        values = {}
        invalid = set()
        for k, v in r.items():
            if v is None or v == "":
                values[k] = None
                continue
            try:
                # handle commas? simple
                vv = v.replace(",", "").strip()
                # try float
                values[k] = float(vv)
            except Exception:
                values[k] = None
                invalid.add(k)
        rows.append(Row(line=i, well_id=well_id, date=d_iso, values=values, raw=r, invalid_numeric=invalid))
    return rows, list(cols), _sha256(path)
